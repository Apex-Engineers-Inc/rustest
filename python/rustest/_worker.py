"""The collection worker: one file in, collected-test data out.

The Rust orchestrator spawns ``python -m rustest._worker`` and talks to it over
stdin/stdout in JSON lines (one object per line, newline-terminated, flushed).  Both
channels are moved off the public fds before any test runs — stdout via
:func:`_detach_protocol_stream`, stdin via :func:`_detach_protocol_stdin` — so a test
cannot block on, swallow, or close the instruction pipe (issue #173).  The
wire contract is frozen in ``src/engine/protocol.rs`` and ``src/engine/manifest.rs``; the
golden strings there are authority and are mirrored byte-for-byte by this module's
tests.  Two rules are easy to violate and impossible to detect downstream:

* **Omission, not emptiness.**  A ``collected`` response carries ``tests`` *or*
  ``error`` — never both keys, never ``"tests":[]``, never ``"error":null``.  The
  Rust decoder tolerates the noisy forms, so only the goldens catch a regression.
* **``ready.protocol_version`` declares what this worker speaks** — it is the
  constant below, never an echo of what ``init`` asked for, or the handshake could
  not detect skew at all.

**pytest is the oracle.**  Every collection rule below cites the installed pytest
source (``.venv/Lib/site-packages/_pytest/``, pytest 8.4.2) that it ports, and the
behaviours that source leaves ambiguous were probed by running pytest itself.  This
module must never ``import pytest``: it installs rustest's compat shim into
``sys.modules`` first (:func:`install_pytest_shim`), so a test module's own
``import pytest`` resolves to ``rustest.compat.pytest`` and its decorators leave the
``__rustest_*`` metadata this module reads.

**The fixture engine** (core 3) is the second half of this module.  Collection now
resolves each test's fixture *closure* — builtins, the conftest chain from rootdir down,
then the module and any test class — because that closure is what expands a
``@pytest.fixture(params=[...])`` fixture into one collected id per parameter.  The same
registry drives setup, scope caching and reverse-order teardown at execute time
(:class:`FixtureRunner`), so what was collected and what runs cannot drift apart.

**The execute half** (core 4) turns a collected id into a ``test_result`` line.  Three rules
carry the whole design: outcomes are classified **by exception type**, never by matching a
message (`_pytest/outcomes.py` defines ``Skipped``/``Failed``/``XFailed`` as classes for
exactly that reason); ``failed`` and ``error`` are separated by the **phase** that raised,
not by the exception; and a ``unittest.TestCase`` runs through ``unittest`` with a real
``TestResult`` whose callbacks are translated back into those same exception types, which is
how pytest itself does it (`_pytest/unittest.py::TestCaseFunction`) and what keeps one
classifier for both worlds.

**What the pytest differential does and does not pin.**  The execute tests compare *status*
per nodeid against real pytest, byte for byte.  They do **not** compare ``message`` text, and
that is a deliberate line: pinning prose would make every upstream reword a red gate.  Message
*shape* is pinned where it is load-bearing — ``[XPASS(strict)]``, ``[NOTRUN]``, and the
traceback filtering — because those distinguish one outcome from another.

**Known scope limits of this worker** (each deliberate, none silent):

* *No ``--runxfail``.*  It is not on the wire, so xfail is always honoured.
* *Boundary-teardown output goes to stderr, not to a test's ``stdout``.*  Class- and
  module-scoped teardown belongs to the tests that just finished; pytest prints it under the
  *previous* test's teardown section because ``runtestprotocol`` is handed ``nextitem``.  The
  execute wire has no lookahead, so :func:`drain_boundaries` runs outside any capture window
  rather than prefixing one test's teardown onto the next test's output.  Per-boundary
  attribution needs a place on the wire — 1c.
* *Traceback filtering reaches only the outermost exception.*  :func:`_format_exception`
  filters the frames of the exception it is given; the sub-tracebacks nested inside a
  ``BaseExceptionGroup`` — which :meth:`FixtureRunner.teardown` raises when several fixtures
  fail at once — are rendered unfiltered, so a runner frame can still appear inside a group's
  sub-traceback.  The status is unaffected; only the message is noisier.
* *``pytest_generate_tests`` without a parameter scope.*  The hook runs on a test class, in
  a test module and in a conftest (:func:`_generated_cases`); ``metafunc.parametrize(scope=)``
  wider than the function, which makes pytest reorder the session, hands off.
* *Async tests sharing a loop run **sequentially**, never batched into one
  ``asyncio.gather``.*  pytest-asyncio drives each coroutine through ``asyncio.Runner.run``
  (`plugin.py::_synchronize_coroutine` l. 708-723), which runs one coroutine to completion
  and cannot be re-entered — so tests sharing a loop scope never overlap under it.  Probed
  on pytest 8.4.2 + pytest-asyncio 1.2.0 with two tests each awaiting ``asyncio.sleep(0.30)``
  on one session-scoped loop: 0.613 s wall, the second starting 3 ms *after* the first
  finished.  Batching would be a wall-clock feature bought with a divergence in execution
  order, output interleaving and failure attribution; a suite that wants the concurrency can
  still ``gather`` inside one test.  The loop-scope machinery batching would need exists
  (:meth:`FixtureRunner.loop_runner`), so it could be added behind an opt-in.
* *``asyncio_debug`` is not on the wire.*  pytest-asyncio builds its runner with
  ``Runner(debug=_get_asyncio_debug(config))`` (l. 809-811); this worker always uses the
  default.  Debug mode changes only the loop's own diagnostics — slow-callback warnings,
  coroutine-origin tracking — and no test outcome.
* *``asyncio_mode`` defaults to ``auto``, where pytest-asyncio defaults to ``strict``.*  Both
  modes are implemented faithfully; only the default differs, and only because rustest cannot
  be uninstalled the way a plugin can.  The reasoning is at ``src/engine/config.rs::
  DEFAULT_ASYNCIO_MODE`` and the measurement is ``conformance/corpus/async/mode-default``.
* *No warning for a bare ``@usefixtures``.*  pytest warns that it has no effect
  (`_pytest/fixtures.py::_getusefixturesnames`); with no warnings channel the mark is simply
  inert, which is the same *behaviour* and one fewer line of output.
* *Markdown code blocks are a rustest tier with no pytest counterpart.*  See
  :func:`collect_markdown`.
* *Items are reordered within a file, not across files.*  pytest groups the tests that share a
  parameter of a fixture wider than ``function`` (`_pytest/fixtures.py::reorder_items`), so the
  fixture is set up once per parameter.  :func:`_reorder_entries` is that pass over one file's
  tests, which is all a **module**- or **class**-scoped parameter can ever group.  A
  *session*- or *package*-scoped ``params=[...]`` fixture used by several files is still set
  up once per file per parameter: three files sharing ``params=["a","b"]`` cost **2** setups
  under pytest and **6** here, because grouping them would interleave the files.
* *``session`` and ``package`` scope are **per worker**, for setup and teardown alike.*  A
  worker is handed a subset of the run's files (``src/engine/collect.rs::route``),
  so a session fixture is instantiated once per worker process — pytest-xdist's contract, and
  the same boundary the asyncio loops have.  The conftest chain's ``FixtureDef`` objects
  are cached per conftest (the value cache keys on their identity).  See
  :data:`_SCOPE_BUCKET` for the teardown bucket, and
  ``conformance/corpus/fixtures/session-scope`` (single-worker, now MATCH) and
  ``conformance/corpus/async/session-loop-shared`` (multi-worker, still waived) for the two
  halves of the measurement.

  **"Once per worker" is a claim about *unparametrized* session and package fixtures.**  A
  ``params=[...]`` one is still re-set-up per file, for the reason in the reordering bullet
  above — the fix shared the ``FixtureDef``, and a parametrized fixture's cache key carries the
  parameter as well.  Measured after the fix, unchanged from before it: 3 files x 2 params =
  **6** setups against pytest's 2.
* *A file is enumerated exactly as handed over.*  pytest never collects ``conftest.py``
  as a test module (it matches no ``python_files`` pattern and is loaded as a plugin),
  so the orchestrator should not send one as a collect target; doing so anyway is
  harmless — a conventional conftest yields no tests — and imports it under its real
  name.
"""

from __future__ import annotations

# `asyncio` is deliberately NOT imported here: it costs ~240 ms on the reference machine and
# a worker pays it N times per run (one process per pool slot) for a suite that may contain
# no async test at all.  The two functions that need it -- `FixtureRunner.run_coroutine` and
# `FixtureRunner._close_loop` -- import it in their own bodies, and the only module-scope
# reference left is the annotation on `self._loop`, which `from __future__ import
# annotations` never evaluates.  Measured: worker boot 550 ms -> 300 ms.
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
    Set as AbstractSet,
)
import ast
from collections import Counter, OrderedDict, deque
import contextlib
from contextlib import AbstractContextManager
import contextvars
import copy
from dataclasses import dataclass, field, replace
import fnmatch
import functools
import hashlib
import importlib
import inspect
import io
import itertools
import json
import math
import os
from pathlib import Path
import platform
import sys
import textwrap
import threading
import time
import traceback
import types
from typing import (
    TYPE_CHECKING,
    Any,
    BinaryIO,
    Final,
    Literal,
    NoReturn,
    NotRequired,
    Protocol,
    TextIO,
    TypedDict,
    cast,
    override,
)
import unittest
import warnings

# Run as `python -m rustest._worker`, this module is `__main__`; alias it so a later
# `import rustest._worker` in this process reuses it instead of executing a second copy.
# The import system only sets the parent package's attribute when it loads a module, not when
# it finds one in `sys.modules`, so bind `rustest._worker` by hand or attribute access fails.
if __name__ == "__main__":
    sys.modules.setdefault("rustest._worker", sys.modules[__name__])
    setattr(sys.modules["rustest"], "_worker", sys.modules[__name__])

from . import _builtins as _builtins
from ._runtest import Stash

if TYPE_CHECKING:
    # Type-check-only, so the ~240 ms runtime import stays deferred (see the note above
    # the stdlib imports).  `from __future__ import annotations` makes every annotation a
    # string, so nothing here is evaluated at import time.
    import asyncio

    from ._hookshim import HookRunner

__all__ = [
    "AsyncioConfig",
    "BUILTIN_FIXTURES",
    "DEFAULT_NAMING",
    "ABORT_EXCEPTIONS",
    "CAPTURE_CLOSED_MESSAGE",
    "PHASES",
    "PROTOCOL_VERSION",
    "SESSION_EXIT_EXIT",
    "SHUTDOWN_TEARDOWN_EXIT",
    "SCOPE_NAMES",
    "DEFAULT_ASYNCIO_MODE",
    "DEFAULT_ASYNCIO_TEST_LOOP_SCOPE",
    "STATUSES",
    "UNSUPPORTED_BUILTIN_FIXTURES",
    "CollectionRefusal",
    "FixtureClosure",
    "FixtureDef",
    "FixtureLookupError",
    "FixtureRegistry",
    "FixtureRunner",
    "MarkSpec",
    "NotInitializedError",
    "Naming",
    "PhaseReport",
    "BatchDoneResponse",
    "UnknownTestError",
    "ScopeMismatch",
    "Skip",
    "Xfail",
    "ExecutionPlan",
    "build_closure",
    "build_nodeid",
    "build_registry",
    "collect_file",
    "collect_module",
    "conftest_chain",
    "conftest_fixturedefs",
    "conftest_registry",
    "encode_response",
    "drain_at_shutdown",
    "drain_boundaries",
    "enumerate_module",
    "evaluate_condition",
    "evaluate_skip_marks",
    "evaluate_xfail_marks",
    "execute_batch",
    "execute_test",
    "fixture_param_dimensions",
    "handle_init",
    "handle_shutdown",
    "import_conftest",
    "import_conftests",
    "import_test_module",
    "install_pytest_shim",
    "main",
    "matches_name_pattern",
    "parse_fixturedefs",
    "reduce_reports",
    "report_for_phase",
    "reset_registry_caches",
    "resolve_module_identity",
    "execution_plan",
]

#: The protocol this worker **speaks**.  Mirrors ``PROTOCOL_VERSION`` in
#: ``src/engine/protocol.rs``; the two must move together — a worker declaring the other side's
#: number turns every run into a handshake error.
#:
#: v2 adds the execute ops (``execute_test`` -> ``test_result``) and ``init.invocation_dir``.
#: Both halves are implemented here: :func:`collect_file` and :func:`execute_test`.
#:
#: v3 adds ``collect_file.assert_key`` (assertion rewriting, :func:`collect_file`) and the
#: batch execute op (``execute_batch`` -> N x ``test_result`` + ``batch_done``,
#: :func:`execute_batch`).
#:
#: v4 adds the three asyncio ini values to ``init`` (:class:`AsyncioConfig`).  They are read
#: at *collection* time as well as at execution time — ``asyncio_mode`` decides whether an
#: ``async def`` + ``yield`` test acquires the synthesised ``xfail`` mark
#: (:func:`_async_generator_xfail`) — which is why they ride on ``init`` rather than on the
#: execute ops.
#:
#: v5 adds ``init.coverage`` — ``--cov``'s only wire footprint (:mod:`rustest._coverage`).
#: **Absent** for a run without ``--cov``, and the absence is load-bearing: it is what makes
#: the worker register no ``sys.monitoring`` tool at all.  Measurement has to start at ``init``
#: rather than at execution, because a module's import-time lines are lines coverage.py counts.
#:
#: v6 adds ``init.pythonpath`` — the ``pythonpath`` ini as absolute posix directories,
#: prepended to ``sys.path`` in :func:`handle_init` before anything is imported, which is
#: where pytest does it (``Config._configure_python_path``, called from
#: ``pytest_load_initial_conftests``).  **Absent** when the ini is unset, which is almost
#: every project; the absence is why a plain run's ``init`` line is byte-identical to v5's
#: apart from the number.
#:
#: v7 adds ``execute_batch.max_fail`` — ``--maxfail=N``'s **remaining** budget for that
#: batch, so a worker can cut it on the Nth failure rather than only on the first.  Absent
#: when there is no limit, which keeps an ordinary batch line byte-identical to v6's.
#:
#: v8 adds ``bye.hooks`` — the ``pytest_*`` callables this worker found in the conftest and
#: ``pytest_plugins`` modules it loaded (:func:`unrun_hooks`).  Absent when there are none, so
#: an ordinary ``bye`` line is byte-identical to v7's.
#:
#: v9 makes every ``execute_batch`` one **module instance**: :func:`execute_batch` tears
#: module scope down before its first test even when the file is the previous batch's, as
#: pytest does on reaching a different ``Module`` object of the same file.
#:
#: v10 moves ``hooks`` from ``bye`` to ``collected``: each ``collected`` line names the hooks
#: its file's conftest chain (and ``pytest_plugins`` modules) brought in that this worker has
#: not named before, so the orchestrator has the complete set at the collection barrier
#: rather than at shutdown.  Absent when there are none, so an ordinary ``collected`` line is
#: byte-identical to v9's, and ``bye`` is ``{"op":"bye"}`` again.
#:
#: v11 adds ``import_conftests`` -> ``conftests_imported``: import the conftest chains of
#: directories whose test files ``--lf`` skips, as pytest's collection still does, without
#: importing those files. The reply names the hooks (and import failures) they brought in.
#:
#: v12 carries the ``filterwarnings`` and ``xfail_strict`` inis on ``init`` and the warnings
#: recorded during a file's collection or a test on ``collected`` / ``test_result``.
#:
#: v13 is the native hook runtime: ``init`` carries ``conftests`` (registration order) and an
#: opaque ``hook_context``; ``ready`` carries ``hooks`` (hand-off reasons) and
#: ``modify_items``; ``collected`` tests carry ``record``; the barrier sends ``modify_items``
#: once per stage, answered by ``items_modified``. All omitted when unused.
#:
#: v14 carries the ``markers`` ini and ``--strict-markers`` on ``init`` and ``xfail_strict`` as its
#: raw text; ``bye`` carries the shutdown teardown's warnings.
#:
#: v19: ``batch_done`` carries ``overlapped`` (how many tests ran overlapped under
#: ``asyncio_concurrency``) and ``serial`` (``[id, why]`` for each ``concurrent``-marked test
#: that ran alone). Both omitted when empty.
PROTOCOL_VERSION: Final = 22

#: The pytest the compat layer emulates: what ``PYTEST_VERSION`` says, which pytest sets for
#: the whole run (:func:`handle_init`).
PYTEST_VERSION: Final = "8.4.2"

#: Exit code for "the response stream is complete, but a fixture teardown failed after the
#: last test was answered" — i.e. :func:`drain_at_shutdown` raised.
#:
#: **Why it cannot be 0.**  A class- or module-scoped teardown that fails on the *last* test
#: routed to a worker has no test left to be attributed to: that test was already answered
#: ``passed``.  Exiting 0 turns a real failure into a **green run** with the traceback buried
#: in stderr, which is the exact silent-failure shape this worker exists to refuse.
#:
#: **Why it is not 2.**  Exit 2 means *protocol drift* — a malformed line, an unknown op, an
#: id nobody collected — and a user's broken teardown is not that.  A distinct code keeps the
#: two diagnoses apart while still being fatal: the orchestrator treats any non-zero status
#: after ``bye`` as a failed run and reports the code
#: (``src/engine/collect.rs::a_nonzero_exit_after_bye_is_still_a_failure``), so ``bye`` is still
#: written and the stream is still well-formed — the run just does not come back green.
SHUTDOWN_TEARDOWN_EXIT: Final = 3


# ---------------------------------------------------------------------------
# wire shapes — the TypedDicts encode the omit-when-empty rules
# ---------------------------------------------------------------------------


class MarkSpecDict(TypedDict):
    """``MarkSpec`` (``src/engine/manifest.rs``).  A bare mark is ``{"name": "slow"}``."""

    name: str
    args: NotRequired[list[Any]]
    kwargs: NotRequired[dict[str, Any]]


class CollectedTestDict(TypedDict):
    """``CollectedTest`` (``src/engine/manifest.rs``), key order = serde field order."""

    id: str
    path: str
    qualname: str
    class_name: NotRequired[str]
    param_id: NotRequired[str]
    marks: NotRequired[list[MarkSpecDict]]
    fixtures: NotRequired[list[str]]
    #: What ``-k`` matches beyond the node names and marks (:func:`_function_keywords`).
    keywords: NotRequired[list[str]]
    #: A plugin this test uses that rustest runs only while nothing does (:func:`_plugin_needs`).
    needs: NotRequired[list[str]]
    #: The ``_hookshim.ItemRecord`` as JSON (protocol v13): what a ``pytest_collection_modifyitems``
    #: hook is shown of this test (``_hookwire.build_record``); only when such a hook is registered.
    record: NotRequired[dict[str, Any]]
    #: Which of the file's tests with this same id it is, from the second on (v22):
    #: :func:`_number_repeated_ids`.
    nth: NotRequired[int]


class CollectionErrorDict(TypedDict):
    """``CollectionErrorEntry`` (``src/engine/manifest.rs``)."""

    path: str
    message: str


class ReadyResponse(TypedDict):
    op: str
    protocol_version: int
    hooks: NotRequired[list[str]]
    modify_items: NotRequired[bool]
    #: A hook only a session's controller sees whole exists (protocol v18).
    controller: NotRequired[bool]
    #: Among them, one that runs at the session's end.
    session_end: NotRequired[bool]
    #: A hook asked ``config.workerinput`` (v18).
    workerinput: NotRequired[bool]


class AddedMarkDict(TypedDict):
    """``AddedMark`` (``src/engine/protocol.rs``): one ``_hookshim.MarkAdded``."""

    nodeid: str
    mark: MarkSpecDict
    append: bool


class ItemsModifiedResponse(TypedDict):
    """``WorkerResponse::ItemsModified``: one ``_hookshim.CollectionEffects`` stage."""

    op: str
    order: list[str]
    deselected: NotRequired[list[str]]
    vanished: NotRequired[list[str]]
    marks: NotRequired[list[AddedMarkDict]]
    hooks: NotRequired[list[str]]


class CollectedResponse(TypedDict):
    """``WorkerResponse::Collected`` (``src/engine/protocol.rs``).

    ``skipped`` is the module-level skip: the file asked, at import time, not to be
    collected at all (``pytest.skip(..., allow_module_level=True)`` or an
    ``importorskip`` that could not import).  It is **neither** ``tests`` nor ``error``,
    and it needs its own field because pytest reports it as neither:

    * it contributes **no node id** — probed on pytest 8.4.2, ``--collect-only -q`` over a
      tree with two module-level-skipped files lists only the surviving file's tests;
    * it *does* contribute **one ``skipped``** to the summary line — the same probe prints
      ``1 passed, 2 skipped``.

    So a count with no id, which is exactly the shape ``CollectionManifest::deselected``
    already has. Carrying it as ``tests`` would invent an id pytest does not have; carrying
    it as ``error`` would abort the session for a file pytest ran past.
    """

    op: str
    path: str
    tests: NotRequired[list[CollectedTestDict]]
    error: NotRequired[CollectionErrorDict]
    skipped: NotRequired[str]
    hooks: NotRequired[list[str]]
    warnings: NotRequired[list[RecordedWarningDict]]
    #: Controller-side / session-end hooks registered by this file's conftests (v18).
    controller: NotRequired[bool]
    session_end: NotRequired[bool]
    workerinput: NotRequired[bool]


class ResultResponse(TypedDict):
    """``WorkerResponse::TestResult`` (``src/engine/protocol.rs``), key order = serde field order.

    Named for the *response*, not for the wire tag: a ``TestResultDict`` would match the
    default ``python_classes = ["Test"]`` prefix and be probed for collection in every module
    that imports it — the same trap that renamed ``TestPlan`` to :class:`ExecutionPlan`.

    ``message``/``stdout``/``stderr`` are **omitted, never empty** — an unremarkable pass is
    the five-key line (``own_s`` included), the shape the golden test pins.
    """

    op: str
    id: str
    status: str
    duration_s: float
    #: The test's own share of it: all but the setup of the fixtures wider than the test
    #: (class scope in a class, module, package, session) that it happened to run. What the
    #: split weighs and cuts by.
    own_s: NotRequired[float]
    message: NotRequired[str]
    stdout: NotRequired[str]
    stderr: NotRequired[str]
    warnings: NotRequired[list[RecordedWarningDict]]
    #: This test's own teardown failed; its status is still what setup and call made it
    #: (pytest reports both: ``1 passed, 1 error``).
    teardown_error: NotRequired[str]
    #: A class- or module-scoped teardown that ran at this test's boundary but belongs to an
    #: earlier test, the one pytest's ``nextitem`` teardown would have run it in.
    previous_teardown: NotRequired[LateTeardownDict]
    #: Why the session must go to pytest, found while this test ran (protocol v17).
    handoff: NotRequired[list[str]]
    #: The test's phase reports for the session's controller (v18), when it asked for them.
    reports: NotRequired[list[dict[str, object]]]


class LateTeardownDict(TypedDict):
    """``LateTeardown`` (``src/engine/protocol.rs``): a teardown error for a reported test."""

    id: str
    message: str


class BatchDoneResponse(TypedDict):
    """``WorkerResponse::BatchDone`` (``src/engine/protocol.rs``) — the batch stream terminator.

    Both fields are always written. ``executed`` is counted here, independently of the
    orchestrator's own tally, so a result that never reached the wire becomes a loud protocol
    error instead of a test quietly missing from the report; ``stopped`` says the batch ended
    early because ``-x`` fired, which the orchestrator must be able to tell apart from that
    same lost result.
    """

    op: str
    executed: int
    stopped: bool
    overlapped: NotRequired[int]
    serial: NotRequired[list[tuple[str, str]]]


class ByeResponse(TypedDict):
    op: str
    #: The shutdown teardown's warnings, located at the last test (protocol v14).
    warnings: NotRequired[list[RecordedWarningDict]]
    #: The shutdown teardown failed: an error of the last test this worker ran, as pytest's
    #: ``nextitem=None`` teardown makes it.
    teardown: NotRequired[LateTeardownDict]
    #: A session-end hook touched what the hook runtime cannot answer (protocol v17).
    handoff: NotRequired[list[str]]
    #: ``pytest_terminal_summary``'s output as recorded operations (v18): ``["sep", c, title]``
    #: and ``["line", text]``, for the renderer to print before the short test summary.
    summary: NotRequired[list[list[object]]]
    #: The exit status a ``pytest_sessionfinish`` set on ``session`` (v18).
    exitstatus: NotRequired[int]
    #: A session-end hook raised (v18): its traceback is on stderr; pytest exits 1 with no
    #: summary line.
    end_error: NotRequired[bool]
    #: A session-end hook called ``pytest.exit`` (v18): no summary line either.
    aborted: NotRequired[bool]


class ConftestsImportedResponse(TypedDict):
    """``WorkerResponse::ConftestsImported`` (``src/engine/protocol.rs``)."""

    op: str
    hooks: NotRequired[list[str]]
    modify_items: NotRequired[bool]
    controller: NotRequired[bool]
    session_end: NotRequired[bool]
    workerinput: NotRequired[bool]


class NotInitializedError(Exception):
    """`collect_file` arrived before `init` — a protocol violation, not a bad file.

    Routed to the fatal-on-drift path in :func:`main` (exit 2), never turned into a
    ``collected`` error entry: the worker has no rootdir, so it could not even name
    the file correctly in one.
    """


class UnknownTestError(Exception):
    """``execute_test`` named an id this worker never collected.

    The orchestrator routes an execute back to the worker that collected the file
    (``src/engine/collect.rs`` stem-hash routing), so an id that is not in this worker's index
    is **routing drift, not data**.  ``WorkerResponse`` has no error variant for the execute
    op, and the two candidate answers are not equivalent: replying ``status:"error"`` would
    put a fabricated test into the report and let a whole worker's worth of mis-routed ids
    look like ordinary failures.  So this takes the same path as an unknown op — stderr and
    exit 2 — which is what ``WorkerRequest::ExecuteTest``'s doc means by "a protocol error
    response, not a silent skip".
    """


class CollectionRefusal(Exception):
    """A file pytest itself refuses to collect, carrying pytest's own message.

    Raised for the two shapes pytest turns into a *collection error* (not a warning):
    an import-file mismatch (`_pytest/python.py::importtestmodule`) and a generator
    test function (`_pytest/python.py::pytest_pycollect_makeitem`).  Both abort the
    whole file, which is what pytest does.
    """


# ---------------------------------------------------------------------------
# naming rules
# ---------------------------------------------------------------------------

#: Source: `_pytest/python.py::pytest_addoption` — the three `addini` defaults.
DEFAULT_PYTHON_FILES: Final = ("test_*.py", "*_test.py")
DEFAULT_PYTHON_CLASSES: Final = ("Test",)
DEFAULT_PYTHON_FUNCTIONS: Final = ("test",)


@dataclass(frozen=True)
class Naming:
    """The three naming patterns from ``ResolvedConfig``, passed through ``init``.

    File selection is the Rust orchestrator's job (it decides which paths to send);
    ``python_files`` is carried so the ini surface (``config.getini("python_files")``) can
    answer.
    """

    python_files: tuple[str, ...] = DEFAULT_PYTHON_FILES
    python_classes: tuple[str, ...] = DEFAULT_PYTHON_CLASSES
    python_functions: tuple[str, ...] = DEFAULT_PYTHON_FUNCTIONS


DEFAULT_NAMING: Final = Naming()


def matches_name_pattern(name: str, patterns: Sequence[str]) -> bool:
    """pytest's prefix-or-glob rule for ``python_classes`` / ``python_functions``.

    Port of `_pytest/python.py::PyCollector._matches_prefix_or_glob_option`::

        for option in self.config.getini(option_name):
            if name.startswith(option):
                return True
            elif ("*" in option or "?" in option or "[" in option) and fnmatch.fnmatch(name, option):
                return True
        return False

    The prefix test comes first, which is why the default ``python_functions =
    ["test"]`` collects ``testfoo`` (corpus ``collection/naming-testfoo``).  Mirrors
    ``src/engine/config.rs::matches_name_pattern``.
    """
    for option in patterns:
        if name.startswith(option):
            return True
        if ("*" in option or "?" in option or "[" in option) and fnmatch.fnmatch(name, option):
            return True
    return False


class _IgnoredProbe:
    """Probe class for :data:`IGNORED_ATTRIBUTES` (pytest calls it ``_EmptyClass``)."""


#: Names never considered for collection, however permissive the patterns are.
#: Port of `_pytest/python.py::IGNORED_ATTRIBUTES` — without it a wildcard pattern
#: such as ``python_functions = ["*"]`` would try to collect ``__init_subclass__``.
IGNORED_ATTRIBUTES: Final[frozenset[str]] = frozenset(
    [
        *dir(types.ModuleType("empty_module")),
        "__builtins__",
        "__file__",
        "__cached__",
        *dir(_IgnoredProbe),
        *dir(_IgnoredProbe()),
    ]
)


# ---------------------------------------------------------------------------
# nodeids
# ---------------------------------------------------------------------------


def build_nodeid(path: str, parts: Sequence[str], param_id: str | None) -> str:
    """Port of ``src/engine/nodeid.rs::build_nodeid``.

    ``path`` is rootdir-relative posix, ``parts`` is the class chain followed by the
    function name, ``param_id`` is the bracket content *without* brackets.  Nothing
    is escaped: pytest sanitises ids when it generates them
    (`_pytest/python.py::IdMaker`), not when it assembles the nodeid.
    """
    nodeid = path + "".join("::" + part for part in parts)
    if param_id is not None:
        nodeid += "[" + param_id + "]"
    return nodeid


def _relative_posix(path: Path, rootdir: Path) -> str:
    """Rootdir-relative posix path — the manifest's ``path`` contract.

    Source: `_pytest/nodes.py::FSCollector.__init__` —
    ``str(self.path.relative_to(session.config.rootpath))`` with ``os.sep`` rewritten
    to ``/``.

    The outside-rootdir branch is a **v2 choice, not a port**: pytest falls back to
    ``_check_initialpaths_for_relpath``, which relativises against an *initial path*
    and returns ``None`` when none matches — pytest never produces an absolute
    nodeid, it produces no nodeid at all (the caller then requires ``parent`` to
    supply one).  The worker has no initialpaths and must return something
    addressable, so it emits the absolute posix path rather than ``..`` segments,
    which would break the "first segment is a path" nodeid contract in
    ``src/engine/nodeid.rs``.  Unreachable in practice: the orchestrator only sends files
    it walked from rootdir.
    """
    try:
        return path.relative_to(rootdir).as_posix()
    except ValueError:
        return path.as_posix()


# ---------------------------------------------------------------------------
# core 1: module identity (issue #130)
# ---------------------------------------------------------------------------


def _resolve_package_path(path: Path) -> Path | None:
    """Highest directory above *path* still containing ``__init__.py``.

    Port of `_pytest/pathlib.py::resolve_package_path`, including the
    ``isidentifier()`` guard that stops the walk at a directory like ``my-tests``
    whose name could never appear in a dotted module name.
    """
    result: Path | None = None
    for parent in (path, *path.parents):
        if parent in _package_dirs:
            is_package = _package_dirs[parent]
        else:
            is_package = _package_dirs[parent] = (
                (parent / "__init__.py").is_file() and parent.name.isidentifier()
                if parent.is_dir()
                else None
            )
        if is_package is None:
            continue  # not a directory: the walk goes on, as pytest's does
        if not is_package:
            break
        result = parent
    return result


#: Per directory: a package directory pytest's walk continues through (``True``), a
#: directory that stops it (``False``), or not a directory (``None``). Memoized for the
#: worker's life, as pytest memoizes its own per-directory conftest lookups: a worker asks
#: about the same few directories for every file it collects.
_package_dirs: dict[Path, bool | None] = {}


def _compute_module_name(root: Path, module_path: Path) -> str | None:
    """Port of `_pytest/pathlib.py::compute_module_name`."""
    try:
        path_without_suffix = module_path.with_suffix("")
    except ValueError:  # pragma: no cover - only reachable for empty paths
        return None
    try:
        relative = path_without_suffix.relative_to(root)
    except ValueError:  # pragma: no cover - root always contains module_path here
        return None
    names = list(relative.parts)
    if not names:
        return None
    if names[-1] == "__init__":
        names.pop()
    return ".".join(names)


def resolve_module_identity(path: Path, rootdir: Path) -> tuple[str, str | None]:
    """Return ``(module_name, package_root)`` — the file's REAL import identity.

    Port of `_pytest/pathlib.py::resolve_pkg_root_and_module_name` as reached from
    `import_path` in its default ``ImportMode.prepend`` mode::

        try:
            pkg_root, module_name = resolve_pkg_root_and_module_name(path, ...)
        except CouldNotResolvePathError:
            pkg_root, module_name = path.parent, path.stem

    A file inside a package chain gets its full dotted name (``tests.unit.test_a``)
    and the package root as the directory to place on ``sys.path``; a file in a
    non-package directory gets its bare stem (``conftest``, ``test_a``) and
    ``package_root is None``, meaning "the sys.path root is the containing
    directory" (:func:`sys_path_root_for`).

    ``rootdir`` is **deliberately unused**: pytest's default importmode anchors the
    name on the ``__init__.py`` chain alone, never on rootdir — only
    ``ImportMode.importlib`` uses ``root`` (the ``module_name_from_path(path, root)``
    branch of `import_path`).  Probed: with rootdir set to the file's own directory,
    pytest still reports ``pkg.sub.test_deep``.  The parameter stays in the signature
    because it is the contract Task 3 was planned against and because an importlib
    mode would need it.

    Known limitation: ``consider_namespace_packages`` is not implemented.  pytest's
    ini default is ``False`` (`_pytest/main.py::pytest_addoption`), so this matches
    the default configuration; a suite that opts in would get bare-stem identities.
    """
    del rootdir  # see docstring: prepend-mode identity never consults rootdir
    package_path = _resolve_package_path(path)
    if package_path is not None:
        package_root = package_path.parent
        module_name = _compute_module_name(package_root, path)
        if module_name is not None and module_name:
            return module_name, str(package_root)
    return path.stem, None


def sys_path_root_for(path: Path, package_root: str | None) -> str:
    """The directory pytest's ``prepend`` importmode puts on ``sys.path``."""
    return package_root if package_root is not None else str(path.parent)


def _import_mismatch_message(module_name: str, module_file: object, path: Path) -> str:
    """pytest's own wording for an import-file mismatch.

    Source: `_pytest/python.py::importtestmodule`, the ``ImportPathMismatchError``
    branch.  Reproduced verbatim so operators can search for the same string.
    """
    return (
        "import file mismatch:\n"
        + f"imported module {module_name!r} has this __file__ attribute:\n"
        + f"  {module_file}\n"
        + "which is not the same as the test file we want to collect:\n"
        + f"  {path}\n"
        + "HINT: remove __pycache__ / .pyc files and/or use a "
        + "unique basename for your test file modules"
    )


def _is_same_file(first: str, second: str) -> bool:
    """Port of `_pytest/pathlib.py::_is_same` (the Windows branch, which is a superset)."""
    if Path(first) == Path(second):
        return True
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def import_test_module(path: Path, rootdir: Path) -> types.ModuleType:
    """Import *path* under its real dotted name and return the module.

    This is the #130 fix.  Because the module lands in ``sys.modules`` under the name
    Python itself would use, a test module's ``import conftest`` reaches **the same
    object** the worker imported — shared state in a conftest is visible, and a
    fixture defined there is the same function object.

    Port of `_pytest/pathlib.py::import_path` in ``ImportMode.prepend``:

    * insert the package root at ``sys.path[0]`` unless it is already there —
      ``if str(pkg_root) != sys.path[0]: sys.path.insert(0, str(pkg_root))``.  The
      insertion is permanent by design; pytest documents that restoring ``sys.path``
      afterwards breaks delayed imports inside the imported module.
    * ``importlib.import_module(module_name)``, which returns the cached module if
      that name is already imported — this is what makes same-stem collisions
      *first-wins*.
    * verify ``mod.__file__`` really is *path*; a mismatch is
      ``ImportPathMismatchError``, which pytest turns into a collection error.
      Probed against pytest 8.4.2: two ``test_dup.py`` files in different
      non-package directories collect the first and **error** on the second.
      ``PY_IGNORE_IMPORTMISMATCH=1`` skips the check, exactly as in
      `import_path` (``ignore = os.environ.get("PY_IGNORE_IMPORTMISMATCH", "")``);
      the escape hatch exists for build systems that legitimately import the same
      file under two paths, and honouring it keeps such suites collectable.

    ``insert_missing_modules`` is deliberately NOT ported: it exists only for
    ``ImportMode.importlib``'s synthetic dotted names (`_pytest/pathlib.py`
    docstring: "Used by ``import_path`` to create intermediate modules when using
    mode=importlib").  In prepend mode the parents are real packages and Python's
    own import machinery creates them.
    """
    module_name, package_root = resolve_module_identity(path, rootdir)
    root = sys_path_root_for(path, package_root)
    if not sys.path or root != sys.path[0]:
        sys.path.insert(0, root)

    _ = importlib.import_module(module_name)
    module = sys.modules[module_name]

    if path.name == "__init__.py":
        return module
    if os.environ.get("PY_IGNORE_IMPORTMISMATCH", "") == "1":
        return module

    module_file = getattr(module, "__file__", None)
    if module_file is None:
        raise CollectionRefusal(_import_mismatch_message(module_name, module_file, path))
    if module_file.endswith((".pyc", ".pyo")):
        module_file = module_file[:-1]
    init_suffix = os.sep + "__init__.py"
    if module_file.endswith(init_suffix):
        module_file = module_file[: -len(init_suffix)]
    if not _is_same_file(module_file, str(path)):
        raise CollectionRefusal(_import_mismatch_message(module_name, module_file, path))
    return module


# ---------------------------------------------------------------------------
# core 2: enumeration
# ---------------------------------------------------------------------------


def _safe_getattr(obj: object, name: str, default: object) -> object:
    """Port of `_pytest/compat.py::safe_getattr` — a property that raises is not a veto."""
    try:
        return getattr(obj, name, default)
    except Exception:
        return default


def _unwrap(obj: object) -> object:
    """staticmethod/classmethod (and bound methods) carry the real function on ``__func__``.

    Source: `_pytest/python.py::PyCollector.istestfunction` and
    `pytest_pycollect_makeitem` ("mock seems to store unbound methods, normalize it").
    """
    return getattr(obj, "__func__", obj)


def _is_nose_test(obj: object) -> bool:
    """Port of `_pytest/python.py::PyCollector.isnosetest` — explicit ``__test__ = True``."""
    return _safe_getattr(obj, "__test__", False) is True


def _has_fixture_marker(obj: object) -> bool:
    """rustest's analogue of pytest's ``fixtures.getfixturemarker(obj) is None`` check.

    `_pytest/python.py::PyCollector.istestfunction` refuses to collect a fixture even
    when its name matches; rustest marks fixtures with ``__rustest_fixture__``
    (``python/rustest/decorators.py::fixture``), which the compat shim's
    ``pytest.fixture`` sets too.
    """
    return _safe_getattr(obj, "__rustest_fixture__", False) is True


def _is_test_function(obj: object, name: str, naming: Naming) -> bool:
    """Port of `_pytest/python.py::PyCollector.istestfunction`."""
    if not (matches_name_pattern(name, naming.python_functions) or _is_nose_test(obj)):
        return False
    candidate = _unwrap(cast(object, obj)) if isinstance(obj, (staticmethod, classmethod)) else obj
    return callable(candidate) and not _has_fixture_marker(candidate)


def _is_test_class(obj: type, name: str, naming: Naming) -> bool:
    """Port of `_pytest/python.py::PyCollector.istestclass`."""
    if not (matches_name_pattern(name, naming.python_classes) or _is_nose_test(obj)):
        return False
    return not inspect.isabstract(obj)


def _hasinit(obj: type) -> bool:
    """Port of `_pytest/python.py::hasinit`."""
    init: object = getattr(obj, "__init__", None)
    return bool(init) and init != object.__init__


def _hasnew(obj: type) -> bool:
    """Port of `_pytest/python.py::hasnew`."""
    new: object = getattr(obj, "__new__", None)
    return bool(new) and new != object.__new__


def _is_unittest_case(obj: object) -> bool:
    """Port of `_pytest/unittest.py::pytest_pycollect_makeitem`.

    Note what this does **not** check: the class name.  A ``unittest.TestCase``
    subclass is collected even when it fails ``python_classes`` — probed, and
    ``class Legacy(unittest.TestCase)`` does collect under pytest 8.4.2.  pytest also
    guards on ``sys.modules["unittest"]`` existing; this worker imports ``unittest``
    itself, and a module defining a ``TestCase`` subclass has necessarily imported it,
    so the guard is vacuous here.
    """
    if not inspect.isclass(obj):
        return False
    try:
        if not issubclass(obj, unittest.TestCase):
            return False
    except Exception:  # pragma: no cover - issubclass on exotic metaclasses
        return False
    return not inspect.isabstract(obj)


def _mro_ordered_members(cls: type) -> list[tuple[str, object]]:
    """Class members in pytest's collection order.

    Port of `_pytest/python.py::PyCollector.collect`: walk ``[cls.__dict__] +
    [base.__dict__ for base in cls.__mro__]`` de-duplicating by first sighting, then
    emit the per-dict groups in **reverse** order ("nodes inherited from base classes
    should come before subclasses").  Probed: ``class TestB(TestA)`` yields
    ``TestB::test_base`` then ``TestB::test_derived``; an **override** is attributed
    to the derived dict (first seen) and therefore sorts with the derived methods.
    """
    dicts: list[Mapping[str, object]] = [cast(Mapping[str, object], getattr(cls, "__dict__", {}))]
    for base in cls.__mro__:
        dicts.append(cast(Mapping[str, object], base.__dict__))

    seen: set[str] = set()
    groups: list[list[tuple[str, object]]] = []
    for namespace in dicts:
        members: list[tuple[str, object]] = []
        for name, obj in list(namespace.items()):
            if name in IGNORED_ATTRIBUTES or name in seen:
                continue
            seen.add(name)
            members.append((name, obj))
        groups.append(members)

    return [member for group in reversed(groups) for member in group]


def _json_safe(value: object) -> Any:
    """Make a mark argument JSON-encodable.

    Convention: anything JSON cannot represent is replaced by its ``repr()`` string.
    Marks are *data* on this wire — they are carried for 1b.2 to interpret, and a
    lossy-but-printable value beats refusing to collect the test.  Non-finite floats
    take the same route because ``NaN``/``Infinity`` are not valid JSON and serde
    would reject the line.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in cast(Sequence[object], value)]
    if isinstance(value, dict):
        return {
            str(key): _json_safe(item) for key, item in cast(Mapping[object, object], value).items()
        }
    return repr(value)


#: Shared empty kwargs mapping for :class:`MarkSpec`.  A ``MappingProxyType`` rather than a
#: ``{}`` for two reasons: ``dataclasses`` refuses a ``dict`` as a field default outright
#: (mutable-default guard), and a read-only proxy cannot be mutated through one mark and
#: silently appear on every other mark that shares it.
_NO_KWARGS: Final[Mapping[str, object]] = types.MappingProxyType({})


@dataclass(frozen=True)
class MarkSpec:
    """One mark as collected — arguments still **live Python objects**.

    The wire form (:class:`MarkSpecDict`) is JSON-safe: :func:`_json_safe` replaces anything
    JSON cannot represent by its ``repr()``.  That is right for a manifest, which only ever
    *displays* marks, and fatal for the execute half, which has to *evaluate* them:

    * ``@pytest.mark.xfail(raises=ValueError)`` would arrive as the string
      ``"<class 'ValueError'>"``, and ``isinstance(exc, "<class 'ValueError'>")`` is not a
      check, it is a ``TypeError``;
    * a ``skipif`` condition that is falsy but not a builtin — a ``numpy.bool_(False)``, an
      object with ``__bool__`` — would arrive as a **non-empty repr string**, i.e. truthy,
      and silently skip a test that should have run.

    So collection keeps the objects and :meth:`to_wire` projects them lossily at the wire
    boundary only.  :attr:`ExecutionPlan.marks` therefore holds ``MarkSpec``, and
    ``CollectedTest.marks`` holds ``MarkSpecDict``; there is exactly one producer for both.
    """

    name: str
    args: tuple[object, ...] = ()
    kwargs: Mapping[str, object] = _NO_KWARGS

    def to_wire(self) -> MarkSpecDict:
        """The JSON-safe ``MarkSpec`` of ``src/engine/manifest.rs``, empty fields omitted."""
        spec: MarkSpecDict = {"name": self.name}
        if self.args:
            spec["args"] = [_json_safe(arg) for arg in self.args]
        if self.kwargs:
            spec["kwargs"] = {key: _json_safe(value) for key, value in self.kwargs.items()}
        return spec


def _spec_from_mark_dict(raw: object, owner: object) -> MarkSpec:
    """One ``__rustest_marks__`` entry -> one :class:`MarkSpec`.

    A non-dict entry is malformed metadata and becomes a hard refusal rather than a
    silent skip: the mark would vanish from the manifest with nothing to show for it,
    and a mark that silently disappears is exactly the class of failure the protocol's
    loud-on-drift philosophy exists to prevent.
    """
    if not isinstance(raw, dict):
        raise CollectionRefusal(
            "malformed rustest mark metadata on "
            + f"{getattr(owner, '__qualname__', owner)!r}: expected a dict, got {raw!r}"
        )
    mark = cast(Mapping[str, object], raw)
    return MarkSpec(
        name=str(mark.get("name", "")),
        args=tuple(cast(Sequence[object], mark.get("args", ()))),
        kwargs={
            str(key): value
            for key, value in cast(Mapping[object, object], mark.get("kwargs", {})).items()
        },
    )


def _spec_from_pytestmark(entry: object, owner: object) -> MarkSpec:
    """One ``pytestmark`` entry -> one ``MarkSpec``.

    ``pytestmark`` holds *decorator objects*, not dicts.  Through the compat shim an
    uncalled ``pytest.mark.slow`` is a ``decorators.py::BareOrFactoryMark`` and
    ``pytest.mark.skipif(...)`` is a ``MarkDecorator``; both expose ``name``/``args``/
    ``kwargs``, and so does real pytest's ``MarkDecorator``, so the duck typing covers a
    worker running without the shim too.  Anything else is malformed and refuses the file
    rather than silently dropping a mark.
    """
    name = _safe_getattr(entry, "name", None)
    if isinstance(name, str):
        return _spec_from_mark_dict(
            {
                "name": name,
                "args": _safe_getattr(entry, "args", ()),
                "kwargs": _safe_getattr(entry, "kwargs", {}),
            },
            owner,
        )
    raise CollectionRefusal(
        "malformed pytestmark entry on "
        + f"{getattr(owner, '__qualname__', getattr(owner, '__name__', owner))!r}: "
        + f"{entry!r} is not a mark"
    )


def _pytestmark_specs(obj: object, *, consider_mro: bool) -> list[MarkSpec]:
    """Port of `_pytest/mark/structures.py::get_unpacked_marks`.

    For a class, read ``pytestmark`` out of each ``__dict__`` in **reversed MRO**
    order (base first) — never plain ``getattr``, which would report a base class's
    marks as the subclass's own and count them twice.  For anything else, read the
    attribute and accept either a single mark or a list.
    """
    mark_lists: list[object] = []
    if isinstance(obj, type) and consider_mro:
        for klass in reversed(obj.__mro__):
            mark_lists.append(klass.__dict__.get("pytestmark", []))
    elif isinstance(obj, type):
        mark_lists.append(obj.__dict__.get("pytestmark", []))
    else:
        mark_lists.append(_safe_getattr(obj, "pytestmark", []))

    specs: list[MarkSpec] = []
    for item in mark_lists:
        entries = cast(Sequence[object], item) if isinstance(item, list) else [item]
        specs.extend(
            _spec_from_pytestmark(entry, obj)
            for entry in entries
            if not _safe_getattr(entry, "__rustest_parametrize__", False)
        )
    return specs


def _pytestmark_parametrized(obj: object) -> object:
    """*obj* (a module or class), or a stand-in carrying its parametrization plus every
    ``pytestmark = pytest.mark.parametrize(...)`` entry applied on top, as pytest applies
    a parametrize mark from ``pytestmark`` to each test underneath."""
    # ponytail: a class's own `pytestmark` only; walk the MRO if a suite inherits one.
    marks = (
        vars(obj).get("pytestmark", [])
        if isinstance(obj, type)
        else _safe_getattr(obj, "pytestmark", [])
    )
    entries = [
        entry
        for entry in (cast(Sequence[object], marks) if isinstance(marks, list) else [marks])
        if _safe_getattr(entry, "__rustest_parametrize__", False)
    ]
    if not entries:
        return obj
    own = isinstance(obj, type)
    probe = types.SimpleNamespace(
        __name__=_safe_getattr(obj, "__name__", "?"),
        __qualname__=_safe_getattr(obj, "__qualname__", _safe_getattr(obj, "__name__", "?")),
        __rustest_parametrization__=_safe_getattr(obj, "__rustest_parametrization__", None)
        if own
        else None,
        __rustest_parametrization_indirect__=list(
            cast("Any", _safe_getattr(obj, "__rustest_parametrization_indirect__", None) or ())
            if own
            else ()
        ),
    )
    for entry in entries:
        _ = cast("Any", entry)(probe)
    return probe


def _rustest_mark_specs(obj: object, *, consider_mro: bool) -> list[MarkSpec]:
    """Read ``__rustest_marks__`` with the same reversed-MRO ``__dict__`` discipline as
    `get_unpacked_marks`: each class holds only its own marks (``MarkDecorator.__call__``)."""
    mark_lists: list[object] = []
    if isinstance(obj, type) and consider_mro:
        for klass in reversed(obj.__mro__):
            raw = klass.__dict__.get("__rustest_marks__")
            if raw is not None:
                mark_lists.append(raw)
    elif isinstance(obj, type):
        raw = obj.__dict__.get("__rustest_marks__")
        if raw is not None:
            mark_lists.append(raw)
    else:
        raw = _safe_getattr(obj, "__rustest_marks__", None)
        if raw is not None:
            mark_lists.append(raw)

    specs: list[MarkSpec] = []
    for raw_list in mark_lists:
        if not isinstance(raw_list, list):
            raise CollectionRefusal(
                "malformed rustest mark metadata on "
                + f"{getattr(obj, '__qualname__', obj)!r}: "
                + f"__rustest_marks__ must be a list, got {raw_list!r}"
            )
        specs.extend(_spec_from_mark_dict(raw, obj) for raw in cast(Sequence[object], raw_list))
    return specs


def _mark_specs(obj: object, *, consider_mro: bool = False) -> list[MarkSpec]:
    """All marks carried *directly* by *obj*, as :class:`MarkSpec` objects.

    Three sources, in the order pytest itself would report them for one node:

    * ``pytestmark`` — the attribute pytest reads
      (`_pytest/nodes.py` line 284/1599: ``own_markers.extend(get_unpacked_marks(self.obj))``);
    * ``__rustest_marks__`` — rustest's own decorator metadata
      (``decorators.py::MarkDecorator.__call__``);
    * ``__rustest_skip__`` — the reason string set by ``decorators.py::skip_decorator``,
      which is what the *compat* ``pytest.mark.skip`` uses instead of a mark entry.

    Conditions are **not** evaluated here — :func:`evaluate_skip_marks` and
    :func:`evaluate_xfail_marks` do that at *execute* time, which is where pytest does it
    (`_pytest/skipping.py::pytest_runtest_setup`) -- string conditions included, which
    arrive as the source text the user wrote.
    """
    inner = _given_inner(obj)
    # Below `@given` first: they were applied first, and pytest lists them first (`given`
    # copies `pytestmark` onto its wrapper, which rustest's own attributes do not ride on).
    specs = [] if inner is None else _rustest_channel_specs(inner, consider_mro=False)
    specs.extend(_pytestmark_specs(obj, consider_mro=consider_mro))
    specs.extend(_rustest_channel_specs(obj, consider_mro=consider_mro))
    return specs


def _rustest_channel_specs(obj: object, *, consider_mro: bool) -> list[MarkSpec]:
    """The marks rustest's own decorators leave: ``__rustest_marks__`` and the compat skip."""
    specs = _rustest_mark_specs(obj, consider_mro=consider_mro)
    raw_skip = _safe_getattr(obj, "__rustest_skip_mark__", None)  # compat `pytest.mark.skip`
    skip_reason = _safe_getattr(obj, "__rustest_skip__", None)
    if isinstance(raw_skip, tuple) and len(cast("tuple[object, ...]", raw_skip)) == 2:
        skip_args, skip_kwargs = cast("tuple[tuple[object, ...], dict[str, object]]", raw_skip)
        specs.append(MarkSpec("skip", tuple(skip_args), dict(skip_kwargs)))
    elif skip_reason is not None:
        specs.append(MarkSpec("skip", kwargs={"reason": skip_reason}))
    return specs


def _hypothesis_mark(func: object) -> list[MarkSpec]:
    """hypothesis's ``pytest_collection_modifyitems`` marks every hypothesis test
    (``_hypothesis``): a ``@given`` function, or a state machine's ``runTest``."""
    if _hypothesis_mod is not None and _hypothesis_mod.is_test(func):
        return [MarkSpec("hypothesis")]
    return []


def _given_inner(func: object) -> object | None:
    """The test a hypothesis ``@given`` wraps (``func.hypothesis.inner_test``), or ``None``.

    A mark or ``@parametrize`` *below* ``@given`` is on it: ``given`` copies only the wrapped
    function's public attributes, so ``pytestmark`` reaches the wrapper and rustest's own
    ``__rustest_*`` attributes do not.
    """
    if _safe_getattr(func, "is_hypothesis_test", False) is not True:
        return None
    inner = _safe_getattr(_safe_getattr(func, "hypothesis", None), "inner_test", None)
    return inner if callable(inner) else None


def _parametrize_source(func: object) -> object:
    """Where ``@parametrize`` metadata is read from: the test, or for a ``@given`` test both the
    wrapper and the wrapped function, stacked as two decorators are (the inner one closest)."""
    from . import decorators

    inner = _given_inner(func)
    if inner is None:
        return func
    below = cast("Any", _safe_getattr(inner, "__rustest_parametrization__", None))
    above = cast("Any", _safe_getattr(func, "__rustest_parametrization__", None))
    cases = (
        decorators._cross_product_cases(tuple(below), tuple(above))
        if below and above
        else below or above
    )
    indirect = [
        *cast("Any", _safe_getattr(inner, "__rustest_parametrization_indirect__", None) or ()),
        *cast("Any", _safe_getattr(func, "__rustest_parametrization_indirect__", None) or ()),
    ]
    return types.SimpleNamespace(
        __rustest_parametrization__=cases,
        __rustest_parametrization_indirect__=indirect,
        __qualname__=_safe_getattr(func, "__qualname__", "?"),
    )


def _parametrization(func: object) -> "list[_Case] | None":
    """Read the decorator's parametrize metadata and return ``(param_id, values, marks)`` per case.

    The ids are **consumed verbatim** — not recomputed.  They are produced at
    decoration time by ``python/rustest/decorators.py::parametrize`` ->
    ``_build_cases`` -> ``_resolve_case_id`` (explicit ``ids=``, ``pytest.param(id=)``,
    else ``_generate_param_id``), and stacked decorators are cross-producted by
    ``_cross_product_cases``.  Recomputing them here is impossible without changing
    the decorator: the stored case keeps only the final id and the value mapping, so an explicit
    ``ids=["one", "two"]`` is indistinguishable from a generated one.

    Divergences from `_pytest/python.py::IdMaker` therefore carry over — the decorator's ids match
    pytest for int/float/bool/None/short-str values, argname-matching tuples,
    explicit ids and ``param(id=)`` (which is every corpus case), and differ for
    long strings (truncated), non-ASCII (pytest ascii-escapes), bytes, complex,
    enums, objects with ``__name__`` and container values (pytest falls back to
    ``<argname><index>``).  See the task report for the probed table.
    """
    cases = _safe_getattr(func, "__rustest_parametrization__", None)
    if cases is None:
        return None
    if not isinstance(cases, (list, tuple)):
        raise CollectionRefusal(
            "malformed rustest parametrization on "
            + f"{getattr(func, '__qualname__', func)!r}: expected a sequence of cases, "
            + f"got {cases!r}"
        )
    if not cases:
        return None

    raw_ids: list[str] = []
    valuesets: list[Mapping[str, object]] = []
    marksets: list[tuple[MarkSpec, ...]] = []
    routed: list[tuple[_Indirect, ...]] = []
    for case in cast(Sequence[object], cases):
        if not isinstance(case, dict):
            # Silently collapsing to a single unparametrized entry would delete every
            # case from the manifest with no error anywhere; refuse the file instead.
            raise CollectionRefusal(
                "malformed rustest parametrization on "
                + f"{getattr(func, '__qualname__', func)!r}: "
                + f"expected a case dict, got {case!r}"
            )
        entry = cast(Mapping[str, object], case)
        raw_ids.append(str(entry.get("id", "")))
        values = entry.get("values", {})
        valuesets.append(
            {str(name): value for name, value in cast(Mapping[object, object], values).items()}
            if isinstance(values, dict)
            else {}
        )
        # `pytest.param(x, marks=...)` — the payloads `decorators.py::_mark_payloads`
        # writes are the same `{"name", "args", "kwargs"}` dicts `__rustest_marks__` uses,
        # so the existing reader takes them unchanged.
        raw_marks = entry.get("marks", ())
        marksets.append(
            tuple(_spec_from_mark_dict(raw, func) for raw in cast(Sequence[object], raw_marks))
            if isinstance(raw_marks, (list, tuple))
            else ()
        )
        routed.append(cast("tuple[_Indirect, ...]", entry.get("indirect", ())))
    # Each `parametrize` call made its own ids unique before they were joined, which is all pytest
    # does: joined ids can still meet (`c` + `a-b`, `c-a` + `b`), and both tests keep the name.
    return list(zip(raw_ids, valuesets, marksets, routed, strict=True))


#: One ``parametrize`` call that routes all of its names through fixtures: the names, and the
#: position in that call's values (pytest's ``CallSpec2.indices``).
_Indirect = tuple[tuple[str, ...], int]

#: One parametrization case: its id component, the values it supplies, the marks that
#: **that set alone** carries (`pytest.param(..., marks=...)`), and the :data:`_Indirect` calls
#: it draws from, in call order.
_Case = tuple[str, Mapping[str, object], tuple["MarkSpec", ...], tuple[_Indirect, ...]]


def _cross_product_cases(outer: list[_Case], inner: list[_Case]) -> list[_Case]:
    """Combine an enclosing class's cases with a method's own — **pytest's order**.

    The *values* merge with the inner (method) call winning a name collision and the outer
    (class) dimension varying slowest, which is what makes the run order
    ``[10-1], [10-2], [20-1], [20-2]`` for a class carrying ``@parametrize("x", [1, 2])``
    and a method carrying ``@parametrize("y", [10, 20])``.

    The *id* joins **method component first**, which is the opposite of the values' nesting
    and is not a typo: pytest appends each ``parametrize`` call's id component to
    ``CallSpec2._idlist`` in the order the calls are *made*, and a method's own decorator is
    applied before the enclosing class's mark is unpacked. Measured on pytest 8.4.2:
    ``test_m[10-1]``.

    The id is the thing a user writes in ``-k`` and reads in CI output, so the order matches
    pytest's rather than the decorator's own ``test_m[1-10]``.
    """
    # The **method** dimension is the outer loop as well as the leading id component: both
    # are the same fact, and pytest shows it as `[10-1], [10-2], [20-1], [20-2]`.
    return [
        (
            f"{inner_id}-{outer_id}",
            {**outer_values, **inner_values},
            (*outer_marks, *inner_marks),
            (*inner_routed, *outer_routed),
        )
        for inner_id, inner_values, inner_marks, inner_routed in inner
        for outer_id, outer_values, outer_marks, outer_routed in outer
    ]


def _indirect_names(func: object) -> frozenset[str]:
    """Argnames a ``@parametrize(..., indirect=...)`` routes **through a fixture**.

    Read from ``__rustest_parametrization_indirect__``, which
    ``decorators.py::parametrize`` writes after normalising through
    ``_normalize_indirect`` (the port of `_pytest/python.py::Metafunc._resolve_args_directness`).
    An indirect name is pytest's ``arg_directness[...] == "indirect"``: it keeps its
    fixturedefs in the closure, its parametrized value is delivered to that fixture as
    ``request.param``, and the *test* receives whatever the fixture returns.
    """
    raw = _safe_getattr(func, "__rustest_parametrization_indirect__", None)
    if not isinstance(raw, (list, tuple)):
        return frozenset()
    return frozenset(str(name) for name in cast(Sequence[object], raw))


def _unique_parameterset_ids(ids: list[str]) -> list[str]:
    from . import decorators

    return decorators._unique_parameterset_ids(ids)


#: pytest's message for a test it cannot run asynchronously
#: (`_pytest/python.py::async_fail`, l. 137-147), reproduced verbatim so an operator greps
#: for the same string they would under pytest.
ASYNC_NOT_SUPPORTED_MESSAGE: Final = (
    "async def functions are not natively supported.\n"
    "You need to install a suitable plugin for your async framework, for example:\n"
    "  - anyio\n"
    "  - pytest-asyncio\n"
    "  - pytest-tornasync\n"
    "  - pytest-trio\n"
    "  - pytest-twisted"
)


def _async_generator_xfail(func: object, name: str, is_asyncio_test: bool) -> MarkSpec | None:
    """An `xfail(run=False)` mark for an ``async def`` + ``yield`` test, or ``None``.

    **Port of `pytest_asyncio/plugin.py::AsyncGenerator._from_function` (l. 512-531)**, which
    is the oracle here rather than bare pytest: rustest natively runs `async def` tests, so it
    occupies pytest-asyncio's role, and pytest-asyncio's answer to an async *generator* test
    is::

        unsupported_item_type_message = (
            f"Tests based on asynchronous generators are not supported. "
            f"{function.name} will be ignored."
        )
        async_gen_item.warn(PytestCollectionWarning(unsupported_item_type_message))
        async_gen_item.add_marker(
            pytest.mark.xfail(run=False, reason=unsupported_item_type_message)
        )

    Probed on this repo's pytest 8.4.2 + pytest-asyncio 1.2.0 in ``asyncio_mode = auto``:
    ``async def test_x(): assert 1 == 2; yield`` reports **xfailed** with that warning, and
    the body never runs. Reproduced here byte-for-byte in reason text and outcome; the
    ``PytestCollectionWarning`` is the already-documented no-warnings-channel gap.

    What this replaces is a **silent green**: the body was called, returned an async
    generator object, raised nothing, and the test reported PASSED — measured. Bare pytest
    (no async plugin) hard-fails the same shape via ``async_fail``; either answer is red,
    and the plugin's is the one rustest is impersonating.

    The mark is prepended so it is the *closest* `xfail`, which is what
    :func:`evaluate_xfail_marks` takes; a test that also carries its own ``@xfail`` still gets
    `run=False`, because a body that cannot run cannot run either way.

    **Only when the test is an asyncio test**, which is what *is_asyncio_test* carries.
    pytest-asyncio synthesises the mark inside ``AsyncGenerator._from_function``, and
    ``_from_function`` is only reached for an item the collection hook actually *converted*
    (l. 606-614) — in ``strict`` mode an unmarked async generator test is never converted, so
    it acquires no xfail, is called like any other function, returns an async generator object
    and fails through ``_pytest/python.py::async_fail``. Probed in strict mode: **failed**,
    not xfailed. Synthesising the mark unconditionally turned that red into a green ``xfailed``
    — a *worse* answer than the old silent pass, because an xfail is a result the reader
    trusts.
    """
    if not is_asyncio_test or not inspect.isasyncgenfunction(func):
        return None
    reason = f"Tests based on asynchronous generators are not supported. {name} will be ignored."
    from .compat.pytest import PytestCollectionWarning

    warn_at_node(func, PytestCollectionWarning(reason))
    return MarkSpec(name="xfail", kwargs={"run": False, "reason": reason})


def warn_at_node(obj: object, warning: Warning) -> None:
    """`_pytest/nodes.py::Node.warn`: ``warn_explicit`` at the object's own source line."""
    try:
        filename = inspect.getsourcefile(cast("Callable[..., object]", obj)) or "<unknown>"
        lineno = inspect.findsource(cast("Callable[..., object]", obj))[1]
    except (OSError, TypeError):
        filename, lineno = "<unknown>", -1
    warnings.warn_explicit(warning, category=None, filename=filename, lineno=lineno + 1)


def _requested_argnames(
    func: object,
    name: str,
    owner: type | None,
) -> list[str]:
    """Every name *func* requests, in signature order.

    Port of `_pytest/compat.py::getfuncargnames` (l. 133-171), which is what pytest
    itself uses to decide what a test — or a fixture — *requests*:

    * only ``POSITIONAL_OR_KEYWORD`` and ``KEYWORD_ONLY`` parameters count;
    * **a parameter with a default is not a fixture request** —
      ``and p.default is Parameter.empty``.  ``def test_x(tmp_path, flag=1)`` requests
      only ``tmp_path``; pytest would never try to resolve a fixture named ``flag``.
      Verified against the installed pytest:
      ``getfuncargnames(def test_defaults(tmp_path, flag=1, *, capsys, extra=2))``
      returns ``('tmp_path', 'capsys')``.
    * the bound-method first argument is dropped when the attribute is *not* a
      ``staticmethod`` — pytest decides that with
      ``inspect.getattr_static(cls, name)`` and an explicit comment ("Not using
      `getattr` because we don't want to resolve the staticmethod"), **not** by
      looking at the parameter's name.  So a method written ``def test_m(this)``
      loses ``this``, and a ``@staticmethod`` keeps its first parameter — neither of
      which a ``self``/``cls`` name test gets right.  The guard on
      ``POSITIONAL_ONLY`` is ported with it.

    Unlike :func:`_fixture_names` this keeps names supplied by ``parametrize``: pytest's
    ``initialnames`` are the raw ``getfuncargnames`` result and the parametrized names are
    excluded from *resolution* instead, via ``getfixtureclosure``'s ``ignore_args``
    (`_pytest/fixtures.py::getfixtureinfo` l. 1565-1578).  Keeping them here is what makes
    :func:`build_closure` a faithful port.

    ``mock.patch``-injected parameters are stripped last, exactly as
    ``getfuncargnames`` l. 169-171 does it: ``if hasattr(function, "__wrapped__"):
    arg_names = arg_names[num_mock_patch_args(function):]``.  Without it a
    ``@patch("mod.thing")``-decorated test asks for a fixture named after its mock argument
    and reports ``fixture 'mock_thing' not found`` — a setup error for a perfectly correct
    test, which is what the self-suite's ``test_patch_decorator.py`` was reporting.
    """
    try:
        signature = inspect.signature(cast(Any, func))
    except (TypeError, ValueError):  # pragma: no cover - builtins never reach here
        return []
    parameters = list(signature.parameters.values())
    accepted = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    names = [
        parameter.name
        for parameter in parameters
        if parameter.kind in accepted and parameter.default is inspect.Parameter.empty
    ]
    has_positional_only = any(
        parameter.kind is inspect.Parameter.POSITIONAL_ONLY for parameter in parameters
    )
    if (
        names
        and not has_positional_only
        and owner is not None
        and not isinstance(inspect.getattr_static(owner, name, None), staticmethod)
    ):
        names = names[1:]
    if hasattr(func, "__wrapped__"):
        names = names[_num_mock_patch_args(func) :]
    return names


def _default_arg_names(func: object) -> frozenset[str]:
    """Parameters that carry a **default**, i.e. what `getfuncargnames` deliberately drops.

    Port of `_pytest/compat.py::get_default_arg_names` (l. 174-181), used by
    :func:`_validate_if_using_arg_names` for pytest's more specific wording: parametrizing a
    name the function already accepts *with a default* is a different mistake from
    parametrizing a name it does not accept at all, and pytest says so.

    The bound-method first argument is not stripped here because it never has a default.
    """
    try:
        signature = inspect.signature(cast(Any, func))
    except (TypeError, ValueError):  # pragma: no cover - builtins never reach here
        return frozenset()
    return frozenset(
        parameter.name
        for parameter in signature.parameters.values()
        if parameter.default is not inspect.Parameter.empty
    )


def _validate_if_using_arg_names(
    func: object,
    name: str,
    owner: type | None,
    argnames: AbstractSet[str],
    indirect: AbstractSet[str],
    fixturenames: AbstractSet[str],
) -> None:
    """Every parametrized name must be something the test can actually receive.

    Port of `_pytest/python.py::Metafunc._validate_if_using_arg_names` (pytest 8.4.2,
    l. 1455-1483), message for message. Four shapes, all measured on the oracle first and
    all of which rustest used to accept silently — the test ran and **passed**, with the
    parameter simply never delivered:

    * ``@parametrize("nosuch", ...)`` on a function that does not take ``nosuch`` ->
      ``In <func>: function uses no argument 'nosuch'``;
    * the same with ``indirect`` -> ``... uses no **fixture** 'nosuch'``. The word changes
      with the directness of *that* name, which is why `indirect` is a set here and not a
      flag;
    * ``@parametrize("val", ...)`` where ``def test(val=7)`` -> ``In <func>: function
      already takes an argument 'val' with a default value``;
    * one bad name inside a multi-name ``"a,b"`` -> reported for that name alone.

    All four are collection errors, exit 2, on both runners.
    """
    defaults = _default_arg_names(func)
    func_name = str(_safe_getattr(func, "__name__", name))
    for arg in sorted(argnames):
        if arg in fixturenames:
            continue
        if arg in defaults:
            raise CollectionRefusal(
                f"In {func_name}: function already takes an argument "
                + f"{arg!r} with a default value"
            )
        kind = "fixture" if arg in indirect else "argument"
        raise CollectionRefusal(f"In {func_name}: function uses no {kind} {arg!r}")


def _num_mock_patch_args(func: object) -> int:
    """Port of `_pytest/compat.py::num_mock_patch_args` (l. 88-104).

    ``mock.patch`` records one ``_patch`` object per decorator on the wrapper's
    ``patchings``, and prepends a positional argument for each one that has **no**
    ``attribute_name`` (i.e. is not ``patch.object(..., new_callable=...)`` style naming its
    own target) and whose ``new`` is still the ``DEFAULT`` sentinel (i.e. the user did not
    supply a replacement, so a ``MagicMock`` is created and passed in).  A ``patch`` with an
    explicit ``new=`` injects nothing and must not shift the count.

    Both sentinels are consulted — ``mock.DEFAULT`` and ``unittest.mock.DEFAULT`` — because
    the standalone ``mock`` backport and the stdlib module are different objects, and pytest
    looks each up in ``sys.modules`` rather than importing either.
    """
    patchings = _safe_getattr(func, "patchings", None)
    if not patchings:
        return 0
    sentinels = [
        _safe_getattr(sys.modules.get(module), "DEFAULT", object())
        for module in ("mock", "unittest.mock")
    ]
    return len(
        [
            patching
            for patching in cast(Sequence[object], patchings)
            if not _safe_getattr(patching, "attribute_name", None)
            and any(_safe_getattr(patching, "new", None) is sentinel for sentinel in sentinels)
        ]
    )


def _fixture_names(
    func: object,
    name: str,
    owner: type | None,
    param_names: frozenset[str],
) -> list[str]:
    """Direct fixture parameters, in signature order (the manifest's ``fixtures``).

    Port of `_pytest/compat.py::getfuncargnames` (l. 133-171), which is what pytest
    itself uses to decide what a test *requests*:

    * only ``POSITIONAL_OR_KEYWORD`` and ``KEYWORD_ONLY`` parameters count;
    * **a parameter with a default is not a fixture request** —
      ``and p.default is Parameter.empty``.  ``def test_x(tmp_path, flag=1)`` requests
      only ``tmp_path``; pytest would never try to resolve a fixture named ``flag``.
      Verified against the installed pytest:
      ``getfuncargnames(def test_defaults(tmp_path, flag=1, *, capsys, extra=2))``
      returns ``('tmp_path', 'capsys')``.
    * the bound-method first argument is dropped when the attribute is *not* a
      ``staticmethod`` — pytest decides that with
      ``inspect.getattr_static(cls, name)`` and an explicit comment ("Not using
      `getattr` because we don't want to resolve the staticmethod"), **not** by
      looking at the parameter's name.  So a method written ``def test_m(this)``
      loses ``this``, and a ``@staticmethod`` keeps its first parameter — neither of
      which a ``self``/``cls`` name test gets right.  The guard on
      ``POSITIONAL_ONLY`` is ported with it.

    This is :func:`_requested_argnames` minus the names the *direct* parametrization
    supplies: those come from the decorator, not from a fixture, so reporting them as
    requested fixtures would be a lie on the wire.  An ``indirect=`` name is **not**
    subtracted — it really is resolved through a fixture of that name, which is what
    `_pytest/python.py::Metafunc._get_direct_parametrize_args` encodes by filtering on
    ``"direct"``.
    """
    return [
        argname for argname in _requested_argnames(func, name, owner) if argname not in param_names
    ]


# ---------------------------------------------------------------------------
# core 3: the fixture engine — registry, closure, param expansion, execution
# ---------------------------------------------------------------------------

#: Fixture scopes, narrowest first.  Port of `_pytest/scope.py::Scope`, whose members
#: carry the comment "Scopes need to be listed from lower to higher"; the index into
#: this tuple *is* pytest's ``_SCOPE_INDICES`` and drives both the closure sort
#: (`getfixtureclosure`'s ``sort_by_scope``) and the ScopeMismatch check.
SCOPE_NAMES: Final = ("function", "class", "module", "package", "session")

_SCOPE_INDEX: Final[Mapping[str, int]] = {name: index for index, name in enumerate(SCOPE_NAMES)}

#: Which teardown bucket the worker actually caches each declared scope in.
#:
#: ``package`` and ``session`` collapse onto one worker-lifetime *teardown* bucket.
#: **Documented limitation, not an oversight:** a worker is handed an arbitrary subset of
#: the run's files (``src/engine/collect.rs::route``), so it cannot know when the
#: last test of a package — or of the session — has run anywhere else.  A package fixture
#: is therefore not torn down at the package boundary.
#:
#: A *conftest* session fixture executes once per worker, not once per file:
#: :func:`conftest_fixturedefs` caches each conftest's :class:`FixtureDef` objects per worker,
#: and :attr:`FixtureRunner._cache` keys on their *identity* (``eq=False``, deliberately, so
#: it keys the way pytest's does).  :meth:`FixtureRunner.teardown` leaves the session bucket
#: alone at a module boundary, so setup and teardown are both once per worker and only the
#: genuine cross-worker split remains.
#:
#: ``class`` has its own bucket and a real boundary, but the boundary is **caller-driven**:
#: pytest gets it from the collection tree (`SetupState.teardown_exact` unwinds every node
#: the next item does not share), and a worker has no tree, so
#: :meth:`FixtureRunner.note_test_boundary` compares ``CollectedTest.class_name`` instead.
#: :meth:`FixtureRunner.setup` calls it, so a caller cannot forget; a caller that drives the
#: runner some other way must call it, or one class's fixtures leak into the next.
_SCOPE_BUCKET: Final[Mapping[str, str]] = {
    "function": "function",
    "class": "class",
    "module": "module",
    "package": "session",
    "session": "session",
}

#: Teardown buckets, narrowest first — the order :meth:`FixtureRunner.teardown` unwinds.
_BUCKET_ORDER: Final = ("function", "class", "module", "session")


# ---------------------------------------------------------------------------
# asyncio — the loop-scope model, ported from pytest_asyncio/plugin.py (1.2.0)
# ---------------------------------------------------------------------------
#
# pytest-asyncio implements "a loop per scope" as **fixtures**: `_create_scoped_runner_fixture`
# (l. 799-835) registers one `_{scope}_scoped_runner` fixture per `Scope` member, each holding
# an `asyncio.Runner`, and an async test or fixture *requests* the one matching its loop scope
# (l. 459-467, l. 742-743).  The scope of the fixture is the lifetime of the loop, for free.
#
# This worker has the same two ingredients — a scope-keyed cache and per-scope teardown
# buckets — so the port keeps the shape rather than the mechanism: :attr:`FixtureRunner._loops`
# is keyed by scope name and each entry registers its close on the matching bucket
# (:data:`_SCOPE_BUCKET`), which is drained at exactly the boundary the fixture would have
# been finalised at.  Because a runner's close finalizer is pushed *before* the finalizer of
# whatever fixture caused it to exist, the bucket's LIFO drain closes the loop **after** every
# async fixture that ran on it — the same ordering the request graph gives pytest.
#
# The keying is on the **scope name**, not on the teardown bucket: `package` and `session`
# collapse to one bucket here (see :data:`_SCOPE_BUCKET`) but pytest-asyncio has two distinct
# runner fixtures, so two distinct loops.  Sharing the bucket costs the `package` loop a
# too-late close, which is the already-documented package-scope divergence; sharing the *loop*
# would have made `id(get_running_loop())` compare equal across two scopes pytest keeps apart.


def _as_coroutine(awaitable: Any) -> Any:
    """A true coroutine for *awaitable*, wrapping it if it is merely awaitable.

    **``asyncio.Runner.run`` only accepts a coroutine before Python 3.14.** 3.12 and 3.13
    open with ``if not coroutines.iscoroutine(coro): raise ValueError("a coroutine was
    expected, got ...")`` (`Lib/asyncio/runners.py` l. 86-89). 3.14 added a shim that wraps
    any awaitable instead (l. 96-104), and this reproduces it on the versions that lack it.

    Without it, everything this worker does to support a *non-coroutine* awaitable stops at
    the last step. :func:`_consume_test_result` duck-types on ``__await__`` precisely because
    pytest does -- a ``Future``, an anyio task wrapper, any object with ``__await__`` -- and
    then handed the object straight to a ``Runner`` that rejects it. The symptom is not a
    false green but a false **red**: on 3.12/3.13 such a test failed with
    ``ValueError: a coroutine was expected``, naming asyncio internals rather than anything
    the user wrote. It passed on 3.14 only because CPython had grown the wrapper.

    Found when the project's first Linux CI run turned out to be running 3.12 for every
    matrix entry; the ``3.12``-vs-``3.14`` split, not the platform, was the discriminator.
    """
    import asyncio

    if asyncio.iscoroutine(awaitable):
        return awaitable

    async def _wrap() -> Any:
        return await awaitable

    return _wrap()


#: pytest-asyncio's default `asyncio_default_test_loop_scope` (plugin.py l. 123-128).
DEFAULT_ASYNCIO_TEST_LOOP_SCOPE: Final = "function"

#: rustest's default `asyncio_mode`.  pytest-asyncio's is ``strict``; the reasoning for the
#: difference lives with the config that produces it (``src/engine/config.rs::
#: DEFAULT_ASYNCIO_MODE``) and is measured by ``conformance/corpus/async/mode-default``.
DEFAULT_ASYNCIO_MODE: Final = "auto"

#: The kwargs ``@mark.asyncio`` accepts.
#:
#: pytest-asyncio's ``_get_marked_loop_scope`` (l. 763-781) allows ``{"loop_scope", "scope"}``
#: and raises ``ValueError`` for anything else.  ``timeout`` is added because it is **rustest's
#: own** documented extension — ``decorators.py::asyncio`` accepts it and
#: :meth:`FixtureRunner.run_coroutine` applies it — and the async-testing guide names it as
#: the thing "pytest-asyncio lacks out of the box".  Dropping it would break a shipped feature
#: to gain conformance on an error message for a keyword pytest-asyncio has no meaning for.
_ASYNCIO_MARK_KWARGS: Final = frozenset({"loop_scope", "scope", "timeout"})

#: `plugin.py::_DUPLICATE_LOOP_SCOPE_DEFINITION_ERROR` (l. 752-755), verbatim.
_DUPLICATE_LOOP_SCOPE_ERROR: Final = (
    'An asyncio pytest marker defines both "scope" and "loop_scope", '
    'but it should only use "loop_scope".\n'
)


@dataclass(frozen=True)
class AsyncioConfig:
    """The three ``asyncio_*`` ini values, as ``init`` delivered them.

    Immutable and passed by value because it is read from two halves of the worker that must
    not be able to disagree: collection consults :attr:`mode` to decide whether an async
    generator test is xfailed, and execution consults all three to decide which loop a
    coroutine runs on.
    """

    #: ``auto`` or ``strict``; validated orchestrator-side (``src/engine/config.rs``).
    mode: str = DEFAULT_ASYNCIO_MODE
    #: ``None`` when unset, and that is a **third answer**, not a synonym for ``"function"``:
    #: `plugin.py::pytest_fixture_setup` l. 736-741 resolves an async fixture's loop scope as
    #: ``mark ?? this ?? fixturedef.scope``, so an unset option leaves a ``scope="module"``
    #: async fixture on a *module*-scoped loop.
    default_fixture_loop_scope: str | None = None
    #: Always set — the oracle gives it the real default ``"function"``.
    default_test_loop_scope: str = DEFAULT_ASYNCIO_TEST_LOOP_SCOPE


#: The configuration a :class:`FixtureRunner` built without one uses.
_DEFAULT_ASYNCIO: Final = AsyncioConfig()


def _is_asyncio_fixture_function(func: object) -> bool:
    """Port of `plugin.py::_is_asyncio_fixture_function` (l. 186-188).

    The attribute is set by ``pytest_asyncio.fixture`` (l. 191-197, via
    ``_make_asyncio_fixture_function``) and by nothing else — in particular **not** by
    ``pytest.fixture``/``rustest.fixture``, which is the whole distinction ``strict`` mode
    turns on.  ``rustest/compat/pytest_asyncio.py`` sets it for the shimmed decorator.
    """
    func = getattr(func, "__func__", func)
    return bool(_safe_getattr(func, "_force_asyncio_fixture", False))


def _is_coroutine_or_asyncgen(func: object) -> bool:
    """Port of `plugin.py::_is_coroutine_or_asyncgen` (l. 199-200)."""
    return inspect.iscoroutinefunction(func) or inspect.isasyncgenfunction(func)


def _asyncio_mark(marks: Sequence[MarkSpec]) -> MarkSpec | None:
    """The closest ``asyncio`` mark, or ``None`` — pytest's ``get_closest_marker``.

    :func:`_mark_specs` already emits function marks before class-chain marks before module
    marks, which is ``iter_markers`` order, so "first match" is "closest".
    """
    return next((mark for mark in marks if mark.name == "asyncio"), None)


def _marked_loop_scope(mark: MarkSpec, default_loop_scope: str) -> str:
    """Port of `plugin.py::_get_marked_loop_scope` (l. 763-781), errors included.

    Three rules, each with a probe under it:

    * a positional argument, or a keyword outside :data:`_ASYNCIO_MARK_KWARGS`, is a
      ``ValueError`` naming the only keyword the mark takes;
    * ``scope=`` is a deprecated alias for ``loop_scope=`` and **both together** is an error
      (l. 771-774; pytest-asyncio raises ``pytest.UsageError``, which this raises as a
      ``ValueError`` carrying the same message — both land in the setup phase and are
      reported as the same ``error`` outcome, and importing pytest here is forbidden).
      pytest-asyncio also warns for the alias alone, which this worker has no channel for
      (the documented no-warnings gap);
    * an absent (or falsy) scope falls back to ``asyncio_default_test_loop_scope``.

    The final ``assert scope in {...}`` is reproduced as a real error rather than an
    ``assert``: a mark carrying ``loop_scope="sesion"`` must not depend on ``-O`` to be
    caught, and "loop scope silently became the default" is precisely the silent-wrong-answer
    shape the rest of this module refuses.
    """
    if mark.args or (set(mark.kwargs) - _ASYNCIO_MARK_KWARGS):
        raise ValueError("mark.asyncio accepts only a keyword argument 'loop_scope'.")
    if "scope" in mark.kwargs and "loop_scope" in mark.kwargs:
        raise ValueError(_DUPLICATE_LOOP_SCOPE_ERROR)
    scope = mark.kwargs.get("loop_scope") or mark.kwargs.get("scope") or default_loop_scope
    if scope not in _SCOPE_INDEX:
        raise ValueError(
            f"{scope!r} is not a valid loop_scope. Valid scopes are: {', '.join(SCOPE_NAMES)}."
        )
    return cast(str, scope)


def _apply_contextvar_changes(
    context: contextvars.Context,
) -> Callable[[], None] | None:
    """Port of `plugin.py::_apply_contextvar_changes` (l. 385-414), verbatim in behaviour.

    Copies whatever *context* changed into the **current** context and returns an undo, or
    ``None`` when nothing changed.

    The oracle's own comment says why a fixture author cannot do this themselves: "the author
    of the fixture can't write such a finalizer because they have no way to capture the
    Context in which the setup function was run" (l. 368-375).

    **It is what makes a fixture's ``ContextVar`` reach the test that requested it**, and it
    became load-bearing here the moment test bodies got their own context
    (:func:`_consume_test_result`). Before that, fixtures and tests shared the runner's
    context and the reachability was accidental; isolating the test body alone broke it —
    measured, a session fixture setting a ``ContextVar`` went from ``from-fixture`` to
    ``unset`` where pytest keeps saying ``from-fixture``. The two halves are one change.

    ``var.get() is context.get(var)`` compares identity, not equality, exactly as the oracle
    does: a fixture that reassigns a ``ContextVar`` to an equal-but-distinct object has still
    changed it, and a ``__eq__`` that raises must not take the teardown down with it.
    """
    context_tokens: list[tuple[contextvars.ContextVar[Any], contextvars.Token[Any]]] = []
    for var in context:
        try:
            if var.get() is context.get(var):
                # Unmodified, so leave it as-is.
                continue
        except LookupError:
            # Not yet set in the current context at all.
            pass
        context_tokens.append((var, var.set(context.get(var))))

    if not context_tokens:
        return None

    def restore_contextvars() -> None:
        while context_tokens:
            var, token = context_tokens.pop()
            var.reset(token)

    return restore_contextvars


def _default_event_loop_policy() -> object:
    """Port of `plugin.py::_get_event_loop_policy` (l. 634-637), warning filter included.

    ``asyncio.get_event_loop_policy`` is deprecated from 3.12 and emits a
    ``DeprecationWarning`` the plugin suppresses; a suite running with ``-W error`` would
    otherwise fail inside rustest's own machinery rather than in anything it wrote.  On an
    interpreter that has removed the API the answer is ``None``, which
    :func:`_temporary_event_loop_policy` treats as "leave the policy alone" — the loop is
    then built by whatever the interpreter's default is, which is the same loop pytest-asyncio
    would end up with once the policy concept is gone.
    """
    import asyncio

    getter = _safe_getattr(asyncio, "get_event_loop_policy", None)
    if getter is None:  # pragma: no cover - 3.16+, where policies are removed
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return cast(Callable[[], object], getter)()


@contextlib.contextmanager
def _temporary_event_loop_policy(policy: object) -> Generator[None, None, None]:
    """Port of `plugin.py::_temporary_event_loop_policy` (l. 619-631).

    The policy is installed only for as long as it takes to *build* the loop, and the previous
    policy **and the previous current-loop** are both restored afterwards.  Restoring the loop
    matters as much as restoring the policy: ``set_event_loop_policy`` resets the policy's
    idea of the current loop, so without the restore a nested scope's loop creation would
    detach the outer scope's loop from ``asyncio.get_event_loop()`` and a library that calls
    it mid-test would build a second one.
    """
    import asyncio

    if policy is None:  # pragma: no cover - 3.16+, where policies are removed
        yield
        return
    old_policy = _default_event_loop_policy()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            old_loop = asyncio.get_event_loop()
        except RuntimeError:
            old_loop = None
        # pytest-asyncio's policy API, deprecated in 3.14 but still what 3.12-3.15 run.
        asyncio.set_event_loop_policy(cast(Any, policy))  # ty: ignore[deprecated]
        try:
            yield
        finally:
            asyncio.set_event_loop_policy(cast(Any, old_policy))  # ty: ignore[deprecated]
            asyncio.set_event_loop(old_loop)


def _asyncio_timeout(mark: MarkSpec | None) -> float | None:
    """rustest's own ``@mark.asyncio(timeout=...)``, or ``None``.

    **Not from the oracle** — pytest-asyncio has no timeout at all, which is exactly what
    ``docs/guide/async-testing.md`` advertises rustest as adding.  It is applied as
    ``asyncio.wait_for(coro, timeout)``, so a test that overruns is *cancelled* rather than
    left running.

    A non-numeric or non-positive value is rejected by ``decorators.py::asyncio`` at decoration
    time; this re-checks because a mark can also arrive through ``pytest.mark.asyncio``, which
    performs no validation, and a string timeout would otherwise surface as a ``TypeError``
    from deep inside ``asyncio``.
    """
    if mark is None:
        return None
    raw = mark.kwargs.get("timeout")
    if raw is None:
        return None
    if not isinstance(raw, (int, float)) or isinstance(raw, bool):
        raise ValueError(f"asyncio mark timeout must be a number, got {raw!r}")
    if raw <= 0:
        raise ValueError(f"asyncio mark timeout must be positive, got {raw!r}")
    return float(raw)


#: Builtin fixtures this worker provides — :mod:`rustest._builtins`, which owns both the
#: implementations and the order they are registered in.  Mirrored here because it is part of
#: this module's public surface (the "supported builtins" list a lookup failure prints).
BUILTIN_FIXTURES: Final = _builtins.BUILTIN_FIXTURES

#: Fixtures real pytest provides that this worker does not yet.  Requesting one is an
#: error with its own wording rather than pytest's ``not found``: "not found" would send
#: an operator hunting for a missing ``@fixture`` that was never theirs to write.
#:
#: Everything else (``cache``, ``capfd``, ``caplog``, ``mocker``, ``pytestconfig``, ``tmpdir``,
#: ``recwarn``, ...) is in :data:`BUILTIN_FIXTURES`.  What is listed here is genuinely
#: unimplemented, and each entry is a distinct piece of machinery rather than a variation on
#: one that exists:
#:
#: * the ``*binary`` capture pair and ``capteesys`` need a bytes-flavoured capture class and,
#:   for ``capteesys``, a *tee* — output both captured and passed through;
#: * ``pytester``/``testdir`` are pytest's own in-process test harness;
#: * ``record_testsuite_property`` and ``record_xml_attribute`` write JUnit XML, and there is no
#:   XML report (``record_property`` only appends to ``user_properties``, so it is supported).
UNSUPPORTED_BUILTIN_FIXTURES: Final = frozenset(
    {
        "capfdbinary",
        "capsysbinary",
        "capteesys",
        "pytester",
        "record_testsuite_property",
        "record_xml_attribute",
        "testdir",
    }
)


class FixtureLookupError(Exception):
    """A fixture a test requested cannot be resolved.

    Carries pytest's own message shape (`_pytest/fixtures.py::FixtureLookupError.formatrepr`
    l. 861-877), so an operator greps for the same string they would under pytest.  The
    execute half reports this as status ``error`` — pytest reports an unresolvable fixture
    as a setup **error**, never as a failure.
    """


class ScopeMismatch(Exception):
    """A wider-scoped fixture requested a narrower-scoped one.

    Port of `_pytest/fixtures.py::FixtureRequest._check_scope`.  Allowing it would cache
    the narrow fixture for the wide fixture's lifetime, which is a silently wrong result
    rather than an error — exactly the class of defect this worker refuses to ship.
    """


@dataclass(eq=False)
class FixtureDef:
    """One registered fixture.  Port of `_pytest/fixtures.py::FixtureDef`'s data half.

    ``eq=False`` keeps dataclass identity semantics, so an instance is hashable and can
    key the runtime cache the way pytest keys off the ``FixtureDef`` object itself.

    ``params`` is ``(id, value)`` pairs, already de-duplicated by
    :func:`_unique_parameterset_ids`; ``None`` means the fixture is not parametrized
    (pytest's ``fixturedef.params is not None`` test in ``pytest_generate_tests``).
    """

    name: str
    func: Callable[..., object]
    scope: str
    #: `(id, value, marks)` per parameter — the marks being those of a
    #: `pytest.param(..., marks=...)` inside `params=`, which pytest carries because
    #: `FixtureManager.pytest_generate_tests` hands `fixturedef.params` to
    #: `metafunc.parametrize` as ordinary parameter sets.
    params: tuple[tuple[str, object, tuple["MarkSpec", ...]], ...] | None
    autouse: bool
    baseid: str
    argnames: tuple[str, ...]
    #: True for a plain ``def`` in a test-class body, whose first parameter is ``self``.
    #: :meth:`FixtureRunner._call` binds it to the test's instance, as pytest's
    #: ``resolve_fixture_function`` does.  False for module-level fixtures and for
    #: ``staticmethod``/``classmethod`` ones, which need no instance.
    needs_instance: bool = False


def _fixture_param_cases(
    func: object, fixture_name: str
) -> tuple[tuple[str, object, tuple[MarkSpec, ...]], ...] | None:
    """Read the decorator's ``__rustest_fixture_params__`` into ``(id, value)`` pairs.

    The ids are consumed verbatim, exactly as :func:`_parametrization` consumes the
    ``@parametrize`` ids — produced by ``decorators.py::_build_fixture_params`` ->
    ``_resolve_case_id``.  The same divergence table applies (they match
    `_pytest/python.py::IdMaker` for int/float/bool/None/short-str and explicit ids,
    differs for long strings, non-ASCII, bytes, complex, enums and containers).

    :func:`_unique_parameterset_ids` is applied here because the decorator does **not** apply it to
    fixture params: pytest de-duplicates per ``parametrize`` call
    (`IdMaker.make_unique_parameterset_ids`), and ``params=[1, 1]`` would otherwise
    collect two tests sharing one nodeid.

    ``params=[]`` is treated as *not parametrized*.  pytest instead generates one call
    marked with ``empty_parameter_set_mark`` (skip by default); the worker has no
    skip-injection stage until Task 3, and a silently-dropped test would be worse than a
    documented gap.
    """
    raw = _safe_getattr(func, "__rustest_fixture_params__", None)
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)):
        raise CollectionRefusal(
            f"malformed rustest fixture params on {fixture_name!r}: "
            + f"expected a sequence of cases, got {raw!r}"
        )
    ids: list[str] = []
    values: list[object] = []
    marksets: list[tuple[MarkSpec, ...]] = []
    for case in cast(Sequence[object], raw):
        if not isinstance(case, dict):
            raise CollectionRefusal(
                f"malformed rustest fixture params on {fixture_name!r}: "
                + f"expected a case dict, got {case!r}"
            )
        entry = cast(Mapping[str, object], case)
        ids.append(str(entry.get("id", "")))
        values.append(entry.get("value"))
        raw_marks = entry.get("marks", ())
        marksets.append(
            tuple(_spec_from_mark_dict(item, func) for item in cast(Sequence[object], raw_marks))
            if isinstance(raw_marks, (list, tuple))
            else ()
        )
    if not ids:
        return None
    return tuple(zip(_unique_parameterset_ids(ids), values, marksets, strict=True))


def _call_with_optional_argument(func: Callable[..., object], arg: object) -> None:
    """Port of `_pytest/python.py::_call_with_optional_argument` (l. 682-689).

    xunit hooks may take the collected object or take nothing: ``def setup_module()`` and
    ``def setup_module(module)`` are both legal, and pytest decides by counting the
    signature's parameters rather than by trying and catching a ``TypeError`` -- which would
    swallow a genuine ``TypeError`` raised *inside* a correct one-argument hook.
    """
    numargs = len(_requested_argnames(func, getattr(func, "__name__", "hook"), None))
    if numargs:
        _ = func(arg)
    else:
        _ = func()


class _XunitHook(Protocol):
    """An xunit ``setup_*``/``teardown_*`` hook: a ``def``, so it carries its ``__name__``."""

    __name__: str

    def __call__(self, *args: object) -> object: ...


def _get_first_non_fixture_func(holder: object, names: Sequence[str]) -> _XunitHook | None:
    """Port of `_pytest/python.py::_get_first_non_fixture_func` (l. 674-679).

    A name that has been turned into a *fixture* is not an xunit hook -- pytest looks past
    it rather than calling it twice, and rustest's marker for that is
    ``__rustest_fixture__`` where pytest's is ``FixtureFunctionDefinition``.
    """
    for name in names:
        meth = _safe_getattr(holder, name, None)
        if meth is not None and not _safe_getattr(meth, "__rustest_fixture__", False):
            return cast(_XunitHook, meth)
    return None


def _xunit_fixturedefs(
    holder: object,
    baseid: str,
    *,
    kind: str,
) -> list[FixtureDef]:
    """The xunit setup/teardown hooks of *holder*, as autouse fixtures.

    Port of `_pytest/python.py`'s four ``_register_setup_*_fixture`` methods (l. 559-627 for
    the module pair, l. 776-839 for the class pair). pytest injects each as an **autouse
    fixture** at the right scope rather than calling it from a bespoke hook, "so we play
    nicely and unsurprisingly with other fixtures (#517)" -- and doing the same here means
    ordering, teardown-on-error and scope caching are the ones this worker already has.

    Nothing is registered when neither half exists, which is what keeps a suite that uses no
    xunit hooks byte-identical to before.

    Ported faithfully, including the two rules that are easy to miss:

    * ``setup_function``/``teardown_function`` **stand down inside a class** --
      ``if request.instance is not None: yield; return`` (l. 607-612) -- because
      ``setup_method`` owns that case;
    * the hooks are looked up through :func:`_get_first_non_fixture_func`, so a name the
      suite turned into a fixture is not also called as a hook.

    **Not ported:** ``setUpModule``/``tearDownModule`` are accepted alongside
    ``setup_module``/``teardown_module`` (pytest checks both, in that order), but
    ``unittest.TestCase``'s own ``setUp``/``tearDown`` are not -- those already run through
    the unittest path.
    """
    arg_of: Callable[[object], object]
    if kind == "module":
        setup = _get_first_non_fixture_func(holder, ("setUpModule", "setup_module"))
        teardown = _get_first_non_fixture_func(holder, ("tearDownModule", "teardown_module"))
        scope = "module"
        arg_of = lambda request: _safe_getattr(request, "module", None)  # noqa: E731
    elif kind == "function":
        setup = _get_first_non_fixture_func(holder, ("setup_function",))
        teardown = _get_first_non_fixture_func(holder, ("teardown_function",))
        scope = "function"
        arg_of = lambda request: _safe_getattr(request, "function", None)  # noqa: E731
    elif kind == "class":
        setup = _get_first_non_fixture_func(holder, ("setup_class",))
        teardown = _get_first_non_fixture_func(holder, ("teardown_class",))
        scope = "class"
        arg_of = lambda request: _safe_getattr(request, "cls", None)  # noqa: E731
    else:  # "method"
        setup = _get_first_non_fixture_func(holder, ("setup_method",))
        teardown = _get_first_non_fixture_func(holder, ("teardown_method",))
        scope = "function"
        arg_of = lambda request: _safe_getattr(request, "function", None)  # noqa: E731
    if setup is None and teardown is None:
        return []

    is_method = kind == "method"

    def xunit_fixture(request: object) -> Iterator[None]:
        instance = _safe_getattr(request, "instance", None)
        if kind == "function" and instance is not None:
            # Bound to an instance: `setup_method` owns this one (pytest l. 607-612).
            yield
            return
        arg = arg_of(request)
        if setup is not None:
            # A method hook is re-read off the *instance* so it binds to this test's object,
            # which is what `getattr(instance, setup_name)` does in pytest (l. 825).
            bound = _safe_getattr(instance, setup.__name__, setup) if is_method else setup
            _call_with_optional_argument(cast("Callable[..., object]", bound), arg)
        yield
        if teardown is not None:
            bound = _safe_getattr(instance, teardown.__name__, teardown) if is_method else teardown
            _call_with_optional_argument(cast("Callable[..., object]", bound), arg)

    label = _safe_getattr(holder, "__qualname__", None) or _safe_getattr(holder, "__name__", kind)
    return [
        FixtureDef(
            # pytest's own "use a unique name to speed up lookup" naming, so two classes in
            # one module cannot collide and neither can shadow a user fixture.
            name=f"_xunit_setup_{kind}_fixture_{label}",
            func=xunit_fixture,
            scope=scope,
            params=None,
            autouse=True,
            baseid=baseid,
            argnames=("request",),
            needs_instance=False,
        )
    ]


#: A name's definitions, closest last. Never empty: an unknown name is ``None`` instead.
type FixtureDefs = tuple[FixtureDef, *tuple[FixtureDef, ...]]


class FixtureRegistry:
    """The fixtures visible to one file: builtins, its conftest chain, its own module.

    Port of `_pytest/fixtures.py::FixtureManager`'s ``_arg2fixturedefs`` /
    ``_nodeid_autousenames`` pair, with one deliberate simplification: pytest stores every
    fixture in the session and filters per node with ``_matchfactories`` (l. 1872-1878,
    "``fixturedef.baseid in parentnodeids``"), because one session holds every file's
    fixtures at once.  A worker builds a registry *per file*, from exactly that file's
    ancestry, so every entry is applicable by construction and the filter is a no-op.
    ``baseid`` is still recorded — it is what a future session-wide registry would filter
    on, and it is the only thing that says where a fixture came from.

    Per file is the **container**, not the contents.  :func:`conftest_registry` builds a fresh
    registry for each file but fills it with :class:`FixtureDef` objects cached per worker
    (:func:`_builtin_registry`, :func:`conftest_fixturedefs`), so two files under one conftest
    hold the *same* objects — which is what gives session scope a worker lifetime rather than a
    file one, since :attr:`FixtureRunner._cache` keys on those objects.  The fresh container is
    what keeps the sharing one-way: a file's own module- and class-level fixtures land on it and
    reach nothing else.

    Registration order is furthest-to-nearest (builtins, rootdir conftest, ..., nearest
    conftest, module, class), which is what makes ``defs[-1]`` the *nearest* definition —
    pytest's own convention: "``fixturedefs`` is sorted from furthest to closest, so use
    negative indexing to go in reverse" (`_get_active_fixturedef` l. 601-603).
    """

    def __init__(self) -> None:
        super().__init__()
        self._name2defs: dict[str, list[FixtureDef]] = {}
        self._autouse: list[str] = []

    def register(self, fixturedef: FixtureDef) -> None:
        """Port of `_pytest/fixtures.py::FixtureManager._register_fixture` (l. 1758-1769).

        pytest's ``has_location`` split (locationless plugin fixtures inserted *before*
        conftest fixtures) does not apply: every fixture this worker registers has a
        location, and the builtins are registered first anyway, which is the position
        that split exists to produce.
        """
        self._name2defs.setdefault(fixturedef.name, []).append(fixturedef)
        if fixturedef.autouse and fixturedef.name not in self._autouse:
            self._autouse.append(fixturedef.name)

    @property
    def autouse_names(self) -> tuple[str, ...]:
        """Autouse fixture names, outermost registration first.

        Matches `_getautousenames` (l. 1606-1611), which walks ``node.listchain()`` —
        session, package, module, class — and yields each level's names in turn, then
        ``deduplicate_names`` (l. 1494-1497) keeps the first sighting.  Registering in
        chain order and skipping repeats gives the identical tuple.
        """
        return tuple(self._autouse)

    def getfixturedefs(self, name: str) -> FixtureDefs | None:
        """Port of `getfixturedefs` (l. 1852-1870): ``None`` when the name is unknown."""
        defs = self._name2defs.get(name, ())
        return cast(FixtureDefs, tuple(defs)) if defs else None

    def names(self) -> tuple[str, ...]:
        """Every registered fixture name — the "available fixtures" line of an error."""
        return tuple(self._name2defs)

    def child(self) -> FixtureRegistry:
        """A copy that further registrations do not leak back into.

        Used for class bodies: pytest registers a class's fixtures at the class nodeid
        (`_pytest/python.py::Class.collect` l. 772,
        ``parsefactories(self.newinstance(), self.nodeid)``), so they are invisible to the
        module-level tests that were collected before the class.
        """
        clone = FixtureRegistry()
        clone._name2defs = {name: list(defs) for name, defs in self._name2defs.items()}
        clone._autouse = list(self._autouse)
        return clone

    def parse_factories(self, holder: object, baseid: str, owner: type | None = None) -> None:
        """Port of `_pytest/fixtures.py::FixtureManager.parsefactories` (l. 1786-1850).

        ``dir(holder)`` is pytest's own traversal, and it is **sorted** — so two autouse
        fixtures in one conftest run in alphabetical order, not definition order.  Probed:
        that is real pytest behaviour, not an artefact.

        Two rustest-specific substitutions, both from ``decorators.py::fixture``:
        pytest's ``type(obj_ub) is FixtureFunctionDefinition`` test becomes the
        ``__rustest_fixture__`` marker, and ``marker.name or name`` becomes
        ``__rustest_fixture_name__ or name``.  The rest — scope, params, ids, autouse —
        maps attribute for attribute, including through the compat shim, which forwards
        ``pytest.fixture`` straight into ``rustest.fixture`` (``compat/pytest.py`` l. 586-642).

        A fixture *imported* into a module is registered at the module's baseid, exactly as
        under pytest: ``dir()`` does not distinguish defined from imported names.

        The parse itself is :func:`parse_fixturedefs`, which returns the objects instead of
        registering them, so a caller that wants to **reuse** them — :func:`conftest_fixturedefs`,
        which is the whole of the session-scope fix — is running the same parse rather than a
        second one free to drift from this.
        """
        for fixturedef in parse_fixturedefs(holder, baseid, owner):
            self.register(fixturedef)


def parse_fixturedefs(holder: object, baseid: str, owner: type | None = None) -> list[FixtureDef]:
    """The fixtures *holder* declares, in ``dir()`` order — the parse half of
    :meth:`FixtureRegistry.parse_factories`.

    Split out from the registration half so the result can be **cached and re-registered**:
    :attr:`FixtureRunner._cache` keys on ``FixtureDef`` identity, so re-parsing a conftest for
    the next file would mint a new key for the same fixture and lose its cached value.  See
    :func:`conftest_fixturedefs`.
    """
    fixturedefs: list[FixtureDef] = []
    for name in dir(holder):
        obj = _safe_getattr(holder, name, None)
        if not _has_fixture_marker(obj):
            continue
        declared = _safe_getattr(obj, "__rustest_fixture_name__", None)
        fixture_name = declared if isinstance(declared, str) and declared else name
        scope = _safe_getattr(obj, "__rustest_fixture_scope__", "function")
        if not isinstance(scope, str) or scope not in _SCOPE_INDEX:
            raise CollectionRefusal(
                f"fixture {fixture_name!r} has an unknown scope {scope!r}; "
                + f"expected one of {', '.join(SCOPE_NAMES)}"
            )
        fixturedefs.append(
            FixtureDef(
                name=fixture_name,
                func=cast(Callable[..., object], obj),
                scope=scope,
                params=_fixture_param_cases(obj, fixture_name),
                autouse=_safe_getattr(obj, "__rustest_fixture_autouse__", False) is True,
                baseid=baseid,
                argnames=tuple(_requested_argnames(obj, name, owner)),
                needs_instance=owner is not None
                and inspect.isfunction(inspect.getattr_static(owner, name, None)),
            )
        )
    return fixturedefs


@dataclass(frozen=True)
class FixtureClosure:
    """The result of `getfixtureclosure`: every name a test transitively needs.

    ``names`` is scope-sorted (widest first), which is both pytest's instantiation order
    and — because ``pytest_generate_tests`` walks it in order — the order the parametrized
    fixtures' id components appear in a nodeid.
    """

    names: tuple[str, ...]
    arg2defs: Mapping[str, FixtureDefs]
    registry: FixtureRegistry


def usefixtures_names(marks: Sequence[MarkSpec]) -> list[str]:
    """The names every ``usefixtures`` mark on a test contributes, closest-first.

    Port of `_pytest/fixtures.py::FixtureManager._getusefixturesnames` (l. 1613-1626):
    ``for marker_node, mark in node.iter_markers_with_node(name="usefixtures"): yield from
    mark.args``.  *marks* arrives in ``iter_markers`` order already (:func:`_mark_specs`
    emits function, then the class chain, then module), so the ordering is inherited rather
    than re-derived.

    **Divergence, deliberate:** pytest additionally *warns* for a bare ``@usefixtures``
    (``usefixtures() in <nodeid> without arguments has no effect``).  The protocol has no
    warnings channel, so an argument-less mark contributes nothing and says nothing — the
    same observable effect on the run, one fewer line of output.  Recorded in the module
    docstring's scope-limit list.
    """
    return [str(arg) for mark in marks if mark.name == "usefixtures" for arg in mark.args]


def build_closure(
    registry: FixtureRegistry,
    argnames: Sequence[str],
    ignore_args: AbstractSet[str] = frozenset(),
    usefixtures: Sequence[str] = (),
) -> FixtureClosure:
    """Port of `_pytest/fixtures.py::FixtureManager.getfixtureclosure` (l. 1624-1664).

    The initial set is ``deduplicate_names(autousenames, usefixturesnames, argnames)``
    (`getfixtureinfo` l. 1568-1570) — **autouse first**, which is why an autouse
    parametrized fixture contributes the *leftmost* id component even for a test that
    never mentions it (probed: ``test_auto_only[1]``/``[2]``) — then ``usefixtures``, then
    the requested names.  The middle slot is load-bearing for ids in exactly the same way:
    a parametrized fixture pulled in by ``usefixtures`` contributes its id component ahead
    of one the signature asks for.

    The fixpoint loop is pytest's verbatim, including iterating the list *while appending
    to it* — that is load-bearing, since a dependency discovered mid-pass must be resolved
    in the same pass to keep the append order (and therefore the id-component order)
    identical to pytest's.

    ``ignore_args`` are the names the test parametrizes directly
    (`_get_direct_parametrize_args`): they stay in the closure but are never resolved, so
    a fixture of the same name is shadowed rather than double-parametrized.

    The final ``sort(key=sort_by_scope, reverse=True)`` is a **stable** sort in both
    languages, so same-scope names keep their discovery order; a name with no fixturedef
    sorts as ``Function`` (pytest's ``except KeyError`` branch).
    """
    closure = list(dict.fromkeys([*registry.autouse_names, *usefixtures, *argnames]))
    arg2defs: dict[str, FixtureDefs] = {}
    lastlen = -1
    while lastlen != len(closure):
        lastlen = len(closure)
        for argname in closure:  # noqa: B020 - appends during iteration are pytest's algorithm
            if argname in ignore_args or argname in arg2defs:
                continue
            defs = registry.getfixturedefs(argname)
            if defs:
                arg2defs[argname] = defs
                for arg in defs[-1].argnames:
                    if arg not in closure:
                        closure.append(arg)

    def sort_by_scope(argname: str) -> int:
        defs = arg2defs.get(argname)
        return _SCOPE_INDEX[defs[-1].scope] if defs else 0

    closure.sort(key=sort_by_scope, reverse=True)
    return FixtureClosure(tuple(closure), arg2defs, registry)


def fixture_param_dimensions(
    closure: FixtureClosure,
    direct_argnames: AbstractSet[str],
) -> list[tuple[str, tuple[tuple[str, object, tuple[MarkSpec, ...]], ...]]]:
    """Which closure fixtures parametrize the test, in pytest's order.

    Port of `_pytest/fixtures.py::FixtureManager.pytest_generate_tests` (l. 1666-1710):
    walk ``metafunc.fixturenames`` (= :attr:`FixtureClosure.names`); skip a name the test
    parametrizes itself ("If the test itself parametrizes using this argname, give it
    precedence"); otherwise walk the fixturedefs **from nearest to furthest**
    (``for fixturedef in reversed(fixture_defs)``) and take the first parametrized one,
    stopping early at an override that does not request its own super fixture (pytest
    #1953 — "if the fixture overrides another fixture, while requesting the super fixture,
    keep going in case the super fixture is parametrized").

    The returned order is the order the id components appear in the nodeid, because
    ``metafunc.parametrize`` appends to ``CallSpec2._idlist`` in call order.  Probed
    against pytest 8.4.2 for every ordering that matters — two fixtures
    (``test_two_fixtures[1-a]``, signature order irrelevant), scope sorting
    (``test_scope_order[m1-1-f1]``: module fixture first), autouse (leftmost), and a
    fixture-plus-``@parametrize`` mix (``test_mixed[1-7]``: **fixture components precede
    direct ones**, because pluggy calls the last-registered ``pytest_generate_tests``
    first and ``FixtureManager`` is registered after the ``python`` plugin).
    """
    dimensions: list[tuple[str, tuple[tuple[str, object, tuple[MarkSpec, ...]], ...]]] = []
    for argname in closure.names:
        if argname in direct_argnames:
            continue
        fixturedef = _parametrized_def(closure, argname)
        if fixturedef is not None and fixturedef.params is not None:
            dimensions.append((argname, fixturedef.params))
    return dimensions


def _parametrized_def(closure: FixtureClosure, argname: str) -> FixtureDef | None:
    """The definition of *argname* whose ``params=`` parametrize the test, nearest first (see
    :func:`fixture_param_dimensions`); not always the nearest one, whose scope may differ."""
    for fixturedef in reversed(closure.arg2defs.get(argname, ())):
        if fixturedef.params is not None:
            return fixturedef
        if argname not in fixturedef.argnames:
            break
    return None


@dataclass(frozen=True)
class ExecutionPlan:
    """Everything the execute half needs to run one collected test.

    Worker-local and never serialised: the manifest carries ids, this carries the live
    objects behind one id.  Built during collection because the closure has to be resolved
    then anyway (it is what expands parametrized fixtures into separate ids), and
    recomputing it at execute time could only drift.
    """

    id: str
    path: Path
    module: types.ModuleType
    parts: tuple[str, ...]
    func: types.FunctionType | None
    owner: type | None
    closure: FixtureClosure
    fixture_params: Mapping[str, object]
    direct_params: Mapping[str, object]
    argnames: tuple[str, ...]
    marks: tuple[MarkSpec, ...]
    unittest_case: type | None = None
    unittest_method: str | None = None
    #: The enclosing documentation code block's segment, or ``None`` for an ordinary
    #: `.py` test. Carried for parity with the wire entry's id/qualname; deliberately
    #: excluded from :attr:`class_name` below, for the same reason `_build_entry` excludes
    #: it from the wire ``class_name``.
    block_segment: str | None = None
    #: What a ``pytest_collection_modifyitems`` hook is shown (``_hookwire.build_record``): the
    #: marks in pytest's ``iter_markers`` order *minus* the ``parametrize`` marks, how many of
    #: them are the item's own (``None``: unknown), and whether the test is parametrized.
    #: ``record_kind`` is ``"function"``, ``"unittest"`` or ``"markdown"`` (not modelled).
    record_marks: tuple[MarkSpec, ...] = ()
    record_own: int | None = None
    record_kind: str = "function"
    parametrized: bool = False
    #: How many of :attr:`marks` are the item's own (the function's, then the callspec's):
    #: where ``add_marker`` inserts.
    func_mark_count: int = 0
    has_function_marks: bool = False
    #: The parameters this test draws for fixtures wider than ``function``, as ``(scope,
    #: fixture name, position)``: what :func:`_reorder_entries` groups by.
    high_scope_params: tuple[tuple[str, str, int], ...] = ()
    #: Which of the file's tests with this same :attr:`id` it is (:func:`_number_repeated_ids`).
    nth: int = 0

    @property
    def key(self) -> str:
        """What this worker finds the plan by: :func:`_plan_key`."""
        return _plan_key(self.id, self.nth)

    @property
    def class_name(self) -> str | None:
        """The class chain this test belongs to, or ``None`` at module level.

        Identical to ``CollectedTest.class_name`` on the wire.  It is what marks a
        **class-scope boundary**: :meth:`FixtureRunner.note_test_boundary` compares it
        against the previous test's and tears class scope down when it changes.
        """
        return ".".join(self.parts[:-1]) if len(self.parts) > 1 else None


#: The attribute names a real pytest ``Function`` item has (its class's and its instance's,
#: a parametrized one's ``callspec`` included), pinned against pytest 8.4.2 by
#: ``python/tests/test_run_hooks.py``.  Inside a hook, reading one of these that the item here
#: lacks is a hand-off; any other missing name is pytest's own ``AttributeError``.
PYTEST_FUNCTION_NAMES: Final = frozenset(
    {
        "_ALLOW_MARKERS", "_abc_impl", "_check_item_and_collector_diamond_inheritance",
        "_fixtureinfo", "_getinstance", "_getobj", "_initrequest", "_instance", "_nodeid",
        "_obj", "_pyfuncitem", "_pytest_diamond_inheritance_warning_shown", "_report_sections",
        "_repr_failure_py", "_request", "_store", "_traceback_filter", "add_marker",
        "add_report_section", "addfinalizer", "callspec", "cls", "config",
        "extra_keyword_matches", "fixturenames", "from_parent", "fspath", "funcargs",
        "function", "get_closest_marker", "getmodpath", "getparent", "ihook", "instance",
        "iter_markers", "iter_markers_with_node", "iter_parents", "keywords", "listchain",
        "listextrakeywords", "listnames", "location", "module", "name", "nextitem", "nodeid",
        "obj", "originalname", "own_markers", "parent", "path", "reportinfo", "repr_failure",
        "runtest", "session", "setup", "stash", "teardown", "user_properties", "warn",
    }
)  # fmt: skip

#: The same for pytest's ``FixtureDef``.
PYTEST_FIXTUREDEF_NAMES: Final = frozenset(
    {
        "_autouse", "_finalizers", "_scope", "addfinalizer", "argname", "argnames", "baseid",
        "cache_key", "cached_result", "execute", "finish", "func", "has_location", "ids",
        "params", "scope",
    }
)  # fmt: skip

_UNBUILT: Final = object()


class _Keywords(dict[str, object]):
    """``item.keywords`` as rustest answers it: a snapshot, so a write would be lost -- it is
    refused instead (a hand-off inside the hook runtime, a ``TypeError`` without one)."""

    @override
    def __setitem__(self, key: str, value: object) -> None:
        _refuse_keywords_write(key)

    @override
    def __delitem__(self, key: str) -> None:
        _refuse_keywords_write(key)


def _refuse_keywords_write(key: str) -> NoReturn:
    if _hookwire_mod is not None:
        _hookwire_mod.violate(f"writes item.keywords[{key!r}]")
    raise TypeError(f"rustest does not support writing item.keywords[{key!r}]")


def _config_for_now() -> _builtins.Config:
    """``config`` as the code reading it should see it: the hook runtime's while a user's hook
    implementation runs, the worker's own everywhere else.

    Typed as the worker's :class:`~rustest._builtins.Config` either way: the hook runtime's
    answers the same reads (and the plugin-system ones, which that class's ``__getattr__``
    types ``Any``), and one name is what a user annotates with."""
    if _hookwire_mod is not None and _hookwire_mod.hook_active():
        hooks = _hookwire_mod.hook_runner()
        if hooks is not None:
            return cast(_builtins.Config, hooks.config)
    return _builtins.current_config()


def _item_bases() -> tuple[type, ...]:
    """The classes ``pytest.Function`` / ``Item`` / ``Node`` (and ``_pytest.nodes.Item``)
    resolve to under rustest, so ``isinstance(item, pytest.Item)`` holds in a hook."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # `_pytest_stub` warns that it is private API
        from rustest._pytest_stub import nodes as _stub_nodes
        from rustest.compat import pytest as _compat

    return (
        *(cast(type, getattr(_compat, name)) for name in ("Function", "Item", "Node")),
        _stub_nodes.Item,
    )


class _ItemNode(*_item_bases()):  # ty: ignore[unsupported-base] - runtime stubs
    """The collection-tree node ``request.node`` returns — pytest's ``Function`` item.

    the engine has no collection tree (the manifest replaced it), so this is a **façade** over the
    :class:`ExecutionPlan` carrying the attributes real conftests actually read.  It exists
    because "no tree" is an implementation choice and ``request.node.name`` is a public
    pytest API: rustest's own ``tests/test_conftest_nested`` uses it in an autouse fixture,
    and 21 of its tests were erroring on ``'SubRequest' object has no attribute 'node'``.

    What is *not* here is as deliberate as what is: no ``session``, no
    ``parent``, no ``listchain`` — each would need a tree, and returning a stub that answers
    plausibly would be worse than an ``AttributeError`` that names the missing feature.

    ``own_markers`` is a live list, which is what makes :meth:`add_marker` observable to
    ``get_closest_marker``.  Marks added at *run* time do not retroactively change the
    outcome, because pytest evaluates ``skip``/``xfail`` in ``pytest_runtest_setup``
    (`_pytest/skipping.py`, ``tryfirst``) — before fixtures, let alone before the body.  A
    ``request.applymarker(pytest.mark.skipif(...))`` from a test body is therefore
    bookkeeping under pytest too, which is exactly what the self-suite asserts.
    """

    # Declared at class level: the bases are runtime-built stubs, so without these the type
    # checker resolves every attribute through an unknown base.
    _plan: ExecutionPlan
    name: Final[str]
    nodeid: Final[str]
    path: Final[Path]
    cls: Final[type | None]
    module: Final[types.ModuleType]
    _instance: object
    own_markers: list[MarkSpec]
    funcargs: dict[str, object] | None

    def __init__(self, plan: ExecutionPlan, instance: object | None) -> None:
        super().__init__()
        self._plan = plan
        #: pytest's ``Item.name`` is the last ``::`` segment, parametrization included
        #: (``test_add[1-2]``); ``nodeid`` is the whole thing.
        self.name = plan.id.rsplit("::", 1)[-1]
        self.nodeid = plan.id
        self.path = plan.path
        self.cls = plan.owner
        self.module = plan.module
        self._instance = instance if instance is not None else _UNBUILT
        self.own_markers = list(plan.marks)
        #: pytest's ``Function.funcargs``: the closure's values as they are set up (the very
        #: dict :meth:`FixtureRunner.setup` fills), ``None`` once torn down.
        self.funcargs = {}

    @functools.cached_property
    def stash(self) -> Stash:
        """pytest's ``Node.stash``."""
        return Stash()

    @functools.cached_property
    def user_properties(self) -> list[tuple[str, object]]:
        """pytest's ``Item.user_properties``."""
        return []

    @property
    def instance(self) -> object | None:
        """`Function.instance`: built on first use, as pytest's ``_getinstance`` does, so a hook
        that runs before setup sees the same object the test and its fixtures will."""
        if self._instance is _UNBUILT:
            self._instance = FixtureRunner.build_instance(self._plan)
        return self._instance

    @instance.setter
    def instance(self, value: object | None) -> None:
        self._instance = value

    @property
    def obj(self) -> object:
        """`PyobjMixin.obj`: the test function (a ``TestCase`` method bound to its instance)."""
        return self.function

    @property
    def function(self) -> object:
        """pytest's ``Function.function`` is ``self.obj``, which for a ``TestCaseFunction``
        is the **bound method on the instance** (`_pytest/python.py::PyobjMixin.obj` ->
        ``getattr(self.instance, self.name)``), not a plain function. A ``TestCase`` plan
        carries no ``func``, so it is read off the instance here -- which is what makes
        ``setup_method(self, request.function)`` receive a method rather than ``None``."""
        plan = self._plan
        if plan.unittest_case is not None and plan.unittest_method is not None:
            return _safe_getattr(self.instance, plan.unittest_method, None)
        return plan.func

    @functools.cached_property
    def location(self) -> tuple[str, int, str]:
        """`Item.location`: the rootdir-relative path (``bestrelpath``, so ``os.sep``), the
        0-based line of the ``def`` (`compat.getfslineno`, decorators included) and the dotted
        name below the module (`PyobjMixin.getmodpath`)."""
        plan = self._plan
        rootdir = _state.rootdir if _state is not None else Path.cwd()
        try:
            relative = os.path.relpath(plan.path, rootdir)
        except ValueError:  # another drive
            relative = str(plan.path)
        func = self.function if plan.unittest_case is not None else plan.func
        try:
            func = inspect.unwrap(cast("Callable[..., object]", func))
        except (TypeError, ValueError):
            pass
        code = _safe_getattr(func, "__code__", None)
        lineno = code.co_firstlineno - 1 if isinstance(code, types.CodeType) else -1
        return relative, lineno, ".".join((*plan.parts[:-1], self.name))

    @property
    def fixturenames(self) -> list[str]:
        """`Function.fixturenames`: the closure, in setup order."""
        return list(self._plan.closure.names)

    def __getattr__(self, name: str) -> NoReturn:
        # Inside a hook, a name pytest's `Function` has and this one lacks is a reason to hand
        # off (a hook may `getattr(item, "callspec", None)` and draw the wrong conclusion).  A
        # name pytest's item does not have either is the plain AttributeError pytest raises,
        # so `hasattr(item, "rep_call")` stays native.
        if (
            name in PYTEST_FUNCTION_NAMES
            and _hookwire_mod is not None
            and _hookwire_mod.hook_active()
        ):
            _hookwire_mod.violate(f"uses item.{name}")
        raise AttributeError(f"'Function' object has no attribute {name!r}")

    @override
    def __repr__(self) -> str:
        return f"<Function {self.name}>"

    @property
    def originalname(self) -> str:
        """`_pytest/python.py::Function.originalname` — the name without the ``[params]``."""
        return self._plan.parts[-1] if self._plan.parts else self.name

    @property
    def keywords(self) -> Mapping[str, object]:
        """A read-only stand-in for pytest's ``Node.keywords`` chain-map.

        Real ``keywords`` is a `NodeKeywords` that also carries the node's name and every
        parent's; this carries the mark names, the node name and
        the names of the enclosing class and module, which is what completes the answer for
        the check people actually write, ``"slow" in item.keywords``, when the mark is on the
        class.  Marks already arrive with the class and module chain folded in
        (:func:`_mark_specs`), so this only adds the *node names* pytest's chain-map carries.

        Probed against pytest 8.4.2 for a ``@pytest.mark.slow class TestGroup`` in
        ``test_kw.py``: pytest answers ``['', 'kw', 'TestGroup', 'slow', 'test_inside',
        'test_kw.py']``.  The two this does not carry are the **session**'s name (``""``) and
        the **directory** node's (``'kw'``), because both are tree nodes and there is no tree
        — and neither is a name anything keys on: `-k` matches against these, and matching a
        rootdir's own basename would select every test in the run.
        """
        names: dict[str, object] = {mark.name: True for mark in self.own_markers}
        names[self.name] = True
        if self._plan.class_name is not None:
            for part in self._plan.class_name.split("."):
                names[part] = True
        names[self.path.name] = True
        return _Keywords(names)

    @property
    def config(self) -> object:
        """`Node.config` — the same object ``request.config`` and ``pytestconfig`` answer, and
        inside a hook the hook's own ``config`` (pytest's ``item.config is config``), with the
        hook runtime's surface and its violations."""
        return _config_for_now()

    def add_marker(self, marker: object, append: bool = True) -> None:
        """Port of `_pytest/nodes.py::Node.add_marker` (l. 265-287).

        ``append=False`` prepends, which is how pytest lets a late marker win
        ``get_closest_marker``.  A raw string is accepted for the same reason pytest accepts
        one (``item.add_marker("slow")``).
        """
        spec = (
            MarkSpec(name=marker)
            if isinstance(marker, str)
            else _spec_from_pytestmark(marker, self._plan.func)
        )
        if append:
            self.own_markers.append(spec)
        else:
            self.own_markers.insert(0, spec)

    @property
    def fspath(self) -> object:
        """`_pytest/legacypath.py::Node_fspath`: the path as a ``py.path.local``.

        A property, so ``py`` is imported only by a suite that reads it.
        """
        return _builtins.legacy_path(self.path)

    def iter_markers(self, name: str | None = None) -> Iterator[MarkSpec]:
        """Port of `Node.iter_markers` — closest first, which is the order
        :func:`_mark_specs` already emits (function, class chain, module)."""
        for mark in self.own_markers:
            if name is None or mark.name == name:
                yield mark

    def get_closest_marker(self, name: str, default: MarkSpec | None = None) -> MarkSpec | None:
        """Port of `Node.get_closest_marker` — the first match in ``iter_markers`` order."""
        return next(self.iter_markers(name), default)


class SubRequest:
    """The ``request`` object a fixture (or a test) receives.

    **Named without the underscore on purpose.** The class name reaches users through
    ``AttributeError``/``TypeError`` messages -- ``'SubRequest' object has no attribute
    'node'`` -- and pytest's own class is `_pytest/fixtures.py::SubRequest` (l. 727). A
    reader who searches the message should land on pytest's documentation for the same
    object, not on a name that exists nowhere else.

    pytest special-cases ``request`` in `_get_active_fixturedef` (l. 566-570): it is never
    a registered fixture, it is a ``PseudoFixtureDef`` synthesised per requester.  Same
    here — which is why ``request`` appearing in a closure never raises "not found".

    Deliberately smaller than pytest's ``SubRequest``: ``param``, ``scope``,
    ``fixturename``, ``addfinalizer``, ``getfixturevalue``, ``node``, ``applymarker``,
    ``instance``, ``cls``, ``function``, ``module``, ``path``, ``keywords`` and ``config``
    are what fixtures actually use; ``session`` needs a collection tree the worker does not
    build.  ``param`` is *absent* (not ``None``) on an unparametrized fixture, so
    ``request.param`` raises ``AttributeError`` exactly as under pytest.

    ``config`` is a **subset** and loud past its edge — see
    :class:`rustest._builtins.Config`.  It answers ``rootpath``, ``inipath``,
    ``invocation_params.dir``, ``cache`` and ``getini`` for the six ini values ``init``
    carries; ``getoption`` without a default raises pytest's own ``no option named`` error,
    because the worker wire carries no command-line options and a fabricated answer would let a
    suite report on a mode it never ran in.
    """

    #: The current parameter of a parametrized fixture (``@fixture(params=...)`` or an
    #: ``indirect`` parametrize). Declared, not assigned: it is *absent* on an unparametrized
    #: fixture, so reading it raises ``AttributeError`` as pytest's does. ``Any``, as pytest
    #: types it, because the value is whatever the fixture was parametrized with.
    param: Any

    def __init__(
        self,
        runner: FixtureRunner,
        closure: FixtureClosure,
        params: Mapping[str, object],
        fixturename: str | None,
        scope: str,
        chain: tuple[FixtureDef, ...],
    ) -> None:
        super().__init__()
        self._runner = runner
        self._closure = closure
        self._params = params
        self._chain = chain
        # Captured now rather than read from the runner on access: a finalizer runs during
        # some *later* test's boundary drain, and a `request.node` that answered with
        # whatever test is current then would misattribute the teardown it belongs to.
        self._node = runner.current_node
        self.fixturename: Final = fixturename
        #: The **declared** scope of the fixture holding this request — ``"session"`` stays
        #: ``"session"`` even though the runner caches it in the worker-lifetime bucket.
        #: `SubRequest._scope` is the declared scope, it is what ``ScopeMismatch`` reports,
        #: and a fixture reading ``request.scope`` must see what it wrote.
        self.scope: Final = scope
        if fixturename is not None and fixturename in params:
            self.param = params[fixturename]

    def addfinalizer(self, finalizer: Callable[[], object]) -> None:
        """Port of `SubRequest.addfinalizer` (l. 722-724).

        pytest keeps a fixture's finalizers on that fixture's own ``FixtureDef`` and drains
        them LIFO in ``finish`` (l. 1055-1061), so they belong to the *fixture*, not to the
        scope: a fixture finalised early — by a parametrization change — takes its
        finalizers with it.  :meth:`FixtureRunner.add_finalizer` attaches to the fixture
        currently being set up for exactly that reason; only a ``request`` held by the test
        itself falls back to the function bucket, which is pytest's ``TopRequest`` behaviour
        (its finalizers live on the item).
        """
        self._runner.add_finalizer(finalizer)

    def getfixturevalue(self, argname: str) -> Any:
        """Port of `FixtureRequest.getfixturevalue` (l. 527-534): resolve a name on demand.

        Routed through the same `_get_active_fixturedef` path a declared dependency takes —
        which is pytest's structure exactly (``getfixturevalue`` *is* a thin wrapper over
        it) — so a dynamic request is scope-checked too.  Names outside the static closure
        fall back to the registry, mirroring pytest's
        ``getfixturedefs(argname, self._pyfuncitem)`` branch (l. 583-587).
        """
        value, _fixturedef = self._runner._resolve_active(
            argname, self._closure, self._params, self._chain, self.scope
        )
        return value

    @property
    def node(self) -> _ItemNode:
        """The collection node for the test being set up — see :class:`_ItemNode`.

        pytest's ``SubRequest.node`` returns the node for the *request's own scope* (l. 758-778):
        a module-scoped fixture's request answers with the ``Module``.  There is only one
        node kind here, so every scope answers with the item; a session-scoped fixture asking
        ``request.node.name`` therefore gets the name of whichever test happened to trigger
        its setup, which is the same value pytest's ``TopRequest`` would give a
        function-scoped fixture and is *not* what pytest gives a session-scoped one.
        Recorded rather than papered over: the alternative is a tree.
        """
        if self.scope != "function" and _hookwire_mod is not None and _hookwire_mod.hook_active():
            _hookwire_mod.violate(
                f"reads request.node of a {self.scope}-scoped fixture, which pytest answers with"
                + " a collection node rustest does not build"
            )
        node = self._node
        if node is None:
            raise AttributeError(
                "request.node is only available while a test is being set up or run"
            )
        return node

    @property
    def fixturenames(self) -> list[str]:
        """`FixtureRequest.fixturenames`: the test's closure, in setup order.

        ponytail: pytest appends names resolved dynamically by ``getfixturevalue``; this
        lists the static closure only. Track the dynamic ones if a suite reads them here.
        """
        return list(self._closure.names)

    @property
    def instance(self) -> object | None:
        """The test-class instance, or ``None`` at module level (`FixtureRequest.instance`)."""
        return self._runner.instance

    @property
    def cls(self) -> type | None:
        return self.node.cls

    @property
    def function(self) -> object:
        return self.node.function

    @property
    def module(self) -> types.ModuleType:
        return self.node.module

    @property
    def path(self) -> Path:
        """`FixtureRequest.path`: absent from a session-scoped fixture's request, as in pytest."""
        if self.scope not in ("function", "class", "module", "package"):
            raise AttributeError(f"path not available in {self.scope}-scoped context")
        return self.node.path

    @property
    def fspath(self) -> object:
        """`_pytest/legacypath.py::FixtureRequest_fspath`: ``legacy_path(self.path)``."""
        return _builtins.legacy_path(self.path)

    @property
    def keywords(self) -> Mapping[str, object]:
        """`FixtureRequest.keywords` (l. 208-211): ``self.node.keywords``."""
        return self.node.keywords

    @property
    def config(self) -> _builtins.Config:
        """`FixtureRequest.config` — see :class:`rustest._builtins.Config` for the subset (inside
        a hook, the hook's ``config``).

        Unlike :attr:`node` this does **not** need a live test: it is whole-run state, so a
        session fixture built before any test can read it.
        """
        return _config_for_now()

    def applymarker(self, marker: object) -> None:
        """Port of `FixtureRequest.applymarker` (l. 449-458): ``self.node.add_marker(marker)``.

        pytest's own docstring is the whole semantics — "Apply a marker to a single test
        function invocation" — and the timing caveat lives in :class:`_ItemNode`: marks
        applied from a fixture or a body are recorded, not retroactively evaluated, because
        `skipping.py::pytest_runtest_setup` has already run.
        """
        self.node.add_marker(marker)


def _direct_param_value(request: SubRequest) -> object:
    """`_pytest/python.py::get_direct_param_fixture_func`."""
    return getattr(request, "param")


def _fixturedef_base() -> type:
    from rustest.compat import pytest as _compat

    return cast(type, getattr(_compat, "FixtureDef"))


class _FixtureDefView(_fixturedef_base()):  # ty: ignore[unsupported-base] - runtime stub
    """``fixturedef`` in ``pytest_fixture_setup``: what rustest's :class:`FixtureDef` can answer
    as pytest's does.  Anything else is a reason to hand off."""

    _def: FixtureDef  # class-level: the base is a runtime-built stub the checker cannot see

    def __init__(self, fixturedef: FixtureDef) -> None:
        super().__init__()
        self._def = fixturedef

    @property
    def argname(self) -> str:
        return self._def.name

    @property
    def scope(self) -> str:
        return self._def.scope

    @property
    def baseid(self) -> str:
        return self._def.baseid

    @property
    def func(self) -> Callable[..., object]:
        return self._def.func

    @property
    def argnames(self) -> tuple[str, ...]:
        return self._def.argnames

    @property
    def params(self) -> list[object] | None:
        params = self._def.params
        return None if params is None else [value for _id, value, _marks in params]

    @property
    def ids(self) -> list[str] | None:
        params = self._def.params
        return None if params is None else [id_ for id_, _value, _marks in params]

    def __getattr__(self, name: str) -> NoReturn:
        if name in PYTEST_FIXTUREDEF_NAMES and _hookwire_mod is not None:
            _hookwire_mod.violate(f"uses fixturedef.{name}")
        raise AttributeError(f"'FixtureDef' object has no attribute {name!r}")

    @override
    def __repr__(self) -> str:
        return f"<FixtureDef argname={self.argname!r} scope={self.scope!r} baseid={self.baseid!r}>"


@dataclass
class _Cached:
    """``FixtureDef.cached_result``: the value, or the exception the setup raised (with its
    traceback as first raised), for the cache key until the scope tears the fixture down."""

    value: object
    param_key: object
    finalizer: _Finalizer
    error: tuple[BaseException, types.TracebackType | None] | None = None


@dataclass
class _Finalizer:
    """One fixture's teardown list — a direct model of ``FixtureDef._finalizers``.

    Three kinds of entry land here, and the order they are appended in is the whole
    contract, because `FixtureDef.finish` drains it **LIFO**
    (l. 1055-1061, ``while self._finalizers: fin = self._finalizers.pop()``):

    1. whatever the fixture body registered through ``request.addfinalizer``;
    2. the post-yield teardown, appended by `call_fixture_func` *after* the body ran;
    3. one entry per **dependent** fixture, appended by `FixtureDef.execute`
       (l. 1115-1121) as each consumer is set up.

    Popping that stack therefore runs dependents first (newest), then this fixture's own
    post-yield half, then the body's finalizers in reverse — which is what makes tearing
    down a parametrized fixture tear its dependents down first (pytest #4871).
    """

    #: Draining is **destructive** — ``while calls: calls.pop()`` — which is both pytest's
    #: own loop and the entire reason a finalizer cannot run twice.  A fixture finished early
    #: by a parametrization change is still sitting on its scope bucket, and the bucket drain
    #: finds its list already empty.  No "already done" flag: a guard no test can kill is a
    #: guard that is not doing anything.
    fixturedef: FixtureDef | None
    calls: list[Callable[[], object]] = field(default_factory=list)


_NO_PARAM: Final = object()


class FixtureRunner:
    """Executes fixture setup and teardown for one worker process.

    Scope caching is keyed on the :class:`FixtureDef` object, as pytest keys on the
    ``FixtureDef`` instance itself (``fixturedef.cached_result``), so a fixture and the
    fixture it overrides cache independently.

    **Teardown is reverse setup order.**  pytest gets that from two stacks that both pop:
    ``FixtureDef.finish`` (l. 1053-1072, ``while self._finalizers: fin = self._finalizers.pop()``)
    and ``SetupState.teardown_exact``, which unwinds the node stack narrowest-first.  This
    keeps one finalizer stack per scope bucket, appended in setup order and drained in
    reverse, and :meth:`teardown` unwinds buckets narrowest-first — the same observable
    order without a collection tree.  A wider fixture can never depend on a narrower one
    (:class:`ScopeMismatch`), so a single stack per bucket is sufficient.

    Teardown exceptions are collected, not swallowed: one is re-raised, several become a
    ``BaseExceptionGroup``, mirroring ``FixtureDef.finish`` l. 1065-1072.  The cache entry
    is dropped either way ("Even if finalization fails, we invalidate the cached fixture
    value").
    """

    #: Set on an overlapped test's runner (:meth:`child`): the narrowest scope index that is
    #: *wide* for that test, so a cache miss at or above it raises :class:`_DynamicWide`.
    _wide_from: int | None = None

    def __init__(self, asyncio_config: AsyncioConfig = _DEFAULT_ASYNCIO) -> None:
        super().__init__()
        #: The three ``asyncio_*`` ini values.  Defaulted so a caller driving the runner
        #: directly (this module's own tests) need not thread config it is not testing.
        self.asyncio: Final = asyncio_config
        self._cache: dict[FixtureDef, _Cached] = {}
        self._finalizers: dict[str, list[_Finalizer]] = {name: [] for name in _BUCKET_ORDER}
        #: One entry per fixture body currently executing; ``addfinalizer`` targets the top.
        self._extras_stack: list[list[Callable[[], object]]] = []
        #: The ``anyio_backend`` value the fixture about to be called runs on, set by
        #: :meth:`_resolve_active` and taken by :meth:`_call`; ``_NO_PARAM`` for any other.
        self._anyio_pending: object = _NO_PARAM
        #: The class chain of the last test :meth:`note_test_boundary` saw, so a change of
        #: class can drain class scope.  ``None`` means "module level, or nothing yet".
        self._current_class: str | None = None
        #: The file of the last test :meth:`note_module_boundary` saw — the module-scope
        #: analogue of :attr:`_current_class`.  ``None`` means "nothing yet".
        self._current_module: Path | None = None
        #: The test-class instance the current test (and its class fixtures) is bound to.
        #: pytest builds one per ``Function`` and both the test method and any class-body
        #: fixture see the same object (`resolve_fixture_function` l. 1142-1164, which
        #: rebinds the fixture to ``request.instance``).  ``None`` for a module-level test.
        self.instance: object | None = None
        #: The node ``request.node`` answers with, rebuilt per test by :meth:`setup`.  It is
        #: state rather than an argument because a fixture reaches its request object several
        #: frames below the call that knows which test is running.
        self.current_node: _ItemNode | None = None
        #: One ``asyncio.Runner`` per **loop scope name**, created on first use by
        #: :meth:`loop_runner` and closed when that scope's teardown bucket drains.  This is
        #: pytest-asyncio's ``_{scope}_scoped_runner`` fixture family (plugin.py l. 799-835)
        #: without the fixture machinery — see the module-level note above
        #: :class:`AsyncioConfig` for why the keying is on the scope and not on the bucket.
        self._loops: dict[str, asyncio.Runner] = {}
        #: Loop scopes currently being *created*, so resolving a user ``event_loop_policy``
        #: fixture that is itself async cannot recurse into loop creation forever.
        self._loops_opening: set[str] = set()
        #: The closure and fixture params of the test being set up, so :meth:`loop_runner`
        #: can resolve an ``event_loop_policy`` override through the ordinary fixture path.
        #: ``None`` before the first :meth:`setup`, which is when a runner driven directly by
        #: a test of this module can still ask for a loop.
        self._active: tuple[FixtureClosure, Mapping[str, object]] | None = None
        #: Seconds spent setting up fixtures wider than the test since :func:`execute_test`
        #: last zeroed it: what a test's ``own_s`` leaves out.
        self.wide_s = 0.0

    # -- setup ------------------------------------------------------------

    def setup(self, plan: ExecutionPlan, node: _ItemNode | None = None) -> dict[str, object]:
        """Instantiate *plan*'s closure and return the test function's keyword arguments.

        Port of `_pytest/fixtures.py::FixtureRequest._fillfixtures` as reached from
        `_pytest/python.py::Function.setup` (l. 1673-1674): iterate the closure **in order**
        and resolve anything not already supplied.  Closure order is scope-sorted, so
        session/module fixtures are built before function ones and autouse before
        requested — and teardown therefore unwinds in exactly the reverse.

        Directly parametrized argnames are seeded from ``plan.direct_params`` rather than
        resolved, which is how pytest's pre-filled ``funcargs`` avoids looking up a
        fixture that does not exist for a ``@parametrize``d name.

        :meth:`note_test_boundary` is called first so a class-scope fixture cannot leak
        across a class boundary.  It is public as well, so a caller can drive the boundary
        explicitly, but calling it here means Task 3 cannot forget to.
        """
        self.note_test_boundary(plan.class_name)
        self._active = (plan.closure, plan.fixture_params)
        self._open_test_loop(plan)
        if node is None:
            self.instance = self.build_instance(plan)
            node = _ItemNode(plan, self.instance)
        else:
            self.instance = node.instance  # built now, unless a hook already asked for it
        self.current_node = node
        values: dict[str, object] = dict(plan.direct_params)
        # pytest's `item.funcargs` fills in as each fixture is set up: the same dict, live.
        node.funcargs = values
        # `indirect` names are deliberately absent from `direct_params`: they are ordinary
        # closure members whose fixture reads the parametrized value off `request.param`
        # (seeded into `plan.fixture_params` at collection), so the loop below resolves them
        # like any other fixture — scope-checked, cached per parameter, torn down in order.
        hooks = _hookwire_mod.hook_runner() if _hookwire_mod is not None else None
        hooked = hooks is not None and hooks.runs("pytest_fixture_setup")
        for name in plan.closure.names:
            if name in values:
                if hooked and name in plan.direct_params:
                    # pytest gives a directly parametrized name a pseudo `FixtureDef`
                    # (`get_direct_param_fixture_func`), set up through the same hook.
                    self._hooked_direct(cast("HookRunner", hooks), name, plan)
                continue
            # The test itself is the requester, so the requesting scope is ``function`` --
            # pytest's ``TopRequest._scope`` (l. 690-692).
            values[name] = self._resolve_active(
                name, plan.closure, plan.fixture_params, (), "function"
            )[0]
        return {name: values[name] for name in plan.argnames if name in values}

    @staticmethod
    def build_instance(plan: ExecutionPlan) -> object | None:
        """The object this test runs on, built once per test and shared with its fixtures.

        Port of `_pytest/python.py::Function.instance` (l. 1637-1646), which **caches**
        ``self._instance = self._getinstance()``, and of
        `_pytest/unittest.py::TestCaseFunction._getinstance` (l. 208-210), which is
        ``self.parent.obj(self.name)`` -- the ``TestCase`` constructed with the method name
        it will run.

        Building the ``TestCase`` **here** rather than in :func:`_run_body` is what makes
        MECHANISM M4 fixable at all. pytest's ``unittest_setup_method_fixture`` calls
        ``setup(request.instance, request.function)``, so ``setup_method`` must receive the
        *same* object the body then runs on; a second instance constructed at call time
        would take every attribute ``setup_method`` assigned with it. The single cached
        instance is exactly pytest's arrangement.
        """
        if plan.unittest_case is not None:
            factory = cast("Callable[[str], object]", plan.unittest_case)
            return factory(plan.unittest_method or "runTest")
        return plan.owner() if plan.owner is not None else None

    def _open_test_loop(self, plan: ExecutionPlan) -> None:
        """Resolve — and build — an async test's event loop during **setup**.

        pytest-asyncio does both here, not at call time: `PytestAsyncioFunction.setup`
        (l. 459-463) appends ``_{self._loop_scope}_scoped_runner`` to the item's fixture names
        before delegating to ``super().setup()``, so the scope is computed and the runner
        fixture is instantiated as part of the setup phase.

        Both halves are observable and neither is cosmetic:

        * **the phase a bad mark fails in.**  ``@pytest.mark.asyncio(loop_scope="x", scope="y")``
          raises while the loop scope is being resolved, so pytest reports it as an ``ERROR``
          at setup and exits 1.  Resolving it lazily at call time instead reported ``failed``
          — a different outcome word, a different section of the report, and a different
          answer to "did this test run".  Measured both ways against pytest 8.4.2.
        * **when the loop comes into existence.**  Building it here puts its close finalizer
          *underneath* every fixture finalizer of the same bucket, so the LIFO drain closes
          the loop after the fixtures that may need it, whichever of them asked for a loop
          first.

        Restricted to a body that is genuinely ``async def``, because that is the condition
        under which pytest-asyncio's collection hook substitutes its own item class at all
        (l. 606-614).  A **sync** test in ``auto`` mode has a nominal loop scope and no loop:
        creating one would cost every synchronous test in every suite an event loop it never
        touches.
        """
        if plan.func is None or not _is_coroutine_or_asyncgen(plan.func):
            return
        if _anyio_mod is not None and "anyio_backend" in plan.closure.names:
            return  # anyio's runner owns the loop (and trio refuses a second one's signals)
        scope = self.test_loop_scope(plan)
        if scope is not None:
            _ = self.loop_runner(scope)

    def note_test_boundary(self, class_name: str | None) -> None:
        """Tear down class scope when the incoming test belongs to a different class.

        pytest gets this from the collection tree: `SetupState.teardown_exact` unwinds every
        node the next item does not share, so leaving ``TestA`` for ``TestB`` finalises
        ``TestA``'s class-scoped fixtures before ``TestB`` sets up.  A worker has no tree, so
        the boundary is the change in ``CollectedTest.class_name`` within a module — probed
        against pytest 8.4.2, which emits ``setup:TestA, A.one, A.two, teardown:TestA,
        setup:TestB, B.three, teardown:TestB`` for one class-scoped fixture used by two
        classes.

        **A module-level test always ends class scope**, which is not the same rule as
        "the class changed".  `_pytest/fixtures.py::SubRequest.node` (l. 758-778) resolves the
        node a class-scoped fixture is finalised with, and for a test that is not in a class
        ``get_scope_node`` returns ``None``, whereupon::

            if node is None and scope is Scope.Class:
                # Fallback to function item itself.
                node = self._pyfuncitem

        — so the fixture is torn down with that *one test*, exactly like a function-scoped
        one.  Probed: three module-level tests requesting one ``scope="class"`` fixture see
        three different values (the self-suite's ``test_isolation_1/2/3`` assert exactly
        ``1``, ``2``, ``3``).  Comparing ``None != None`` and concluding "same class" caches
        the first value for the whole file, which is a silently wrong result rather than an
        error — 14 of them in rustest's own suite before this branch existed.

        Called automatically by :meth:`setup`; exposed for callers that want to drive the
        boundary themselves.  A module change is handled by ``teardown("module")``, which
        drains class scope and resets this marker on the way past.
        """
        if class_name is None or class_name != self._current_class:
            self.teardown("class")
        self._current_class = class_name

    def has_wide_finalizers(self) -> bool:
        """Whether a class- or module-scoped finalizer is pending, i.e. whether the boundary
        drain before the next test could run user code."""
        return bool(self._finalizers["class"] or self._finalizers["module"])

    def note_module_boundary(self, path: Path) -> None:
        """Tear down module scope when the incoming test belongs to a different file.

        The module-scope twin of :meth:`note_test_boundary`, and it exists for the same
        reason: pytest unwinds the ``Module`` node from the collection tree
        (`SetupState.teardown_exact`) and a worker has no tree.  Without it a module-scoped
        fixture would live until Shutdown — and, worse, two files each defining ``class
        TestA`` would compare equal at the *class* boundary, so the first file's class-scoped
        fixtures would never be finalised either.

        **Divergence, deliberate and documented.**  pytest tears a module down during the
        *outgoing* test's teardown phase, because ``runtestprotocol`` is handed ``nextitem``.
        The execute wire has no lookahead, so this fires at the start of the *incoming*
        test and a module-fixture teardown failure is reported against that test's setup —
        the wrong test, but loudly, which beats losing the failure entirely.  Called by
        :func:`_run_phases`, not by :meth:`setup`, so the fixture engine's contract is
        unchanged and a caller driving the runner itself keeps the choice.
        """
        if path != self._current_module:
            self.teardown("module")
        self._current_module = path

    def start_module_instance(self) -> None:
        """Make the next test's :meth:`note_module_boundary` a boundary whatever its file.

        A batch is one module instance (protocol v9), and pytest builds a fresh one each time
        it reaches a different ``Module`` object — including the same file again, as in
        ``a.py b.py a.py`` or ``a.py a.py``.  The teardown itself still runs from
        :func:`drain_boundaries`, so a failure in it is attributed exactly as before.
        """
        self._current_module = None

    # -- asyncio_concurrency ------------------------------------------------

    def setup_wide(self, plan: ExecutionPlan) -> None:
        """Set up *plan*'s wide fixtures (:func:`_wide_names`) on this runner, before its window.

        A fixture that raises is cached with its error (:meth:`_resolve_active`), so each test
        that depends on it reports it at setup, as each would serially.
        """
        self.note_test_boundary(plan.class_name)
        self._active = (plan.closure, plan.fixture_params)
        self.instance = self.build_instance(plan)
        self.current_node = _ItemNode(plan, self.instance)
        for name in _wide_names(plan):
            _ = self._resolve_active(name, plan.closure, plan.fixture_params, (), "function")

    def child(self, plan: ExecutionPlan) -> FixtureRunner:
        """A runner for one overlapped test: this one's wide fixtures, its own everything else.

        Function and class finalizers share one fresh list, so a class-scoped fixture of a
        module-level test (pytest tears it down with the test) unwinds in the test's teardown.
        """
        child = copy.copy(self)
        child._cache = dict(self._cache)
        own: list[_Finalizer] = []
        child._finalizers = {**self._finalizers, "function": own, "class": own}
        child._extras_stack = []
        child._loops = {scope: run for scope, run in self._loops.items() if scope != "function"}
        child._loops_opening = set()
        child._wide_from = _wide_from(plan)
        return child

    def _resolve_active(
        self,
        name: str,
        closure: FixtureClosure,
        params: Mapping[str, object],
        chain: tuple[FixtureDef, ...],
        requesting_scope: str,
    ) -> tuple[object, FixtureDef | None]:
        """Port of `_get_active_fixturedef` (l. 566-641) + `FixtureDef.execute` (l. 1074-1140).

        Returns the value **and** the fixturedef that produced it, because the caller needs
        the def to register itself as a dependent (see below).  ``None`` for ``request``,
        which is pytest's ``PseudoFixtureDef`` and is excluded from both the scope check and
        the dependency cascade.

        ``chain`` is the fixturedefs currently being resolved, outermost first — pytest's
        ``_iter_chain`` walk. An overriding fixture that requests its own name gets the
        *next* definition up (l. 596-608, ``index = -1``, decremented once per matching
        request in the chain), and exhausting the levels is an error rather than infinite
        recursion.

        **The dependency order is pytest #4871 and it is not an optimisation.**  Dependencies
        are resolved BEFORE this fixture's own cache is consulted, because resolving them can
        finalise *us*: pytest's comment at l. 1077-1082 says so outright — "This needs to be
        done before checking if we have a cached value, since if a dependent fixture has
        their cache invalidated, e.g. due to parametrization, they finalize themselves and
        fixtures depending on it (which will likely include this fixture) setting
        `self.cached_result = None`."  Then every dependency gets a finalizer that finishes
        *this* fixture (l. 1115-1121, ``requested_fixtures_that_should_finalize_us``), so
        tearing a dependency down tears its dependents down first.  Registering that only
        after the cache check is pytest #12135 ("avoid adding our finalizer multiple times").

        Without both halves a module-scoped fixture built on a module-scoped **parametrized**
        fixture is handed a stale value: probed, pytest re-creates it per parameter and emits
        ``setup:base:a, setup:derived(a), test, teardown:derived(a), teardown:base:a,
        setup:base:b, setup:derived(b), test``.
        """
        if name == "request":
            requester = chain[-1] if chain else None
            return (
                SubRequest(
                    self,
                    closure,
                    params,
                    requester.name if requester is not None else None,
                    requester.scope if requester is not None else "function",
                    chain,
                ),
                None,
            )

        defs = closure.arg2defs.get(name) or closure.registry.getfixturedefs(name)
        if not defs:
            raise FixtureLookupError(_fixture_not_found_message(name, closure.registry))

        index = -1 - sum(1 for entry in chain if entry.name == name)
        if -index > len(defs):
            raise FixtureLookupError(
                f" recursive dependency involving fixture '{name}' detected"
                + _available_fixtures_suffix(closure.registry)
            )
        fixturedef = defs[index]

        # Checked against the SELECTED def, not the nearest one: an override chain can put a
        # differently scoped definition at `index`, and pytest checks the def it is about to
        # execute (l. 633, `self._check_scope(fixturedef, fixturedef._scope)`).
        self._check_scope(fixturedef, requesting_scope, chain)

        sub_chain = (*chain, fixturedef)
        kwargs: dict[str, object] = {}
        dependencies: list[FixtureDef] = []
        for argname in fixturedef.argnames:
            value, dependency = self._resolve_active(
                argname, closure, params, sub_chain, fixturedef.scope
            )
            kwargs[argname] = value
            if dependency is not None:
                dependencies.append(dependency)
        # anyio's `pytest_fixture_setup`: an async fixture of a test that has `anyio_backend`
        # among its fixtures depends on it too, and runs on that backend's runner.
        anyio_backend: object = _NO_PARAM
        if (
            _anyio_mod is not None
            and name != "anyio_backend"
            and "anyio_backend" in closure.names
            and (
                inspect.iscoroutinefunction(fixturedef.func)
                or inspect.isasyncgenfunction(fixturedef.func)
            )
        ):
            if "anyio_backend" in kwargs:
                anyio_backend = kwargs["anyio_backend"]
            else:
                anyio_backend, dependency = self._resolve_active(
                    "anyio_backend", closure, params, sub_chain, fixturedef.scope
                )
                if dependency is not None:
                    dependencies.append(dependency)

        param_key = params.get(name, _NO_PARAM)
        cached = self._cache.get(fixturedef)
        if (
            self._wide_from is not None
            and _SCOPE_INDEX[fixturedef.scope] >= self._wide_from
            and (cached is None or not _same_param(cached.param_key, param_key))
        ):
            # An overlapped test's runner (:meth:`child`) met a wide fixture the window did
            # not set up: building it here would build it per test. The test runs serially.
            raise _DynamicWide(f"{fixturedef.name!r} ({fixturedef.scope} scope)")
        if cached is not None:
            if cached.param_key is param_key or cached.param_key == param_key:
                if cached.error is not None:
                    # `FixtureDef.execute`: a setup that raised (a skip included) raises the
                    # same exception for every later request in its scope, without running again.
                    exc, tb = cached.error
                    raise exc.with_traceback(tb)
                return cached.value, fixturedef
            # "We have a previous but differently parametrized fixture instance so we
            # need to tear it down before creating a new one." (FixtureDef.execute
            # l. 1119-1122).  It is the *registered* finalizer that runs -- running a
            # freshly made empty one would drop the cache and silently skip both the
            # post-yield teardown and the dependents hanging off it.
            self._finish(cached.finalizer)

        finalizer = _Finalizer(fixturedef)
        for dependency in dependencies:
            dependency_cache = self._cache.get(dependency)
            if dependency_cache is not None:
                dependency_cache.finalizer.calls.append(functools.partial(self._finish, finalizer))

        hooks = _hookwire_mod.hook_runner() if _hookwire_mod is not None else None
        self._anyio_pending = anyio_backend
        # Timed only for a fixture wider than the test: a function-scoped one costs nothing
        # here, and neither does a class-scoped one outside a class, which lives and dies with
        # its test (:meth:`note_test_boundary`, :func:`_wide_from`).
        # ponytail: a wide parametrized fixture's teardown of its previous parameter (the
        # `_finish` above) is not timed, so it counts as the test's own; time it if a suite
        # with slow ones splits unevenly.
        wide = fixturedef.scope != "function" and (
            fixturedef.scope != "class" or self._current_class is not None
        )
        wide_before, started = (self.wide_s, time.perf_counter()) if wide else (0.0, 0.0)
        try:
            if hooks is not None and hooks.runs("pytest_fixture_setup"):
                value = self._hooked_call(
                    hooks, fixturedef, kwargs, finalizer, closure, params, sub_chain
                )
            else:
                value = self._call(fixturedef, kwargs, finalizer)
        except BaseException as exc:
            # `pytest_fixture_setup`: `except TEST_OUTCOME` caches the exception for the key.
            if not isinstance(exc, (*ABORT_EXCEPTIONS, SystemExit, GeneratorExit)):
                self._cache[fixturedef] = _Cached(
                    None, param_key, finalizer, (exc, exc.__traceback__)
                )
            raise
        finally:
            if wide:
                # Assigned, not added: a wide fixture the body asked for itself
                # (`getfixturevalue`) is inside this one's time already.
                self.wide_s = wide_before + (time.perf_counter() - started)
            # `FixtureDef.execute` schedules the finalizer "even if the setup failed": a
            # finalizer the body registered, or a hook wrapper raising after the body ran,
            # must not leak the fixture's teardown.
            self._finalizers[_SCOPE_BUCKET[fixturedef.scope]].append(finalizer)
        self._cache[fixturedef] = _Cached(value, param_key, finalizer)
        return value, fixturedef

    def _hooked_call(
        self,
        hooks: HookRunner,
        fixturedef: FixtureDef,
        kwargs: dict[str, object],
        finalizer: _Finalizer,
        closure: FixtureClosure,
        params: Mapping[str, object],
        chain: tuple[FixtureDef, ...],
    ) -> object:
        """``ihook.pytest_fixture_setup(fixturedef=..., request=...)`` around :meth:`_call`.

        Dependencies are already resolved, as in `FixtureDef.execute` (l. 1083-1122): pytest
        builds them before the hook, so a nested fixture is not inside an outer wrapper.  The
        ``ihook`` is the *scope* node's: a session fixture reaches only the conftests at or
        above the rootdir.
        """
        from ._hookshim import builtin_impl

        rootdir = _state.rootdir if _state is not None else Path.cwd()
        node = self.current_node
        if fixturedef.scope == "session":
            directory = rootdir
        elif fixturedef.scope == "package":
            directory = rootdir / fixturedef.baseid if fixturedef.baseid else rootdir
        else:
            directory = node.path.parent if node is not None else rootdir
        request = SubRequest(self, closure, params, fixturedef.name, fixturedef.scope, chain)

        def fixtures_setup(fixturedef: object, request: object) -> object:
            return self._call(fixturedef_, kwargs, finalizer)

        fixturedef_ = fixturedef
        return hooks.run_hook(
            "pytest_fixture_setup",
            os.path.normcase(str(directory)),
            [builtin_impl("pytest_fixture_setup", fixtures_setup)],
            fixturedef=_FixtureDefView(fixturedef),
            request=request,
        )

    def _hooked_direct(self, hooks: HookRunner, name: str, plan: ExecutionPlan) -> None:
        """``pytest_fixture_setup`` for a directly parametrized argname's pseudo fixture."""
        from ._hookshim import builtin_impl

        value = plan.direct_params[name]
        pseudo = FixtureDef(
            name=name,
            func=_direct_param_value,
            scope="function",
            params=None,
            autouse=False,
            baseid="",
            argnames=("request",),
        )
        request = SubRequest(self, plan.closure, {name: value}, name, "function", (pseudo,))

        def direct(fixturedef: object, request: object) -> object:
            return value

        _ = hooks.run_hook(
            "pytest_fixture_setup",
            _directory_key(plan.path),
            [builtin_impl("pytest_fixture_setup", direct)],
            fixturedef=_FixtureDefView(pseudo),
            request=request,
        )

    def _check_scope(
        self,
        fixturedef: FixtureDef,
        requesting_scope: str,
        chain: tuple[FixtureDef, ...],
    ) -> None:
        """Port of `SubRequest._check_scope` (l. 780-801) — including its message, verbatim.

        A wider-scoped fixture may not request a narrower-scoped one; allowing it would cache
        the narrow value for the wide lifetime, which is silently wrong rather than an error.

        One divergence, unavoidable: pytest renders each frame's path with ``bestrelpath``
        against ``session.path`` (l. 803-809); the runner has no session, so the path is
        absolute.  Everything else — the sentence, the two headings, the
        ``path:lineno:  def name(sig)`` frame format — is byte-identical.
        """
        if _SCOPE_INDEX[requesting_scope] <= _SCOPE_INDEX[fixturedef.scope]:
            return
        fixture_stack = "\n".join(_format_fixturedef_line(entry) for entry in chain)
        raise ScopeMismatch(
            f"ScopeMismatch: You tried to access the {fixturedef.scope} scoped "
            + f"fixture {fixturedef.name} with a {requesting_scope} scoped request object. "
            + f"Requesting fixture stack:\n{fixture_stack}\n"
            + f"Requested fixture:\n{_format_fixturedef_line(fixturedef)}"
        )

    def fixture_value(self, name: str, plan: ExecutionPlan) -> object:
        """The value *plan*'s closest fixture *name* has now, or ``None`` when it is not set up."""
        defs = plan.closure.arg2defs.get(name)
        cached = self._cache.get(defs[-1]) if defs else None
        return None if cached is None else cached.value

    def _call(
        self, fixturedef: FixtureDef, kwargs: Mapping[str, object], finalizer: _Finalizer
    ) -> object:
        """Port of `call_fixture_func` (l. 916-932) — run to the yield, defer the rest.

        The finalizer is registered *after* the body runs, so a finalizer the body added
        through ``request.addfinalizer`` sits below it on the stack and therefore runs
        after it, matching pytest's single per-fixture LIFO list.  A finalizer is appended
        even for a non-yield fixture: `FixtureDef.execute` schedules ``finish`` in a
        ``finally`` regardless (l. 1132-1136), and that is what drops the cached value at
        the end of the scope.

        A fixture defined in a test-class body is bound to the same instance the test
        method gets — `resolve_fixture_function` l. 1152-1163
        (``fixturefunc.__get__(instance)``).  Without it the fixture would be called with
        ``self`` missing.

        An **async** fixture is driven on the event loop of its own *loop scope*
        (:meth:`fixture_loop_scope`): an ``async def`` body is awaited to its value, and an
        ``async def`` + ``yield`` body is advanced to the yield at setup and to exhaustion at
        teardown — on the **same** loop, which is why the scope is captured into the teardown
        partial rather than recomputed.  That is pytest-asyncio's model
        (`plugin.py::_wrap_async_fixture`/`_wrap_asyncgen_fixture`, l. 299-382), and without
        it the fixture value handed to a test is a **coroutine object**, silently truthy,
        failing only wherever the test first uses it.

        Whether the body is driven at all is :meth:`wraps_async_fixture`'s decision, and in
        ``strict`` mode the answer for a plain ``@pytest.fixture async def`` is *no* — the
        oracle's behaviour, reproduced deliberately.
        """
        func = fixturedef.func
        if fixturedef.needs_instance and self.instance is not None:
            func = cast(Callable[..., object], cast(Any, func).__get__(self.instance))
        wraps_async = self.wraps_async_fixture(fixturedef.func)
        anyio_backend, self._anyio_pending = self._anyio_pending, _NO_PARAM
        self._extras_stack.append(finalizer.calls)
        try:
            if anyio_backend is not _NO_PARAM:
                generator = _anyio_mod.fixture_generator(func, kwargs, anyio_backend)
                value = cast(object, next(generator))
                teardown: Callable[[], object] | None = functools.partial(
                    _teardown_yield, fixturedef, generator
                )
            elif wraps_async and inspect.isasyncgenfunction(func):
                import contextvars

                loop_scope = self.fixture_loop_scope(fixturedef)
                # `_wrap_asyncgen_fixture` l. 317-318: one context, built here, used for BOTH
                # halves of the generator -- the setup run below and the resume in the
                # finalizer -- which is why it is captured into the teardown partial.
                context = contextvars.copy_context()
                agen = cast(Any, func)(**kwargs)
                try:
                    value = self.run_coroutine(agen.__anext__(), loop_scope, context=context)
                except StopAsyncIteration:
                    raise FixtureLookupError(f"{fixturedef.name} did not yield a value") from None
                teardown = functools.partial(
                    _teardown_async_yield,
                    self,
                    fixturedef,
                    agen,
                    loop_scope,
                    context,
                    _apply_contextvar_changes(context),
                )
            elif inspect.isgeneratorfunction(func):
                generator = cast(Any, func)(**kwargs)
                try:
                    value = cast(object, next(generator))
                except StopIteration:
                    raise FixtureLookupError(f"{fixturedef.name} did not yield a value") from None
                teardown = functools.partial(_teardown_yield, fixturedef, generator)
            else:
                value = func(**kwargs)
                # Detected on the **value**, and duck-typed, exactly as the test-body guard
                # in `_consume_test_result` is — pytest's own
                # `hasattr(result, "__await__")` (`_pytest/python.py` l. 158).
                #
                # NOT because the decorator hides anything: `decorators.fixture` returns the
                # function unchanged (it only attaches `__rustest_fixture__*` attributes), so
                # `inspect.iscoroutinefunction` on the registered callable is perfectly
                # reliable — verified. The reason is the *other* half of pytest's check: a
                # fixture may legitimately hand back an awaitable that is not a coroutine —
                # an `asyncio.Future`, a task wrapper, any object with `__await__` — and
                # `iscoroutine` says False for every one of them, so the narrow check handed
                # the test an un-awaited object. Same false green as the test-body one, one
                # layer along.
                #
                # Gated on `wraps_async` so it does not leak into `strict` mode, where the
                # oracle's rule is "an async fixture the user did not mark is not the
                # plugin's business" (see `wraps_async_fixture`). In `auto` this is reached
                # for a *sync* fixture too, where pytest-asyncio returns early -- that is the
                # extension, and it is confined to the mode that already means "rustest runs
                # async things for you".
                if wraps_async and hasattr(value, "__await__"):
                    import contextvars

                    # `_wrap_async_fixture` l. 365-378: run the body in a copied context,
                    # replay whatever it changed into the caller's, and register the undo as
                    # an ordinary finalizer of this fixture -- which is what
                    # `request.addfinalizer(reset_contextvars)` is.
                    context = contextvars.copy_context()
                    value = self.run_coroutine(
                        value, self.fixture_loop_scope(fixturedef), context=context
                    )
                    reset = _apply_contextvar_changes(context)
                    if reset is not None:
                        finalizer.calls.append(reset)
                teardown = None
        finally:
            _ = self._extras_stack.pop()
        if teardown is not None:
            finalizer.calls.append(teardown)
        return value

    # -- asyncio ----------------------------------------------------------

    def run_coroutine(
        self,
        coro: Any,
        scope: str,
        timeout: float | None = None,
        context: contextvars.Context | None = None,
    ) -> object:
        """Drive *coro* to completion on the event loop of *scope*.

        *scope* is **required and has no default**, which is the point: every one of the four
        call sites has already resolved a loop scope from the config and the marks, and a
        default here would let a fifth one silently pick a loop rather than fail to compile.
        "It ran on the wrong loop" is diagnosed three frames inside somebody's library.

        *context* is the ``contextvars.Context`` the coroutine runs in, and ``None`` means
        "the runner's own" — which is what an ``asyncio.Runner`` uses by default and what
        every *fixture* call site passes.  The **test** call site passes a fresh
        ``copy_context()``; see :func:`_consume_test_result` for why the two differ.

        **One loop per loop-scope, for that scope's lifetime** — the model this replaced was
        one loop per *worker*, which made ``@mark.asyncio(loop_scope=...)`` decorative and
        made two tests asking for different scopes compare ``id(get_running_loop())`` equal.
        The loop comes from :meth:`loop_runner`, so its lifetime is the matching teardown
        bucket's; see the note above :class:`AsyncioConfig`.

        Execution is `asyncio.Runner.run`, which is what pytest-asyncio uses
        (`_synchronize_coroutine` l. 708-723, `runner.run(coro, context=context)`) rather
        than a bare ``loop.run_until_complete``.  The difference is not cosmetic: ``Runner``
        wraps the coroutine in a Task, installs and restores a SIGINT handler around the run,
        and on close drains async generators and the default executor before closing the
        loop.

        **Sequential, one coroutine at a time, and that is the oracle's behaviour** —
        `Runner.run` cannot be re-entered, so two tests sharing a loop scope do not overlap
        under pytest-asyncio.  Probed on pytest 8.4.2 + pytest-asyncio 1.2.0: two tests each
        awaiting ``asyncio.sleep(0.30)`` on one *session*-scoped loop take 0.613 s wall, with
        the second starting 0.003 s after the first ended.  Batching such tests into one
        ``asyncio.gather`` is deliberately not done — see the module docstring's scope-limit list.

        *timeout* is rustest's own extension (:func:`_asyncio_timeout`) and is applied
        **inside** the loop with ``asyncio.wait_for``, so an overrunning test is cancelled on
        the loop it is running on rather than abandoned.
        """
        import asyncio

        coro = _as_coroutine(coro)
        runner = self.loop_runner(scope)
        if timeout is not None:
            coro = asyncio.wait_for(coro, timeout)
            try:
                return runner.run(coro, context=context)
            except TimeoutError:
                # The wording is part of the documented ``timeout`` feature; a suite may grep
                # its CI output for it.
                _fail(f"Test timed out after {timeout} seconds")
        return runner.run(coro, context=context)

    def loop_runner(self, scope: str) -> asyncio.Runner:
        """The ``asyncio.Runner`` for *scope*, created on first use.

        Port of `plugin.py::_create_scoped_runner_fixture` (l. 799-829)::

            with _temporary_event_loop_policy(new_loop_policy):
                runner = Runner(debug=debug_mode).__enter__()

        — with the fixture's *scope* becoming an entry on the matching teardown bucket.  The
        close finalizer is registered **before** the caller's own finalizer can be (a fixture's
        finalizer is pushed only after its body returns, and the body is what asks for the
        loop), so the bucket's LIFO drain closes the loop last: every async fixture that ran
        on it has already been unwound.  That is the ordering pytest gets from the runner
        fixture being *requested* by the fixtures that need it.

        ``debug`` is not honoured: ``asyncio_debug`` is not on the wire.  It changes only the
        loop's own diagnostics (slow-callback warnings, coroutine-origin tracking) and no test
        outcome, so it is a named gap rather than a silent one.
        """
        import asyncio

        existing = self._loops.get(scope)
        if existing is not None:
            return existing
        if self._wide_from is not None:
            # An overlapped test's child runner, on a pool thread.  No policy lookup and no
            # swap: both sit in `catch_warnings`, which rewrites the process-global filter
            # list and would silence a neighbour's `DeprecationWarning` mid-body.  Nothing
            # is lost — a suite with its own `event_loop_policy` fixture never overlaps.
            runner = asyncio.Runner()
            _ = runner.__enter__()
        else:
            policy = self._event_loop_policy(scope)
            with _temporary_event_loop_policy(policy):
                runner = asyncio.Runner()
                # `__enter__` is `_lazy_init` — it builds the loop *now*, which has to happen
                # inside the policy context or the policy would have no effect on it.
                _ = runner.__enter__()
        self._loops[scope] = runner
        self._finalizers[_SCOPE_BUCKET[scope]].append(
            _Finalizer(None, [functools.partial(self._close_loop, scope)])
        )
        return runner

    def _event_loop_policy(self, scope: str) -> object:
        """The event loop policy a new loop for *scope* is built under.

        pytest-asyncio ships ``event_loop_policy`` as a **session-scoped autouse fixture**
        returning ``asyncio.get_event_loop_policy()`` (l. 838-841), and each runner fixture
        requests it (l. 804-808).  Overriding that fixture is the documented way to run a
        suite on ``uvloop`` — so the override has to go through the ordinary fixture path,
        not a special case: a user's ``event_loop_policy`` may itself request fixtures, and it
        is scope-checked like any other (a ``scope="function"`` override feeding a
        session-scoped loop is the same :class:`ScopeMismatch` pytest raises).

        Two guards:

        * before the first :meth:`setup` there is no closure to resolve against, so the
          default policy is used — that is the path a test of this module driving
          :meth:`run_coroutine` by hand takes;
        * a scope already being opened returns the default rather than recursing, which is
          what an ``async def event_loop_policy`` would otherwise do forever.  pytest-asyncio
          cannot hit this (its fixture is sync by contract); reaching it here means the
          override is unusable, and a default policy is a better answer than a
          ``RecursionError``.
        """
        if self._active is None or scope in self._loops_opening:
            return _default_event_loop_policy()
        closure, params = self._active
        if not closure.registry.getfixturedefs("event_loop_policy"):
            return _default_event_loop_policy()
        self._loops_opening.add(scope)
        try:
            value, _def = self._resolve_active("event_loop_policy", closure, params, (), scope)
        finally:
            self._loops_opening.discard(scope)
        return value

    def _close_loop(self, scope: str) -> None:
        """Close one scope's runner — the teardown half of :meth:`loop_runner`.

        Port of the `_scoped_runner` fixture's exit path (l. 817-827): close the runner, and
        turn the ``RuntimeError`` a test that closed the loop out from under it provokes into
        a warning rather than a teardown failure, because the runner is already gone either
        way and failing here would attribute the fault to whatever scope happened to end.
        pytest-asyncio raises it as a ``RuntimeWarning``; with no warnings channel it goes to
        stderr, with the plugin's own text so the phrase is greppable.
        """
        runner = self._loops.pop(scope, None)
        if runner is None:
            return
        try:
            runner.close()
        except RuntimeError:
            print(
                "An exception occurred during teardown of an asyncio.Runner. "
                + "The reason is likely that you closed the underlying event loop in a test, "
                + "which prevents the cleanup of asynchronous generators by the runner.\n"
                + traceback.format_exc(),
                file=sys.stderr,
            )

    def _close_loops(self) -> None:
        """Close every runner still open — the belt to :meth:`loop_runner`'s braces.

        Every runner registers its own close on a teardown bucket, and
        :meth:`teardown_all` drains every bucket, so this normally finds nothing.  It exists
        because "the loop was left open" is a leak with no symptom in the run that caused it:
        the process exits, the loop is collected, and the missing ``shutdown_asyncgens`` is
        never reported.
        """
        for scope in list(self._loops):
            self._close_loop(scope)

    def fixture_loop_scope(self, fixturedef: FixtureDef) -> str:
        """The loop scope an async *fixture* runs on.

        Port of `plugin.py::pytest_fixture_setup` (l. 736-741), verbatim in precedence::

            loop_scope = (
                getattr(fixturedef.func, "_loop_scope", None)
                or default_loop_scope
                or fixturedef.scope
            )

        The third fallback is the one that surprises: with ``asyncio_default_fixture_loop_scope``
        unset, an async fixture's loop scope is **its own caching scope**, so a
        ``scope="module"`` async fixture gets a module-lived loop without anyone configuring
        one.  That is why the option travels as an ``Option`` all the way from
        ``src/engine/config.rs``: collapsing "unset" into ``"function"`` would put every wider
        async fixture on a loop that dies before it does.

        The scope check is **inside** this method rather than beside its callers, because the
        answer and its legality are one question: there is no caller that wants an
        unchecked loop scope, and a second entry point would be a second way to skip
        :meth:`_check_loop_scope`.
        """
        func = getattr(fixturedef.func, "__func__", fixturedef.func)
        marked = _safe_getattr(func, "_loop_scope", None)
        scope = marked or self.asyncio.default_fixture_loop_scope or fixturedef.scope
        if scope not in _SCOPE_INDEX:
            raise ValueError(
                f"{scope!r} is not a valid loop_scope for fixture {fixturedef.name!r}. "
                + f"Valid scopes are: {', '.join(SCOPE_NAMES)}."
            )
        self._check_loop_scope(fixturedef, cast(str, scope))
        return cast(str, scope)

    def _check_loop_scope(self, fixturedef: FixtureDef, loop_scope: str) -> None:
        """A fixture may not run on a loop narrower than itself.  ``ScopeMismatch`` if it does.

        **The oracle gets this for free and this port had to be told.**  pytest-asyncio
        acquires the loop through the fixture's *own* request —
        ``runner = request.getfixturevalue(f"_{loop_scope}_scoped_runner")``
        (`plugin.py::pytest_fixture_setup` l. 742-743) — so pytest's ordinary
        ``SubRequest._check_scope`` fires: a session-scoped fixture asking for a
        function-scoped runner fixture is the same error as a session-scoped fixture asking
        for any other function-scoped fixture.  :meth:`loop_runner` is called directly here,
        which skips the fixture graph and therefore skipped the check.

        **What it cost, measured.**  ``@pytest_asyncio.fixture(scope="session",
        loop_scope="function")`` — a shape reachable straight from the configuration
        pytest-asyncio's own deprecation warning steers people towards — ran **green** under
        rustest while pytest reported ``2 errors``: the async-generator's teardown resumed on
        a *different, newly built* loop after the loop its setup ran on had been closed
        (probed: ``teardown same=False setup_loop_closed=True``).  A fixture holding anything
        loop-bound — a connection pool, a task, a lock — is then torn down against a foreign
        loop, silently, in the one direction where "it passed" is the wrong answer.

        The first two lines of the message are pytest's, byte for byte, including the
        synthetic ``_{scope}_scoped_runner`` fixture name an operator would grep for.  The
        ``Requested fixture:`` line is **not** faked: pytest points at
        ``pytest_asyncio/plugin.py:800``'s ``_scoped_runner`` because that function exists;
        here the loop is :meth:`loop_runner`, and naming a plugin file this runner does not
        use would send a reader to source that has nothing to do with the failure.
        """
        if _SCOPE_INDEX[loop_scope] >= _SCOPE_INDEX[fixturedef.scope]:
            return
        raise ScopeMismatch(
            f"ScopeMismatch: You tried to access the {loop_scope} scoped "
            + f"fixture _{loop_scope}_scoped_runner with a {fixturedef.scope} scoped "
            + "request object. Requesting fixture stack:\n"
            + f"{_format_fixturedef_line(fixturedef)}\n"
            + "Requested fixture:\n"
            + f"  the {loop_scope}-scoped event loop "
            + "(python/rustest/_worker.py::FixtureRunner.loop_runner)"
        )

    def wraps_async_fixture(self, func: object) -> bool:
        """Would pytest-asyncio drive this fixture's body on a loop?

        Port of `plugin.py::pytest_fixture_setup`'s two early returns (l. 728-735)::

            if not _is_asyncio_fixture_function(fixturedef.func):
                if asyncio_mode == Mode.STRICT:
                    return (yield)          # left alone entirely
                if not _is_coroutine_or_asyncgen(fixturedef.func):
                    return (yield)

        In **strict** mode an ``async def`` fixture written with a plain ``@pytest.fixture``
        is therefore *not* awaited, and the test is handed a **coroutine object** — probed
        under pytest 8.4.2 + pytest-asyncio 1.2.0, which additionally emits pytest's own
        ``PytestRemovedIn9Warning`` about it.  That looks like a false green and is one; it is
        also exactly what the oracle does, and the escape hatches are the two the oracle
        offers: ``@pytest_asyncio.fixture`` or ``asyncio_mode = auto``.

        The ``auto`` answer here is ``True`` for a *sync* fixture as well, where the oracle
        returns early.  The difference is only reachable through rustest's own extension —
        :meth:`_call` awaits a sync fixture that *returns* an awaitable — and keeping the
        extension inside the ``auto`` branch is what stops strict mode from acquiring a
        behaviour the oracle has no counterpart for.
        """
        return _is_asyncio_fixture_function(func) or self.asyncio.mode != "strict"

    def test_loop_scope(self, plan: ExecutionPlan) -> str | None:
        """The loop scope a *test body* runs on, or ``None`` if rustest must not run it.

        ``None`` is the strict-mode answer for an unmarked coroutine test, and it is what
        makes the mode observable at all.  pytest-asyncio decides this at collection, in
        `pytest_pycollect_makeitem_convert_async_functions_to_subclass` (l. 606-614)::

            if _get_asyncio_mode(node.config) == Mode.AUTO and not node.get_closest_marker("asyncio"):
                node.add_marker("asyncio")
            if node.get_closest_marker("asyncio"):
                updated_item = specialized_item_class._from_function(node)

        — i.e. auto marks every async function, and only a marked item is converted.  An
        unconverted one falls through to pytest's own ``pytest_pyfunc_call``, which calls it
        and hits ``async_fail`` (`_pytest/python.py` l. 150-159).  Probed: in strict mode an
        unmarked ``async def test_x`` and an unmarked ``async def`` + ``yield`` test both
        report **failed** with :data:`ASYNC_NOT_SUPPORTED_MESSAGE`, while a marked one runs.

        The scope itself is `PytestAsyncioFunction._loop_scope` (l. 476-489): the closest
        ``asyncio`` mark's ``loop_scope``, else ``asyncio_default_test_loop_scope``.
        """
        mark = _asyncio_mark(plan.marks)
        if mark is None and self.asyncio.mode == "strict":
            return None
        default = self.asyncio.default_test_loop_scope
        return default if mark is None else _marked_loop_scope(mark, default)

    def add_finalizer(self, finalizer: Callable[[], object]) -> None:
        """Attach a ``request.addfinalizer`` callable to the fixture being set up.

        Outside any fixture body — a ``request`` the test itself holds — it goes on the
        function bucket, which is where pytest's ``TopRequest.addfinalizer`` puts it
        (``self._pyfuncitem.addfinalizer``).
        """
        if self._extras_stack:
            self._extras_stack[-1].append(finalizer)
        else:
            self._finalizers["function"].append(_Finalizer(None, [finalizer]))

    # -- teardown ---------------------------------------------------------

    def teardown(self, scope: str) -> None:
        """Unwind every bucket up to and including *scope*, narrowest first.

        Port of `_pytest/runner.py::SetupState.teardown_exact`, which pops the node stack
        from the deepest node upwards.  Task 3 calls ``teardown("function")`` after each
        test and ``teardown("module")`` when the worker leaves a module; :meth:`teardown_all`
        at Shutdown.

        Raises the single teardown exception, or a ``BaseExceptionGroup`` of several —
        never swallows one.  pytest reports a teardown failure as an **error** even when
        the test body passed, so the execute half maps this to status ``error``.
        """
        limit = _BUCKET_ORDER.index(_SCOPE_BUCKET.get(scope, scope))
        if limit >= _BUCKET_ORDER.index("class"):
            # Leaving the class (or anything wider) invalidates the boundary marker, so the
            # next `note_test_boundary` compares against nothing rather than a dead class.
            self._current_class = None
        if limit >= _BUCKET_ORDER.index("module"):
            self._current_module = None
        exceptions: list[BaseException] = []
        for bucket in _BUCKET_ORDER[: limit + 1]:
            stack = self._finalizers[bucket]
            while stack:
                try:
                    self._finish(stack.pop())  # noqa: B023 - popped, not captured
                except BaseException as exc:  # noqa: BLE001 - re-raised below, never dropped
                    exceptions.append(exc)
        if len(exceptions) == 1:
            raise exceptions[0]
        if exceptions:
            raise BaseExceptionGroup("errors while tearing down fixtures", exceptions[::-1])

    def teardown_all(self) -> None:
        """Unwind every scope — the worker is shutting down.

        Every loop's close is already an entry on a teardown bucket (:meth:`loop_runner`), so
        ``teardown("session")`` closes them in the right order by itself: a session-scoped
        async fixture is unwound on a live loop and the loop is closed after it.  The sweep in
        the ``finally`` is the backstop for a loop whose bucket never drained — an
        already-failed teardown, or a runner built outside any setup — and for the ordinary
        case it finds nothing.
        """
        try:
            self.teardown("session")
        finally:
            self._close_loops()

    def _finish(self, finalizer: _Finalizer) -> None:
        """Drain one fixture's teardown and drop its cached value, even if it raised.

        Port of `FixtureDef.finish` (l. 1053-1072): LIFO over the fixture's finalizer list —
        the post-yield half first (appended last by ``call_fixture_func``), then whatever the
        body registered, in reverse — collecting exceptions rather than stopping, and
        invalidating the cache regardless ("Even if finalization fails, we invalidate the
        cached fixture value").

        The eviction is guarded on **identity**, and that guard is load-bearing.  pytest
        finalises a ``FixtureDef`` object and clears *its own* ``cached_result``; here the
        cache is a dict keyed by fixturedef, and a finalizer can outlive the entry it was
        made for — a parametrization change finishes the old instance and immediately caches
        a new one, while the *old* finalizer is still sitting on its scope bucket waiting to
        be drained.  Popping unconditionally would then evict the **live** value at the end
        of the scope, and the next request would rebuild a fixture that was supposed to be
        cached (or, worse, re-run a session fixture mid-run).  Comparing
        ``cached.finalizer is finalizer`` makes a stale drain a no-op, exactly as pytest's
        per-object model makes it one.
        """
        exceptions: list[BaseException] = []
        while finalizer.calls:
            call = finalizer.calls.pop()
            try:
                _ = call()
            except BaseException as exc:  # noqa: BLE001 - re-raised below, never dropped
                exceptions.append(exc)
        if finalizer.fixturedef is not None:
            cached = self._cache.get(finalizer.fixturedef)
            if cached is not None and cached.finalizer is finalizer:
                del self._cache[finalizer.fixturedef]
        if len(exceptions) == 1:
            raise exceptions[0]
        if exceptions:
            name = finalizer.fixturedef.name if finalizer.fixturedef else "request"
            raise BaseExceptionGroup(
                f"errors while tearing down fixture {name!r}", exceptions[::-1]
            )


def _teardown_async_yield(
    runner: FixtureRunner,
    fixturedef: FixtureDef,
    generator: object,
    loop_scope: str,
    context: contextvars.Context,
    reset_contextvars: Callable[[], None] | None,
) -> None:
    """The async twin of :func:`_teardown_yield`: resume an ``async def`` + ``yield`` fixture.

    Same contract — exhausting the generator is success, a second yield is the user error
    pytest calls "fixture function has more than one 'yield'" — driven through the loop
    instead of ``next()``.

    *loop_scope* is the scope :meth:`FixtureRunner._call` resolved at **setup** and is passed
    through rather than recomputed, so the second half of the generator runs on the same loop
    as the first.  Recomputing would give the same answer today and would silently stop doing
    so the moment anything about the fixture's loop scope became state rather than a pure
    function of the fixturedef — and "the async generator resumed on a different loop" is an
    error message that names the generator, not the mistake.
    """

    async def drain() -> None:
        try:
            _ = await cast(Any, generator).__anext__()
        except StopAsyncIteration:
            return
        raise ValueError(f"fixture {fixturedef.name} has more than one 'yield'")

    _ = runner.run_coroutine(drain(), loop_scope, context=context)
    # `_wrap_asyncgen_fixture` l. 335-337: the undo runs AFTER the generator is drained, so
    # the second half of the body still sees the variables its first half set.
    if reset_contextvars is not None:
        reset_contextvars()


def _teardown_yield(fixturedef: FixtureDef, generator: object) -> None:
    """Port of `_pytest/fixtures.py::_teardown_yield_fixture` (l. 934-949).

    A second yield is an error, not a silent stop: the code after it would never run.
    """
    try:
        _ = next(cast(Any, generator))
    except StopIteration:
        return
    raise FixtureLookupError(f"fixture function has more than one 'yield': {fixturedef.name}")


def _format_fixturedef_line(fixturedef: FixtureDef) -> str:
    """Port of `SubRequest._format_fixturedef_line` (l. 803-809).

    ``getfslineno`` returns a **0-based** line and pytest prints ``lineno + 1``; that is
    exactly ``co_firstlineno``, which is what this reads.  The path is absolute where pytest
    would relativise against the session — see :meth:`FixtureRunner._check_scope`.
    """
    func = fixturedef.func
    try:
        path = inspect.getsourcefile(cast(Any, func)) or "<unknown>"
        lineno = cast(Any, func).__code__.co_firstlineno
    except (OSError, TypeError, AttributeError):  # pragma: no cover - exotic callables
        path, lineno = "<unknown>", 1
    try:
        signature = str(inspect.signature(cast(Any, func)))
    except (TypeError, ValueError):  # pragma: no cover - builtins never reach here
        signature = "(...)"
    return f"{path}:{lineno}:  def {getattr(func, '__name__', fixturedef.name)}{signature}"


def _available_fixtures_suffix(registry: FixtureRegistry) -> str:
    """The two trailing lines of pytest's lookup error (l. 876-877), verbatim."""
    return (
        "\n available fixtures: {}".format(", ".join(sorted(registry.names())))
        + "\n use 'pytest --fixtures [testpath]' for help on them."
    )


def _fixture_not_found_message(name: str, registry: FixtureRegistry) -> str:
    """pytest's ``fixture '<name>' not found`` message (l. 875-877), verbatim.

    A name this worker knows *of* but does not implement gets its own wording instead —
    ``capfd`` is not a fixture the user forgot to write, it is a gap in this worker, and
    sending them to ``pytest --fixtures`` for it would waste their time.
    """
    if name in UNSUPPORTED_BUILTIN_FIXTURES:
        return (
            f"fixture '{name}' is not supported by the rustest worker yet "
            + f"(supported builtins: {', '.join(BUILTIN_FIXTURES)})"
        )
    if (plugin := plugin_of_fixture(name)) is not None:
        # A fixture of an installed plugin rustest runs only while nothing uses it, asked for
        # in a way collection could not see (a computed `getfixturevalue` name).
        return (
            f"fixture '{name}' is the pytest plugin {plugin}'s, which rustest does not run;"
            + " run this session under pytest (`python -m pytest`), which loads it"
        )
    return f"fixture '{name}' not found" + _available_fixtures_suffix(registry)


# -- registry construction --------------------------------------------------

#: Conftest modules already imported in this worker, keyed by absolute path.
#: pytest's ``PytestPluginManager._conftest_plugins`` / ``get_plugin(str(conftestpath))``
#: cache (`_pytest/config/__init__.py::_importconftest` l. 695-698) — without it a conftest
#: would be re-imported once per test file, resetting its module-level state.
_conftest_modules: dict[Path, types.ModuleType] = {}

#: Conftests whose registration raised (a late ``pytest_configure``), re-raised for every file
#: under them, as each import failure is, though the module itself is cached above.
_conftest_failures: dict[Path, BaseException] = {}

#: Builtins, parsed **once** per worker.  See :func:`_builtin_registry`.
_builtins_registry: FixtureRegistry | None = None

#: One conftest's contributed :class:`FixtureDef` objects, keyed by ``(path, sha256 of its
#: bytes)``.  See :func:`conftest_fixturedefs` — this dict *is* the session-scope fix.
_conftest_fixturedefs_cache: dict[tuple[str, str], tuple[FixtureDef, ...]] = {}

#: One ``pytest_plugins``-declared module's :class:`FixtureDef` objects, keyed by module name
#: — pytest's own plugin-registry key.  See :func:`_plugin_fixturedefs`.
_plugin_fixturedefs_cache: dict[str, tuple[FixtureDef, ...]] = {}


def reset_registry_caches() -> None:
    """Forget every cached conftest module, plugin block and ``FixtureDef``.

    Nothing in production calls this — a worker process exists for one run.  It is here so
    that this repo's own tests, which drive :func:`build_registry` over dozens of throwaway
    trees inside a *single* interpreter, can put the worker back into its start-of-process
    state.  Without it a test would inherit the previous test's ``FixtureDef`` objects and
    the session values keyed on them, which is exactly the sharing these caches exist to
    produce and exactly the wrong thing to carry between two unrelated trees.
    """
    global _builtins_registry
    _conftest_modules.clear()
    _conftest_failures.clear()
    _conftest_fixturedefs_cache.clear()
    _plugin_fixturedefs_cache.clear()
    _conftest_chains.clear()
    _package_dirs.clear()
    _builtins_registry = None


def conftest_chain(path: Path, rootdir: Path) -> list[Path]:
    """The ``conftest.py`` files that apply to *path*, outermost first.

    Port of `_pytest/config/__init__.py::_loadconftestmodules` (l. 638-668)::

        for parent in reversed((directory, *directory.parents)):
            if self._is_in_confcutdir(parent):
                conftestpath = parent / "conftest.py"
                if conftestpath.is_file():
                    ...

    with ``confcutdir`` at its default, which `Config._preparse` (l. 1424-1429) sets to
    ``self.inipath.parent`` when a config file was found and ``self.rootpath`` otherwise —
    i.e. rootdir in every case the v2 orchestrator produces.  ``_is_in_confcutdir`` is
    ``path not in confcutdir.parents``, so the conftest **at** rootdir is included and
    anything strictly above it is not.

    Divergence, deliberate: pytest reaches directories outside rootdir when an explicit
    ``--confcutdir`` says so.  The worker has no such option on the wire, so the walk stops
    at rootdir; a file outside rootdir gets no conftests at all rather than an unbounded
    walk to the filesystem root.
    """
    directory = path.parent if path.is_file() or path.suffix else path
    key = (directory, rootdir)
    cached = _conftest_chains.get(key)
    if cached is not None:
        return list(cached)
    chain: list[Path] = []
    for parent in (directory, *directory.parents):
        conftest = parent / "conftest.py"
        if conftest.is_file():
            chain.append(conftest)
        if parent == rootdir:
            break
    chain.reverse()
    _conftest_chains[key] = tuple(chain)
    return chain


#: ``conftest_chain`` per ``(directory, rootdir)``: pytest's ``_dirpath2confmods`` memo,
#: which likewise answers each directory once per session.
_conftest_chains: dict[tuple[Path, Path], tuple[Path, ...]] = {}


def import_conftest(path: Path, rootdir: Path) -> types.ModuleType:
    """Import one ``conftest.py`` under its real identity, cached by path.

    Port of `_pytest/config/__init__.py::_importconftest` (l. 687-737).  The load-bearing
    line is the one pytest annotates itself::

        # conftest.py files there are not in a Python package all have module
        # name "conftest", and thus conflict with each other. Clear the existing
        # before loading the new one, otherwise the existing one will be
        # returned from the module cache.
        pkgpath = resolve_package_path(conftestpath)
        if pkgpath is None:
            try:
                del sys.modules[conftestpath.stem]
            except KeyError:
                pass

    Without it, two sibling non-package directories each holding a ``conftest.py`` would
    give the second one an import-file mismatch — probed under pytest 8.4.2, which collects
    both happily, so the eviction is required for parity, not an optimisation.

    Consequence worth stating: ``sys.modules["conftest"]`` names *the most recently
    imported* non-package conftest, so a test module's own ``import conftest`` sees the one
    for its own directory only because the chain is imported immediately before the module.
    pytest has the identical hazard (it does not restore ``sys.modules`` either).
    """
    if (failure := _conftest_failures.get(path)) is not None:
        raise failure
    cached = _conftest_modules.get(path)
    if cached is not None:
        return cached
    if _resolve_package_path(path) is None:
        _ = sys.modules.pop(path.stem, None)
    module = import_test_module(path, rootdir)
    _conftest_modules[path] = module
    if _hookwire_mod is not None:
        try:
            _hookwire_mod.on_module(_relative_posix(path, rootdir), module, conftest=path)
        except BaseException as exc:
            _conftest_failures[path] = exc
            raise
    return module


def _conftest_baseid(conftest: Path, rootdir: Path) -> str:
    """The visibility id of a conftest's fixtures.

    Port of `_pytest/fixtures.py::FixtureManager.pytest_plugin_registered` (l. 1587-1600):
    the conftest's **directory**, relative to rootdir, posix-separated, with ``"."``
    normalised to ``""`` — pytest writes that normalisation out explicitly, because ``""``
    is the nodeid of the session and a rootdir conftest is visible to everything.
    """
    relative = _relative_posix(conftest.parent, rootdir)
    return "" if relative == "." else relative


def _register_builtin_fixtures(registry: FixtureRegistry) -> None:
    """Register this worker's builtins, at total visibility.

    The implementations live in :mod:`rustest._builtins` and are ports of pytest's own
    plugins — ``capsys``/``capfd`` of `_pytest/capture.py`, ``caplog`` of
    `_pytest/logging.py`, ``cache`` of `_pytest/cacheprovider.py`, ``tmp_path``/``tmpdir`` of
    `_pytest/tmpdir.py` + `_pytest/legacypath.py`, ``mocker`` of pytest-mock's plugin.  Each
    carries ``__rustest_fixture__`` metadata, so the ordinary
    :meth:`FixtureRegistry.parse_factories` path could read them; they are registered by name
    instead so that :data:`BUILTIN_FIXTURES` is the single list, and a fixture added to the
    module without being listed is simply not registered rather than silently shadowing a
    user's.

    ``baseid=""`` is pytest's "always matches" marker for a plugin-provided fixture
    (`FixtureDef.__init__`: "For other plugins, the baseid is the empty string").
    Registered first, so any user fixture of the same name shadows it — which is what
    pytest's furthest-to-nearest ordering does for plugin fixtures too.
    """
    xdist = (
        ("worker_id", "testrun_uid") if any(n == "xdist" for n, _ in _loaded_plugin_dists) else ()
    )
    for name in (*BUILTIN_FIXTURES, *xdist):
        if name == "cache" and _builtins.cache_provider_off:
            continue  # the provider's fixture: `fixture 'cache' not found`
        func = getattr(_builtins, name)
        registry.register(
            FixtureDef(
                name=name,
                func=cast(Callable[..., object], func),
                scope=cast(str, getattr(func, "__rustest_fixture_scope__", "function")),
                params=None,
                autouse=False,
                baseid="",
                argnames=tuple(_requested_argnames(func, name, None)),
            )
        )
    for name in _anyio_mod.FIXTURES if _anyio_mod is not None else ():
        func = getattr(_anyio_mod, name)
        registry.register(
            FixtureDef(
                name=name,
                func=cast(Callable[..., object], func),
                scope=cast(str, getattr(func, "__rustest_fixture_scope__", "function")),
                params=_fixture_param_cases(func, name),
                autouse=False,
                baseid="",
                argnames=tuple(_requested_argnames(func, name, None)),
            )
        )


def _builtin_registry() -> FixtureRegistry:
    """The builtins' :class:`FixtureDef` objects, minted once for the whole worker.

    Shared by every chain rather than per chain, because four builtins are ``scope="session"``
    (``tmp_path_factory``, ``tmpdir_factory``, ``cache``, ``pytestconfig``) and the value cache
    keys on the ``FixtureDef`` object: one object per worker is what makes ``tmp_path_factory``
    a single factory for the process, as `_pytest/tmpdir.py` gives one per session.  Two chains holding two objects would give a worker two base directories and two
    ``Cache`` instances, which is the same defect as the conftest one a level up.
    """
    global _builtins_registry
    if _builtins_registry is None:
        registry = FixtureRegistry()
        _register_builtin_fixtures(registry)
        _builtins_registry = registry
    return _builtins_registry


def _content_key(path: Path) -> tuple[str, str] | None:
    """``(path, sha256 of its bytes)`` — a cache key that goes stale when the file changes.

    ``None`` means "do not cache": a file that cannot be read (deleted or unreadable between
    the conftest walk and here) is keyed on nothing rather than on a guess, and the import
    that follows raises into :func:`collect_file` exactly as it did before.

    Hashing the *contents* is the conservative half of the contract.  The path alone already
    distinguishes ``pkg/conftest.py`` from ``pkg/sub/conftest.py``, which is the chain-mismatch
    case; what it cannot distinguish is the same path over different bytes.  For a cache whose
    hit means *sharing live session state*, "reuse unless provably identical" is the wrong
    default, so the rule is byte-identical or rebuild.

    **``normcase``, and it is load-bearing rather than tidy.**  :data:`_conftest_modules` keys
    on ``Path``, whose hash and equality are *case-insensitive* on Windows
    (``PurePath._str_normcase``), while ``as_posix()`` preserves case.  Without the ``normcase``
    the two caches disagree about identity for one file reached under two spellings -- and the
    realistic vector is not a typo, it is **drive-letter case**: ``c:\\repo`` and ``C:\\repo``
    both arrive from ordinary tooling.  The result was one conftest *module* (correct) behind
    two ``FixtureDef`` blocks (wrong), which resurrects exactly the per-file duplication this
    cache exists to remove: measured on a mixed-case argv, a session fixture ran its setup
    **twice** where pytest runs it once.  ``normcase`` is a no-op on POSIX, where the two
    spellings really are two files.
    """
    try:
        return (
            os.path.normcase(path.as_posix()),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )
    except OSError:
        return None


def _plugin_fixturedefs(name: str) -> tuple[FixtureDef, ...]:
    """One ``pytest_plugins``-named module's fixtures, parsed once per worker.

    Keyed on the **module name**, which is pytest's own plugin-registry key: `import_plugin`
    registers a plugin under its name and `FixtureManager.pytest_plugin_registered` parses it
    exactly once for the whole session, no matter how many conftests or modules named it.
    Re-parsing per file would mint fresh :class:`FixtureDef` objects and cost a plugin's
    session-scoped fixture the same per-file re-instantiation this module's conftest cache
    exists to remove.

    No content digest: the module is a `sys.modules` entry, so ``import_module`` answers with
    the same object for the rest of the process however the file on disk changes — a digest
    would key on bytes nothing will re-read.
    """
    cached = _plugin_fixturedefs_cache.get(name)
    if cached is not None:
        return cached
    if name in ("pytester", "_pytest.pytester"):
        # pytest's own plugin, and an in-process pytest: only pytest can run what uses it. A
        # test module's is that file's collection error, which the engine recognises by its
        # ending (`src/engine/execute.rs::PYTESTER_MARK`) and runs under pytest first
        # (B-lite); a conftest's is that conftest's import failure, the whole session's.
        raise ImportError(f"rustest could not import {name}: pytest's in-process test runner")
    module = importlib.import_module(name)
    if _hookwire_mod is not None:
        _hookwire_mod.on_module(name, module)
    # A placeholder first, so a plugin that names itself (or a cycle) ends here, as pytest's
    # registry ends it at an already-registered name.
    _plugin_fixturedefs_cache[name] = ()
    block = [*parse_fixturedefs(module, "")]
    # pytest registers a plugin's own `pytest_plugins` too (`import_plugin` -> `register` ->
    # `consider_module`), so a nested module's fixtures are visible and its hooks are named.
    for nested in _plugin_specs(_safe_getattr(module, "pytest_plugins", None)):
        block.extend(_plugin_fixturedefs(nested))
    _plugin_fixturedefs_cache[name] = tuple(block)
    return tuple(block)


def conftest_fixturedefs(conftest: Path, rootdir: Path) -> tuple[FixtureDef, ...]:
    """One conftest's contributed :class:`FixtureDef` objects, **reused across files**.

    This is the fix for the ``fixtures/session-scope`` divergence, and the whole of it is the
    reuse of the objects:

    * :attr:`FixtureRunner._cache` is ``dict[FixtureDef, _Cached]`` and :class:`FixtureDef` is
      ``@dataclass(eq=False)`` deliberately, so it keys on **object identity**, the way pytest
      keys off its own ``FixtureDef`` instance.
    * :func:`parse_fixturedefs` mints a fresh object per call.  Calling it once per file —
      which is what :func:`build_registry` used to do for the conftest chain too — presented a
      *different key for the same fixture* on every file, so a session-scoped conftest fixture
      missed the cache, re-ran once per file, and queued one teardown per file as well.  Two
      tests in one file shared it; two files did not.
    * Handing back the same objects makes the second file's lookup hit: one instance per
      worker, torn down once at Shutdown.  That is pytest-xdist's contract for session scope,
      and the same boundary the asyncio loops (keyed by scope *name*) have always had.

    **Keyed per conftest, not per chain**, which matters for the ordinary nested layout: a
    rootdir conftest's session fixture is one instance for the worker whether it is reached
    from ``tests/test_a.py`` or from ``tests/sub/test_b.py``, because both chains compose the
    *same* block for the rootdir conftest and their own for the rest.  Keying whole chains
    would have given that fixture one instance per distinct chain — closer than per file, but
    still not pytest's one.

    **Only ``session`` and ``package`` change.**  ``module``, ``class`` and ``function`` scope
    are unaffected because their values are evicted at a *boundary*, not by the key going
    stale: :meth:`FixtureRunner.note_module_boundary` drains the module bucket on every file
    change and :meth:`FixtureRunner._finish` deletes the cache entry as it drains.  A
    module-scoped conftest fixture is therefore still set up once per file even though its
    ``FixtureDef`` is now shared — pinned, because it is the half a reader expects this change
    to have broken.

    The import still goes through :func:`import_conftest` on every call, cache hit or miss, so
    the ``sys.modules`` bookkeeping a test module's own ``import conftest`` depends on is
    unchanged.
    """
    conftest_module = import_conftest(conftest, rootdir)
    key = _content_key(conftest)
    if key is not None:
        cached = _conftest_fixturedefs_cache.get(key)
        if cached is not None:
            return cached
    block = [*parse_fixturedefs(conftest_module, _conftest_baseid(conftest, rootdir))]
    for name in _plugin_specs(_safe_getattr(conftest_module, "pytest_plugins", None)):
        block.extend(_plugin_fixturedefs(name))
    if key is not None:
        _conftest_fixturedefs_cache[key] = tuple(block)
    return tuple(block)


def conftest_registry(path: Path, rootdir: Path) -> FixtureRegistry:
    """Builtins plus *path*'s conftest chain — a fresh registry over **shared** fixturedefs.

    The container is new every call, so a file's own module-level fixtures (registered on top
    of it by :func:`build_registry`) cannot leak sideways into a sibling.  What is shared is
    the :class:`FixtureDef` objects inside it: the builtins from :func:`_builtin_registry` and
    each conftest's block from :func:`conftest_fixturedefs`.  See the latter for why that
    sharing *is* session scope.
    """
    registry = _builtin_registry().child()
    for conftest in conftest_chain(path, rootdir):
        try:
            fixturedefs = conftest_fixturedefs(conftest, rootdir)
        except (*ABORT_EXCEPTIONS, _Skipped):
            raise
        except Exception as exc:
            # Still the collection error it always was (re-raised); also named, so a run that
            # may hand itself to pytest can: such a conftest usually needs the `_pytest`
            # internals this worker's shim does not provide, and pytest imports it fine.
            reason = traceback.format_exception_only(type(exc), exc)[-1].strip()
            _conftest_import_failures.add(
                f"rustest could not import {_relative_posix(conftest, rootdir)}: {reason}"
            )
            raise
        for fixturedef in fixturedefs:
            registry.register(fixturedef)
    return registry


def build_registry(path: Path, rootdir: Path) -> tuple[types.ModuleType, FixtureRegistry]:
    """Import one test file with its conftest chain and assemble its fixture registry.

    **The single entry point :func:`collect_file` uses**, so the path the tests exercise is
    the path production takes — there is no second, subtly different assembly to drift from.

    Order is load-bearing twice over:

    * *Conftests before the module*, as pytest loads them (they are plugins, resolved during
      ``_set_initial_conftests``, long before any test module is imported).  It is what makes
      a test module's own ``import conftest`` reach the object the registry just parsed —
      corpus ``fixtures/autouse``, and the shape of importing it twice, which this avoids.
    * *Builtins, then each conftest rootdir-down, then the module* — registration order **is**
      the shadowing rule, so ``defs[-1]`` is the nearest definition, which is what corpus
      ``fixtures/override-nearest`` asserts.

    All of it happens during collection, not at execute time, because the closure this feeds
    is what expands parametrized fixtures into separate nodeids.

    The builtin-plus-conftest half comes from :func:`conftest_registry`, whose *container* is
    private to this file but whose :class:`FixtureDef` objects are shared with every other file
    under the same conftests — see :func:`conftest_fixturedefs` for why that sharing is the
    whole of the session-scope fix.  Everything registered below lands on this file's own
    container and reaches nothing else.
    """
    registry = conftest_registry(path, rootdir)
    module = import_test_module(path, rootdir)
    # xunit module/function hooks, as autouse fixtures, registered **before** the module's
    # own fixtures — `Module.collect` calls `_register_setup_module_fixture` and
    # `_register_setup_function_fixture` at l. 554-555 and only then `parsefactories`
    # (l. 556). Autouse order is registration order, so the reverse makes `setup_function`
    # run *after* a user's autouse fixture. Measured: pytest
    # `['setup_function', 'fixture']`, rustest `['fixture', 'setup_function']`.
    module_baseid = _relative_posix(path, rootdir)
    for kind in ("module", "function"):
        for fixturedef in _xunit_fixturedefs(module, module_baseid, kind=kind):
            registry.register(fixturedef)
    registry.parse_factories(module, module_baseid)
    _register_declared_plugins(module, registry)
    return module, registry


def _plugin_specs(raw: object) -> list[str]:
    """``pytest_plugins`` as a list of module names, accepting pytest's two spellings.

    Port of `_pytest/config/__init__.py::_get_plugin_specs_as_list` (pytest 8.4.2): a single
    ``str`` is one name, a non-string sequence is a list of names, anything else is ignored
    here (pytest raises ``UsageError``; refusing the whole file over a malformed declaration
    would be a harsher failure than the feature warrants, and the fixtures it would have
    contributed then show up as an ordinary "fixture not found").
    """
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, (list, tuple)):
        return [str(name) for name in cast(Sequence[object], raw)]
    return []


def _register_declared_plugins(module: types.ModuleType, registry: FixtureRegistry) -> None:
    """Honour a module's ``pytest_plugins`` declaration by registering its fixtures.

    pytest reaches this through
    `_pytest/config/__init__.py::PytestPluginManager.consider_module` ->
    ``_import_plugin_specs(getattr(mod, "pytest_plugins", []))`` -> ``import_plugin`` ->
    ``register`` -> ``FixtureManager.pytest_plugin_registered`` -> ``parsefactories(plugin)``
    **with no nodeid**, which is why plugin fixtures are visible everywhere rather than only
    below the conftest that named them.  ``baseid=""`` reproduces that ("For other plugins,
    the baseid is the empty string" — `FixtureDef.__init__`).

    This is the *fixture* half of the plugin protocol. The hook half goes through the hook
    runtime: ``_hookwire.on_module`` registers the module, in import order, so the hooks it
    defines run natively where ``_hookshim.NATIVE_HOOKS`` has them, and any other hook it
    defines is a hand-off reason. A plugin that only supplies fixtures — the overwhelmingly
    common shape, and the one rustest's own ``tests/test_pytest_plugins_and_applymarker``
    exercises — needs nothing more.

    An unimportable plugin raises out of here into :func:`collect_file`, which turns it into a
    collection error entry for the file — the same treatment a broken ``import`` in the
    conftest itself gets.

    Only *test modules* reach this; a conftest's declaration is honoured inside
    :func:`conftest_fixturedefs`, so that its plugins' fixturedefs are cached alongside the
    conftest's own.  Both routes go through :func:`_plugin_fixturedefs`, so a plugin is parsed
    once per worker either way.
    """
    for name in _plugin_specs(_safe_getattr(module, "pytest_plugins", None)):
        for fixturedef in _plugin_fixturedefs(name):
            registry.register(fixturedef)


def _build_entry(
    rel_path: str,
    parts: tuple[str, ...],
    param_id: str | None,
    marks: list[MarkSpec],
    fixtures: list[str],
    block_segment: str | None = None,
    keywords: Sequence[str] = (),
    needs: Sequence[str] = (),
) -> CollectedTestDict:
    """Assemble one ``CollectedTest``, omitting every empty optional field.

    ``class_name`` carries the whole class chain (``TestBox.TestInner``), which is
    identical to the innermost class name for every non-nested case; ``qualname``
    already carries the same chain plus the function name.

    For a documentation code block the qualname carries a leading block segment that
    `class_name` deliberately does not, so the two are not derivable from each other.

    This is the **only** place a :class:`MarkSpec` is projected onto the wire, so the
    lossy ``_json_safe`` step cannot leak into the copy the execute half evaluates.
    """
    id_parts = (block_segment, *parts) if block_segment is not None and block_segment else parts
    entry: CollectedTestDict = {
        "id": build_nodeid(rel_path, id_parts, param_id),
        "path": rel_path,
        "qualname": ".".join(id_parts),
    }
    # `class_name` is derived from `parts` ALONE, never from `id_parts`. A block segment
    # here would give every module-level test in a block a phantom class, and
    # `FixtureRunner.note_test_boundary` uses `class_name` as the class-scope teardown
    # boundary -- so a class-scoped fixture would be reused across tests that must each
    # get their own. This asymmetry is deliberate; see the doc-block execution spec.
    if len(parts) > 1:
        entry["class_name"] = ".".join(parts[:-1])
    if param_id is not None:
        entry["param_id"] = param_id
    if marks:
        entry["marks"] = [spec.to_wire() for spec in marks]
    if fixtures:
        entry["fixtures"] = fixtures
    if keywords:
        entry["keywords"] = list(keywords)
    if needs:
        entry["needs"] = list(needs)
    return entry


#: ``(entry point, distribution)`` of the plugins pytest would load here (``handle_init``).
_loaded_plugin_dists: list[tuple[str, str]] = []

#: ``_hookshim._PLUGIN_USES`` for the plugins pytest would load here (``handle_init``).
_loaded_plugin_uses: dict[str, tuple[frozenset[str], frozenset[str]]] = {}
#: :mod:`rustest._anyio` when anyio's plugin is loaded and its runner is usable; else ``None``.
_anyio_mod: Any = None


def _anyio_usefixtures(func: object, marks: Sequence[MarkSpec]) -> list[str]:
    """anyio's ``pytest_pycollect_makeitem``: an ``async def`` test marked ``anyio`` (itself,
    its class or its module) is marked ``usefixtures("anyio_backend")``.

    ponytail: the name lands after every other ``usefixtures`` name, where pytest puts it
    among the function's own marks; the order of id components differs only when a class or
    module ``usefixtures`` names another parametrized fixture.
    """
    if _anyio_mod is None or not any(mark.name == "anyio" for mark in marks):
        return []
    inner = getattr(getattr(func, "hypothesis", None), "inner_test", func)
    return ["anyio_backend"] if inspect.iscoroutinefunction(inner) else []


def _plugin_needs(marks: Sequence[MarkSpec], closure: "FixtureClosure | None") -> list[str]:
    """What this test uses of a plugin in :data:`_loaded_plugin_uses`: its mark, or one of its
    fixtures in the closure that nothing here defines, or whose definition here requests it in
    turn (``def faker(faker)``, syrupy's ``def snapshot(snapshot)``). anyio's ``anyio_backend``
    counts however it is defined, because anyio acts on the name."""
    from ._hookshim import _NAME_KEYED_FIXTURES

    names = {mark.name for mark in marks}
    used: set[str] = set()
    if closure is not None:
        for name in closure.names:
            defs = closure.arg2defs.get(name)
            if not defs or name in defs[-1].argnames or name in _NAME_KEYED_FIXTURES:
                used.add(name)
    return [
        f"the pytest plugin {plugin} is used ({what} {name!r}), and rustest does not run it"
        for plugin, (plugin_marks, fixtures) in _loaded_plugin_uses.items()
        for what, name in (
            *(("mark", n) for n in sorted(plugin_marks & names)),
            *(("fixture", n) for n in sorted(fixtures & used)),
        )
    ]


@contextlib.contextmanager
def _timeout(marks: Sequence[MarkSpec]) -> Generator[None, None, None]:
    """pytest-timeout, when the plugin is installed: a bound on the whole test, fixtures
    included.  The closest ``timeout`` mark gives the seconds and the method; what it leaves
    out comes from ``PYTEST_TIMEOUT``, then the ``timeout`` and ``timeout_method`` ini keys
    (which the CLI passes down in ``RUSTEST_TIMEOUT_INI``), as in the plugin.

    As the plugin does: where ``SIGALRM`` exists the test fails with the plugin's message; with
    the ``thread`` method, or on Windows, every thread's stack is dumped and the process ends
    (here a worker, whose death the orchestrator reports).  ``--timeout``, ``session_timeout``
    and ``timeout_func_only`` are still pytest's (``_fallback.autoload_reasons``).
    """
    if "timeout" not in _loaded_plugin_uses:
        yield
        return
    mark = next((m for m in marks if m.name == "timeout"), None)
    args: Sequence[Any] = mark.args if mark is not None else ()
    kwargs: Mapping[str, Any] = mark.kwargs if mark is not None else {}
    ini_seconds, _, ini_method = os.environ.get("RUSTEST_TIMEOUT_INI", "").partition("\n")
    raw: Any = args[0] if args else kwargs.get("timeout")
    if raw is None:
        raw = os.environ.get("PYTEST_TIMEOUT") or ini_seconds
    try:
        seconds = float(raw)
    except (TypeError, ValueError):  # ponytail: the plugin makes a bad value a usage error
        seconds = 0.0
    # ponytail: `func_only=True` times the body alone, which this window cannot; such a test
    # runs with no timer rather than a wrong one.
    if seconds <= 0 or kwargs.get("func_only"):
        yield
        return
    method = (args[1] if len(args) > 1 else kwargs.get("method")) or ini_method
    import signal
    import threading

    alarm = getattr(signal, "SIGALRM", None)
    if (
        alarm is not None
        and method != "thread"
        and threading.current_thread() is threading.main_thread()
    ):

        def expired(signum: int, frame: object) -> None:
            from .decorators import fail

            fail(f"Timeout (>{seconds}s) from pytest-timeout.")

        previous = signal.signal(alarm, expired)
        signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            _ = signal.signal(alarm, previous)
        return

    def dump_and_exit() -> None:
        import faulthandler

        stream = sys.__stderr__ or sys.stderr
        _ = stream.write(f"\n+++ Timeout (>{seconds}s) from pytest-timeout +++\n")
        faulthandler.dump_traceback(file=stream)
        os._exit(1)

    timer = threading.Timer(seconds, dump_and_exit)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()


def _function_attrs(func: object, has_marks: bool) -> list[str]:
    """The keys of the test function's ``__dict__`` as pytest sees them: ``pytestmark`` when a
    decorator marked it, where rustest's own ``__rustest_*`` attributes stand in for it."""
    attributes = cast("dict[object, object]", _safe_getattr(func, "__dict__", None) or {})
    names = {key for key in attributes if isinstance(key, str) and not key.startswith("__rustest_")}
    if has_marks:
        names.add("pytestmark")
    return sorted(names)


def _function_keywords(func: object, has_marks: bool, parametrized: bool) -> list[str]:
    """The names pytest's ``KeywordMatcher`` takes from a test beyond its node names and its
    marks' names: :func:`_function_attrs`, and ``parametrize``, the mark name pytest's
    ``iter_markers`` yields for a parametrized test, which rustest's collector consumes."""
    return sorted({*_function_attrs(func, has_marks), *(["parametrize"] if parametrized else [])})


@dataclass(frozen=True)
class _CollectContext:
    """The per-file state every collection helper needs, threaded instead of global."""

    module: types.ModuleType
    path: Path
    rel_path: str
    naming: Naming
    plans: list[ExecutionPlan]
    #: Collection reads exactly one thing from it -- :attr:`AsyncioConfig.mode`, which
    #: decides whether an async generator test is xfailed (:func:`_async_generator_xfail`).
    #: Carried on the context rather than passed down the four call levels that separate
    #: :func:`collect_module` from :func:`_collect_function`.
    asyncio: AsyncioConfig = _DEFAULT_ASYNCIO
    #: Set only when the module under collection is a documentation code block. Reaches
    #: `_build_entry`'s id/qualname and `ExecutionPlan.block_segment`, and deliberately
    #: never `class_name` -- see `_build_entry`'s docstring.
    block_segment: str | None = None


def _chain_cases(first: list[_Case], second: list[_Case]) -> list[_Case]:
    """Two ``metafunc.parametrize`` calls in a row: the first call's id component leads and its
    cases vary slowest."""
    return [
        (
            f"{a_id}-{b_id}",
            {**a_values, **b_values},
            (*a_marks, *b_marks),
            (*a_routed, *b_routed),
        )
        for a_id, a_values, a_marks, a_routed in first
        for b_id, b_values, b_marks, b_routed in second
    ]


class _Definition:
    """``metafunc.definition``: the test function's marks, closest first."""

    def __init__(self, name: str, marks: Sequence[MarkSpec]) -> None:
        super().__init__()
        self.name = name
        self._marks = tuple(marks)

    def iter_markers(self, name: str | None = None) -> Iterator[MarkSpec]:
        return (mark for mark in self._marks if name is None or mark.name == name)

    def get_closest_marker(self, name: str, default: object = None) -> object:
        return next(self.iter_markers(name), default)


class Metafunc:
    """pytest's ``Metafunc``, as a ``pytest_generate_tests`` hook uses it: what the test is and
    asks for, and :meth:`parametrize`, which records cases exactly as a ``parametrize`` mark
    would have declared them."""

    def __init__(
        self,
        func: types.FunctionType,
        cls: type | None,
        module: types.ModuleType,
        config: object,
        fixturenames: Sequence[str],
        marks: Sequence[MarkSpec],
    ) -> None:
        super().__init__()
        self.function = func
        self.cls = cls
        self.module = module
        self.config = config
        self.fixturenames = list(fixturenames)
        self.definition = _Definition(func.__name__, marks)
        self.cases: list[_Case] | None = None
        self.indirect: frozenset[str] = frozenset()

    def parametrize(
        self,
        argnames: str | Sequence[str],
        argvalues: Any,
        indirect: bool | Sequence[str] = False,
        ids: Any = None,
        scope: str | None = None,
    ) -> None:
        if scope not in (None, "function"):
            # pytest reorders the session's tests by such a parameter's scope.
            _generate_refusals.add(
                f"{HOOK_REASON_PREFIX}a pytest_generate_tests hook calls"
                + f" metafunc.parametrize(scope={scope!r}), which rustest's hook runtime does"
                + " not support"
            )
        from . import decorators

        def holder() -> None: ...

        _ = decorators.parametrize(argnames, list(argvalues), ids=ids, indirect=indirect)(holder)
        new = _parametrization(holder) or []
        self.indirect |= _indirect_names(holder)
        self.cases = new if self.cases is None else _chain_cases(self.cases, new)


#: How the engine recognises a whole hand-off reason from the hook runtime
#: (``_hookwire.REASON_PREFIX``, ``collect.rs::HOOK_RUNTIME_PREFIX``).
HOOK_REASON_PREFIX: Final = "rustest's hook runtime: "
#: Reasons a ``pytest_generate_tests`` hook gave this worker to hand the session to pytest.
_generate_refusals: set[str] = set()


def _generated_cases(
    func: types.FunctionType,
    owner: type | None,
    marks: Sequence[MarkSpec],
    fixturenames: Callable[[], Sequence[str]],
    context: _CollectContext,
) -> tuple[list[_Case] | None, list[_Case] | None, frozenset[str]]:
    """Run every ``pytest_generate_tests`` that applies to *func*; returns the cases that come
    before the fixture parameters in a node id, those that come after, and the indirect names.

    pytest's order, probed on 8.4.2 (``test_all[M1-lowid-f1-T1-k1]``): the test class's method,
    the module's function, the conftests loaded during collection (nearest first), then
    ``FixtureManager``'s fixture parameters, the initial conftests and plugins, and last the
    ``parametrize`` marks.
    """
    module_hook = _safe_getattr(context.module, "pytest_generate_tests", None)
    class_hook = _safe_getattr(owner, "pytest_generate_tests", None) if owner is not None else None
    hooks = _hookwire_mod.hook_runner() if _hookwire_mod is not None else None
    conftest_hooks = hooks is not None and hooks.implements("pytest_generate_tests")
    if not (callable(module_hook) or callable(class_hook) or conftest_hooks):
        return None, None, frozenset()

    config = hooks.config if hooks is not None else _builtins.current_config()
    directory = _directory_key(context.path)
    names = fixturenames()

    def metafunc() -> Metafunc:
        return Metafunc(func, owner, context.module, config, names, marks)

    lead, trail = metafunc(), metafunc()
    if callable(class_hook) and owner is not None:
        getattr(owner(), "pytest_generate_tests")(lead)
    if callable(module_hook):
        _ = module_hook(lead)
    if hooks is not None and conftest_hooks:
        hooks.generate_tests(directory, lead, initial=False)
        hooks.generate_tests(directory, trail, initial=True)
    return lead.cases, trail.cases, lead.indirect | trail.indirect


def _collect_function(
    obj: object,
    name: str,
    parts: tuple[str, ...],
    owner: type | None,
    outer_marks: list[MarkSpec],
    registry: FixtureRegistry,
    context: _CollectContext,
    outer_cases: list[_Case] | None = None,
    outer_indirect: frozenset[str] = frozenset(),
) -> list[CollectedTestDict]:
    """Port of `_pytest/python.py::pytest_pycollect_makeitem`'s function branch.

    A matching name that is not a function warns and collects nothing; ``__test__ =
    False`` hides it; a generator function is a hard ``fail()`` in pytest, i.e. a
    collection error for the whole module.

    **Parametrization is the cross product of the fixture dimensions and the decorator
    cases**, in that order, with the last dimension varying fastest — which is what
    `Metafunc.parametrize` produces by looping ``for callspec in self._calls`` outside and
    ``for param in parametersets`` inside, and therefore what :func:`itertools.product`
    produces here.  Fixture components come first because pluggy runs
    ``FixtureManager.pytest_generate_tests`` before ``python.py``'s (probed:
    ``test_mixed[1-7]`` for ``@parametrize("direct", [7, 8])`` over a ``params=[1, 2]``
    fixture).  This is the change that expands corpus ``fixtures/parametrized-fixture``
    into ``test_number[1]``/``test_number[2]``.

    Limitation: pytest additionally unwraps ``functools.partial``/``__wrapped__``
    chains via ``get_real_func`` before deciding "not a function"; this port checks
    the unwrapped attribute only, so a ``functools.partial`` test object is skipped
    where pytest would collect it.
    """
    func = _unwrap(obj)
    if not inspect.isfunction(func):
        return []
    if _safe_getattr(func, "__test__", True) is False:
        return []
    if inspect.isgeneratorfunction(func):
        raise CollectionRefusal(
            f"'yield' keyword is allowed in fixtures, but not in tests ({name})"
        )

    func_marks = _mark_specs(func)
    marks = func_marks + outer_marks
    # `plugin.py` l. 609-613: auto mode marks every async function, and only a marked item is
    # converted into the plugin's own item class.  The two together are "is this an asyncio
    # test", and that is the only thing collection needs the mode for.
    is_asyncio_test = context.asyncio.mode != "strict" or _asyncio_mark(marks) is not None
    async_generator_mark = _async_generator_xfail(func, name, is_asyncio_test)
    if async_generator_mark is not None:
        marks = [async_generator_mark, *marks]
    full_parts = (*parts, name)
    func_mark_total = len(func_marks) + (1 if async_generator_mark is not None else 0)
    own_cases = _parametrization(_parametrize_source(func))
    if outer_cases is not None and outer_cases:
        cases = (
            list(outer_cases) if own_cases is None else _cross_product_cases(outer_cases, own_cases)
        )
    else:
        cases = own_cases
    argnames = _requested_argnames(func, name, owner)
    # `pytest_generate_tests`, shown the names pytest's hook sees: the closure before any
    # parametrization prunes it.
    usefixtures = [*usefixtures_names(marks), *_anyio_usefixtures(func, marks)]
    lead_cases, trail_cases, generated_indirect = _generated_cases(
        func,
        owner,
        marks,
        lambda: build_closure(registry, argnames, usefixtures=usefixtures).names,
        context,
    )
    if trail_cases is not None:
        cases = trail_cases if cases is None else _chain_cases(trail_cases, cases)
    no_case: tuple[None, Mapping[str, object], tuple[MarkSpec, ...], tuple[_Indirect, ...]]
    no_case = (None, {}, (), ())
    lead = [no_case] if lead_cases is None else lead_cases
    direct_cases = [no_case] if cases is None else cases
    parametrized = frozenset(
        name for _case_id, values, _m, _r in (*direct_cases, *lead) for name in values
    )
    # `outer_indirect` carries a **class-level** `@parametrize(..., indirect=[...])`, whose
    # metadata `decorators.py::parametrize` wrote onto the class object where a method cannot
    # see it -- functions do not inherit class attributes, so reading only the function's
    # own metadata hands a class-level indirect parameter's methods the raw value instead of
    # the fixture's return.
    # Threaded explicitly for the same reason `outer_cases` is, and it composes through
    # nested classes for free.
    indirect = (
        _indirect_names(_parametrize_source(func)) | outer_indirect | generated_indirect
    ) & parametrized
    # `_pytest/fixtures.py::FixtureManager.getfixtureinfo` passes
    # `_get_direct_parametrize_args`, which is the **direct** names only
    # (`_pytest/python.py::Metafunc._get_direct_parametrize_args` filters on
    # `_params_directness[...] == "direct"`). An *indirect* name must keep its fixturedefs,
    # because routing the value through that fixture is the whole feature.
    direct_argnames = parametrized - indirect

    closure = build_closure(
        registry,
        argnames,
        ignore_args=direct_argnames,
        usefixtures=usefixtures,
    )
    # Both direct and indirect names are excluded here: pytest skips a fixture's own
    # `params=` whenever "the test itself parametrizes using this argname"
    # (`FixtureManager.pytest_generate_tests`), and an indirect `@parametrize` is still the
    # test parametrizing it.
    # pytest validates this on the Metafunc, i.e. after the closure is known, and so does
    # this: `closure.names` is the port of `metafunc.fixturenames`.
    _validate_if_using_arg_names(
        func, name, owner, parametrized, indirect, frozenset(closure.names)
    )
    dimensions = fixture_param_dimensions(closure, parametrized)
    hypothesis_mark = _hypothesis_mark(func)
    # A decorator leaves `pytestmark` on the function; a class's `@parametrize` does not.
    has_function_marks = bool(func_marks) or own_cases is not None
    is_parametrized = cases is not None or lead_cases is not None
    keywords = _function_keywords(func, has_function_marks, is_parametrized)

    entries: list[CollectedTestDict] = []
    for (lead_id, lead_values, lead_marks, lead_routed), positions in itertools.product(
        lead, itertools.product(*(range(len(values)) for _name, values in dimensions))
    ):
        combination = [
            values[index] for (_name, values), index in zip(dimensions, positions, strict=True)
        ]
        drawn = dict(zip((name for name, _values in dimensions), positions, strict=True))
        fixture_ids = [param_id for param_id, _value, _marks in combination]
        fixture_params = {
            dimension[0]: value for dimension, (_id, value, _marks) in zip(dimensions, combination)
        }
        # A `pytest.param(..., marks=...)` inside a fixture's `params=` marks the tests that
        # draw that value, exactly as one inside `@parametrize` marks its own case.
        fixture_marks = [mark for _id, _value, marks in combination for mark in marks]
        for case_id, own_values, own_marks, own_routed in direct_cases:
            case_values = {**lead_values, **own_values}
            case_marks = (*lead_marks, *own_marks)
            id_parts = [
                *([] if lead_id is None else [lead_id]),
                *fixture_ids,
                *([] if case_id is None else [case_id]),
            ]
            param_id = "-".join(id_parts) if id_parts else None
            # `iter_markers` order: the item's own marks (the function's, then the callspec's
            # -- fixture params', then the parameter set's) before the class's and module's,
            # so a per-case `xfail` is closer than a module `pytestmark` one, as in pytest.
            own = [*marks[:func_mark_total], *fixture_marks, *case_marks, *hypothesis_mark]
            case_all_marks = [*own, *marks[func_mark_total:]]
            entry = _build_entry(
                context.rel_path,
                full_parts,
                param_id,
                case_all_marks,
                _fixture_names(func, name, owner, frozenset(case_values) - indirect),
                block_segment=context.block_segment,
                keywords=keywords,
                needs=_plugin_needs(case_all_marks, closure) if _loaded_plugin_uses else (),
            )
            entries.append(entry)
            context.plans.append(
                ExecutionPlan(
                    id=entry["id"],
                    path=context.path,
                    module=context.module,
                    parts=full_parts,
                    func=func,
                    owner=owner,
                    closure=closure,
                    block_segment=context.block_segment,
                    # An indirect name's value rides here, keyed by the fixture it is routed
                    # to, which is exactly where `SubRequest.__init__` looks for
                    # `request.param` and where `_resolve_active` reads its per-parameter
                    # cache key. Nothing else has to change for teardown-per-parameter and
                    # for a wider-scoped fixture to be rebuilt once per value.
                    fixture_params={
                        **fixture_params,
                        **{key: value for key, value in case_values.items() if key in indirect},
                    },
                    direct_params={
                        key: value for key, value in case_values.items() if key not in indirect
                    },
                    argnames=tuple(argnames),
                    marks=tuple(case_all_marks),
                    record_marks=(*func_marks, *fixture_marks, *case_marks, *outer_marks),
                    record_own=len(func_marks) + len(fixture_marks) + len(case_marks),
                    record_kind="markdown" if bool(context.block_segment) else "function",
                    parametrized=is_parametrized,
                    func_mark_count=len(own),
                    has_function_marks=has_function_marks,
                    high_scope_params=_high_scope_params(closure, lead_routed, drawn, own_routed),
                )
            )
    return entries


def _unittest_class_registry(
    cls: type,
    parts: tuple[str, ...],
    registry: FixtureRegistry,
    context: _CollectContext,
) -> FixtureRegistry:
    """The registry a ``TestCase``'s methods resolve against.

    A **child** of the module's, exactly as `_pytest/python.py::Class.collect` uses a child
    nodeid, carrying at most one extra fixture: the class-scoped autouse wrapper around
    ``setUpClass``/``tearDownClass`` (`_pytest/unittest.py` l. 116-170).

    pytest skips registering it entirely for a ``@unittest.skip``-decorated class (l. 92-96)
    — ``TestCase.run`` reports that skip itself, and building the class would run
    ``setUpClass`` for a class nobody is going to test.  Ported, so a skipped class with a
    deliberately-exploding ``setUpClass`` still reports SKIPPED rather than ERROR.

    **Three fixtures, not one — MECHANISM M4.**  ``UnitTestCase.collect`` (l. 85-96) calls
    *three* registrars in a row, and rustest used to port only the middle one::

        self._register_unittest_setup_method_fixture(cls)   # setup_method  / teardown_method
        self._register_unittest_setup_class_fixture(cls)    # setUpClass    / tearDownClass
        self._register_setup_class_fixture()                # setup_class   / teardown_class

    The first and third are pytest's **xunit** hooks, and a ``TestCase`` subclass gets them
    *as well as* unittest's native ones. Nothing about the class opts in; inheriting
    ``unittest.TestCase`` does not opt a suite out of pytest's own vocabulary.

    dateutil's ``tests/test_parser.py::ParserTest`` is exactly that shape: it declares its
    shared state in ``@classmethod def setup_class(cls)`` — the pytest spelling — so under
    rustest ``cls.tzinfos``/``brsttz``/``default``/``uni_str``/``str_str`` were never
    assigned, and precisely the 8 tests of ~240 in the class that read one of the five failed
    with ``AttributeError``. The failure set was self-confirming: every test that never
    touched class state passed.

    ``setup_method`` is registered through :func:`_unittest_setup_method_fixture` rather than
    through :func:`_xunit_fixturedefs` because pytest uses a *different* function for the
    ``TestCase`` case (l. 174-200) whose call convention is not the same: it passes
    ``(instance, request.function)`` unconditionally, where the plain-class version
    (`python.py::_register_setup_method_fixture`) goes through
    ``_call_with_optional_argument``. ``setup_class``, by contrast, IS the plain-class
    registrar — pytest calls `Class._register_setup_class_fixture` itself — so it reuses
    :func:`_xunit_fixturedefs` verbatim.

    Note what is *not* registered: ``setup_function``/``teardown_function``, which pytest
    scopes to module-level functions and stands down inside any class.
    """
    class_registry = registry.child()
    if _is_unittest_skipped(cls):
        return class_registry
    baseid = f"{context.rel_path}::{'::'.join(parts)}"
    defs: list[FixtureDef] = []

    method_fixture = _unittest_setup_method_fixture(cls)
    if method_fixture is not None:
        defs.append(
            FixtureDef(
                name=f"_unittest_setup_method_fixture_{cls.__qualname__}",
                func=method_fixture,
                scope="function",
                params=None,
                autouse=True,
                baseid=baseid,
                argnames=("request",),
                needs_instance=False,
            )
        )

    fixture = _unittest_class_fixture(cls)
    if fixture is not None:
        defs.append(
            FixtureDef(
                name=f"_unittest_setUpClass_fixture_{cls.__qualname__}",
                func=fixture,
                scope="class",
                params=None,
                autouse=True,
                baseid=baseid,
                argnames=(),
            )
        )

    # `_register_setup_class_fixture()` — the *plain-class* xunit pair, reached here because
    # `UnitTestCase.collect` calls it on a TestCase too.
    defs.extend(_xunit_fixturedefs(cls, baseid, kind="class"))

    for definition in defs:
        class_registry.register(definition)
    return class_registry


def _unittest_setup_method_fixture(cls: type) -> Callable[..., Iterator[None]] | None:
    """``setup_method``/``teardown_method`` on a ``TestCase``, or ``None``.

    Port of `_pytest/unittest.py::UnitTestCase._register_unittest_setup_method_fixture`
    (l. 172-200).  Three details are pytest's and none is incidental:

    * the hooks are found with a plain ``getattr``, **not** ``_get_first_non_fixture_func``
      — pytest uses the bare form here, so a ``setup_method`` that is also a fixture is
      still called as a hook on a ``TestCase`` (it would not be on a plain class);
    * they are called as ``setup(self, request.function)`` with **both** arguments always,
      never through ``_call_with_optional_argument``. A ``TestCase``'s ``setup_method`` that
      takes only ``self`` is a ``TypeError`` under pytest, and reproducing that is the point
      of porting rather than paraphrasing;
    * a ``@unittest.skip``-decorated *instance* raises ``skip.Exception`` from the fixture,
      before ``setup_method`` runs.

    ``self`` is ``request.instance``, which is the instance the body will run on — see
    :meth:`FixtureRunner.build_instance` for why that is now true.
    """
    setup = _safe_getattr(cls, "setup_method", None)
    teardown = _safe_getattr(cls, "teardown_method", None)
    if setup is None and teardown is None:
        return None

    def unittest_setup_method_fixture(request: object) -> Iterator[None]:
        instance = _safe_getattr(request, "instance", None)
        if _is_unittest_skipped(instance):
            raise _Skipped(cast("str | None", _safe_getattr(instance, "__unittest_skip_why__", "")))
        function = _safe_getattr(request, "function", None)
        if setup is not None:
            cast("Callable[..., object]", setup)(instance, function)
        yield
        if teardown is not None:
            cast("Callable[..., object]", teardown)(instance, function)

    return unittest_setup_method_fixture


def _collect_unittest_class(
    cls: type,
    name: str,
    parts: tuple[str, ...],
    outer_marks: list[MarkSpec],
    registry: FixtureRegistry,
    context: _CollectContext,
) -> list[CollectedTestDict]:
    """Port of `_pytest/unittest.py::UnitTestCase.collect` — the discovery half only.

    Names come from ``unittest.TestLoader().getTestCaseNames(cls)``, which applies
    ``testMethodPrefix`` and **sorts** them (``sortTestMethodsUsing``); probed, and
    ``test_zeta``/``test_alpha`` really do come back alphabetically, unlike a plain
    class.  Nothing is instantiated and nothing is run.

    ``UnitTestCase.nofuncargs = True``, so these items take no fixtures — the
    ``fixtures`` field is left empty rather than filled from the signature, and the
    :class:`ExecutionPlan` carries an empty closure so Task 3's execute path can tell a
    ``TestCase`` method (which it must drive through ``unittest``) from a plain function.

    The ``runTest`` fallback is **only** reached when the loop yielded nothing, and it is
    never itself subject to the ``__test__`` filter — pytest sets ``foundsomething = True``
    *after* that filter and then checks ``if not foundsomething``.  Probed: a ``TestCase``
    whose only ``test_*`` method carries ``__test__ = False`` and which also defines
    ``runTest`` collects as ``Legacy::runTest`` under pytest 8.4.2.  (pytest additionally
    skips ``twisted.trial``'s inherited ``runTest``; twisted is not in scope here.)
    """
    if _safe_getattr(cls, "__test__", True) is False:
        return []

    class_marks = _mark_specs(cls, consider_mro=True) + outer_marks
    child_parts = (*parts, name)
    class_registry = _unittest_class_registry(cls, child_parts, registry, context)
    closure = build_closure(class_registry, (), usefixtures=usefixtures_names(class_marks))
    loader = unittest.TestLoader()
    entries: list[CollectedTestDict] = []

    def record(method_name: str, method: object) -> None:
        decorated = _mark_specs(method)
        marks = [*decorated, *_hypothesis_mark(method), *class_marks]
        entry = _build_entry(
            context.rel_path,
            (*child_parts, method_name),
            None,
            marks,
            [],
            block_segment=context.block_segment,
            keywords=_function_keywords(method, bool(decorated), False),
            needs=_plugin_needs(marks, None) if _loaded_plugin_uses else (),
        )
        entries.append(entry)
        context.plans.append(
            ExecutionPlan(
                id=entry["id"],
                path=context.path,
                module=context.module,
                parts=(*child_parts, method_name),
                func=None,
                owner=cls,
                closure=closure,
                fixture_params={},
                direct_params={},
                argnames=(),
                marks=tuple(marks),
                unittest_case=cls,
                unittest_method=method_name,
                block_segment=context.block_segment,
                record_marks=tuple(marks),
                record_own=None,
                record_kind="unittest",
                func_mark_count=0,
            )
        )

    for method_name in loader.getTestCaseNames(cast(type[unittest.TestCase], cls)):
        method = _safe_getattr(cls, method_name, None)
        if _safe_getattr(method, "__test__", True) is False:
            continue
        record(method_name, _unwrap(method))

    if not entries and getattr(cls, "runTest", None) is not None:
        record("runTest", _unwrap(getattr(cls, "runTest")))
    return entries


def _collect_class(
    cls: type,
    name: str,
    parts: tuple[str, ...],
    outer_marks: list[MarkSpec],
    registry: FixtureRegistry,
    context: _CollectContext,
    outer_cases: list[_Case] | None = None,
    outer_indirect: frozenset[str] = frozenset(),
) -> list[CollectedTestDict]:
    """Port of `_pytest/python.py::Class.collect`.

    A class with an ``__init__`` or a ``__new__`` is refused — pytest emits
    ``PytestCollectionWarning("cannot collect test class ... because it has a
    __init__ constructor")`` and returns ``[]``, **without** failing the run (corpus
    ``collection/class-collection``) -- unless a ``filterwarnings`` ``error`` turns the
    warning into the collection error it then is.

    Fixtures defined in the class body are registered into a **child** registry
    (`_pytest/python.py::Class.collect` l. 772: ``parsefactories(self.newinstance(),
    self.nodeid)``), so they are visible to this class's methods and to nothing else —
    including the module-level tests collected before it.  pytest parses them off an
    *instance*; this parses them off the class with the ``getattr_static`` staticmethod
    rule already used for test methods, which avoids instantiating a class during
    collection for the same result.
    """
    if _safe_getattr(cls, "__test__", True) is False:
        return []
    if _hasinit(cls) or _hasnew(cls):
        from .compat.pytest import PytestCollectionWarning

        constructor = "__init__" if _hasinit(cls) else "__new__"
        parent = "::".join((context.rel_path, *parts))
        warn_at_node(
            cls,
            PytestCollectionWarning(
                f"cannot collect test class {cls.__name__!r} because it has a "
                + f"{constructor} constructor (from: {parent})"
            ),
        )
        return []

    class_marks = _mark_specs(cls, consider_mro=True) + outer_marks
    child_parts = (*parts, name)
    class_registry = registry.child()
    class_baseid = f"{context.rel_path}::{'::'.join(child_parts)}"
    # ...and the class/method pair, which `Class.collect` registers at l. 769-770 — again
    # *before* `parsefactories` (l. 772), which is what puts `setup_method` ahead of a
    # class-body autouse fixture.
    for kind in ("class", "method"):
        for fixturedef in _xunit_fixturedefs(cls, class_baseid, kind=kind):
            class_registry.register(fixturedef)
    class_registry.parse_factories(cls, class_baseid, cls)
    # A class-level `@parametrize` writes its cases onto the **class object**
    # (`decorators.py::parametrize` is target-agnostic), where a method cannot see them:
    # functions do not inherit class attributes.  So the cases are read here and handed down
    # explicitly, which is also what keeps them out of `_parametrization(func)` and stops the
    # same dimension being counted twice.  `_safe_getattr` walks the MRO, so a subclass of a
    # parametrized class inherits the parametrization exactly as it inherits pytest's marks.
    parametrized_cls = _pytestmark_parametrized(cls)
    class_cases = _parametrization(parametrized_cls)
    if class_cases is not None:
        outer_cases = (
            class_cases if outer_cases is None else _cross_product_cases(outer_cases, class_cases)
        )
    # ...and the same for `indirect=`, which rides on the same decorator and therefore lands
    # on the same object.
    outer_indirect = outer_indirect | _indirect_names(parametrized_cls)
    entries: list[CollectedTestDict] = []
    for member_name, member in _mro_ordered_members(cls):
        entries.extend(
            _make_items(
                member,
                member_name,
                child_parts,
                cls,
                class_marks,
                class_registry,
                context,
                outer_cases,
                outer_indirect,
            )
        )
    return entries


def _make_items(
    obj: object,
    name: str,
    parts: tuple[str, ...],
    owner: type | None,
    outer_marks: list[MarkSpec],
    registry: FixtureRegistry,
    context: _CollectContext,
    outer_cases: list[_Case] | None = None,
    outer_indirect: frozenset[str] = frozenset(),
) -> list[CollectedTestDict]:
    """Dispatch one namespace entry, mirroring pytest's ``pytest_pycollect_makeitem`` hooks.

    The unittest branch comes first because the hook is ``firstresult`` and
    `_pytest/python.py::pytest_pycollect_makeitem` carries ``@hookimpl(trylast=True)``
    (l. 209) while `_pytest/unittest.py::pytest_pycollect_makeitem` (l. 51) carries no
    hookimpl marker at all — so python's implementation is deliberately sorted to the
    end and every other implementation, unittest's included, is consulted before it.
    That ordering is by decorator, not by registration order, which is why a
    ``TestCase`` subclass is handled before the ``python_classes`` name filter ever
    applies.

    *owner* is the class whose ``__dict__`` produced *obj*, or ``None`` at module
    level; it is what `_fixture_names` needs for pytest's ``getattr_static``
    staticmethod test.
    """
    if _is_unittest_case(obj):
        return _collect_unittest_class(cast(type, obj), name, parts, outer_marks, registry, context)
    if inspect.isclass(obj):
        if _is_test_class(obj, name, context.naming):
            return _collect_class(
                obj, name, parts, outer_marks, registry, context, outer_cases, outer_indirect
            )
        return []
    if _is_test_function(obj, name, context.naming):
        return _collect_function(
            obj, name, parts, owner, outer_marks, registry, context, outer_cases, outer_indirect
        )
    return []


def collect_module(
    module: types.ModuleType,
    path: Path,
    rootdir: Path,
    naming: Naming,
    registry: FixtureRegistry | None = None,
    asyncio_config: AsyncioConfig = _DEFAULT_ASYNCIO,
    block_segment: str | None = None,
) -> tuple[list[CollectedTestDict], list[ExecutionPlan]]:
    """Enumerate *module* into ``CollectedTest`` dicts **and** their execution plans.

    Port of `_pytest/python.py::PyCollector.collect` for a ``Module``: iterate the
    module ``__dict__`` (definition-ordered), which is exactly why a function nested
    inside another function is invisible (corpus ``collection/nested-function``).

    **Imported test functions are collected**, matching pytest 8.4.2's default:
    ``collect_imported_tests`` defaults to ``True``
    (`_pytest/main.py::pytest_addoption`), and the ``__module__`` filter in
    `PyCollector.collect` runs only when that ini is ``False``.  Probed:
    ``from helpers import test_shared`` collects as ``test_imports.py::test_shared``.
    The ini is not part of the ``init`` message, so the default is hard-coded here;
    honouring a non-default value needs a protocol field.

    **Module-level ``pytestmark`` applies to every test in the file.**  pytest reads
    it into ``Module.own_markers`` (`_pytest/python.py` l. 284:
    ``self.own_markers.extend(get_unpacked_marks(self.obj))``) and every item inherits
    it by walking its parents.  Mark order on each entry is pytest's own, taken from
    `_pytest/nodes.py::Node.iter_markers_with_node` (which iterates
    ``iter_parents()``, i.e. **closest first**) and confirmed by probe — for a method
    of a marked subclass of a marked base in a module with ``pytestmark``, pytest
    yields ``['own', 'base', 'derived', 'modA', 'modB']``: function marks, then the
    class chain base-first, then module marks.  Emitting the reverse would silently
    invert ``get_closest_marker`` for any 1b.2 consumer that takes the first match.

    *registry* defaults to one built from the builtins plus *module* itself
    (:func:`build_registry` without the conftest walk is not offered — the default here
    deliberately skips conftests so a caller that only has a module in hand gets a
    predictable, self-contained registry; :func:`collect_file` always passes the real one).

    **Tests sharing a parameter of a wide-scoped fixture are returned together**, as pytest
    runs them (:func:`_reorder_entries`).
    """
    if _safe_getattr(module, "__test__", True) is False:
        return [], []

    if registry is None:
        registry = FixtureRegistry()
        _register_builtin_fixtures(registry)
        # xunit module/function hooks, as autouse fixtures, registered **before** the
        # module's own — `Module.collect` calls `_register_setup_module_fixture` and
        # `_register_setup_function_fixture` (l. 554-555) and only then `parsefactories`
        # (l. 556). Autouse order is registration order, so the reverse would make
        # `setup_function` run *after* a user's autouse fixture.
        module_baseid = _relative_posix(path, rootdir)
        for kind in ("module", "function"):
            for fixturedef in _xunit_fixturedefs(module, module_baseid, kind=kind):
                registry.register(fixturedef)
        registry.parse_factories(module, module_baseid)

    context = _CollectContext(
        module=module,
        path=path,
        rel_path=_relative_posix(path, rootdir),
        naming=naming,
        plans=[],
        asyncio=asyncio_config,
        block_segment=block_segment,
    )
    module_marks = _mark_specs(module)
    parametrized_module = _pytestmark_parametrized(module)
    module_cases = None if parametrized_module is module else _parametrization(parametrized_module)
    module_indirect = (
        frozenset[str]() if parametrized_module is module else _indirect_names(parametrized_module)
    )
    entries: list[CollectedTestDict] = []
    for name, obj in list(vars(module).items()):
        if name in IGNORED_ATTRIBUTES:
            continue
        entries.extend(
            _make_items(
                obj, name, (), None, module_marks, registry, context, module_cases, module_indirect
            )
        )
    _number_repeated_ids(entries, context.plans)
    return _reorder_entries(entries, context.plans), context.plans


def _plan_key(test_id: str, nth: int) -> str:
    """The key of the *nth* test called *test_id*: the id itself for the first. A node id is
    source text and escaped parameter ids, so it never holds the NUL that marks the others."""
    return f"{test_id}\0{nth}" if nth else test_id


def _number_repeated_ids(entries: list[CollectedTestDict], plans: list[ExecutionPlan]) -> None:
    """Number the tests that share a node id, in collection order, on both halves.

    An id names a test but need not be unique: pytest joins the parameters' ids with ``-``, so
    ``c`` + ``a-b`` and ``c-a`` + ``b`` are both ``c-a-b``. pytest runs each; addressed by id
    alone, one would run twice in the other's place and a failure could go unseen.
    """
    if len({plan.id for plan in plans}) == len(plans):
        return
    seen: Counter[str] = Counter()
    for entry in entries:
        if nth := seen[entry["id"]]:
            entry["nth"] = nth
        seen[entry["id"]] += 1
    seen.clear()
    for position, plan in enumerate(plans):
        if nth := seen[plan.id]:
            plans[position] = replace(plan, nth=nth)
        seen[plan.id] += 1


#: `_pytest/fixtures.py::HIGH_SCOPES`, widest first.
_HIGH_SCOPES: Final = ("session", "package", "module", "class")


def _high_scope_params(
    closure: FixtureClosure,
    before: Sequence[_Indirect],
    drawn: Mapping[str, int],
    after: Sequence[_Indirect],
) -> tuple[tuple[str, str, int], ...]:
    """The ``(scope, name, position)`` of each parameter a test draws wider than ``function``.

    *drawn* holds the fixtures' own ``params=``, each at the scope of the definition carrying
    them; *before* and *after* are the indirect ``parametrize`` calls pytest makes on either
    side of those, each at the narrowest scope of its fixtures (`_pytest/python.py::
    _find_parametrized_scope`).
    """
    if not (before or drawn or after):
        return ()
    found: dict[str, tuple[str, int]] = {}

    def add_calls(calls: Iterable[_Indirect]) -> None:
        for names, index in calls:
            scopes = [defs[-1].scope for name in names if (defs := closure.arg2defs.get(name))]
            wide = bool(scopes) and all(scope in _HIGH_SCOPES for scope in scopes)
            scope = max(scopes, key=_HIGH_SCOPES.index) if wide else "function"
            found.update((name, (scope, index)) for name in names)

    add_calls(before)
    for name, index in drawn.items():
        owner = _parametrized_def(closure, name)
        found[name] = ("function" if owner is None else owner.scope, index)
    add_calls(after)
    return tuple(
        (scope, name, index) for name, (scope, index) in found.items() if scope in _HIGH_SCOPES
    )


def _reorder_entries(
    entries: list[CollectedTestDict], plans: Sequence[ExecutionPlan]
) -> list[CollectedTestDict]:
    """Put the tests that share a parameter of a wide-scoped fixture next to each other.

    Port of `_pytest/fixtures.py::reorder_items` over one file's tests.  A fixture's value is
    dropped when its parameter changes, so without this pass N tests over a module-scoped
    ``params=[...]`` fixture set it up N times per parameter instead of once.
    """
    by_key = {plan.key: plan for plan in plans if plan.high_scope_params}
    if not by_key:
        return entries
    #: Per scope: item -> its keys, and key -> its items. An item is its position in *entries*;
    #: a key is pytest's ``ParamArgKey`` less the path, which one file makes constant.
    keys_of: dict[str, dict[int, dict[_ParamKey, None]]] = {scope: {} for scope in _HIGH_SCOPES}
    items_of: dict[str, dict[_ParamKey, OrderedDict[int, None]]] = {
        scope: {} for scope in _HIGH_SCOPES
    }
    for item, entry in enumerate(entries):
        plan = by_key.get(_plan_key(entry["id"], entry.get("nth", 0)))
        for scope, name, index in plan.high_scope_params if plan is not None else ():
            key = (name, index, plan.owner if plan is not None and scope == "class" else None)
            keys_of[scope].setdefault(item, {})[key] = None
            items_of[scope].setdefault(key, OrderedDict())[item] = None
    order = _reorder_at_scope(dict.fromkeys(range(len(entries))), keys_of, items_of, 0)
    return [entries[item] for item in order]


#: `_pytest/fixtures.py::ParamArgKey`: the fixture, the parameter's position, and for class
#: scope the class.
_ParamKey = tuple[str, int, type | None]


def _reorder_at_scope(
    items: dict[int, None],
    keys_of: Mapping[str, Mapping[int, dict[_ParamKey, None]]],
    items_of: Mapping[str, Mapping[_ParamKey, OrderedDict[int, None]]],
    depth: int,
) -> dict[int, None]:
    """Port of `_pytest/fixtures.py::reorder_items_atscope`, line for line."""
    if depth == len(_HIGH_SCOPES) or len(items) < 3:
        return items
    scope = _HIGH_SCOPES[depth]
    ignore: set[_ParamKey] = set()
    pending = deque(items)
    done: dict[int, None] = {}
    while pending:
        without_key: dict[int, None] = {}
        slicing: _ParamKey | None = None
        while pending:
            item = pending.popleft()
            if item in done or item in without_key:
                continue
            keys = [key for key in keys_of[scope].get(item, ()) if key not in ignore]
            if not keys:
                without_key[item] = None
                continue
            slicing = keys[-1]
            for match in reversed([i for i in items_of[scope][slicing] if i in items]):
                pending.appendleft(match)
                for other in _HIGH_SCOPES:
                    for key in keys_of[other].get(match, ()):
                        items_of[other][key].move_to_end(match, last=False)
            break
        done.update(_reorder_at_scope(without_key, keys_of, items_of, depth + 1))
        if slicing is not None:
            ignore.add(slicing)
    return done


def enumerate_module(
    module: types.ModuleType,
    path: Path,
    rootdir: Path,
    naming: Naming,
) -> list[CollectedTestDict]:
    """:func:`collect_module`'s manifest half — the wire entries, without the plans."""
    entries, _execution_plans = collect_module(module, path, rootdir, naming)
    return entries


# ---------------------------------------------------------------------------
# markdown code blocks — rustest's own tier
# ---------------------------------------------------------------------------

#: HTML comments that mark the *next* fenced block as "do not execute".  All three spellings
#: are accepted: rustest's own, pytest's, and
#: pytest-codeblocks', because a project migrating from either already has them in its docs.
MARKDOWN_SKIP_MARKERS: Final = (
    "<!--rustest.mark.skip-->",
    "<!--pytest.mark.skip-->",
    "<!--pytest-codeblocks:skip-->",
)

#: What a skipped block reports as its reason — the wording is stable.
MARKDOWN_SKIP_REASON: Final = "Skipped via HTML comment marker"


def extract_python_code_blocks(content: str) -> list[tuple[str, int, bool]]:
    """``(code, opening-fence line number, skip?)`` for every ```` ```python ```` block.

    Includes the two rules that are easy to get subtly different:

    * the language is the **lowercased** text after the fence, so ```` ```Python ```` counts
      and ```` ```pycon ```` does not;
    * a skip marker survives only across *comment* lines — the `last_line_was_comment` latch
      — so `<!--pytest.mark.skip-->` followed by a paragraph and then a fence does **not**
      skip that fence.  Reproducing the latch matters: getting it wrong either executes
      blocks the author disabled (loud, wrong failures) or silently stops testing the docs.

    The line number is 1-based and points at the opening fence, which is what goes in the
    test id and in the compiled block's filename.
    """
    blocks: list[tuple[str, int, bool]] = []
    in_block = False
    current: list[str] = []
    language = ""
    start_line = 0
    skip_marker = False
    previous_was_comment = False

    for index, line in enumerate(content.splitlines()):
        stripped = line.strip()

        if not in_block and any(marker in stripped for marker in MARKDOWN_SKIP_MARKERS):
            skip_marker = True
            previous_was_comment = True
            continue

        if stripped.startswith("```"):
            if in_block:
                if language == "python":
                    blocks.append(("\n".join(current), start_line, skip_marker))
                current = []
                language = ""
                in_block = False
                skip_marker = False
            else:
                in_block = True
                start_line = index + 1
                language = stripped[3:].strip().lower()
        elif in_block:
            current.append(line)
        elif not previous_was_comment:
            skip_marker = False

        previous_was_comment = False

    return blocks


def _replay(exc: BaseException) -> types.FunctionType:
    """A failed doc block's ``ExecutionPlan.func``: raise the exception already caught at
    collection, rather than re-running the block's body.

    Outcome transport is replay, not re-execution -- the body ran once, during
    :func:`collect_markdown`, and *exc* is what it raised there. Re-running it at execute
    time would repeat any side effect it had before failing. Raising the same exception
    object again keeps its original traceback (the block's own frames, pointing at
    ``{path}:L{line}``) intact; the one frame this adds, for this closure itself, is
    filtered out by :func:`_visible_frames` the same way ``_run_body``'s own frame is.
    """

    def replay() -> None:
        raise exc

    return replay


def collect_markdown(
    path: Path,
    rootdir: Path,
    naming: Naming,
    asyncio_config: AsyncioConfig = _DEFAULT_ASYNCIO,
) -> tuple[list[CollectedTestDict], list[ExecutionPlan]]:
    """Enumerate a ``.md`` file's python fences, executing each at module level.

    **This tier has no pytest counterpart** — it is rustest's, **off by
    default** and turned on by ``--codeblocks`` or ``[tool.rustest] codeblocks = true``.
    Rustest's own README and guide are tested this way, and so are its users'.

    **A block is executed, not wrapped.**  Wrapping a block in
    ``def run_codeblock(): <indented body>`` would turn a ``def test_*`` written inside it into
    a function nested in that wrapper — defined, then discarded, never called.  This runs
    the block's source directly in a fresh module namespace and then feeds that module
    through :func:`collect_module`, exactly as an ordinary ``.py`` file is, so a ``def
    test_*`` in a block is found and run the same way one at the top of a file is.

    A block that defines no tests keeps the old single-node shape — one entry named for the
    block itself, whose "execution" is a no-op replay, because the block already ran (and
    its own bare ``assert`` statements, if any, already raised or didn't) during the
    ``exec`` above.

    Two shapes worth knowing:

    * the node id is ``docs/guide/fixtures.md::codeblock_0_line_15``, not
      ``...::codeblock_0::line_15``: ids are rootdir-relative posix and a second ``::``
      would claim the block is a class member;
    * a block marked skipped carries a real ``skip`` mark, so it travels on the wire and is
      evaluated by the same :func:`evaluate_skip_marks` every other skip goes through.

    The ``codeblock`` mark attached follows every node down to inner-test granularity —
    a test found *inside* a block carries it too, appended after its own marks (the same
    "own marks, then outer" order :func:`_collect_function` gives a module's ``pytestmark``)
    — so ``-m codeblock`` and ``-m "not codeblock"`` keep meaning "the documentation
    examples" no matter how many real tests one block turns out to define.

    Each block gets its own, separate registry built fresh in the loop below — conftests
    plus that block's own xunit hooks and fixtures — so one block's fixtures cannot leak
    into a sibling block; there is no file-wide registry to accept from a caller.

    **Autouse reaches the tests inside a block, not the block's own top-level statements.**
    The body runs via ``exec`` at *collect*, before any fixture closure exists — the same
    position a `.py` module's top level runs in, which never had autouse applied either.
    Only the ``def test_*`` functions the block goes on to define run inside a closure
    (built per test, same as an ordinary collected test), so a conftest autouse fixture
    setting state a block asserts on **at top level** will not have run yet; the same
    assertion moved inside a test function sees it.
    """
    rel_path = _relative_posix(path, rootdir)
    content = path.read_text(encoding="utf-8")
    entries: list[CollectedTestDict] = []
    plans: list[ExecutionPlan] = []
    #: Names registered into `sys.modules` below, popped in the `finally` once this file's
    #: blocks are all collected -- see the registration comment for why they go in at all.
    registered_module_names: list[str] = []
    try:
        for index, (code, line_number, skipped) in enumerate(extract_python_code_blocks(content)):
            marks = [MarkSpec(name="codeblock")]
            if skipped:
                marks.append(MarkSpec(name="skip", kwargs={"reason": MARKDOWN_SKIP_REASON}))

            segment = f"codeblock_{index}_line_{line_number}"
            module = types.ModuleType(f"rustest_codeblock_{index}_{abs(hash(rel_path))}")
            module.__file__ = str(path)
            # Registered in `sys.modules` under its own generated name -- unlike the old
            # synthetic module, which deliberately wasn't. `dataclasses._process_class`
            # resolves `ClassVar`/`InitVar` field types through
            # `sys.modules[cls.__module__].__dict__`, so an unregistered module makes an
            # ordinary `@dataclass` in a block raise `AttributeError` on `None.__dict__` --
            # not the niche cost (broken pickling) the design doc named. Removed in the
            # `finally` below once this file is done, so entries don't leak into the next
            # file's collection or accumulate for the life of the worker.
            sys.modules[module.__name__] = module
            registered_module_names.append(module.__name__)
            block_registry = conftest_registry(path, rootdir)

            block_entries: list[CollectedTestDict] = []
            block_plans: list[ExecutionPlan] = []
            block_error: BaseException | None = None
            if not skipped:
                # A skipped block is **not compiled**: a
                # `<!--rustest.mark.skip-->` fence containing pseudo-code would otherwise turn the whole file
                # into a collection error — which defeats the purpose of the marker, and the
                # project's own documentation guidelines tell authors to use it for
                # "pseudo-code or incomplete snippets".  A skip mark short-circuits before the
                # body under any engine, so there is nothing to compile it *for*.
                #
                # `textwrap.dedent` first: a fence nested inside a `!!!` admonition or a
                # `===` tab block is itself indented, and `extract_python_code_blocks` only
                # strips whitespace to *recognise* the fence markers -- the lines between
                # them keep their raw indent. The old wrapper hid this by accident, indenting
                # every block uniformly by four spaces to build `def run_codeblock():
                # <body>`, so an already-indented block became evenly eight-indented and
                # still compiled. Executing the block directly has no such wrapper, so an
                # indented body is invalid Python at module level unless dedented first.
                #
                # The exec runs in its own try: a block that raises partway still leaves
                # whatever it defined *before* the raise bound in `module.__dict__` (`exec`
                # does not roll a partial run back), and the registration/`collect_module` step
                # below must still see those -- that is how `test_reached` survives a sibling
                # `raise` in the same block.
                #
                # The catch is `Exception` widened by `MODULE_SKIP_EXCEPTIONS` and
                # `MODULE_ERROR_EXCEPTIONS`, not `Exception` alone: pytest's outcome signals
                # (`Skipped`, `Failed`, `XFailed`) are `BaseException` subclasses on purpose,
                # precisely so a test body's own `except Exception:` cannot swallow the
                # runner's control flow -- which means a bare `except Exception` here does
                # not catch them either. A top-level `pytest.skip()` / `pytest.fail()` /
                # `pytest.xfail()` (or `pytest.importorskip()`, which raises `Skipped`
                # underneath) would otherwise walk straight past this boundary into
                # `collect_file`'s module-level arms, which file the **whole page** as
                # skipped or as a collection error -- erasing every sibling block's tests,
                # the exact failure mode this per-block boundary exists to prevent.
                # `pytest.importorskip` at module scope is not a rare shape either; it is
                # the standard idiom for an optional dependency. `_replay` re-raises the
                # stored exception with its traceback intact, and the execute path already
                # classifies these three by type (`report_for_phase`), so the block's own
                # node comes out skipped / failed / xfailed with no new machinery here.
                #
                # `SystemExit` / `KeyboardInterrupt` (and `pytest.exit()`'s `Exit`) are
                # deliberately still absent, so they pass straight through uncaught, ending
                # the worker exactly as a `.py` module's module-level `sys.exit()` would.
                try:
                    exec(  # noqa: S102
                        compile(textwrap.dedent(code), f"{path}:L{line_number}", "exec"),
                        module.__dict__,
                    )
                except _BLOCK_BODY_EXCEPTIONS as exc:  # replayed as a failing test below
                    block_error = exc

                # `build_registry` minus the import, in its order. The xunit hooks must be
                # registered BEFORE the block's own fixtures: autouse order is registration
                # order, so the reverse makes `setup_function` run after a user's autouse
                # fixture.
                #
                # This enumeration step is wrapped separately from the exec above, and
                # always attempted, so that tests reached before an exec-time raise are
                # still collected. It can also fail on its own (a bad decorator surfacing at
                # collection rather than exec time); if the exec already failed, that
                # earlier exception is the one kept -- it is the one a reader would call
                # "the" failure. Widened the same way as the exec's own catch above, and for
                # the same reason: `_register_declared_plugins` can raise a module-level
                # `pytest.skip()`/`Failed`/`XFailed` just as easily as the block's own top
                # level can.
                try:
                    for kind in ("module", "function"):
                        for fixturedef in _xunit_fixturedefs(module, rel_path, kind=kind):
                            block_registry.register(fixturedef)
                    block_registry.parse_factories(module, rel_path)
                    _register_declared_plugins(module, block_registry)

                    block_entries, block_plans = collect_module(
                        module,
                        path,
                        rootdir,
                        naming=naming,
                        registry=block_registry,
                        asyncio_config=asyncio_config,
                        block_segment=segment,
                    )
                except _BLOCK_BODY_EXCEPTIONS as exc:  # replayed as a failing test below
                    if block_error is None:
                        block_error = exc

            if block_entries:
                # The `codeblock` mark follows tests down to inner-test granularity: it is
                # additive to whatever marks `collect_module` already gave each entry (its
                # own decorators, any module-level `pytestmark` inside the block), appended
                # last so it reads as the outermost mark, same as `_collect_function`'s
                # `_mark_specs(func) + outer_marks` ordering treats a module's `pytestmark`.
                # Without this, `-m codeblock` / `-m "not codeblock"` silently invert for any
                # block that defines tests -- `-m "not codeblock"` would run them and `-m
                # codeblock` would select nothing.
                for block_entry in block_entries:
                    block_entry.setdefault("marks", []).append(marks[0].to_wire())
                block_plans = [replace(plan, marks=(*plan.marks, marks[0])) for plan in block_plans]
                entries.extend(block_entries)
                plans.extend(block_plans)

            if not block_entries or block_error is not None:
                # A block node is built when there were no reachable tests (the old
                # single-node fallback, unchanged) OR the block raised -- the latter is
                # deliberately additive to any tests already appended just above: this is
                # the one place "tests means no block node" does not hold, because otherwise
                # the failure itself would have nowhere to be reported.
                parts = (segment,)
                entry = _build_entry(rel_path, parts, None, marks, [])
                entries.append(entry)
                plans.append(
                    ExecutionPlan(
                        id=entry["id"],
                        path=path,
                        module=module,
                        parts=parts,
                        # Skipped: never ran. Non-skipped-but-empty, no error: already ran,
                        # above, as part of collection -- there is nothing left for
                        # execution to do. Errored: replay the recorded exception rather
                        # than re-executing the body, which would repeat any side effect it
                        # had.
                        func=(lambda: None) if block_error is None else _replay(block_error),
                        owner=None,
                        closure=build_closure(block_registry, ()),
                        fixture_params={},
                        direct_params={},
                        argnames=(),
                        marks=tuple(marks),
                        record_kind="markdown",
                    )
                )
    finally:
        for name in registered_module_names:
            sys.modules.pop(name, None)
    return entries, plans


# ---------------------------------------------------------------------------
# core 4: execution — outcomes by type, mark semantics, unittest translation
# ---------------------------------------------------------------------------

#: pytest's three test phases, in the order `_pytest/runner.py::runtestprotocol` runs them.
#: The phase a failure happened in is what separates ``"failed"`` from ``"error"`` on the
#: wire — see :attr:`PhaseReport.status`.
PHASES: Final = ("setup", "call", "teardown")

#: The closed set of wire statuses (``src/engine/protocol.rs``, `TestResult::status`).  These
#: are pytest's *reporting categories* (its `.`/`F`/`s`/`x`/`X`/`E` letters), not
#: ``TestReport.outcome``, which only ever holds three of them.
STATUSES: Final = ("passed", "failed", "skipped", "xfailed", "xpassed", "error")

#: The phases whose failures are reported as ``error`` rather than ``failed`` — derived from
#: :data:`PHASES` so the two cannot drift: every phase that is not the call is "the test never
#: properly ran".  `_pytest/runner.py` l. 214-223 and `_pytest/terminal.py` l. 333-335.
_ERROR_PHASES: Final = tuple(phase for phase in PHASES if phase != "call")


# The outcome classes this worker classifies **by type**.  ``rustest.decorators`` is the one
# source: ``_pytest.outcomes`` aliases these very objects (pinned by
# :func:`_assert_outcome_aliases_are_identities`), and ``Exit`` is the compat shim's class,
# the one exception in :data:`ABORT_EXCEPTIONS` a user's test can raise on purpose.
from rustest.compat.pytest import Exit as _Exit  # noqa: E402
from rustest.compat.pytest import UsageError as _UsageError  # noqa: E402
from rustest.decorators import Failed as _Failed, Skipped as _Skipped, XFailed as _XFailed  # noqa: E402

#: Exceptions that end the **session** rather than the test: they are re-raised out of every
#: phase, propagate to :func:`main`, and stop the worker — classifying one would turn it into
#: a "failed" test and then calmly run the next one.
#:
#: * ``KeyboardInterrupt`` — Ctrl-C.
#: * ``Exit`` — ``pytest.exit()``.  `_pytest/main.py::wrap_session` catches it *outside* the
#:   run loop, so nothing between the test body and the session boundary may swallow it;
#:   listing it here is how a plain ``Exception`` subclass (which is what pytest's ``Exit``
#:   is) gets that treatment through this worker's own ``except Exception`` handlers.
#:
#: ``SystemExit`` is deliberately **absent**: `_pytest/runner.py::call_runtest_hook` re-raises
#: only ``Exit`` (and ``KeyboardInterrupt``), so pytest reports ``raise SystemExit`` in a body
#: as an ordinary ``FAILED`` and runs the next test.  It re-raises during *collection* only.
ABORT_EXCEPTIONS: Final[tuple[type[BaseException], ...]] = (KeyboardInterrupt, _Exit)


class _NeverRaised(BaseException):
    """Stands in for ``_hookshim.HookRaised`` while the hook runtime is not loaded."""


def _hook_raised() -> type[BaseException]:
    """``_hookshim.HookRaised``, looked up only while an exception is already propagating: a run
    that never loaded the hook runtime cannot have raised one, and does not import it."""
    shim = sys.modules.get("rustest._hookshim")
    return cast("type[BaseException]", shim.HookRaised) if shim is not None else _NeverRaised


#: The worker's exit code when a test called ``pytest.exit()``.
#:
#: Distinct from 0 (clean), 2 (protocol drift) and :data:`SHUTDOWN_TEARDOWN_EXIT` (3, a
#: broken teardown), because the orchestrator has to tell "the user ended the session" from
#: "the worker broke" — the first keeps the results already produced and exits 2, the second
#: is an orchestration failure and exits 3.  ``src/engine/execute.rs::SESSION_EXIT_EXIT``
#: mirrors this constant and **must be changed in the same commit**.
#:
#: The exit code is the whole channel: it carries the *fact* of a session exit and nothing
#: else, which is why ``pytest.exit(returncode=N)``'s N is not honoured (see
#: ``compat/pytest.py::exit``).  A payload would need a wire op.
SESSION_EXIT_EXIT: Final = 4

#: Inside a batch, a result is flushed once this long has passed since the last flush, so a
#: slow test reaches the orchestrator's live display as it finishes while a batch of fast
#: ones still costs one write.
LIVE_FLUSH_SECONDS: Final = 0.1


def _assert_outcome_aliases_are_identities() -> None:
    """Fail loudly at import if ``_pytest.outcomes`` ever re-forks the outcome classes.

    The stub warns on import by design (it is a deprecation shim); this reads it for its
    *types*, not to use it, so the warning is suppressed here — it is emitted anyway the
    moment :func:`install_pytest_shim` runs.
    """
    from rustest.decorators import Failed, Skipped

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        from rustest._pytest_stub.outcomes import Failed as StubFailed
        from rustest._pytest_stub.outcomes import Skipped as StubSkipped

    if StubSkipped is not Skipped or StubFailed is not Failed:
        raise RuntimeError(
            "rustest._pytest_stub.outcomes must ALIAS rustest.decorators' outcome classes,"
            + " not redeclare them: parallel types make `except Skipped:` in a test body catch"
            + " only one of the two ways a suite can skip, which swaps the verdict."
            + " See python/rustest/_pytest_stub/outcomes.py."
        )


_assert_outcome_aliases_are_identities()

#: "The test asked not to run."  Port of `_pytest/outcomes.py::Skipped` semantics.
#:
#: ``unittest.SkipTest`` is in here because pytest converts it explicitly —
#: `_pytest/unittest.py::pytest_runtest_makereport` l. 377-387, *"Convert unittest.SkipTest
#: to pytest.skip"* — and probed: a plain function raising ``unittest.SkipTest`` reports
#: SKIPPED under pytest 8.4.2, not FAILED.
SKIPPED_EXCEPTIONS: Final[tuple[type[BaseException], ...]] = (
    _Skipped,
    unittest.SkipTest,
)

#: What :func:`collect_file` treats as a *module-level* skip request, i.e. what pytest's
#: ``except skip.Exception`` arm in `_pytest/python.py::importtestmodule` (l. 534-542)
#: catches around the module import.
#:
#: **Deliberately narrower than :data:`SKIPPED_EXCEPTIONS`**: ``unittest.SkipTest`` is
#: absent.  pytest converts that class to a skip only in ``pytest_runtest_makereport``,
#: which is a *runtest* hook; nothing converts it during collection, so a module raising
#: ``unittest.SkipTest`` at import is an ordinary collection error under pytest, and adding
#: it here would turn one of pytest's errors into a silent non-collection.
MODULE_SKIP_EXCEPTIONS: Final[tuple[type[BaseException], ...]] = (_Skipped,)

#: The *other* outcome exceptions a module body can raise, and what :func:`collect_file`
#: must turn into an ordinary **collection error**.
#:
#: They need their own arm because :class:`rustest.decorators.OutcomeException` is a
#: ``BaseException`` on purpose (so a test body's ``except Exception:`` cannot swallow the
#: runner's control flow), which also means :func:`collect_file`'s ``except Exception``
#: handler never sees them.  Without this arm a module-level ``pytest.fail()`` or
#: ``pytest.xfail()`` escapes the worker entirely, the worker dies, and the orchestrator
#: reports an internal failure at **exit 3** — the whole run lost to one bad file.
#:
#: pytest's answer is exit **2**, and it is not a special case there: collection runs inside
#: `_pytest/runner.py::pytest_make_collect_report`'s ``CallInfo.from_call``, which catches
#: ``BaseException`` with ``reraise=(KeyboardInterrupt, SystemExit)`` and files everything
#: that is not a ``Skipped`` as a failed collect — then ``Session.perform_collect`` raises
#: ``Interrupted`` and ``wrap_session`` sets ``ExitCode.INTERRUPTED``.  Probed on pytest
#: 8.4.2: a module calling ``pytest.fail("boom")`` reports ``ERROR collecting`` /
#: ``E   Failed: boom`` at exit 2, and ``pytest.xfail("xf")`` reports
#: ``E   _pytest.outcomes.XFailed: xf`` at exit 2.
#:
#: ``XFailed`` is already a ``Failed`` subclass, so naming it is redundant *today*; it is
#: named anyway because this tuple's correctness would otherwise depend on a hierarchy
#: detail documented two declarations below as load-bearing for a different reason.
#:
#: ``SystemExit`` is deliberately **absent** for the same reason it is absent from
#: :data:`ABORT_EXCEPTIONS`'s neighbours: pytest *reraises* it out of collection, which ends
#: that session as an internal error, and rustest's worker dying at exit 3 is the same
#: answer.  ``KeyboardInterrupt`` and ``Exit`` are handled earlier, by
#: :data:`ABORT_EXCEPTIONS`.
MODULE_ERROR_EXCEPTIONS: Final[tuple[type[BaseException], ...]] = (_Failed, _XFailed)

#: What :func:`collect_markdown` catches around a block's ``exec`` and its enumeration:
#: ``Exception`` widened by the outcome signals (which are ``BaseException`` subclasses).
_BLOCK_BODY_EXCEPTIONS: Final[tuple[type[BaseException], ...]] = (
    Exception,
    *MODULE_SKIP_EXCEPTIONS,
    *MODULE_ERROR_EXCEPTIONS,
)

#: "The test declared itself an expected failure while running."  Port of
#: `_pytest/outcomes.py::XFailed`, consumed by `_pytest/skipping.py` l. 279-282, which turns
#: it into ``outcome="skipped"`` plus ``wasxfail`` — i.e. the ``xfailed`` category —
#: **whatever phase raised it**.
#:
#: Checked *before* the generic ``failed`` default: pytest declares ``class XFailed(Failed)``,
#: and so does rustest, so the order is load-bearing on both sides.
XFAILED_EXCEPTIONS: Final[tuple[type[BaseException], ...]] = (_XFailed,)


#: The modules whose frames sit between the protocol loop and a test: this worker, and the
#: hook machinery a hooked test runs inside (pluggy's frames are hidden under pytest too).
_RUNNER_MODULES: Final = frozenset(
    {
        __name__,
        "rustest._worker",
        "rustest._hookshim",
        "rustest._runtest",
        "rustest._assertion_rewrite",
    }
)


def _visible_frames(exc: BaseException, cut: types.CodeType | None = None) -> list[bool]:
    """Which of *exc*'s traceback frames belong in a user-facing message.

    Port of the two filters pytest applies before printing a traceback, both of which key on
    the **frame**, never on the text of the message:

    * `_pytest/unittest.py::TestCaseFunction._traceback_filter` (l. 355-364) drops frames
      whose globals carry ``__unittest`` — the marker ``unittest.case`` sets on itself — so a
      failed ``assertEqual`` points at the assertion, not at four frames of
      ``testPartExecutor``/``_callTestMethod`` plumbing;
    * `_pytest/_code/code.py::TracebackEntry.ishidden` drops frames whose locals set
      ``__tracebackhide__``, which is how ``rustest.fail()`` and every user-written assertion
      helper keep themselves out of the report.

    This worker's own frames go too: ``_run_phases`` and ``_run_body`` are between the
    protocol loop and the test, and naming them in a failure message would send an operator
    reading it into the runner instead of into their test.
    """
    visible: list[bool] = []
    tb = exc.__traceback__
    if cut is not None:
        # `Function._traceback_filter`: from the test function's own frame on, when it is in
        # the traceback (a hook wrapper around the call is above it, and pytest cuts it away).
        probe = tb
        while probe is not None and probe.tb_frame.f_code is not cut:
            probe = probe.tb_next
        if probe is not None:
            while tb is not probe and tb is not None:
                visible.append(False)
                tb = tb.tb_next
    while tb is not None:
        frame_globals = tb.tb_frame.f_globals
        hidden = (
            frame_globals.get("__name__") in _RUNNER_MODULES
            # `_pytest/python.py::filter_traceback`: the frozen import machinery
            or tb.tb_frame.f_code.co_filename.startswith("<frozen importlib._bootstrap")
            or bool(frame_globals.get("__unittest"))
            or bool(tb.tb_frame.f_locals.get("__tracebackhide__"))
        )
        visible.append(not hidden)
        tb = tb.tb_next
    return visible


def _format_exception(exc: BaseException, cut: types.CodeType | None = None) -> str:
    """A failure message: the exception's traceback, runner and plumbing frames removed.

    pytest's own fallback is ported with the filter: *"if not ntraceback: ntraceback =
    traceback"* — a traceback filtered down to nothing is shown unfiltered, because an
    exception with no visible frame at all is less useful than a noisy one.
    """
    rendered = traceback.TracebackException.from_exception(exc)
    visible = _visible_frames(exc, cut)
    if any(visible) and len(visible) == len(rendered.stack):
        rendered.stack = traceback.StackSummary.from_list(
            [frame for frame, keep in zip(rendered.stack, visible, strict=True) if keep]
        )
    return "".join(rendered.format()).rstrip()


# -- marks at execution -----------------------------------------------------


@dataclass(frozen=True)
class Skip:
    """The result of :func:`evaluate_skip_marks`.  Port of `_pytest/skipping.py::Skip`."""

    reason: str = "unconditional skip"


@dataclass(frozen=True)
class Xfail:
    """The result of :func:`evaluate_xfail_marks`.  Port of `_pytest/skipping.py::Xfail`."""

    reason: str
    run: bool
    strict: bool
    raises: tuple[type[BaseException], ...] | None


def _fail(message: str) -> NoReturn:
    """Raise rustest's ``Failed`` — the worker's stand-in for ``fail(..., pytrace=False)``."""
    raise _Failed(message)


def evaluate_condition(
    mark: MarkSpec, condition: object, namespace: Mapping[str, object]
) -> tuple[bool, str]:
    """Port of `_pytest/skipping.py::evaluate_condition` (l. 88-158).

    A **string** condition is compiled and ``eval``'d against ``os``/``sys``/``platform``
    plus the test function's own globals — pytest's ``globals_`` dict, minus ``config`` and
    the ``pytest_markeval_namespace`` hook, neither of which exists on this wire.  Anything
    else is ``bool()``-ed.

    Judging the source text by its truthiness instead would make every string condition
    true.  Probed: pytest reports ``@pytest.mark.xfail("1 == 1", reason=...)`` XFAIL and the
    same test with a would-be-false string condition FAILED; ``skipif`` strings likewise,
    with ``condition: <source>`` as the default reason.

    Both failure shapes pytest turns into ``fail(..., pytrace=False)`` are ported, message
    included: a broken condition, and a **boolean condition with no ``reason=``** — probed,
    pytest reports ``@pytest.mark.skipif(True)`` as an ERROR at setup, not as a skip.
    Swallowing that would skip a test whose author never said why.
    """
    result: object
    if isinstance(condition, str):
        globals_: dict[str, object] = {"os": os, "sys": sys, "platform": platform}
        globals_.update(namespace)
        try:
            condition_code = compile(condition, f"<{mark.name} condition>", "eval")
            # `eval` is the ported behaviour, not a shortcut: the string is an expression the
            # user wrote in their own test file, which this process is already importing and
            # executing, so it grants no capability the test module does not already have.
            # `ast.literal_eval` cannot express `sys.platform == "win32"`, which is the whole
            # point of a string condition.  Source: `_pytest/skipping.py` l. 115-118.
            result = eval(condition_code, globals_)  # noqa: S307 - pytest's own semantics
        except SyntaxError as exc:
            _fail(
                "\n".join(
                    [
                        f"Error evaluating {mark.name!r} condition",
                        "    " + condition,
                        "    " + " " * (exc.offset or 0) + "^",
                        "SyntaxError: invalid syntax",
                    ]
                )
            )
        except Exception as exc:  # noqa: BLE001 - pytest reports, never propagates
            _fail(
                "\n".join(
                    [
                        f"Error evaluating {mark.name!r} condition",
                        "    " + condition,
                        *traceback.format_exception_only(type(exc), exc),
                    ]
                )
            )
    else:
        try:
            result = bool(condition)
        except Exception as exc:  # noqa: BLE001 - pytest reports, never propagates
            _fail(
                "\n".join(
                    [
                        f"Error evaluating {mark.name!r} condition as a boolean",
                        *traceback.format_exception_only(type(exc), exc),
                    ]
                )
            )

    reason = mark.kwargs.get("reason", None)
    if reason is None:
        if isinstance(condition, str):
            return bool(result), "condition: " + condition
        _fail(
            f"Error evaluating {mark.name!r}: "
            + "you need to specify reason=STRING when using booleans as conditions."
        )
    return bool(result), str(reason)


def _reason(mark: MarkSpec) -> str:
    """A mark's ``reason=`` as a string, treating an explicit ``None`` as absent.

    pytest reads ``mark.kwargs.get("reason", "")`` and never sees a ``None``, because
    ``pytest.mark.xfail`` stores only the keywords the user actually passed.  rustest's
    ``MarkGenerator`` normalises instead: ``@pytest.mark.xfail()`` arrives carrying
    ``reason=None``, ``raises=None``, ``run=True``, ``strict=False`` in full.  Without this,
    ``str(None)`` would put the literal word ``"None"`` in the report where pytest puts
    nothing.  (The *missing-reason-with-a-boolean-condition* error in
    :func:`evaluate_condition` is a different rule and still fires — there, ``None`` means
    the user genuinely did not say why.)
    """
    reason = mark.kwargs.get("reason")
    return "" if reason is None else str(reason)


def _conditions(mark: MarkSpec) -> tuple[object, ...]:
    """``mark.kwargs["condition"]`` if given, else the positional args.

    Port of the identical four lines in `evaluate_skip_marks` (l. 171-174) and
    `evaluate_xfail_marks` (l. 219-222): the keyword form takes precedence and collapses to
    a single condition, the positional form is a disjunction.
    """
    if "condition" in mark.kwargs:
        return (mark.kwargs["condition"],)
    return mark.args


def evaluate_skip_marks(marks: Sequence[MarkSpec], namespace: Mapping[str, object]) -> Skip | None:
    """Port of `_pytest/skipping.py::evaluate_skip_marks` (l. 168-193) — the #131 root fix.

    **Every ``skipif`` is considered before any ``skip``**, which is pytest's structure (two
    separate loops), not an accident of ordering: a test carrying both is skipped for the
    *condition's* reason when the condition holds.  Within each loop, *marks* is closest-first
    — the order :func:`collect_module` records and pytest's ``iter_markers`` yields — so the
    nearest mark wins.

    An unconditional ``skipif`` (no args at all) skips with ``reason=`` as-is, including the
    empty string; that is pytest's l. 177-179 and it is why the empty-reason case is not an
    error here while the *boolean-condition-without-reason* case is.
    """
    for mark in marks:
        if mark.name != "skipif":
            continue
        conditions = _conditions(mark)
        if not conditions:
            return Skip(_reason(mark))
        for condition in conditions:
            result, reason = evaluate_condition(mark, condition, namespace)
            if result:
                return Skip(reason)

    for mark in marks:
        if mark.name != "skip":
            continue
        try:
            return Skip(*(str(arg) for arg in mark.args), **_skip_kwargs(mark))
        except TypeError as exc:
            raise TypeError(str(exc) + " - maybe you meant pytest.mark.skipif?") from None
    return None


def _skip_kwargs(mark: MarkSpec) -> dict[str, str]:
    """``Skip``'s keyword arguments, stringified.

    ``@pytest.mark.skip`` reaches this worker through ``decorators.py::skip_decorator``,
    which stores ``__rustest_skip__`` as whatever it was handed.  That is a string for every
    shape the shim now produces — the bare (uncalled) form used to hand it the *test
    function*, which is defect #136, fixed by ``decorators.py::BareOrFactoryMark``.  The
    coercion is kept as a boundary guard rather than removed with the defect: this attribute
    is public and a user may set it directly, ``Skip.reason`` is a ``str``, and a reason that
    is quietly not one would reach the wire and the report.
    """
    return {str(key): str(value) for key, value in mark.kwargs.items()}


def _as_raises(raw: object) -> tuple[type[BaseException], ...] | None:
    """``xfail(raises=...)`` as a tuple of exception classes, or ``None`` for "any".

    pytest passes the value straight to ``isinstance`` (`skipping.py` l. 286-289); a value
    that is not an exception class would therefore raise ``TypeError`` from deep inside the
    reporting path, where it has nowhere to go.  This validates up front and reports it as a
    setup failure naming the mark instead — the same class of "loud beats mysterious" choice
    the rest of this worker makes.

    (pytest's ``AbstractRaises`` branch — ``raises=pytest.RaisesGroup(...)`` — is not ported;
    rustest has no such object.)
    """
    if raw is None:
        return None
    candidates: tuple[object, ...] = (
        cast(tuple[object, ...], raw) if isinstance(raw, tuple) else (raw,)
    )
    for candidate in candidates:
        if not (isinstance(candidate, type) and issubclass(candidate, BaseException)):
            _fail(
                "Error evaluating 'xfail': raises= must be an exception class or a tuple of "
                + f"them, got {raw!r}"
            )
    return cast(tuple[type[BaseException], ...], candidates)


def _strtobool(value: str) -> bool:
    """`_pytest/config/__init__.py::_strtobool` on ``str(value).strip()``, as ``getini`` calls it."""
    text = value.strip().lower()
    if text in ("y", "yes", "t", "true", "on", "1"):
        return True
    if text in ("n", "no", "f", "false", "off", "0"):
        return False
    raise ValueError(f"invalid truth value {text!r}")


def evaluate_xfail_marks(
    marks: Sequence[MarkSpec], namespace: Mapping[str, object]
) -> Xfail | None:
    """Port of `_pytest/skipping.py::evaluate_xfail_marks` (l. 213-235).

    ``strict`` defaults to pytest's ``xfail_strict`` ini (`skipping.py::pytest_addoption`
    l. 40-46, default ``False``), which ``init`` carries; the mark's own ``strict=`` wins.
    """
    raw = _state.xfail_strict if _state is not None else None
    for mark in marks:
        if mark.name != "xfail":
            continue
        run = bool(mark.kwargs.get("run", True))
        # pytest evaluates `getini("xfail_strict")` as the default argument, so an
        # unparseable value errors every xfail-marked test, given `strict=` or not.
        default = _strtobool(raw) if raw is not None else False
        strict = bool(mark.kwargs.get("strict", default))
        raises = _as_raises(mark.kwargs.get("raises", None))
        conditions = _conditions(mark)
        if not conditions:
            return Xfail(_reason(mark), run, strict, raises)
        for condition in conditions:
            result, reason = evaluate_condition(mark, condition, namespace)
            if result:
                return Xfail(reason, run, strict, raises)
    return None


# -- outcome classification, by type ----------------------------------------


@dataclass(frozen=True)
class PhaseReport:
    """One phase's outcome — this worker's ``TestReport`` for ``setup``/``call``/``teardown``.

    ``outcome`` holds only pytest's three ``TestReport.outcome`` values
    (`_pytest/reports.py` l. 64); the six-value wire *category* is :attr:`status`, derived
    exactly as pytest's ``pytest_report_teststatus`` chain derives its letters.
    """

    phase: str
    outcome: str
    message: str | None = None
    #: Set (possibly to ``""``) when this report was promoted by an xfail — pytest's
    #: ``rep.wasxfail``.  Presence is the signal, **not** truthiness: a
    #: ``@unittest.expectedFailure`` carries an empty reason and is still an xfail.
    wasxfail: str | None = None

    @property
    def plain_pass(self) -> bool:
        """A pass with nothing to report — pytest's ``.``, the only status that is not news."""
        return self.outcome == "passed" and self.wasxfail is None

    @property
    def status(self) -> str:
        """The wire category.  Port of the ``pytest_report_teststatus`` hook chain:

        * `_pytest/skipping.py` l. 310-316 runs first and owns ``wasxfail``: a *skipped*
          report becomes ``xfailed``, a *passed* one ``xpassed``;
        * `_pytest/runner.py` l. 214-223 turns a failed ``setup``/``teardown`` into
          ``error``;
        * `_pytest/terminal.py` l. 325-337 restates the same rule as the fallback
          (``if report.when in ("collect", "setup", "teardown") and outcome == "failed"``).

        So ``failed`` means "the body ran and disagreed" and ``error`` means "the body never
        properly ran".  A *strict* xpass is deliberately not in the xfail branch: pytest
        rewrites it to ``rep.outcome = "failed"`` before this hook sees it (l. 300-303), so
        it arrives here already carrying no ``wasxfail``.
        """
        if self.wasxfail is not None:
            if self.outcome == "skipped":
                return "xfailed"
            if self.outcome == "passed":
                return "xpassed"
        if self.outcome == "skipped":
            return "skipped"
        if self.outcome == "passed":
            return "passed"
        return "error" if self.phase in _ERROR_PHASES else "failed"


def report_for_phase(phase: str, exc: BaseException | None, xfailed: Xfail | None) -> PhaseReport:
    """Classify one phase **by exception type**, then apply pytest's xfail promotion.

    Two stages, both ports, and neither one does any string matching — the type *is* the
    classification (`_pytest/outcomes.py`: ``Skipped``, ``Failed``, ``XFailed`` are classes
    precisely so that this decision never has to read a message):

    1. *Raw outcome.*  :data:`XFAILED_EXCEPTIONS` -> ``skipped`` **with** ``wasxfail``
       (`skipping.py` l. 279-282, which fires for any phase);
       :data:`SKIPPED_EXCEPTIONS` -> ``skipped``; no exception -> ``passed``; **everything
       else** -> ``failed``, which is where ``AssertionError``, ``pytest.fail()``'s
       ``Failed`` and an arbitrary ``ValueError`` all land.
    2. *The xfail mark's promotion* (`skipping.py` l. 283-306), applied only to a report that
       is not already skipped — pytest's ``elif not rep.skipped and xfailed``, which is why a
       ``skip`` mark beats an ``xfail`` mark (probed: SKIPPED):

       * an exception matching ``raises=`` (or no ``raises=`` at all) -> ``skipped`` +
         ``wasxfail``, i.e. ``xfailed`` — **including in setup and teardown**, probed: a test
         with a broken fixture and an ``xfail`` mark reports XFAIL, not ERROR;
       * an exception *not* matching ``raises=`` -> ``failed``;
       * no exception, and only in the ``call`` phase -> ``xpassed``, or ``failed`` with
         pytest's ``"[XPASS(strict)] "`` prefix when ``strict=True`` (l. 300-303).
    """
    outcome, message = raw_outcome(exc)
    outcome, message, wasxfail = xfail_promotion(phase, exc, xfailed, outcome, message)
    if wasxfail is not None and not bool(message):
        message = wasxfail or None
    return PhaseReport(phase=phase, outcome=outcome, message=message, wasxfail=wasxfail)


def raw_outcome(exc: BaseException | None) -> tuple[str, str | None]:
    """Stage 1, `runner.py::pytest_runtest_makereport`: the exception's type alone.  An
    ``xfail()`` is a ``Failed`` here; stage 2 turns it into an xfail."""
    if exc is None:
        return "passed", None
    if isinstance(exc, SKIPPED_EXCEPTIONS) and not isinstance(exc, XFAILED_EXCEPTIONS):
        return "skipped", str(exc)
    return "failed", _format_exception(exc)


def xfail_promotion(
    phase: str,
    exc: BaseException | None,
    xfailed: Xfail | None,
    outcome: str,
    message: str | None,
) -> tuple[str, str | None, str | None]:
    """Stage 2, `skipping.py::pytest_runtest_makereport` (l. 272-306): ``(outcome, message,
    wasxfail)`` after the ``xfail()`` call or the ``xfail`` mark."""
    if exc is not None and isinstance(exc, XFAILED_EXCEPTIONS):
        return "skipped", None, str(exc)
    if outcome != "skipped" and xfailed is not None:
        if exc is not None:
            # Several failed subtests are one report here: `raises=` is about each of them.
            raised = exc.exceptions if isinstance(exc, SubtestFailures) else (exc,)
            if xfailed.raises is None or all(isinstance(e, xfailed.raises) for e in raised):
                return "skipped", None, xfailed.reason
            return "failed", message, None
        if phase == "call":
            if xfailed.strict:
                return "failed", "[XPASS(strict)] " + xfailed.reason, None
            return "passed", None, xfailed.reason
    return outcome, message, None


def reduce_reports(reports: Sequence[PhaseReport]) -> PhaseReport:
    """Collapse pytest's up-to-three reports into the one the wire carries.

    **The earliest phase that is not a plain pass wins.**  pytest prints one line per report
    and lets the terminal sum them; ``WorkerResponse::TestResult`` carries a single status,
    and its docs put that reduction on the worker precisely so the orchestrator never has to
    guess how many phases there were.

    The rule is the reading of pytest's own output, checked against every probed shape:
    a broken fixture is ``ERROR`` (setup); a passing body with a broken teardown is
    ``PASSED`` + ``ERROR`` and reduces to ``error``; a *failing* body with a broken teardown
    is ``FAILED`` + ``ERROR`` and reduces to ``failed``, which is the headline pytest itself
    puts in its short summary.  It also gets the xfail corners right for free: an ``xpassed``
    call is not a plain pass, so it wins over a later teardown report.
    """
    for report in reports:
        if not report.plain_pass:
            return report
    return reports[-1]


# -- unittest, via an explicit TestResult -----------------------------------

_SysExcInfo = (
    tuple[type[BaseException], BaseException, types.TracebackType] | tuple[None, None, None]
)


class SubtestFailures(BaseExceptionGroup[BaseException]):
    """What failed in a ``TestCase`` method that went on after a failed ``subTest``."""

    __module__ = "builtins"  # so a traceback names it without this file's path


#: Both spellings of a skip: rustest's own (``addSkip``, ``pytest.skip()``) and unittest's.
_SKIPS: Final = (_Skipped, unittest.SkipTest)


class _UnittestOutcomeRecorder(unittest.TestResult):
    """The ``unittest.TestResult`` this worker hands to ``TestCase(name)(result)``.

    **This is the #129 fix, and it is a translation, not a reinterpretation.**  pytest does
    not read ``result.failures`` / ``result.errors`` either — its ``TestCaseFunction`` *is*
    the result object, and every callback converts back into the exception the ordinary
    report machinery already understands (`_pytest/unittest.py` l. 267-314):

    | ``TestResult`` callback  | pytest raises        | classified as | wire status |
    | ------------------------ | -------------------- | ------------- | ----------- |
    | ``addSuccess``           | *nothing*            | passed        | ``passed``  |
    | ``addFailure``           | the raw exception    | failed        | ``failed``  |
    | ``addError``             | the raw exception    | failed        | ``failed``  |
    | ``addSkip``              | ``skip.Exception``   | skipped       | ``skipped`` |
    | ``addExpectedFailure``   | ``xfail.Exception``  | xfail         | ``xfailed`` |
    | ``addUnexpectedSuccess`` | ``fail.Exception``   | failed        | ``failed``  |

    Two rows are worth stating because the obvious guess is wrong, and both were **probed
    against pytest 8.4.2** rather than assumed:

    * ``addError`` is ``failed``, not ``error``.  pytest drives the whole ``TestCase`` inside
      the *call* phase, so a ``ValueError`` in the body — or in ``setUp`` — is a call-phase
      failure (``F``).  ``error`` is reserved for what breaks *outside* the test, which for a
      ``TestCase`` means ``setUpClass`` (a class-scoped fixture, hence the setup phase).
    * ``addUnexpectedSuccess`` is ``failed``, not ``xpassed``.  pytest says so in a comment
      at l. 307 — *"Preserve unittest behaviour - fail the test. Explicitly not an XPASS."* —
      and probed, ``@unittest.expectedFailure`` over a passing test reports FAILED.

    Recording an ordered *list* is also pytest's shape: ``_addexcinfo`` appends and
    ``pytest_runtest_makereport`` pops ``[0]`` (l. 370-371), so when a body fails **and**
    ``tearDown`` raises, the body's failure is what the test is reported as.  Probed: pytest
    prints ``FAILED`` then a separate teardown ``ERROR`` for exactly that shape.

    **A skip never hides a failure.**  ``unittest`` goes on after a ``subTest`` that failed or
    skipped, and runs ``tearDown`` after a skip, so an outcome list can hold both. pytest fails
    such a session (which report carries the failure depends on its version); one status has to
    carry it here, so the failure is it.
    """

    def __init__(
        self,
        stream: TextIO | None = None,
        descriptions: bool | None = None,
        verbosity: int | None = None,
    ) -> None:
        super().__init__(stream, descriptions, verbosity)
        #: Callbacks converted to exceptions, in the order unittest reported them.
        self.outcomes: list[BaseException] = []
        #: The failed ``subTest`` blocks, each noted with its message and parameters.
        self.subtests: list[BaseException] = []

    def first_outcome(self) -> BaseException | None:
        """The exception the call phase is reported as: every failure when a subtest failed,
        else the first failure, else the first outcome (pytest's ``_excinfo.pop(0)``)."""
        rest = [exc for exc in self.outcomes if not isinstance(exc, _SKIPS)]
        failures = [*self.subtests, *rest]
        if self.subtests and len(failures) > 1:
            where = "in subtests and the test itself" if rest else "in subtests"
            return SubtestFailures(f"{len(failures)} failures {where}", failures)
        return next(iter([*failures, *self.outcomes]), None)

    def _record_raw(self, err: _SysExcInfo) -> None:
        value = err[1]
        if value is None:  # pragma: no cover - unittest never passes the empty triple here
            value = RuntimeError("unittest reported a failure with no exception")
        self.outcomes.append(value)

    @override
    def addSubTest(
        self, test: unittest.TestCase, subtest: unittest.TestCase, err: _SysExcInfo | None
    ) -> None:
        # Called for each `subTest` block that passed (no *err*) or failed. The base class files
        # failures under `self.failures`, which nothing here reads.
        exc = err[1] if err is not None else None
        if exc is None:
            return
        if isinstance(exc, _SKIPS):  # `pytest.skip()`, which unittest does not know for a skip
            self.outcomes.append(exc)
            return
        describe = cast("Callable[[], str]", _safe_getattr(subtest, "_subDescription", None))
        exc.add_note(f"in subTest {describe() if callable(describe) else subtest}")
        self.subtests.append(exc)

    @override
    def addError(self, test: unittest.TestCase, err: _SysExcInfo) -> None:
        self._record_raw(err)

    @override
    def addFailure(self, test: unittest.TestCase, err: _SysExcInfo) -> None:
        self._record_raw(err)

    @override
    def addSkip(self, test: unittest.TestCase, reason: str) -> None:
        self.outcomes.append(_Skipped(reason))

    @override
    def addExpectedFailure(self, test: unittest.TestCase, err: _SysExcInfo) -> None:
        self.outcomes.append(_XFailed(""))

    @override
    def addUnexpectedSuccess(self, test: unittest.TestCase) -> None:
        self.outcomes.append(_Failed("Unexpected success"))

    @override
    def addSuccess(self, test: unittest.TestCase) -> None:
        """Nothing to record — pytest's ``addSuccess`` is a ``pass`` too (l. 313-314)."""


def _is_unittest_skipped(obj: object) -> bool:
    """Port of `_pytest/unittest.py::_is_skipped` (l. 390-392) — ``@unittest.skip`` applied."""
    return bool(_safe_getattr(obj, "__unittest_skip__", False))


def _unittest_class_fixture(cls: type) -> Callable[..., Iterator[None]] | None:
    """``setUpClass``/``tearDownClass`` as a class-scoped autouse fixture, or ``None``.

    Port of `_pytest/unittest.py::UnitTestCase._register_unittest_setup_class_fixture`
    (l. 116-170).  It has to be a *fixture* rather than something the call phase does,
    because ``unittest.TestCase.run`` does not invoke ``setUpClass`` at all — ``TestSuite``
    does — so a worker that only calls ``TestCase(name)(result)`` would run every method of a
    class whose class-level setup never happened.  That is silently wrong for a mainstream
    shape, and it is also what puts a ``setUpClass`` failure in the **setup** phase, where
    probed pytest reports it as ERROR rather than FAILED.

    ``doClassCleanups`` and the ``tearDown_exceptions`` drain are ported with it (l. 123-161),
    including unittest's own rule that cleanups run for ``Exception`` but not for a bare
    ``BaseException``.

    Not ported: ``parsefactories`` over the instance — an autouse ``@pytest.fixture``
    written inside a ``TestCase`` body is not picked up.  A recorded gap, not a silent one.
    """
    setup = _safe_getattr(cls, "setUpClass", None)
    teardown = _safe_getattr(cls, "tearDownClass", None)
    if setup is None and teardown is None:
        return None
    cleanup = cast(Callable[[], object], _safe_getattr(cls, "doClassCleanups", lambda: None))

    def process_teardown_exceptions() -> None:
        exc_infos = _safe_getattr(cls, "tearDown_exceptions", None)
        if not exc_infos:
            return
        exceptions: list[Any] = [exc for (_type, exc, _tb) in cast(Sequence[Any], exc_infos)]
        if len(exceptions) == 1:
            raise cast(BaseException, exceptions[0])
        raise BaseExceptionGroup("Unittest class cleanup errors", exceptions)

    def unittest_setup_class_fixture() -> Iterator[None]:
        if setup is not None:
            try:
                _ = cast(Callable[[], object], setup)()
            except Exception:
                _ = cleanup()
                process_teardown_exceptions()
                raise
        yield
        try:
            if teardown is not None:
                _ = cast(Callable[[], object], teardown)()
        finally:
            _ = cleanup()
            process_teardown_exceptions()

    return unittest_setup_class_fixture


# -- capture ----------------------------------------------------------------


class _Capture:
    """Per-test ``stdout``/``stderr``, captured at the **file-descriptor** level.

    A stream-level redirect would miss ``os.write(1, ...)``, and fd 1 would otherwise be the
    protocol channel: a test writing to it would emit JSON-adjacent bytes into the
    orchestrator's parser.  That hazard is closed twice over.  :func:`_detach_protocol_stream` moves the protocol off
    fd 1 before any test module is imported, and this class redirects fd 1 into a temporary
    file for the duration of every test, so the write becomes **captured output attributed to
    the test that made it**.

    Structure is pytest's default capture mode, `--capture=fd`
    (`_pytest/capture.py::CaptureManager.start_global_capturing` -> ``MultiCapture`` of
    ``FDCapture``), reduced to out and err: fd 0 is the null device after
    :func:`_detach_protocol_stdin` (the request channel lives on a private descriptor),
    and nothing here needs to touch it.  ``rustest._builtins.FdCapture`` also redirects
    ``sys.stdout`` /
    ``sys.stderr`` onto the same temporary file, which is what keeps a ``print()`` and a raw
    fd write in the order they happened.

    **One capture per worker, suspended between tests.**  The temporary files and the saved
    fds are made once and reused (``snap()`` truncates), because creating two temporary files
    per test would put a filesystem round trip on the per-test overhead this engine exists to
    minimise.  Between tests the capture is *suspended* — the fds go back to the worker's own
    stderr — which is what keeps boundary teardown output out of the next test's capture
    (:func:`drain_boundaries`).
    """

    def __init__(self) -> None:
        super().__init__()
        self._out: _builtins.FdCapture | None = None
        self._err: _builtins.FdCapture | None = None

    def _ensure(self) -> tuple[_builtins.FdCapture, _builtins.FdCapture]:
        """Build the two fd captures on first use, started and immediately suspended.

        Lazy rather than built at ``init`` so a worker that only ever collects — and every
        unit test that imports this module — pays nothing and, more importantly, does not
        have two live ``dup``s of its stdio for its whole life.
        """
        if self._out is None or self._err is None:
            self._out = _builtins.FdCapture(1)
            self._err = _builtins.FdCapture(2)
            self._out.start()
            self._err.start()
            self._out.suspend()
            self._err.suspend()
        return self._out, self._err

    @contextlib.contextmanager
    def window(self) -> Generator[None, None, None]:
        """Capture everything written to fd 1 / fd 2 inside the block.

        Under ``-s`` / ``--no-capture`` this is a no-op, so a test's ``print`` lands on
        whatever ``sys.stdout`` is, which :func:`main` has already rebound to the worker's
        **stderr**.  The orchestrator forwards that stderr verbatim through
        ``RunReport::worker_stderr``.

        So `-s` under v2 means "not captured, not attributed to a test, forwarded live-ordered
        per worker" rather than pytest's "written straight to the terminal".  Documented
        divergence; the alternative — an extra inherited fd per worker — is plumbing for a
        flag whose whole purpose is `pdb`-style debugging, where `-n 1` is the sane setting
        anyway.
        """
        if not capture_enabled():
            yield
            return
        out, err = self._ensure()
        out.resume()
        err.resume()
        # pytest's `CaptureManager.item_capture`: a capsys/capfd set up in an earlier window
        # (the hooked path has one per phase) goes back on top of the `sys.stdout` the resume
        # just rebound, and comes off before the suspend (#174).
        try:
            if (fixture := _builtins._capture_fixture) is not None:
                fixture._resume()
            yield
        finally:
            if (fixture := _builtins._capture_fixture) is not None:
                fixture._suspend()
            out.suspend()
            err.suspend()

    @contextlib.contextmanager
    def disabled(self) -> Generator[None, None, None]:
        """Suspend the capture for a block — ``capsys.disabled()``'s global half.

        Guarded on :attr:`_builtins.FdCapture.started` rather than assuming the capture is
        live, because ``suspend`` is idempotent and ``resume`` is not *conditional*: called
        while the capture was already suspended — between tests, or under ``-s`` — the
        ``finally`` would **start** it, leaving the next boundary drain captured and
        attributed to whichever test ran next.  pytest's ``global_and_fixture_disabled``
        makes the same check (l. 840-843, ``do_global = ... and is_started()``).
        """
        out, err = self._out, self._err
        if out is None or err is None or not (out.started and err.started):
            yield
            return
        out.suspend()
        err.suspend()
        try:
            yield
        finally:
            out.resume()
            err.resume()

    @property
    def broken(self) -> bool:
        """True once a test has closed one of the streams out from under the capture.

        ``sys.stdout.close()`` in a test body closes **the capture's temporary file** — the
        redirect makes them the same object — and every later read raises ``ValueError: I/O
        operation on closed file``.  Left unguarded that exception escapes
        :func:`execute_test`, kills the worker with exit 1 mid-stream, and leaves every
        queued test unanswered; worse, exit 1 is indistinguishable from an uncaught
        traceback, i.e. from protocol drift.

        pytest has the same failure and reports it as a **test failure**, because reading the
        capture is part of its per-phase protocol (`_pytest/capture.py::CaptureFixture.snap`
        raising out of the item's capture context).  Probed: a test doing
        ``sys.stdout.close()`` reports ``FAILED`` for the call phase and ``ERROR`` for
        teardown.  :func:`_run_phases` reproduces that pair by consulting this flag after
        each phase.
        """
        return any(capture is not None and capture.broken for capture in (self._out, self._err))

    def drain(self) -> tuple[str, str]:
        """This test's ``(stdout, stderr)``, or markers if the test closed one of them.

        Never raises: this runs after the phases are over, so an exception here would
        destroy a result that has already been computed.  A capture the test broke is torn
        down and forgotten, so the **next** test gets a working one — strictly kinder than
        pytest, whose global capture stays broken, and invisible to the test that broke it.
        """
        if self._out is None or self._err is None:
            return "", ""
        try:
            out = self._out.snap()
        except ValueError:
            out = CAPTURE_CLOSED_MESSAGE
        try:
            err = self._err.snap()
        except ValueError:
            err = CAPTURE_CLOSED_MESSAGE
        if self.broken:
            self.close()
        return out, err

    def close(self) -> None:
        """Restore the real fds and drop the temporary files. Never raises."""
        for capture in (self._out, self._err):
            if capture is None:
                continue
            try:
                capture.done()
            except (OSError, ValueError):  # pragma: no cover - best effort at teardown
                pass
        self._out = None
        self._err = None


#: What a test that closed its own stream gets instead of captured output — and, when the
#: closure is what broke an otherwise-passing phase, that phase's failure message.
CAPTURE_CLOSED_MESSAGE: Final = "<capture closed by the test>"

#: Set to ``no`` by the orchestrator under ``-s`` / ``--no-capture``
#: (`src/engine/collect.rs::CAPTURE_ENV`, which **must be renamed in the same commit** as this).
#:
#: An environment variable rather than a protocol field because capture is *spawn*
#: configuration: it is constant for a worker's whole life and identical for every worker in
#: the pool, exactly like the interpreter path and the argv.  Putting it on the wire would
#: mean a `PROTOCOL_VERSION` bump for a value that can never vary between two messages.
CAPTURE_ENV: Final = "RUSTEST_CAPTURE"


def capture_enabled() -> bool:
    """Whether a test's ``sys.stdout``/``sys.stderr`` are redirected into :class:`_Capture`.

    Read per call rather than cached in a module constant so a test of this worker can set
    the variable and observe the effect without reloading the module.
    """
    return os.environ.get(CAPTURE_ENV, "").lower() not in ("no", "0", "false")


#: The worker's one capture, created on first use by :func:`_worker_capture`.
#:
#: Worker-lived rather than per test for the reason :class:`_Capture` gives: two temporary
#: files and four ``dup``s per test would be a filesystem round trip on the per-test overhead
#: budget.  Reset to ``None`` only when a test breaks it.
_capture: _Capture | None = None


def _worker_capture() -> _Capture:
    global _capture
    if _capture is None:
        _capture = _Capture()
        _builtins.set_global_capture_control(_capture.disabled)
    return _capture


def reset_capture() -> None:
    """Tear the worker's capture down, so the next test rebuilds it. **For in-process drivers.**

    A real worker never calls this: ``sys.stdout``/``sys.stderr`` are rebound once in
    :func:`main` and stay put, so one capture is correct for the process's whole life and
    :class:`_Capture` caches the streams it must restore accordingly.

    Anything that drives :func:`execute_test` *inside another test runner* breaks that
    assumption, because that runner swaps ``sys.stderr`` per test — a ``capsys`` fixture in
    this repo's own suite does exactly that.  A capture built during test A would then
    restore test A's stream at the end of test B, and B's output would surface under A's
    capture: measured, as a shutdown-drain message landing in pytest's global capture instead
    of in the ``capsys`` that was asserting on it.
    """
    global _capture
    capture, _capture = _capture, None
    if capture is not None:
        capture.close()
    _builtins.set_global_capture_control(None)


# -- the execute op ---------------------------------------------------------


def _condition_namespace(plan: ExecutionPlan) -> Mapping[str, object]:
    """The globals a string ``skipif``/``xfail`` condition is evaluated against.

    pytest uses ``item.obj.__globals__`` (`skipping.py` l. 113-114).  For a ``TestCase``
    method — where the plan carries no function — the module's namespace is the same dict.
    """
    globals_ = _safe_getattr(plan.func, "__globals__", None)
    if isinstance(globals_, dict):
        return cast(Mapping[str, object], globals_)
    return vars(plan.module)


def _run_body(plan: ExecutionPlan, runner: FixtureRunner, kwargs: Mapping[str, object]) -> None:
    """Run the test body: a ``TestCase`` through ``unittest``, anything else directly."""
    if plan.unittest_case is not None:
        recorder = _UnittestOutcomeRecorder()
        # The instance the SETUP phase built (`FixtureRunner.build_instance`), never a
        # fresh one: `setup_method` and any instance-touching fixture have already run
        # against it, and constructing a second here would silently discard everything they
        # did. pytest caches the same object on the item for the same reason.
        built = runner.instance
        case = (
            built
            if isinstance(built, unittest.TestCase)
            else cast(Callable[[str], unittest.TestCase], plan.unittest_case)(
                plan.unittest_method or "runTest"
            )
        )
        case(result=recorder)
        outcome = recorder.first_outcome()
        if outcome is not None:
            raise outcome
        return

    func = plan.func
    if func is None:  # pragma: no cover - collection always supplies one of the two
        raise RuntimeError(f"collected test {plan.id!r} has no function and no unittest case")
    # pytest calls `getattr(instance, name)`: a `@staticmethod` test gets no `self`, though
    # its fixtures still see `request.instance`.
    this = runner.instance
    if plan.owner is not None and isinstance(
        inspect.getattr_static(plan.owner, plan.parts[-1], None), staticmethod
    ):
        this = None
    if (
        _anyio_mod is not None
        and "anyio_backend" in plan.closure.names
        and inspect.iscoroutinefunction(func)
    ):
        # anyio's `pytest_pyfunc_call`: the body runs on the backend the fixture names.
        backend = kwargs.get("anyio_backend") or runner.fixture_value("anyio_backend", plan)
        if backend:
            bound = func.__get__(this) if this is not None else func
            _anyio_mod.run_test(bound, kwargs, backend)
            return
    if _hypothesis_mod is not None:
        obj = func.__get__(this) if this is not None else func
        with (
            _hypothesis_mod.around_call(obj, plan.id, plan.closure.arg2defs, plan.parametrized),
            _async_given(func, plan, runner),
        ):
            result = func(this, **kwargs) if this is not None else func(**kwargs)
    elif this is not None:
        result = func(this, **kwargs)
    else:
        result = func(**kwargs)
    _consume_test_result(plan, runner, result)


@contextlib.contextmanager
def _async_given(
    func: object, plan: ExecutionPlan, runner: FixtureRunner
) -> Generator[None, None, None]:
    """pytest-asyncio's ``AsyncHypothesisTest``: an ``async`` test under ``@given`` runs with
    ``func.hypothesis.inner_test`` swapped for a sync stand-in that runs each example on the
    test's loop, in one context per test (``_synchronize_coroutine``)."""
    inner = _given_inner(func)
    scope = runner.test_loop_scope(plan) if inspect.iscoroutinefunction(inner) else None
    if scope is None:
        yield
        return
    import contextvars

    coroutine = cast("Callable[..., Any]", inner)
    context = contextvars.copy_context()

    @functools.wraps(coroutine)
    def synchronized(*args: object, **kwargs: object) -> None:
        _ = runner.run_coroutine(coroutine(*args, **kwargs), scope, None, context)

    holder = _safe_getattr(func, "hypothesis", None)
    setattr(holder, "inner_test", synchronized)
    try:
        yield
    finally:
        setattr(holder, "inner_test", coroutine)


def _consume_test_result(plan: ExecutionPlan, runner: FixtureRunner, result: object) -> None:
    """Finish a test body whose call has returned — the **false-green guard**.

    An `async def` test called like a sync one returns a coroutine and raises nothing, so the
    run reports PASSED for a body that never executed. Measured before this existed:
    ``async def test(): assert 1 == 2`` printed ``1 passed`` while pytest printed ``1 failed``.

    The shape of the check is **pytest's**, `_pytest/python.py::pytest_pyfunc_call`
    (pytest 8.4.2, l. 150-168)::

        result = testfunction(**testargs)
        if hasattr(result, "__await__") or hasattr(result, "__aiter__"):
            async_fail(pyfuncitem.nodeid)
        elif result is not None:
            warnings.warn(PytestReturnNotNoneWarning(...))

    ...with one substitution, and it is **conditional on the asyncio mode**: where pytest
    calls ``async_fail`` for an awaitable ("async def functions are not natively supported.
    You need to install a suitable plugin"), rustest is that plugin *when it has been asked to
    be*. :meth:`FixtureRunner.test_loop_scope` answers that — a scope when the test is an
    asyncio test, ``None`` when ``asyncio_mode = strict`` and nothing marked it — and ``None``
    routes to pytest's own failure. Probed on pytest 8.4.2 + pytest-asyncio 1.2.0 in strict
    mode: an unmarked ``async def test_x`` reports **failed** with exactly that message.

    The duck-typed ``__await__`` test rather than ``inspect.iscoroutine`` is the point of
    porting it: a custom awaitable — an object with ``__await__``, a ``Future``, an ``anyio``
    task wrapper — is not a coroutine, and the narrower check dropped it silently, which is
    the same false-green one layer along.

    ``__aiter__`` without ``__await__`` is an **async generator object**, which nothing can
    run as a test: pytest fails it and pytest-asyncio refuses it at collection
    (:func:`_async_generator_xfail`). A plain function that *returns* one lands here, and
    gets pytest's own failure with pytest's own message.

    The third branch — a test that ``return``s a non-``None`` value — is pytest's
    ``PytestReturnNotNoneWarning``, which a ``filterwarnings = error`` turns into a failure.

    **A fresh ``contextvars.Context`` per test body, and it is isolation, not tidiness.**
    pytest-asyncio builds one per item — ``context = contextvars.copy_context()`` in
    `PytestAsyncioFunction.runtest` (l. 465-473), handed to `_synchronize_coroutine`
    (l. 708-723) as ``runner.run(coro, context=context)``. Without it every test sharing a
    runner shares **one** context, which is the runner's own, so a ``ContextVar`` set in one
    test is still set in the next. Measured under ``asyncio_mode = auto`` with both loop
    scopes ``session`` — the acceptance shape — where pytest
    printed ``unset`` for the second test and rustest printed ``from-test-one``. Anything
    that stores request state, a DB session or a trace id in a ``ContextVar`` (structlog,
    SQLAlchemy's async session, OpenTelemetry) leaks across tests on that shape, and leaks
    *forward*, so the symptom lands on a test that did nothing wrong.

    The **fixture** call sites deliberately pass no context and run in the runner's own,
    which is where a fixture's ``ContextVar`` writes have to end up for a test to see them:
    the oracle achieves the same reachability the long way round, copying a context per
    fixture and then replaying the changes into the caller's with
    ``_apply_contextvar_changes`` (l. 385-414). Both routes make a session fixture's
    ``ContextVar`` visible to the tests it serves — probed, ``from-fixture`` on both runners,
    before and after this change. What the oracle additionally buys with the long route is a
    *reset* finalizer at the end of the fixture's scope, which this does not have; see the
    named gaps in the Task 1 report.
    """
    if hasattr(result, "__await__"):
        scope = runner.test_loop_scope(plan)
        if scope is None:
            _fail(ASYNC_NOT_SUPPORTED_MESSAGE)
        import contextvars

        _ = runner.run_coroutine(
            result,
            scope,
            _asyncio_timeout(_asyncio_mark(plan.marks)),
            contextvars.copy_context(),
        )
    elif hasattr(result, "__aiter__"):
        _fail(ASYNC_NOT_SUPPORTED_MESSAGE)
    elif result is not None:
        from .compat.pytest import PytestReturnNotNoneWarning

        warnings.warn(
            PytestReturnNotNoneWarning(
                f"Test functions should return None, but {plan.id} returned {type(result)!r}.\n"
                + "Did you mean to use `assert` instead of `return`?\n"
                + "See https://docs.pytest.org/en/stable/how-to/assert.html#return-not-none"
                + " for more information."
            )
        )


def drain_boundaries(plan: ExecutionPlan, runner: FixtureRunner) -> BaseException | None:
    """Unwind the scopes the incoming test does not share, **outside its capture window**.

    Placement is the whole point.  Class- and module-scoped teardown belongs to the tests
    that just *finished*, so running it inside the next test's capture window prefixes
    the previous module's teardown output onto an unrelated test's ``stdout`` — reviewer's
    probe: ``TEARDOWN-CLASS``/``TEARDOWN-MODULE`` appearing in ``test_two``'s capture.  That
    is not a cosmetic mix-up; it attributes one test's output to another on the wire.

    **Documented 1b.2 divergence.**  pytest prints this output under the *previous* test's
    teardown section, because ``runtestprotocol`` is handed ``nextitem`` and can unwind at
    the right moment.  The execute wire has no lookahead, so boundary-teardown output goes to
    the worker's stderr instead of onto any test's ``stdout``.  Attributing it to the test
    that owns it needs per-boundary capture and a place on the wire to put it — 1c, with the
    session-scope channel.

    :meth:`FixtureRunner.note_test_boundary` is called here as well as (idempotently) from
    ``setup``, so the class drain happens out here too rather than half in and half out.

    Returns the exception instead of raising it, so :func:`execute_test` can send it as the
    *previous* test's teardown error (``previous_teardown``), which is where pytest's
    ``nextitem`` teardown puts it; the incoming test runs as if nothing happened.
    """
    try:
        runner.note_module_boundary(plan.path)
        runner.note_test_boundary(plan.class_name)
    except ABORT_EXCEPTIONS:
        raise
    except BaseException as exc:  # noqa: BLE001 - returned, classified by the caller
        return exc
    return None


def _log_capture_for(plan: ExecutionPlan) -> _builtins.LogCapture | None:
    """The logging capture this test needs, or ``None``.

    pytest installs its capture handler for **every** item (`_pytest/logging.py::
    LoggingPlugin.pytest_runtest_setup`), because the same handler also feeds the
    ``add_report_section(when, "log", ...)`` block the terminal prints under a failure.  The
    worker wire has no report sections, so the only reader is the ``caplog`` fixture and the
    handler is installed only when a test's **closure** contains it.

    The closure rather than the signature: an autouse fixture, a ``usefixtures`` mark or a
    fixture-of-a-fixture can pull ``caplog`` in without the test naming it, and all three are
    tests whose records pytest would capture.

    Installing it here — before the setup phase — rather than from the fixture body is the
    point of the whole function: a *fixture* that logs during setup is in
    ``caplog.get_records("setup")`` under pytest, and a handler added when the fixture body
    ran would have missed every record logged before it.
    """
    if "caplog" not in plan.closure.names:
        return None
    return _builtins.LogCapture()


def _run_phases(
    plan: ExecutionPlan,
    runner: FixtureRunner,
    capture: _Capture,
) -> list[PhaseReport]:
    """setup -> call -> teardown, with per-phase exception capture.

    Port of `_pytest/runner.py::runtestprotocol` (l. 122-147), including the two structural
    rules that are easy to lose:

    * **the call phase runs only if setup passed** (``if rep.passed:``), and ``passed`` there
      means *after* the xfail promotion, so an ``xfail``-marked test whose fixture blew up
      never executes its body;
    * **teardown runs regardless**, so a fixture that was half set up is still unwound and a
      teardown failure is still reported.

    Marks are evaluated inside the setup phase because that is where pytest evaluates them
    (`skipping.py::pytest_runtest_setup`, ``tryfirst``): a ``skip`` mark therefore short-
    circuits **before any fixture is built** — probed, a skipped test whose fixture raises
    reports SKIPPED — and a mark that cannot be evaluated at all is a setup *error*.

    After each phase the capture is checked for having been **closed by the test**
    (:attr:`_Capture.broken`).  A phase that otherwise passed becomes a failure, which is
    what reproduces pytest's probed ``FAILED`` (call) + ``ERROR`` (teardown) pair for
    ``sys.stdout.close()`` — see :attr:`_Capture.broken`.

    Each phase also runs inside its **own** logging window when the test asks for ``caplog``
    (:func:`_log_capture_for`), which is pytest's ``_runtest_for(item, when)``: the handler is
    reset per phase, so ``caplog.records`` inside the body holds the call phase's records only
    and a teardown fixture does not see the body's.
    """
    log_capture = _log_capture_for(plan)
    _builtins.set_log_capture(log_capture)

    @contextlib.contextmanager
    def phase(when: str) -> Generator[None, None, None]:
        if log_capture is None:
            yield
            return
        with log_capture.phase(when):
            yield

    try:
        hooks = _hookwire_mod.hook_runner() if _hookwire_mod is not None else None
        if hooks is not None:
            directory = _directory_key(plan.path)
            if _ship_reports or hooks.runs_any(_PER_TEST_HOOKS, directory):
                return _hooked_phases(plan, runner, capture, phase, hooks, directory)
        return _phases(plan, runner, capture, phase)
    finally:
        _builtins.set_log_capture(None)


@functools.lru_cache(maxsize=None)
def _directory_key(path: Path) -> str:
    """The normcased directory a test file's hooks are looked up by (its ``ihook``)."""
    return os.path.normcase(str(path.parent))


#: The hooks pytest calls for every test; any one of them takes a test down the hooked path.
_PER_TEST_HOOKS: Final = (
    "pytest_runtest_logstart",
    "pytest_runtest_logfinish",
    "pytest_runtest_setup",
    "pytest_runtest_call",
    "pytest_runtest_teardown",
    "pytest_runtest_makereport",
    "pytest_runtest_logreport",
)


def _phases(
    plan: ExecutionPlan,
    runner: FixtureRunner,
    capture: _Capture,
    phase: Callable[[str], AbstractContextManager[None]],
) -> list[PhaseReport]:
    """:func:`_run_phases`' body, with the logging window as an argument.

    Split out so the ``caplog`` plumbing is set up and torn down in exactly one place: a
    ``return`` from inside the ``try`` above would otherwise have to remember to clear the
    module-level slot on every path.
    """
    namespace = _condition_namespace(plan)
    xfailed: Xfail | None = None
    setup_exc: BaseException | None = None
    kwargs: Mapping[str, object] = {}
    try:
        with phase("setup"):
            skipped = evaluate_skip_marks(plan.marks, namespace)
            if skipped is not None:
                raise _Skipped(skipped.reason)
            xfailed = evaluate_xfail_marks(plan.marks, namespace)
            if xfailed is not None and not xfailed.run:
                raise _XFailed("[NOTRUN] " + xfailed.reason)
            kwargs = runner.setup(plan)
            collect_unraisable_exceptions()
    except ABORT_EXCEPTIONS:
        raise
    except BaseException as exc:  # noqa: BLE001 - classified below, never dropped
        setup_exc = exc

    reports = [_checked(report_for_phase("setup", setup_exc, xfailed), capture)]

    if reports[0].outcome == "passed":
        call_exc: BaseException | None = None
        try:
            with phase("call"):
                # `skipping.py::pytest_runtest_call` (l. 253-268): an xfail mark applied since
                # setup (`request.applymarker` in a fixture, or in the body) still counts.
                if xfailed is None:
                    xfailed = _current_xfail(runner, plan, namespace)
                if xfailed is not None and not xfailed.run:
                    raise _XFailed("[NOTRUN] " + xfailed.reason)
                try:
                    _run_body(plan, runner, kwargs)
                finally:
                    if xfailed is None:
                        xfailed = _current_xfail(runner, plan, namespace)
                collect_unraisable_exceptions()
        except ABORT_EXCEPTIONS:
            raise
        except BaseException as exc:  # noqa: BLE001 - classified below, never dropped
            call_exc = exc
        reports.append(_checked(report_for_phase("call", call_exc, xfailed), capture))

    teardown_exc: BaseException | None = None
    try:
        with phase("teardown"):
            runner.teardown("function")
            collect_unraisable_exceptions()
    except ABORT_EXCEPTIONS:
        raise
    except BaseException as exc:  # noqa: BLE001 - classified below, never dropped
        teardown_exc = exc
    reports.append(_checked(report_for_phase("teardown", teardown_exc, xfailed), capture))
    return reports


def _current_xfail(
    runner: FixtureRunner, plan: ExecutionPlan, namespace: Mapping[str, object]
) -> Xfail | None:
    """`evaluate_xfail_marks(item)` over the item's marks as they are now."""
    node = runner.current_node
    if node is None or node.nodeid != plan.id or len(node.own_markers) == len(plan.marks):
        return None  # nothing added since setup evaluated these marks (add_marker only grows)
    return evaluate_xfail_marks(node.own_markers, namespace)


def _hooked_phases(
    plan: ExecutionPlan,
    runner: FixtureRunner,
    capture: _Capture,
    phase: Callable[[str], AbstractContextManager[None]],
    hooks: HookRunner,
    directory: str,
) -> list[PhaseReport]:
    """`runner.py::runtest_protocol` with the hooks: ``logstart``, then per phase
    ``CallInfo.from_call(ihook.pytest_runtest_<when>)`` -> ``pytest_runtest_makereport`` ->
    ``pytest_runtest_logreport``, then ``logfinish``.  pytest's own implementations of each
    hook take their places in the chains (:func:`rustest._hookshim.builtin_impl`), so a user's
    ``tryfirst`` / plain / ``trylast`` implementation and wrapper run where pluggy runs them --
    a ``trylast`` makereport wrapper sees the report before the xfail promotion, a plain one
    after it.

    Output is captured where pytest captures it: ``capture.py``'s wrapper sits inside every
    user wrapper and around every plain implementation of the three ``runtest`` hooks, and
    ``logstart`` / ``makereport`` / ``logreport`` / ``logfinish`` run outside it, so what they
    print reaches the worker's stderr, which the run forwards.

    A hook that raises in ``makereport`` / ``logreport`` / ``logstart`` / ``logfinish`` is not
    caught: as under pytest it ends the session (an internal error, exit 3).  A violation is
    caught and reported as the test's error, carrying the hand-off.
    """
    from ._hookshim import HookUnsupported, builtin_impl
    from ._runtest import (
        CallInfo,
        FailureRepr,
        ReprFileLocation,
        TestReport,
        record_of,
        reprcrash,
    )

    node = _ItemNode(plan, None)
    namespace = _condition_namespace(plan)
    xfailed: list[Xfail | None] = [None]  # pytest's `item.stash[xfailed_key]`
    funcargs: dict[str, object] = {}
    torn = [False]  # pytest's own teardown ran (M6)
    test_code = _test_code(plan)

    def capture_wrapper(item: object) -> Generator[None, object, object]:
        with capture.window():
            return (yield)

    def skipping_setup(item: object) -> None:
        skipped = evaluate_skip_marks(node.own_markers, namespace)
        if skipped is not None:
            exc = _Skipped(skipped.reason)
            setattr(exc, "_use_item_location", True)
            raise exc
        xfailed[0] = evaluate_xfail_marks(node.own_markers, namespace)
        if xfailed[0] is not None and not xfailed[0].run:
            raise _XFailed("[NOTRUN] " + xfailed[0].reason)

    def runner_setup(item: object) -> None:
        try:
            funcargs.update(runner.setup(plan, node))
        except SKIPPED_EXCEPTIONS as exc:
            # `fixtures.py::pytest_fixture_setup`: a fixture's skip reports the item's place.
            setattr(exc, "_use_item_location", True)
            raise

    def skipping_call(item: object) -> Generator[None, object, object]:
        if xfailed[0] is None:
            xfailed[0] = evaluate_xfail_marks(node.own_markers, namespace)
        if xfailed[0] is not None and not xfailed[0].run:
            raise _XFailed("[NOTRUN] " + xfailed[0].reason)
        try:
            return (yield)
        finally:
            if xfailed[0] is None:
                xfailed[0] = evaluate_xfail_marks(node.own_markers, namespace)

    def runner_call(item: object) -> None:
        _run_body(plan, runner, funcargs)

    def runner_teardown(item: object) -> None:
        torn[0] = True
        runner.teardown("function")

    def unraisable(item: object) -> None:
        collect_unraisable_exceptions()

    def runner_makereport(item: object, call: CallInfo[object]) -> TestReport:
        exc = None if call.excinfo is None else cast(BaseException, call.excinfo.value)
        outcome, message = raw_outcome(exc)
        longrepr: object = None
        if exc is None:
            if capture.broken:
                outcome, message = "failed", CAPTURE_CLOSED_MESSAGE
                longrepr = FailureRepr(
                    ReprFileLocation(str(plan.path), node.location[1] + 1, message)
                )
        elif outcome == "skipped":
            text = "Skipped: " + (message or "")
            if getattr(exc, "_use_item_location", False):  # a skip mark, or a fixture's skip
                longrepr = (str(plan.path), node.location[1] + 1, text)
            else:
                crash = reprcrash(exc, text)
                longrepr = (crash.path, crash.lineno, crash.message)
        else:
            message = _format_exception(exc, test_code)
            longrepr = FailureRepr(reprcrash(exc))
        return TestReport(
            plan.id,
            node.location,
            {name: 1 for name in node.keywords},
            outcome,
            longrepr,
            call.when,
            call.duration,
            call.start,
            call.stop,
            list(node.user_properties),
            message,
        )

    def skipping_makereport(
        item: object, call: CallInfo[object]
    ) -> Generator[None, object, TestReport]:
        rep = cast(TestReport, (yield))
        exc = None if call.excinfo is None else cast(BaseException, call.excinfo.value)
        before = rep._message
        outcome, message, wasxfail = xfail_promotion(
            call.when, exc, xfailed[0], rep.outcome, before
        )
        if outcome == "failed" and exc is None and message != before:
            rep._longrepr = message  # `[XPASS(strict)] ...`
        rep._outcome, rep._message = outcome, message
        if wasxfail is not None:
            setattr(rep, "wasxfail", wasxfail)
        return rep

    # Registration order is pytest's: capture before skipping, so skipping's wrapper is the
    # outer of the two; both are inside every user wrapper (registered later).
    builtins: dict[str, list[object]] = {
        "setup": [
            builtin_impl("pytest_runtest_setup", capture_wrapper, wrapper=True),
            builtin_impl("pytest_runtest_setup", skipping_setup, tryfirst=True),
            builtin_impl("pytest_runtest_setup", runner_setup),
            builtin_impl("pytest_runtest_setup", unraisable, trylast=True),
        ],
        "call": [
            builtin_impl("pytest_runtest_call", capture_wrapper, wrapper=True),
            builtin_impl("pytest_runtest_call", skipping_call, wrapper=True),
            builtin_impl("pytest_runtest_call", runner_call),
            builtin_impl("pytest_runtest_call", unraisable, trylast=True),
        ],
        "teardown": [
            builtin_impl("pytest_runtest_teardown", capture_wrapper, wrapper=True),
            builtin_impl("pytest_runtest_teardown", runner_teardown),
            builtin_impl("pytest_runtest_teardown", unraisable, trylast=True),
        ],
    }
    makereport = [
        builtin_impl("pytest_runtest_makereport", runner_makereport),
        builtin_impl("pytest_runtest_makereport", skipping_makereport, wrapper=True),
    ]

    def run_phase(when: str) -> PhaseReport:
        def body() -> object:
            return hooks.run_hook(
                f"pytest_runtest_{when}",
                directory,
                cast("list[Any]", builtins[when]),
                item=node,
                nextitem=None,
            )

        with phase(when):
            call = CallInfo[object].from_call(body, when, reraise=ABORT_EXCEPTIONS)
        if when == "teardown" and not torn[0]:
            # A teardown hook raised (or skipped) before pytest's own teardown ran: pytest
            # leaves the fixtures up and fails the next test's setup; rustest cannot.
            hooks.note_reason(
                f"a pytest_runtest_teardown hook raised before {plan.id}'s fixtures were torn"
                + " down, which rustest's hook runtime does not support"
            )
            with contextlib.suppress(Exception):
                runner.teardown("function")
        try:
            report = cast(
                TestReport,
                hooks.run_hook(
                    "pytest_runtest_makereport",
                    directory,
                    cast("list[Any]", makereport),
                    item=node,
                    call=call,
                ),
            )
            _ = hooks.run_hook("pytest_runtest_logreport", directory, report=report)
            if _ship_reports:
                _shipped.append(record_of(report))
        except HookUnsupported as exc:
            return PhaseReport(when, "failed", exc.reason)
        if when == "teardown" and report.outcome == "skipped":
            # pytest counts the call's outcome and the teardown's skip, two reports; the wire
            # carries one status per test.
            hooks.note_reason(
                f"{plan.id}'s teardown was skipped, which pytest reports beside the test's own"
                + " outcome and rustest's hook runtime does not support"
            )
        wasxfail = cast("str | None", getattr(report, "wasxfail", None))
        message = report._message
        if wasxfail is not None and not bool(message):
            message = wasxfail or None
        return PhaseReport(when, report.outcome, message, wasxfail)

    if _ship_reports:
        _shipped.append({"hook": "logstart", "nodeid": plan.id, "location": list(node.location)})
    with capture.disabled():
        try:
            _ = hooks.run_hook(
                "pytest_runtest_logstart", directory, nodeid=plan.id, location=node.location
            )
        except HookUnsupported:
            pass  # recorded: the test reports an error and carries the hand-off
        reports = [run_phase("setup")]
        if reports[0].outcome == "passed":
            reports.append(run_phase("call"))
        reports.append(run_phase("teardown"))
        node.funcargs = None
        try:
            _ = hooks.run_hook(
                "pytest_runtest_logfinish", directory, nodeid=plan.id, location=node.location
            )
        except HookUnsupported:
            pass
    if _ship_reports:
        _shipped.append({"hook": "logfinish", "nodeid": plan.id, "location": list(node.location)})
    return reports


def _test_code(plan: ExecutionPlan) -> types.CodeType | None:
    """The code object of the test function itself, where pytest cuts a failure's traceback."""
    func: object = plan.func
    if plan.unittest_case is not None and plan.unittest_method is not None:
        func = _safe_getattr(plan.unittest_case, plan.unittest_method, None)
    try:
        func = inspect.unwrap(cast("Callable[..., object]", func))
    except (TypeError, ValueError):
        pass
    code = _safe_getattr(func, "__code__", None)
    return code if isinstance(code, types.CodeType) else None


def _checked(report: PhaseReport, capture: _Capture) -> PhaseReport:
    """Turn a phase that closed the capture into a failure, as pytest does.

    Only a report that is otherwise a *plain pass* is rewritten: a test that both failed and
    closed its stream keeps its real failure, which is the more useful message and is also
    what pytest reports (its own ``snap`` runs after the body's exception is recorded).
    """
    if not capture.broken or not report.plain_pass:
        return report
    return PhaseReport(report.phase, "failed", CAPTURE_CLOSED_MESSAGE)


def execute_test(test_id: str) -> ResultResponse:
    """Run one collected test and build its ``test_result`` response.

    The plan comes from this worker's own collection index, so the module is warm and the
    function object is the one enumeration saw; an id that is not in the index is
    :class:`UnknownTestError` — protocol drift, handled in :func:`main`, never answered with
    a fabricated result.

    ``duration_s`` is ``time.perf_counter`` around all three phases — a monotonic clock, so
    it cannot go backwards over an NTP step — and covers fixture setup and teardown as well
    as the body, which is what makes the orchestrator's sum comparable to wall time.  The
    boundary drain is deliberately **outside** both the capture window and the clock: it is
    the previous tests' teardown, and charging its cost and its output to this test would
    misattribute both (:func:`drain_boundaries`).

    Nothing in here may raise on behalf of a *test*: a result that has been computed must
    reach the wire, or the worker dies mid-stream and every queued test goes unanswered.
    That is why the capture read goes through :meth:`_Capture.drain`.
    """
    try:
        plan = execution_plan(test_id)
    except KeyError as exc:
        raise UnknownTestError(str(exc.args[0]) if exc.args else test_id) from None

    runner = _execution_runner()
    recorded: list[RecordedWarningDict] = []
    fault_mark = _hookwire_mod.fault_mark() if _hookwire_mod is not None else None
    late = _drain_previous(plan, runner, recorded)

    capture = _worker_capture()
    _shipped.clear()
    runner.wide_s = 0.0
    started = time.perf_counter()
    with capture.window(), warnings_window(plan.id, plan.marks, recorded), _timeout(plan.marks):
        reports = _run_phases(plan, runner, capture)
    duration = time.perf_counter() - started
    # The test's own time: what it costs wherever it runs. A wide fixture's setup lands on
    # whichever test a slice starts with, and would move the split's cuts from run to run.
    own = max(duration - runner.wide_s, 0.0)
    result = _result_for(
        plan, reports, duration, own, capture.drain(), recorded, _faults_since(fault_mark)
    )
    if late is not None:
        result["previous_teardown"] = late
    return result


def _drain_previous(
    plan: ExecutionPlan, runner: FixtureRunner, recorded: list[RecordedWarningDict]
) -> LateTeardownDict | None:
    """:func:`execute_test`'s boundary: unwind what *plan* does not share with the previous
    test, outside *plan*'s capture, and answer the previous test's late teardown error."""
    global _previous_plan
    previous = _previous_plan
    if previous is not None and runner.has_wide_finalizers():
        with warnings_window(previous.id, previous.marks, recorded):
            boundary_exc = drain_boundaries(plan, runner)
            if boundary_exc is None:
                try:
                    collect_unraisable_exceptions()
                except ABORT_EXCEPTIONS:
                    raise
                except BaseException as exc:  # noqa: BLE001 - the previous test's teardown
                    boundary_exc = exc
    else:
        # Nothing class- or module-scoped is open, so the drain cannot run user code: no
        # window needed (two `catch_warnings` per test were measurable).
        boundary_exc = drain_boundaries(plan, runner)
    if boundary_exc is not None:
        _wide_teardown_failed(previous)
    _previous_plan = plan
    if boundary_exc is not None and previous is not None:
        return _late_teardown(previous, boundary_exc)
    return None


def _faults_since(fault_mark: object) -> list[str]:
    """The hook-runtime faults since *fault_mark*, as hand-off reasons."""
    found, _builtins.pytest_only[:] = list(_builtins.pytest_only), []
    if _hookwire_mod is None or fault_mark is None:
        return found
    return found + [_hookwire_mod.REASON_PREFIX + r for r in _hookwire_mod.faults_since(fault_mark)]


def _result_for(
    plan: ExecutionPlan,
    reports: Sequence[PhaseReport],
    duration: float,
    own_s: float,
    captured: tuple[str, str],
    recorded: list[RecordedWarningDict],
    handoff: list[str],
) -> ResultResponse:
    """One ``test_result`` from a test's phase reports and what it wrote and warned."""
    # pytest reports a failed teardown beside the test's own outcome (`1 passed, 1 error`).
    teardown = reports[-1]
    torn = teardown.phase == "teardown" and teardown.outcome == "failed" and len(reports) > 1
    report = reduce_reports(reports[:-1] if torn else reports)
    status, message = report.status, report.message
    if handoff:
        # A hook (or a shim a hook kept) touched what the runtime cannot answer while this test
        # ran.  The user may have swallowed the exception it raised (`except BaseException`,
        # a `__del__`): the test is an error anyway, and the session is pytest's to run
        # (`handoff`) unless `--no-pytest-fallback` keeps it here.
        status = "error"
        message = "\n".join([*([message] if message is not None and message else []), *handoff])
    result: ResultResponse = {
        "op": "test_result",
        "id": plan.id,
        "status": status,
        "duration_s": duration,
        "own_s": own_s,
    }
    if message is not None and message:
        result["message"] = message
    if handoff:
        result["handoff"] = handoff
    if _ship_reports:
        result["reports"] = list(_shipped)
    global _failed_reports
    _failed_reports += int(status in ("failed", "error")) + int(torn)
    captured_out, captured_err = captured
    if captured_out:
        result["stdout"] = captured_out
    if captured_err:
        result["stderr"] = captured_err
    if recorded:
        result["warnings"] = recorded
    if torn:
        result["teardown_error"] = teardown.message or ""
    return result


def _late_teardown(plan: ExecutionPlan, exc: BaseException) -> LateTeardownDict:
    """A scope teardown that failed after *plan*'s result went out: its error, by id."""
    return {
        "id": plan.id,
        "message": report_for_phase("teardown", exc, None).message or "",
    }


# ---------------------------------------------------------------------------
# protocol
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WorkerState:
    """What ``init`` established, needed by every later ``collect_file``."""

    rootdir: Path
    naming: Naming
    #: The three ``asyncio_*`` ini values (protocol v4).  Defaulted so every test in this
    #: repo that builds a state by hand keeps working and states, by omission, that it is
    #: not exercising the mode.
    asyncio: AsyncioConfig = _DEFAULT_ASYNCIO
    #: The ``xfail_strict`` ini's raw text, or ``None`` when unset (protocol v14).
    xfail_strict: str | None = None
    #: Where warnings outside a test are located from (``WarningReport.get_location``).
    invocation_dir: Path | None = None


_state: WorkerState | None = None

# -- warnings: `_pytest/warnings.py`, ported ------------------------------------------


class RecordedWarningDict(TypedDict):
    """``RecordedWarning`` (``src/engine/protocol.rs``): pytest's ``WarningReport``, as text."""

    location: str
    message: str


WarningAction = Literal["default", "always", "all", "ignore", "module", "once", "error"]
#: ``warnings.filterwarnings``'s positional arguments, as `parse_warning_filter` returns them.
WarningFilter = tuple[WarningAction, str, type[Warning], str, int]

#: ``init``'s ``filterwarnings`` ini, parsed once (pytest parses it once per window; the
#: answer cannot change within a session).
_warning_filters: tuple[WarningFilter, ...] = ()

#: The test the last ``execute_test`` ran, whose scopes the next one's boundary drain tears
#: down -- under *its* marks, since pytest runs that teardown inside the previous item's
#: ``runtest`` window.
_previous_plan: ExecutionPlan | None = None

#: The session has a controller process (protocol v18): every phase report goes on the test's
#: result (``reports``) for it, and every test takes the hooked path that builds them.
_ship_reports = False

#: The current test's shipped phase reports.
_shipped: list[dict[str, object]] = []

#: This worker's failed reports so far (pytest's ``session.testsfailed`` counts reports: a test
#: failing in its call and erroring in teardown is two), for a ``pytest.exit`` mid-run.
_failed_reports = 0

#: The session facts the last ``execute_batch`` carried (v18): what this worker's session end
#: needs if a test calls ``pytest.exit()`` before ``end_session`` arrives.
_session_base: dict[str, object] | None = None

#: The warnings the shutdown teardown recorded, for ``bye``.
_shutdown_warnings: list[RecordedWarningDict] = []

#: The session's warning filters, entered at ``init`` and left at ``shutdown``.
_session_warnings: warnings.catch_warnings[None] | None = None


@functools.cache
def parse_warning_filter(arg: str) -> WarningFilter:
    """Port of `_pytest/config/__init__.py::parse_warning_filter` with ``escape=False``.

    ``escape=True`` is ``-W``'s, which rustest does not take (an unknown flag hands the session
    to pytest). Raises ``ValueError`` (or the category's import error) where pytest raises
    ``UsageError``. Cached: a mark's filters are parsed once, not once per test, and the
    category import is done once.
    """
    parts = arg.split(":")
    if len(parts) > 5:
        raise ValueError(
            f"Too many fields ({len(parts)}), expected at most 5 separated by colons:"
            + " action:message:category:module:line"
        )
    parts += [""] * (5 - len(parts))
    action_, message, category_, module, lineno_ = (part.strip() for part in parts)
    # pytest calls the interpreter's own `warnings._getaction`, so the accepted actions are
    # this Python's (`all` exists from 3.14 only).
    getaction = cast("Callable[[str], str]", getattr(warnings, "_getaction"))
    option_error = cast("type[Exception]", getattr(warnings, "_OptionError"))
    try:
        action = cast("WarningAction", getaction(action_))
    except option_error as exc:
        raise ValueError(str(exc)) from None
    category = _resolve_warning_category(category_)
    lineno = 0
    if lineno_:
        lineno = int(lineno_)
        if lineno < 0:
            raise ValueError(f"invalid lineno {lineno_!r}: number is negative")
    import re

    _ = re.compile(message)
    _ = re.compile(module)
    return action, message, category, module, lineno


def _resolve_warning_category(category: str) -> type[Warning]:
    """Port of `_pytest/config/__init__.py::_resolve_warning_category`: imports propagate."""
    if not category:
        return Warning
    if "." not in category:
        import builtins

        found: object = getattr(builtins, category)
    else:
        module, _, klass = category.rpartition(".")
        found = getattr(__import__(module, None, None, [klass]), klass)
    if not (isinstance(found, type) and issubclass(found, Warning)):
        raise ValueError(f"{found} is not a Warning subclass")
    return found


def apply_session_warning_filters() -> None:
    """The filters every one of pytest's windows starts from (`catch_warnings_for_item`).

    ``always`` for the two deprecation categories unless the interpreter was given
    ``-W``/``PYTHONWARNINGS``, then the ini lines in order, each inserted at the front, so a
    later line wins.
    """
    if not sys.warnoptions:
        warnings.filterwarnings("always", category=DeprecationWarning)
        warnings.filterwarnings("always", category=PendingDeprecationWarning)
    for spec in _warning_filters:
        warnings.filterwarnings(*spec)


def _tracemalloc_message(source: object) -> str:
    """Port of `_pytest/tracemalloc.py::tracemalloc_message`."""
    if source is None:
        return ""
    import tracemalloc

    allocated = tracemalloc.get_object_traceback(source)
    if allocated is not None:
        return "\nObject allocated at:\n" + "\n".join(allocated.format())
    url = "https://docs.pytest.org/en/stable/how-to/capture-warnings.html#resource-warnings"
    return (
        "Enable tracemalloc to get traceback where the object was allocated.\n"
        + f"See {url} for more info."
    )


def _warning_text(record: warnings.WarningMessage) -> str:
    """`_pytest/warnings.py::warning_record_to_str`."""
    return warnings.formatwarning(
        str(record.message), record.category, record.filename, record.lineno, record.line
    ) + _tracemalloc_message(record.source)


# -- unraisable and thread exceptions: `_pytest/unraisableexception.py`, `threadexception.py`


@dataclass(frozen=True)
class _Unraised:
    """``UnraisableMeta`` / ``ThreadExceptionMeta``: the text, computed when it happened."""

    msg: str
    cause_msg: str
    exc_value: BaseException | None


#: What ``sys.unraisablehook`` and ``threading.excepthook`` received since the last collection.
#: A ``BaseException`` entry is the hook itself failing (pytest's ``hook_error``).
_unraisable: list[_Unraised | BaseException] = []
_thread_exceptions: list[_Unraised | BaseException] = []
_previous_hooks: tuple[Callable[..., object], Callable[..., object]] | None = None


def _record_unraisable(unraisable: sys.UnraisableHookArgs, /) -> None:
    """``unraisable_hook``: the strings are computed now, while the object still exists."""
    try:
        err_msg = "Exception ignored in" if unraisable.err_msg is None else unraisable.err_msg
        summary = f"{err_msg}: {unraisable.object!r}"
        trace = "\n\n" + "".join(
            traceback.format_exception(
                unraisable.exc_type, unraisable.exc_value, unraisable.exc_traceback
            )
        )
        tail = "\n" + _tracemalloc_message(unraisable.object)
        found = _routed("unraisable")
        found.append(_Unraised(summary + trace + tail, summary + tail, unraisable.exc_value))
    except BaseException as exc:
        _routed("unraisable").append(exc)
        raise


def _record_thread_exception(args: threading.ExceptHookArgs, /) -> None:
    """``thread_exception_hook``."""
    try:
        name = "<unknown>" if args.thread is None else args.thread.name
        summary = f"Exception in thread {name}"
        trace = "\n\n" + "".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
        )
        tail = "\n" + _tracemalloc_message(args.thread)
        found = _routed("thread_exceptions", _thread_context(args.thread))
        found.append(_Unraised(summary + trace + tail, summary + tail, args.exc_value))
    except BaseException as exc:
        _routed("thread_exceptions", _thread_context(args.thread)).append(exc)
        raise


def _thread_context(thread: threading.Thread | None) -> contextvars.Context | None:
    """The context *thread* ran its target in, when it has one of its own.

    A thread that inherits its starter's context (the default on a free-threaded build,
    ``sys.flags.thread_inherit_context``) runs its target in a copy of it, but ``threading``
    calls ``excepthook`` after leaving that copy, so the hook sees none of the test's routing.
    """
    return cast("contextvars.Context | None", getattr(thread, "_context", None))


def install_exception_hooks() -> None:
    """Both plugins' ``pytest_configure``: install the hooks for the whole session."""
    global _previous_hooks
    if _previous_hooks is None:
        _previous_hooks = (sys.unraisablehook, threading.excepthook)
        sys.unraisablehook = _record_unraisable
        threading.excepthook = _record_thread_exception


def _collect(found: list[_Unraised | BaseException], category: type[Warning], what: str) -> None:
    """``collect_unraisable`` / ``collect_thread_exception``: warn each, raise the errors."""
    errors: list[BaseException] = []
    while found:
        meta = found.pop()
        if isinstance(meta, BaseException):
            hook_error = RuntimeError(f"Failed to process {what}")
            hook_error.__cause__ = meta
            errors.append(hook_error)
            continue
        try:
            warnings.warn(category(meta.msg))
        except category as exc:  # the warning is an error (`filterwarnings = error`)
            if meta.exc_value is not None:
                exc.args = (meta.cause_msg,)
                exc.__cause__ = meta.exc_value
            errors.append(exc)
    if len(errors) == 1:
        raise errors[0]
    if errors:
        raise BaseExceptionGroup(f"multiple {what} warnings", errors)


def collect_unraisable_exceptions() -> None:
    """The two plugins' ``trylast`` ``pytest_runtest_setup/call/teardown``: called at the end
    of a phase that otherwise succeeded, thread exceptions first (pluggy runs the
    later-registered ``threadexception`` first), so a warning raised as an error is that
    phase's failure."""
    from .compat.pytest import (
        PytestUnhandledThreadExceptionWarning,
        PytestUnraisableExceptionWarning,
    )

    sink = _route.get()
    threads, unraisable = (
        (_thread_exceptions, _unraisable)
        if sink is None
        else (sink.thread_exceptions, sink.unraisable)
    )
    _collect(threads, PytestUnhandledThreadExceptionWarning, "thread exception")
    _collect(unraisable, PytestUnraisableExceptionWarning, "unraisable exception")


def _routed(
    kind: Literal["unraisable", "thread_exceptions"], context: contextvars.Context | None = None
) -> list[_Unraised | BaseException]:
    """Where a hook's record goes: the overlapped test this thread runs (or that *context*
    belongs to), or the session."""
    sink = _route.get()
    if sink is None and context is not None:
        sink = context.get(_route)
    if sink is None:
        return _unraisable if kind == "unraisable" else _thread_exceptions
    return sink.unraisable if kind == "unraisable" else sink.thread_exceptions


def _finish_exception_hooks() -> BaseException | None:
    """Both plugins' ``cleanup``: collect garbage five times (the Trio-tuned constant), report
    what that unearthed, and put the previous hooks back."""
    global _previous_hooks
    import gc

    try:
        for _ in range(5):
            _ = gc.collect()
        collect_unraisable_exceptions()
    except ABORT_EXCEPTIONS:
        raise
    except BaseException as exc:  # noqa: BLE001 - returned to the shutdown path
        return exc
    finally:
        if _previous_hooks is not None:
            sys.unraisablehook, threading.excepthook = _previous_hooks
            _previous_hooks = None
    return None


def _fs_location(record: warnings.WarningMessage) -> str:
    """`WarningReport.get_location` for a warning outside any test: `path:line`, relative to
    the invocation directory when they share an ancestor (``bestrelpath``)."""
    filename = os.path.abspath(record.filename)
    base = _state.invocation_dir if _state is not None else None
    try:
        relative = os.path.relpath(filename, base) if base is not None else filename
    except ValueError:  # another drive: no common ancestor
        relative = filename
    return f"{relative}:{record.lineno}"


@contextlib.contextmanager
def warnings_window(
    location: str | None, marks: Sequence[MarkSpec], out: list[RecordedWarningDict]
) -> Generator[None, None, None]:
    """Port of `_pytest/warnings.py::catch_warnings_for_item`, recording into *out*.

    *location* is the node id the warnings belong to, or ``None`` during collection, where
    pytest's ``nodeid`` is empty and each warning is located by its own ``path:line``.
    *marks* are the item's, closest first (``iter_markers``); each ``filterwarnings`` mark's
    arguments are inserted in turn, so the **farthest** mark, and within one mark the last
    argument, wins -- probed on pytest 8.4.2: a class's ``ignore`` beats its method's
    ``error``, a module's ``error`` beats a function's ``ignore``.
    """
    with warnings.catch_warnings(record=True) as log:
        apply_session_warning_filters()
        for mark in marks:
            if mark.name == "filterwarnings":
                for arg in mark.args:
                    # one that does not parse was reported at collection (_check_mark_filters)
                    with contextlib.suppress(Exception):
                        warnings.filterwarnings(*parse_warning_filter(str(arg)))
        try:
            yield
        finally:
            for record in log:
                out.append(
                    {
                        "location": location if location is not None else _fs_location(record),
                        "message": _warning_text(record),
                    }
                )


#: The marks each ``pytest11`` plugin registers in its ``pytest_configure``, read from the
#: plugins' own source as installed in the ``--real`` target venvs. A plugin missing from this
#: table makes the registry unknown, so nothing is checked: a false ``PytestUnknownMarkWarning``
#: would be a false error under ``filterwarnings = error``.
def _install_mark_registry(
    message: Mapping[str, object], plugins: Sequence[tuple[str, str]]
) -> None:
    """Seed the ``PytestUnknownMarkWarning`` registry (protocol v14): pytest's own marks, the
    ``markers`` ini, and the marks of the *plugins* pytest loads here (:func:`_loaded_plugins`).
    The hook runtime adds what a native ``pytest_configure`` registers."""
    from .compat.pytest import set_mark_registry

    strict = bool(message.get("strict_markers", False))
    lines = [str(line) for line in cast("Sequence[object]", message.get("markers") or ())]
    from ._hookshim import _PLUGIN_MARKER_LINES, plugin_marker_lines

    if any(name not in _PLUGIN_MARKER_LINES for name, _ in plugins):
        set_mark_registry(None, strict=strict)
        return
    set_mark_registry(
        [*lines, *(line for name, dist in plugins for line in plugin_marker_lines(name, dist))],
        strict=strict,
    )


def _check_mark_filters(plans: Sequence[ExecutionPlan]) -> None:
    """A ``filterwarnings`` mark pytest cannot parse is its usage error (exit 4) when the test
    runs. Found here, at collection, it is a hand-off reason on the channel an ini line that
    will not parse uses, so pytest reports it."""
    for plan in plans:
        for mark in plan.marks:
            if mark.name != "filterwarnings":
                continue
            for arg in mark.args:
                try:
                    _ = parse_warning_filter(str(arg))
                except Exception as exc:  # noqa: BLE001 - recorded as a reason, never dropped
                    reason = traceback.format_exception_only(type(exc), exc)[-1].strip()
                    _conftest_import_failures.add(
                        f"rustest could not import the warning filter {str(arg)!r}: {reason}"
                    )


def _install_warning_filters(lines: Sequence[str]) -> None:
    """Parse the ``filterwarnings`` ini and install it for the whole session, as pytest's
    ``pytest_configure`` does; everything outside a test or a collection runs under it.

    A line that does not parse is pytest's usage error. Named as a reason instead, on the
    channel a conftest that will not import uses, so a session that can be handed to pytest
    is, and pytest reports it.
    """
    global _warning_filters, _session_warnings
    parsed: list[WarningFilter] = []
    for line in lines:
        try:
            parsed.append(parse_warning_filter(line))
        except Exception as exc:  # noqa: BLE001 - recorded as a reason, never dropped
            reason = traceback.format_exception_only(type(exc), exc)[-1].strip()
            _conftest_import_failures.add(
                f"rustest could not import the warning filter {line!r}: {reason}"
            )
    _warning_filters = tuple(parsed)
    # Undone at `shutdown`, as pytest's `config.add_cleanup` undoes it: an `error` filter left
    # in place would turn the interpreter's own exit-time ResourceWarnings into noise.
    if _session_warnings is None:
        _session_warnings = warnings.catch_warnings()
        _ = _session_warnings.__enter__()
    apply_session_warning_filters()
    install_exception_hooks()


#: Whether ``init`` carried a ``coverage`` object and :func:`rustest._coverage.start`
#: succeeded.
#:
#: A plain `bool` rather than a reference to the monitor, so that :func:`main`'s ``finally``
#: can decide whether to write coverage data **without importing anything**: a run with no
#: ``--cov`` must not pay an import on its shutdown path, and `False` here is the whole check.
_coverage_started: bool = False

#: Execution plans for every test this worker has collected, by :attr:`ExecutionPlan.key`.
#: Worker-local by design: the orchestrator routes an ``execute_test`` back to the worker
#: that collected the file (``src/engine/collect.rs`` stem-hash routing), so the plan — and the
#: warm module object it points at — is always here.  An id that is not is a routing bug,
#: and :func:`execution_plan` says so loudly rather than returning ``None``.
_execution_plans: dict[str, ExecutionPlan] = {}

#: The one :class:`FixtureRunner` for this worker's whole lifetime.  It has to outlive a
#: single ``execute_test``, or module- and session-scoped fixtures would be rebuilt per test
#: and the scope caching would mean nothing.
_runner: FixtureRunner | None = None


def _execution_runner() -> FixtureRunner:
    """This worker's runner, created on first use.

    The asyncio config comes from :data:`_state`, i.e. from ``init``.  It is read **here**
    rather than stored at ``init`` time because the runner outlives no state and the state
    outlives no runner: reading it at construction keeps one source of truth and makes a
    runner built before ``init`` (only this module's own tests do that) fall back to the
    documented defaults instead of to whatever a previous test left behind.
    """
    global _runner
    if _runner is None:
        _runner = FixtureRunner(_state.asyncio if _state is not None else _DEFAULT_ASYNCIO)
    return _runner


def execution_plan(test_id: str) -> ExecutionPlan:
    """The execution plan for *test_id* (a plan key), or ``KeyError`` naming the routing failure."""
    try:
        return _execution_plans[test_id]
    except KeyError:
        raise KeyError(
            f"no collected test with id {test_id!r} in this worker "
            + "(the orchestrator must execute a test in the worker that collected it)"
        ) from None


def _asyncio_config_from_init(message: Mapping[str, object]) -> AsyncioConfig:
    """Read the three ``asyncio_*`` fields off an ``init`` line.

    ``asyncio_default_fixture_loop_scope`` is **absent from the wire when unset**
    (`src/engine/protocol.rs`, `skip_serializing_if`), so ``message.get`` returning ``None`` is
    the option's real third state and is stored as such -- see
    :meth:`FixtureRunner.fixture_loop_scope` for what it means.

    No value is re-validated here.  ``src/engine/config.rs`` already rejected a bad mode or scope
    with pytest-asyncio's own message and exit 4, before this process existed; a second
    implementation of the rules would be a second thing free to disagree with the first.
    """
    fixture_scope = message.get("asyncio_default_fixture_loop_scope")
    return AsyncioConfig(
        mode=str(message.get("asyncio_mode", DEFAULT_ASYNCIO_MODE)),
        default_fixture_loop_scope=None if fixture_scope is None else str(fixture_scope),
        default_test_loop_scope=str(
            message.get("asyncio_default_test_loop_scope", DEFAULT_ASYNCIO_TEST_LOOP_SCOPE)
        ),
    )


def _pattern_tuple(value: object, default: tuple[str, ...]) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        return tuple(str(item) for item in cast(Sequence[object], value))
    return default


def _apply_pythonpath(raw: object) -> list[str]:
    """Prepend the ``pythonpath`` ini to ``sys.path``, in pytest's order.

    Port of ``Config._configure_python_path`` (`_pytest/config/__init__.py` l. 1316-1319)::

        for path in reversed(self.getini("pythonpath")):
            sys.path.insert(0, str(path))

    Reversed-then-insert-at-0 is what makes ``pythonpath = a b`` produce
    ``sys.path == [a, b, ...]`` rather than ``[b, a, ...]``, so the *first* entry wins a
    name collision.  The entries arrive absolute — ``type="paths"`` resolved them against
    the config file's directory in ``config::resolve_config`` — so nothing is joined here.

    Unlike pytest there is no ``_unconfigure_python_path`` counterpart: a worker process
    exists for one run and then exits, so there is no later run to keep clean.  Returned for
    the tests rather than for any caller.

    The project root and an auto-detected ``src/`` are deliberately *not* added: `_pytest/config/__init__.py` does neither, and adding directories pytest
    would not add makes an import succeed under rustest that fails under pytest, which is a
    worse failure than the one being fixed.
    """
    if not raw:
        return []
    # `str(Path(...))`, not the wire string verbatim. The entries travel as **posix** like
    # every other path on the protocol, and inserting `C:/repo/src` on Windows works for the
    # import itself but leaves every module found through it with a forward-slash
    # `__file__` -- so `Path(mod.__file__).relative_to(rootdir)` and every string comparison
    # against a native path silently disagrees with the same run under pytest, which inserts
    # `str(Path)`. Native-separator normalisation is a no-op on posix.
    entries = [str(Path(str(entry))) for entry in cast("Sequence[object]", raw)]
    for entry in reversed(entries):
        sys.path.insert(0, entry)
    return entries


def handle_init(message: Mapping[str, object]) -> ReadyResponse:
    """Handle ``init``; reply ``ready``.

    The reply states :data:`PROTOCOL_VERSION` — the version this worker *speaks*.
    It is never an echo of ``message["protocol_version"]``: an echo would make the
    handshake agree with any orchestrator and detect no skew at all.  Deciding what
    to do about a mismatch is the orchestrator's job (``src/engine/protocol.rs``).

    ``invocation_dir`` is handed to :func:`_builtins.configure`: ``request.config`` answers
    with it through ``Config.invocation_params.dir``.  Nothing in the collection half uses it
    (paths arrive absolute, nodeids are rootdir-relative).

    ``pythonpath`` is applied **first**, before the rewrite hook and before any import, which
    is where pytest applies it: ``Config._configure_python_path`` runs from
    ``pytest_load_initial_conftests``, i.e. ahead of conftest collection.
    """
    global _state
    rootdir = Path(str(message["rootdir"]))
    raw_invocation_dir = message.get("invocation_dir")
    invocation_dir = rootdir if raw_invocation_dir is None else Path(str(raw_invocation_dir))

    pythonpath = _apply_pythonpath(message.get("pythonpath"))
    # What pytest sets for the whole run before it imports a conftest: `PYTEST_VERSION`
    # (`if os.environ.get("PYTEST_VERSION")` is a real pattern) and the user's `sys.argv`.
    raw_context = message.get("hook_context")
    context: Mapping[str, object] = (
        cast("Mapping[str, object]", raw_context) if isinstance(raw_context, dict) else {}
    )
    os.environ["PYTEST_VERSION"] = PYTEST_VERSION
    argv = context.get("args")
    if isinstance(argv, list):
        sys.argv = ["pytest", *(str(arg) for arg in cast("list[object]", argv))]
    blocked = context.get("blocked_plugins")
    blocked_names = (
        [str(name) for name in cast("list[object]", blocked)] if isinstance(blocked, list) else []
    )
    plugins = _loaded_plugins(blocked_names)
    from ._hookshim import _PLUGIN_USES

    _loaded_plugin_uses.update(
        (name, _PLUGIN_USES[name]) for name, _ in plugins if name in _PLUGIN_USES
    )
    if "anyio" in _loaded_plugin_uses:
        from . import _anyio

        if _anyio.available():
            # Its mark and backend fixtures run here; the rest of its fixtures are pytest's.
            global _anyio_mod
            _anyio_mod = _anyio
            _loaded_plugin_uses["anyio"] = (
                frozenset(),
                _loaded_plugin_uses["anyio"][1] - frozenset(_anyio.FIXTURES),
            )
    _builtins.cache_provider_off = "cacheprovider" in blocked_names

    # The assertion-rewriting hook goes on `sys.meta_path` here rather than in `main`,
    # because its bytecode cache lives under the *rootdir* and `init` is the first moment
    # the worker knows one.  It is installed unconditionally and rewrites nothing until a
    # `collect_file` registers a path, so a run with no Tier S files pays one extra
    # `find_spec` delegation per import and nothing else.
    from . import _assertion_rewrite

    # No compiled rewrites written under `sys.dont_write_bytecode` (`PYTHONDONTWRITEBYTECODE`;
    # pytest's `_write_pyc` checks it too). With the cache provider off (`-p no:cacheprovider`)
    # pytest still writes its rewrites to `__pycache__`, but rustest keeps them in the cache
    # directory, which the user has just said not to write: nothing is written there either.
    no_cache = sys.dont_write_bytecode or _builtins.cache_provider_off
    _builtins.cache_root = Path(str(message["cache_dir"])) if message.get("cache_dir") else None
    _ = _assertion_rewrite.install_hook(
        None if no_cache else str(_builtins._cache_dir(rootdir) / "assert")
    )

    # Coverage starts **here**, before the first `collect_file`, because a module's
    # import-time lines are lines coverage.py counts: `coverage run -m pytest` starts before
    # pytest imports anything.  The import is inside the branch so a run without `--cov` never
    # loads `_coverage` — or, behind it, `coverage` — at all.
    coverage_wire = message.get("coverage")
    if coverage_wire is not None:
        global _coverage_started
        from . import _coverage

        _ = _coverage.start(cast("Mapping[str, object]", coverage_wire))
        _coverage_started = True

    naming = Naming(
        python_files=_pattern_tuple(message.get("python_files"), DEFAULT_PYTHON_FILES),
        python_classes=_pattern_tuple(message.get("python_classes"), DEFAULT_PYTHON_CLASSES),
        python_functions=_pattern_tuple(message.get("python_functions"), DEFAULT_PYTHON_FUNCTIONS),
    )
    asyncio_config = _asyncio_config_from_init(message)
    _state = WorkerState(
        rootdir=rootdir,
        naming=naming,
        asyncio=asyncio_config,
        xfail_strict=None if message.get("xfail_strict") is None else str(message["xfail_strict"]),
        invocation_dir=invocation_dir,
    )
    raw_filters = cast("Sequence[object]", message.get("filterwarnings") or ())
    filter_lines = [str(line) for line in raw_filters]
    ini = _ini_values(naming, asyncio_config, pythonpath)
    # `linelist` and `bool`, as pytest's own `getini` answers them.
    ini["filterwarnings"] = filter_lines
    with contextlib.suppress(ValueError):  # unparseable: getini raises, as pytest's does
        ini["xfail_strict"] = (
            _strtobool(_state.xfail_strict) if _state.xfail_strict is not None else False
        )
    _builtins.configure(rootdir, invocation_dir, ini)
    _install_warning_filters(filter_lines)
    names = [name for name, _ in plugins]
    _loaded_plugin_dists[:] = plugins
    _install_mark_registry(message, plugins)
    _start_hypothesis(plugins)
    reasons: list[str] = []
    environ_before = dict(os.environ) if message.get("controller") is not None else None
    if _hypothesis_mod is None:
        _start_hook_runtime(message, rootdir, invocation_dir, names)
    else:
        # The plugin's window closes at `pytest_sessionstart`, after the initial conftests,
        # which pytest imports here with or without hooks.
        with _hypothesis_mod.initialization(reasons):
            _start_hook_runtime(message, rootdir, invocation_dir, names)
            if _hookwire_mod is None:
                for entry in cast("list[dict[str, object]]", message.get("conftests") or []):
                    with contextlib.suppress(Exception):  # recorded as an import failure
                        _ = conftest_registry(Path(str(entry["path"])), rootdir)
                reasons += new_hooks()
        if (directory := message.get("hypothesis_dir")) is not None:
            reasons.append(
                "rustest's hook runtime: hypothesis warns that it skips "
                + f"{_relative_posix(Path(str(directory)), rootdir)} "
                + "(norecursedirs replaces the default ignores), which pytest reports"
            )
    if environ_before is not None and dict(os.environ) != environ_before:
        # xdist's controller configures before it spawns its workers, which inherit what its
        # `pytest_configure` / `pytest_sessionstart` put in `os.environ` (a shared temp dir, a
        # port). rustest's workers are already running: hand the session to pytest.
        changed = sorted(set(os.environ.items()).symmetric_difference(environ_before.items()))
        reasons.append(
            "rustest's hook runtime: the controller's pytest_configure or pytest_sessionstart"
            + f" changed os.environ ({changed[0][0]}), which xdist's workers would inherit"
        )
    ready: ReadyResponse = {"op": "ready", "protocol_version": PROTOCOL_VERSION}
    if _hookwire_mod is not None:
        reasons += _hookwire_mod.pending_reasons()
        if _hookwire_mod.wants_records():
            ready["modify_items"] = True
        _add_hook_flags(ready)
    if reasons:
        ready["hooks"] = reasons
    return ready


def _start_hook_runtime(
    message: Mapping[str, object], rootdir: Path, invocation_dir: Path, plugins: Sequence[str]
) -> None:
    dists = dict(_loaded_plugin_dists)
    """Start the native hook runtime when ``init`` carries ``conftests`` (protocol v13).

    The **initial** conftests are imported here, in pytest's order, before any test module:
    ``pytest_configure`` has to precede the imports it configures, in every worker.  The others
    arrive through ``import_conftests`` in walk order, so the registration order (which decides
    the order hooks run in) is the same in every worker.  A conftest that fails to import is
    recorded as an import failure by :func:`conftest_registry` and the rest are still imported.
    """
    global _hookwire_mod
    context = message.get("hook_context")
    if not message.get("hook_runtime") and not (
        isinstance(context, dict) and cast("dict[str, object]", context).get("unknown_args")
    ):
        return
    from . import _hookwire

    _hookwire_mod = _hookwire

    def load(path: Path) -> None:
        _ = conftest_registry(path, rootdir)

    _ = _hookwire.start(
        message,
        rootdir=rootdir,
        invocation_dir=invocation_dir,
        plugins=plugins,
        load=load,
        plugin_dists=dists,
    )


def _loaded_plugins(blocked: Sequence[str]) -> list[tuple[str, str]]:
    """``(entry point, distribution)`` for the ``pytest11`` plugins pytest would load here: none
    under ``PYTEST_DISABLE_PLUGIN_AUTOLOAD``, and not the ones ``-p no:NAME`` blocks (by ``NAME``
    or ``pytest_NAME``, as ``_fallback.autoload_reasons`` reads it)."""
    if os.environ.get("PYTEST_DISABLE_PLUGIN_AUTOLOAD", ""):
        return []
    from ._fallback import installed_plugins

    return [
        (name, dist)
        for name, dist in installed_plugins()
        if name not in blocked and not (name.startswith("pytest_") and name[7:] in blocked)
    ]


#: ``rustest._hypothesis`` when hypothesis's pytest plugin would load (a version it ports),
#: else ``None``, so a run without hypothesis never imports it.
_hypothesis_mod: types.ModuleType | None = None


def _start_hypothesis(plugins: Sequence[tuple[str, str]]) -> None:
    """hypothesis's pytest plugin loads before any conftest: emulate it (``_hypothesis``)."""
    global _hypothesis_mod
    dist = next((dist for name, dist in plugins if name == "hypothesispytest"), None)
    if dist is None:
        return
    from . import _hypothesis, decorators

    if not _hypothesis.supported(dist):
        return  # the CLI hands such a session to pytest; without fallback it is not emulated
    _hypothesis_mod = _hypothesis
    decorators.ban_given_fixtures = True
    _hypothesis.start()


def _ini_values(
    naming: Naming, asyncio_config: AsyncioConfig, pythonpath: Sequence[str] = ()
) -> dict[str, object]:
    """The ini values ``request.config.getini`` can answer — exactly what ``init`` carries.

    Seven names here, plus ``filterwarnings`` and ``xfail_strict``, which :func:`handle_init`
    adds, and the list is deliberately not padded.  ``markers`` and the rest are real pytest
    inis whose values this worker does not have; :class:`rustest._builtins.Config` refuses them by name rather than returning a
    plausible default, because a suite branching on a fabricated ``getini`` result reports a
    green run about a mode it never ran in.

    ``asyncio_default_fixture_loop_scope`` is included **even when it is ``None``**, since
    ``None`` is the option's real third state (see :meth:`FixtureRunner.fixture_loop_scope`)
    and pytest-asyncio's own ``getini`` answers ``""`` for it — a caller has to be able to
    tell "unset" from "not carried".
    """
    return {
        "python_files": list(naming.python_files),
        "python_classes": list(naming.python_classes),
        "python_functions": list(naming.python_functions),
        "asyncio_mode": asyncio_config.mode,
        "asyncio_default_fixture_loop_scope": asyncio_config.default_fixture_loop_scope,
        "asyncio_default_test_loop_scope": asyncio_config.default_test_loop_scope,
        # `type="paths"`, so pytest's own `getini` answers a list of `Path`s, not strings
        # (`Config._getini` l. 1659-1666 returns `[dp / x for x in ...]`). A suite that does
        # `str(p)` on the result is fine either way; one that does `p.name` is not, so the
        # type is reproduced rather than approximated.
        "pythonpath": [Path(entry) for entry in pythonpath],
    }


def drain_at_shutdown() -> BaseException | None:
    """Unwind every scope still open, returning the failure rather than raising it.

    Paired with :func:`handle_shutdown`, and the pairing is the contract: this unwinds the
    fixtures, that answers the protocol, and :func:`main` sequences them so ``bye`` is only
    written once the drain has actually finished.  A caller that answers ``shutdown`` without
    calling this leaks every module- and session-scoped fixture — a container never stopped, a
    directory never removed.

    The failure is **returned, not swallowed**: :func:`main` turns it into
    :data:`SHUTDOWN_TEARDOWN_EXIT`.  See that constant for why it cannot be exit 0.
    """
    global _runner
    runner, _runner = _runner, None
    if runner is None:
        return _finish_exception_hooks()
    last = _previous_plan
    try:
        # Under the last test's window, as pytest's `nextitem=None` teardown runs inside the
        # last item's `runtest_protocol`: its marks apply and its warnings are counted.
        with warnings_window(
            last.id if last is not None else None,
            last.marks if last is not None else (),
            _shutdown_warnings,
        ):
            runner.teardown_all()
            collect_unraisable_exceptions()
        failure = _finish_exception_hooks()
        if failure is not None:
            raise failure
    except ABORT_EXCEPTIONS:
        raise
    except BaseException as exc:  # noqa: BLE001 - returned to main, never dropped
        return exc
    return None


class _EndResult(TypedDict):
    """What the session's end leaves for ``bye`` (or ``session_exit``)."""

    summary: NotRequired[list[list[object]]]
    exitstatus: NotRequired[int]
    end_error: NotRequired[bool]
    aborted: NotRequired[bool]


def _session_end(facts: Mapping[str, object] | None, drain_failed: bool) -> _EndResult:
    """The session's end, as ``wrap_session`` and ``main`` run it (v18).

    With *facts* (``end_session``, or a ``pytest.exit`` mid-run): ``pytest_sessionfinish`` ->
    ``pytest_terminal_summary`` -> ``pytest_unconfigure`` with them -- the whole session's in a
    pool of one, this worker's own in a pool of two or more (an xdist worker's), the session's in
    the controller.  Without (a plain ``shutdown``: the barrier, collection, a replan): only
    ``pytest_unconfigure``, so what configured, unconfigures.

    A failed shutdown teardown is the last test's teardown error under pytest, before the
    session ends: one more failed report, and a session that would have passed fails.

    A hook that raises ends pytest with that traceback on stderr, exit 1 and no summary line
    (``end_error``).  A ``pytest.exit()`` there writes ``Exit: <msg>`` to stderr and, with a
    return code, sets the exit status.  A violation is recorded and reaches ``bye`` through the fault mark.
    The summary goes back only when ``facts["summary"]`` asks (a worker's goes nowhere).
    """
    result: _EndResult = {}
    hooks = _hookwire_mod.hook_runner() if _hookwire_mod is not None else None
    if hooks is None:
        return result
    from ._hookshim import HookUnsupported

    try:
        if facts is None:
            hooks.unconfigure()
            return result
        exitstatus = int(cast(int, facts.get("exitstatus", 0)))
        testsfailed = int(cast(int, facts.get("testsfailed", 0)))
        if drain_failed:
            testsfailed += 1
            if exitstatus in (0, 5):
                exitstatus = 1
        shouldfail = facts.get("shouldfail")
        end = hooks.run_session_end(
            exitstatus=exitstatus,
            testscollected=int(cast(int, facts.get("testscollected", 0))),
            testsfailed=testsfailed,
            shouldfail=shouldfail if isinstance(shouldfail, str) else False,
        )
    except HookUnsupported:
        return result
    except KeyboardInterrupt:
        raise
    except BaseException as exc:  # noqa: BLE001 - pytest's traceback and exit 1
        print("".join(traceback.format_exception(exc)).rstrip(), file=sys.stderr)
        result["end_error"] = True
        return result
    if end.summary and facts.get("summary"):
        result["summary"] = end.summary
    if end.exitstatus is not None:
        result["exitstatus"] = end.exitstatus
    if end.aborted:
        result["aborted"] = True
    return result


def _exit_session(emit: Callable[[Mapping[str, object]], None], returncode: int | None) -> None:
    """``pytest.exit()`` from a test (v18): pytest's ``wrap_session`` sets the exit status to the
    return code (else ``INTERRUPTED``), tears the session's fixtures down and still ends the
    session.  The worker does that when a session-end hook is registered (the batch carried
    the facts), then says so -- and names the return code, the run's exit code -- on
    ``session_exit`` before it exits."""
    response: dict[str, object] = {"op": "session_exit"}
    if returncode is not None:
        response["returncode"] = returncode
    if _session_base is not None:
        shutdown_failure = drain_at_shutdown()
        facts = dict(_session_base)
        facts["exitstatus"] = 2 if returncode is None else returncode
        facts["testsfailed"] = int(cast(int, facts.get("testsfailed", 0))) + _failed_reports
        response.update(_session_end(facts, shutdown_failure is not None))
    emit(response)


def _wide_teardown_failed(owner: ExecutionPlan | None) -> None:
    """A class-, module- or session-scoped teardown failed outside the test it belongs to.

    pytest reports that failure in the owning item's teardown report, through
    ``pytest_runtest_makereport`` and ``pytest_runtest_logreport``; rustest unwinds those scopes
    at the next test's boundary (or at shutdown) and attributes the error afterwards, so a hook
    of either kind would see a passing teardown report.  It is a hand-off reason then.
    """
    hooks = _hookwire_mod.hook_runner() if _hookwire_mod is not None else None
    if hooks is None:
        return
    directory = os.path.normcase(str(owner.path.parent)) if owner is not None else None
    if (
        _ship_reports  # a controller-side plugin would see the pass xdist does not show it
        or hooks.runs("pytest_runtest_makereport", directory)
        or hooks.runs("pytest_runtest_logreport", directory)
    ):
        hooks.note_reason(
            "a pytest_runtest_makereport or pytest_runtest_logreport hook would see "
            + (owner.id if owner is not None else "the last test")
            + "'s teardown report pass, where pytest reports its failed class-, module- or"
            + " session-scoped fixture teardown"
        )


def unrun_hooks() -> list[str]:
    """``pytest_*`` callables in the conftests and plugin modules this worker loaded.

    The engine has no hook system, so every one of these is inert; naming them is how a suite
    that relies on one finds out.  A conftest is labelled by its rootdir-relative posix path,
    a ``pytest_plugins`` module by its dotted name.  The ``pytest_plugins`` variable is not
    callable and so never matches.
    """
    rootdir = _state.rootdir if _state is not None else Path.cwd()
    loaded = {_relative_posix(path, rootdir): module for path, module in _conftest_modules.items()}
    loaded.update((name, sys.modules[name]) for name in _plugin_fixturedefs_cache)
    native: frozenset[str] = frozenset()
    if _hookwire_mod is not None:
        from ._hookshim import NATIVE_HOOKS

        native = NATIVE_HOOKS
    return sorted(
        f"{label}::{name}"
        for label, module in loaded.items()
        for name, value in vars(module).items()
        if name.startswith("pytest_")
        and callable(value)
        # a hook the runtime took over is not inert; if it could not run it, its reason says so
        and not (
            name in native and _hookwire_mod is not None and _hookwire_mod.native_module(module)
        )
    )


#: Every hook this worker has already named on a ``collected`` line.
_reported_hooks: set[str] = set()

#: ``rustest._hookwire`` once ``init`` started the native hook runtime, else ``None`` (so a run
#: that does not use it never imports it).
_hookwire_mod: types.ModuleType | None = None

#: Conftests (or modules their ``pytest_plugins`` name) that raised while this worker imported
#: them, as ``rustest could not import <path>: <exception line>`` --
#: ``src/engine/collect.rs::IMPORT_FAILURE_PREFIX``. Reported beside the hooks: with
#: ``pytest_fallback`` on, each is a reason to hand the session to pytest.
_conftest_import_failures: set[str] = set()


def new_hooks() -> list[str]:
    """:func:`unrun_hooks` and conftest import failures this worker has not reported yet, and
    mark them reported.

    Called after each ``collect_file``: a file's conftest chain is imported while it is
    collected, so its hooks are known by the time its ``collected`` line is written.
    """
    labels = [*unrun_hooks(), *sorted(_conftest_import_failures), *sorted(_generate_refusals)]
    if _hookwire_mod is not None:
        labels.extend(_hookwire_mod.pending_reasons())
    fresh = [label for label in labels if label not in _reported_hooks]
    _reported_hooks.update(fresh)
    return fresh


def keyboard_interrupt_banner(exc: KeyboardInterrupt) -> str:
    """pytest's report of a session ended by ``KeyboardInterrupt``.

    `_pytest/terminal.py::TerminalReporter._report_keyboardinterrupt`: the exception in a
    ``!`` rule, the ``path:line`` that raised it, and pytest's hint. Probed on pytest 8.4.2
    with a test body that raises it: exactly these three lines, at the terminal's width less
    one on Windows (`TerminalWriter.sep`), 80 columns when not a terminal.
    """
    import shutil

    message = traceback.format_exception_only(type(exc), exc)[-1].strip()
    width = shutil.get_terminal_size().columns - (1 if sys.platform == "win32" else 0)
    fill = "!" * max((width - len(message) - 2) // 2, 1)
    rule = f"{fill} {message} {fill}"
    if len(rule) + 1 <= width:
        rule += "!"
    lines = [rule]
    frames = traceback.extract_tb(exc.__traceback__)
    if frames:
        lines.append(f"{frames[-1].filename}:{frames[-1].lineno}: {message}")
    lines.append("(to show a full traceback on KeyboardInterrupt use --full-trace)")
    return "\n".join(lines)


def import_conftests(dirs: Sequence[str]) -> ConftestsImportedResponse:
    """Import each directory's conftest chain without importing any test file there.

    What pytest does for a directory whose files ``--lf`` skips: the ``Dir`` collector is still
    collected, and collecting it loads its conftests, so their hooks are registered and their
    import-time side effects happen. A conftest that raises is recorded by
    :func:`conftest_registry` (``rustest could not import ...``) and the rest still import.
    The reply names whatever hooks and import failures this brought in.
    """
    if _state is None:
        raise NotInitializedError("import_conftests received before init")
    for directory in dirs:
        try:
            # A file name, so a directory named like `v1.2` is not read as a file.
            _ = conftest_registry(Path(directory, "conftest.py"), _state.rootdir)
        except ABORT_EXCEPTIONS:
            raise
        except BaseException:  # noqa: BLE001 - a raise is recorded by conftest_registry
            pass
    response: ConftestsImportedResponse = {"op": "conftests_imported"}
    if hooks := new_hooks():
        response["hooks"] = hooks
    if _hookwire_mod is not None and _hookwire_mod.wants_records():
        response["modify_items"] = True
    _add_hook_flags(response)
    return response


def _add_hook_flags(
    response: ReadyResponse | ConftestsImportedResponse | CollectedResponse,
) -> None:
    """Say whether the session has controller-side and session-end hooks (v18): the
    orchestrator sizes the pool and decides on a controller process from them."""
    if _hookwire_mod is None:
        return
    controller, session_end, workerinput = _hookwire_mod.hook_flags()
    if controller:
        response["controller"] = True
    if session_end:
        response["session_end"] = True
    if workerinput:
        response["workerinput"] = True


#: The marks the last ``modify_items`` stage added, held until the orchestrator says it accepted
#: that stage (``commit``): a stage it rejects (workers disagreed, a reason) must leave no mark.
_pending_marks: list[Mapping[str, Any]] = []


def modify_items(
    stage: int, records: Sequence[Mapping[str, Any]], commit: bool = False
) -> dict[str, Any]:
    """Run one ``pytest_collection_modifyitems`` stage (1: before the orchestrator's ``-k`` /
    ``-m`` selection, 2: after) over *records*. The marks the hooks add wait in
    :data:`_pending_marks`; *commit* applies the previous stage's first (else drops them)."""
    if _hookwire_mod is None:
        raise NotInitializedError("modify_items received but init started no hook runtime")
    commit_marks(commit)
    reply = _hookwire_mod.modify_items(stage, records)
    _pending_marks.extend(reply.get("marks", []))
    return reply


def commit_marks(accepted: bool) -> None:
    """Apply the held marks to this worker's own plans, where skip / xfail evaluation will find
    them -- or drop them, for a stage the orchestrator rejected."""
    pending = list(_pending_marks)
    _pending_marks.clear()
    if not accepted:
        return
    for added in pending:
        plan = _execution_plans.get(str(added["nodeid"]))
        if plan is None:
            continue  # another worker owns it, and applies the same mark there
        wire = cast("Mapping[str, Any]", added["mark"])
        spec = MarkSpec(
            str(wire["name"]),
            tuple(wire.get("args", ())),
            cast("Mapping[str, object]", wire.get("kwargs", {})),
        )
        position = plan.func_mark_count if added["append"] else 0
        marks = [*plan.marks[:position], spec, *plan.marks[position:]]
        _execution_plans[plan.key] = replace(
            plan, marks=tuple(marks), func_mark_count=plan.func_mark_count + 1
        )


def handle_shutdown() -> ByeResponse:
    """Handle ``shutdown``; reply ``bye`` — the last line the worker writes.

    Answering the protocol only.  :func:`drain_at_shutdown` does the unwinding, and
    :func:`main` calls it first.
    """
    global _session_warnings
    if _session_warnings is not None:
        _session_warnings.__exit__(None, None, None)
        _session_warnings = None
    bye: ByeResponse = {"op": "bye"}
    if _shutdown_warnings:
        bye["warnings"] = list(_shutdown_warnings)
    return bye


def _module_outcome_error_message(exc: BaseException) -> str:
    """The collection-error body pytest prints for a module-level ``fail()``/``xfail()``.

    ``pytrace=False`` is the one branch that is not "format the traceback".
    `_pytest/nodes.py::Node._repr_failure_py` (l. 481-484) sets ``style="value"`` for a
    ``fail.Exception`` that asked for no traceback, and a ``"value"`` repr is the message
    **alone**.  Probed on pytest 8.4.2, both at module scope: ``pytest.fail("np",
    pytrace=False)`` prints exactly ``np`` under the ``ERROR collecting`` banner, while the
    default ``pytest.fail("boom")`` prints the whole import traceback ending in
    ``E   Failed: boom``.  Collapsing the two would either bury a deliberately terse message
    in plumbing frames or hide the line that actually raised.
    """
    if _safe_getattr(exc, "pytrace", True) is False:
        message = _safe_getattr(exc, "msg", None)
        return message if isinstance(message, str) else str(exc)
    return _format_exception(exc)


def collect_file(path: str, assert_key: str | None = None) -> CollectedResponse:
    """Collect one file and build its ``collected`` response.

    ``path`` is echoed verbatim (absolute posix, as sent); the nested entries carry
    rootdir-relative paths per the manifest contract.  Exactly one of ``tests`` /
    ``error`` is present — and neither appears as an empty value: a file that
    legitimately collects nothing is ``{"op":"collected","path":...}`` alone.

    ``assert_key`` is the Tier S manifest cache key when the orchestrator certified this
    file as statically analysable, and ``None`` otherwise.  When it is present the file is
    **registered for assertion rewriting** before the import below, so the module the worker
    ends up holding is the rewritten one — registration has to happen first, because the
    rewrite hook makes its decision inside ``importlib.import_module`` and there is no second
    chance once the module is in ``sys.modules``.  When it is absent nothing is registered
    and the ordinary machinery imports the file unchanged, which is the plan's "Tier D files
    keep plain asserts".

    Any import-time exception becomes an error entry rather than killing the worker,
    since one unimportable file must not lose the whole run.  A blanket ``BaseException``
    is deliberately *not* caught: a ``SystemExit`` or ``KeyboardInterrupt`` raised at
    import time should end the process, exactly as it would under pytest.  The two
    ``BaseException`` subclasses that must **not** end it are named instead —
    :data:`MODULE_SKIP_EXCEPTIONS` and :data:`MODULE_ERROR_EXCEPTIONS`, i.e. the outcome
    signals, which pytest files as a skip and as a collection error respectively.
    """
    if _state is None:
        raise NotInitializedError("collect_file received before init")
    state = _state

    if assert_key is not None:
        from . import _assertion_rewrite

        _assertion_rewrite.register(path, assert_key)

    file_path = Path(path)
    response: CollectedResponse = {"op": "collected", "path": path}

    #: The collection window's warnings (`_pytest/warnings.py::pytest_collection`), filled
    #: when the window closes, which is before any arm below answers.
    recorded: list[RecordedWarningDict] = []

    def answer() -> CollectedResponse:
        if recorded:
            response["warnings"] = recorded
        _add_hook_flags(response)
        return response

    def fail(message: str) -> CollectedResponse:
        response["error"] = {"path": _relative_posix(file_path, state.rootdir), "message": message}
        return answer()

    try:
        with warnings_window(None, (), recorded):
            if file_path.suffix == ".md":
                # The markdown tier: each block gets its own module, exec'd and collected in
                # `collect_markdown` itself, so the conftest chain is loaded per block rather
                # than once here. An autouse fixture reaches the tests a block defines but not
                # the block's own top-level statements -- see `collect_markdown`'s docstring.
                # The orchestrator only ever sends a `.md` path when code blocks are enabled
                # (`src/engine/collect.rs::is_markdown`).
                tests, plans = collect_markdown(
                    file_path,
                    state.rootdir,
                    state.naming,
                    state.asyncio,
                )
            else:
                module, registry = build_registry(file_path, state.rootdir)
                tests, plans = collect_module(
                    module, file_path, state.rootdir, state.naming, registry, state.asyncio
                )
        for plan in plans:
            _execution_plans[plan.key] = plan
        _check_mark_filters(plans)
    except CollectionRefusal as exc:
        return fail(str(exc))
    except ABORT_EXCEPTIONS:
        # A `pytest.exit()` at import time ends the **session**, not this file's collection.
        # `Exit` is an ordinary `Exception` (pytest's own base class), so without this arm the
        # handler below would file it as "this module failed to import" and the run would
        # calmly continue — the silent no-op this fix exists to remove, moved one phase
        # earlier. Ctrl-C reaches the same arm for the same reason.
        raise
    except MODULE_SKIP_EXCEPTIONS as exc:
        # Port of `_pytest/python.py::importtestmodule` l. 534-542, the `except
        # skip.Exception` arm.  The flag decides between two entirely different answers, and
        # the message for the unset case is pytest's, word for word — it is the only thing
        # that tells an author *why* their module-scope `pytest.skip()` was refused.
        if _safe_getattr(exc, "allow_module_level", False):
            reason = _safe_getattr(exc, "msg", None)
            response["skipped"] = reason if isinstance(reason, str) else str(exc)
            return answer()
        return fail(
            "Using pytest.skip outside of a test will skip the entire module. "
            + "If that's your intention, pass `allow_module_level=True`. "
            + "If you want to skip a specific test or an entire class, "
            + "use the @pytest.mark.skip or @pytest.mark.skipif decorators."
        )
    except MODULE_ERROR_EXCEPTIONS as exc:
        # See :data:`MODULE_ERROR_EXCEPTIONS`.  Same answer as the `except Exception` arm
        # below -- one file's collection error, the run continues, exit 2 -- and it needs its
        # own arm only because these are `BaseException` subclasses, so that arm cannot see
        # them and the worker would die at exit 3 instead.
        return fail(_module_outcome_error_message(exc))
    except Exception as exc:
        return fail(_format_exception(exc))

    if tests:
        if _loaded_plugin_uses:
            dynamic = _dynamic_plugin_needs(file_path, state.rootdir)
            for entry in tests if dynamic else ():
                entry["needs"] = [*entry.get("needs", []), *dynamic]
        if _hookwire_mod is not None:  # a later conftest may still register modifyitems
            _attach_records(tests, plans, state.rootdir)
        response["tests"] = tests
    return answer()


@functools.cache
def _getfixturevalue_literals(path: Path) -> frozenset[str]:
    """The string literals passed to a ``getfixturevalue(...)`` call anywhere in *path*."""
    try:
        source = path.read_bytes()
        if b"getfixturevalue" not in source:
            return frozenset()
        tree = ast.parse(source)
    except (OSError, SyntaxError, ValueError):
        return frozenset()
    return frozenset(
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "getfixturevalue"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    )


def _dynamic_plugin_needs(path: Path, rootdir: Path) -> list[str]:
    """A loaded plugin's fixture requested by name at run time (``request.getfixturevalue``)
    in the module or its conftest chain: no closure shows it, so every test of the file
    carries it, as a test requesting the fixture would."""
    literals: frozenset[str] = frozenset[str]().union(
        *(_getfixturevalue_literals(p) for p in (*conftest_chain(path, rootdir), path))
    )
    return [
        f"the pytest plugin {plugin} is used (fixture {name!r}, by getfixturevalue), and rustest"
        + " does not run it"
        for plugin, (_, fixtures) in _loaded_plugin_uses.items()
        for name in sorted(fixtures & literals)
    ]


def plugin_of_fixture(name: str) -> str | None:
    """The loaded-but-unrun plugin that provides fixture *name*, for a lookup error."""
    return next(
        (plugin for plugin, (_, fixtures) in _loaded_plugin_uses.items() if name in fixtures),
        None,
    )


def _attach_records(
    tests: Sequence[CollectedTestDict], plans: Sequence[ExecutionPlan], rootdir: Path
) -> None:
    """Give each collected test the ``ItemRecord`` a ``pytest_collection_modifyitems`` hook is
    shown (``_hookwire.build_record``), built from the plan collection already made."""
    assert _hookwire_mod is not None
    # The plans are in source order; *tests* are grouped (:func:`_reorder_entries`).
    by_key = {plan.key: (position, plan) for position, plan in enumerate(plans)}
    for entry in tests:
        position, plan = by_key.get(_plan_key(entry["id"], entry.get("nth", 0)), (0, None))
        if plan is None:
            continue
        entry["record"] = _hookwire_mod.build_record(
            nodeid=plan.id,
            path=plan.path,
            rootdir=rootdir,
            parts=plan.parts,
            function_attrs=_function_attrs(plan.func, plan.has_function_marks),
            marks=plan.record_marks,
            own_count=plan.record_own,
            parametrized=plan.parametrized,
            reordered=_reordered_by_fixtures(plan),
            position=position,
            kind=plan.record_kind,
        )


def _reordered_by_fixtures(plan: ExecutionPlan) -> bool:
    """Does the test draw a parameter of a fixture wider than function scope? Then pytest's
    ``reorder_items`` may move it (``_hookshim.ItemRecord.reordered``)."""
    for name in plan.fixture_params:
        defs = plan.closure.arg2defs.get(name)
        if defs and defs[-1].scope != "function":
            return True
    return False


# -- asyncio_concurrency: overlapping marked async tests --------------------------------
#
# Opt-in twice: ``asyncio_concurrency = N`` (the CLI puts it in :data:`CONCURRENCY_ENV`) and
# a ``concurrent`` mark on the test. Consecutive eligible tests that share a window key run
# on a pool of N threads, one function-scoped loop each. What makes that unlike pytest is
# listed in ``user_guide/async-testing.md``; the guards here are the ones that can be checked.

#: ``--asyncio-concurrency`` or ``[tool.rustest] asyncio_concurrency``, from the CLI. Spawn
#: configuration like :data:`CAPTURE_ENV`: constant for the worker's life.
CONCURRENCY_ENV: Final = "RUSTEST_ASYNCIO_CONCURRENCY"

#: Fixtures that patch or read process-global state for one test (streams, logging,
#: warnings, attributes, the loop policy): a test that requests one runs alone.
_SERIAL_FIXTURES: Final = frozenset(
    {
        "capfd", "capfdbinary", "caplog", "capsys", "capsysbinary", "capteesys",
        "class_mocker", "event_loop_policy", "mocker", "module_mocker", "monkeypatch",
        "package_mocker", "pytester", "recwarn", "session_mocker", "testdir",
    }
)  # fmt: skip

#: Names in a test body that do the same (:func:`_body_blocker`).
_SERIAL_NAMES: Final = frozenset(
    {
        "all_tasks", "catch_warnings", "deprecated_call", "get_event_loop", "getfixturevalue",
        "patch", "redirect_stderr", "redirect_stdout", "set_event_loop", "warns",
    }
)  # fmt: skip


class _DynamicWide(Exception):
    """An overlapped test needed a wide fixture its window did not set up: it reruns
    serially, as every failure in a window does."""


@dataclass
class _Sink:
    """What one overlapped test wrote, warned and left unraised, routed by :data:`_route`."""

    plan: ExecutionPlan
    out: list[str] = field(default_factory=list)
    err: list[str] = field(default_factory=list)
    recorded: list[RecordedWarningDict] = field(default_factory=list)
    unraisable: list[_Unraised | BaseException] = field(default_factory=list)
    thread_exceptions: list[_Unraised | BaseException] = field(default_factory=list)


#: The overlapped test the current thread (or task) runs, if any.
_route: Final[contextvars.ContextVar[_Sink | None]] = contextvars.ContextVar(
    "rustest_route", default=None
)

#: Where a warning from no overlapped test's context goes while a window is open.
_window_owner: _Sink | None = None

#: This batch's ``batch_done`` extras: how many tests overlapped, and each ``concurrent``
#: test that ran alone with why.
_overlapped: int = 0
_serial_notes: list[tuple[str, str]] = []
_blockers: dict[str, str | None] = {}


class _RoutingStream:
    """``sys.stdout`` / ``sys.stderr`` while a window is open: a write lands on the test whose
    thread made it, anything else on the stream underneath (the window's fd capture)."""

    def __init__(self, base: TextIO, stderr: bool) -> None:
        super().__init__()
        self._base: Final = base
        self._stderr: Final = stderr

    def write(self, text: str) -> int:
        sink = _route.get()
        if sink is None:
            return self._base.write(text)
        (sink.err if self._stderr else sink.out).append(text)
        return len(text)

    def writelines(self, lines: Iterable[str]) -> None:
        for line in lines:
            _ = self.write(line)

    def flush(self) -> None:
        if _route.get() is None:
            self._base.flush()

    def close(self) -> None:
        """A test closing "its" stream must not close the window's."""

    def __getattr__(self, name: str) -> object:
        return getattr(self._base, name)


def _show_routed(record: warnings.WarningMessage) -> None:
    """``warnings._showwarnmsg_impl`` while a window is open."""
    sink = _route.get() or _window_owner
    if sink is not None:
        sink.recorded.append({"location": sink.plan.id, "message": _warning_text(record)})


@contextlib.contextmanager
def _window_io(capture: _Capture, owner: _Sink) -> Generator[None, None, None]:
    """A window's capture and warnings, on the main thread around the pool.

    One fd capture and one ``catch_warnings`` for all of it, because both are process-global;
    ``print``, warnings and unraisable exceptions are told apart by :data:`_route`. The window
    shares one set of ``filterwarnings`` marks (:func:`_window_key`). Output that no test's
    context claimed (an ``os.write``, a thread the test started) goes to the worker's stderr.
    """
    global _window_owner
    with capture.window(), warnings.catch_warnings(record=True) as log:
        apply_session_warning_filters()
        for mark in owner.plan.marks:
            if mark.name == "filterwarnings":
                for arg in mark.args:
                    with contextlib.suppress(Exception):
                        warnings.filterwarnings(*parse_warning_filter(str(arg)))
        setattr(warnings, "_showwarnmsg_impl", _show_routed)
        _window_owner = owner
        saved = sys.stdout, sys.stderr
        if capture_enabled():
            sys.stdout = _RoutingStream(saved[0], stderr=False)
            sys.stderr = _RoutingStream(saved[1], stderr=True)
        try:
            yield
        finally:
            sys.stdout, sys.stderr = saved
            _window_owner = None
    # Context-aware warnings (the free-threaded build) record past `_showwarnmsg_impl`: what
    # this thread warned is the owner's (each pool thread keeps its own, `_overlapped_one`).
    owner.recorded.extend({"location": owner.plan.id, "message": _warning_text(r)} for r in log)
    out, err = capture.drain()
    if out or err:
        _ = sys.stderr.write(
            f"rustest: output from overlapped tests near {owner.plan.id} that no test claimed:\n"
            + out
            + err
        )


def _asyncio_concurrency() -> int:
    """:data:`CONCURRENCY_ENV` as a count; under 2 nothing overlaps."""
    try:
        return int(os.environ.get(CONCURRENCY_ENV) or 0)
    except ValueError:
        return 0


def _wide_from(plan: ExecutionPlan) -> int:
    """The narrowest wide scope for *plan*: class in a class, module at module level, where a
    class-scoped fixture lives and dies with the test (``SubRequest.node``'s fallback)."""
    return _SCOPE_INDEX["class" if plan.class_name is not None else "module"]


def _wide_names(plan: ExecutionPlan) -> list[str]:
    """*plan*'s closure members wider than the test, set up once before its window."""
    limit = _wide_from(plan)
    names: list[str] = []
    for name in plan.closure.names:
        defs = plan.closure.arg2defs.get(name)
        if defs and name not in plan.direct_params and _SCOPE_INDEX[defs[-1].scope] >= limit:
            names.append(name)
    return names


def _window_key(plan: ExecutionPlan) -> tuple[object, ...]:
    """Tests overlap only with neighbours of the same key: one class, the same params for
    every parametrized wide fixture, and one set of ``filterwarnings`` marks."""
    wide = [name for name in _wide_names(plan) if name in plan.fixture_params]
    return (
        plan.class_name,
        tuple((name, plan.fixture_params[name]) for name in wide),
        tuple(mark.args for mark in plan.marks if mark.name == "filterwarnings"),
    )


def _same_param(left: object, right: object) -> bool:
    """A cached fixture's param key against a requested one (``FixtureDef.execute``)."""
    return left is right or bool(left == right)


def _concurrency_blocker(plan: ExecutionPlan, runner: FixtureRunner) -> str | None:
    """Why *plan* cannot overlap, ``""`` when it is not marked ``concurrent``, ``None`` when it
    can. Asked once per test."""
    if plan.key not in _blockers:
        _blockers[plan.key] = _blocker(plan, runner)
    return _blockers[plan.key]


def _blocker(plan: ExecutionPlan, runner: FixtureRunner) -> str | None:
    if not any(mark.name == "concurrent" for mark in plan.marks):
        return ""
    func = plan.func
    if plan.unittest_case is not None or func is None:
        return "a unittest case"
    if not inspect.iscoroutinefunction(func):
        return "not async def"
    if _safe_getattr(func, "hypothesis", None) is not None:
        return "a @given test"
    if _safe_getattr(func, "patchings", None) is not None:
        return "a mock.patch decorator"
    if any(mark.name == "xfail" for mark in plan.marks):
        return "xfail-marked"
    try:
        scope = runner.test_loop_scope(plan)
    except ValueError:
        return "an invalid asyncio mark"
    if scope is None:
        return "asyncio_mode = strict and no asyncio mark"
    if scope != "function":
        return f"runs on a {scope}-scoped loop"
    serial = sorted(_SERIAL_FIXTURES.intersection(plan.closure.names))
    if serial:
        return f"uses {serial[0]}"
    if plan.closure.registry.getfixturedefs("event_loop_policy"):
        return "an event_loop_policy fixture is defined"
    for name in plan.closure.names:
        defs = plan.closure.arg2defs.get(name)
        if not defs or not _is_coroutine_or_asyncgen(defs[-1].func):
            continue
        if not runner.wraps_async_fixture(defs[-1].func):
            continue
        try:
            loop_scope = runner.fixture_loop_scope(defs[-1])
        except (ValueError, ScopeMismatch):
            return f"async fixture {name!r} has an invalid loop scope"
        if loop_scope != "function":
            return f"async fixture {name!r} runs on a {loop_scope}-scoped loop"
    hooks = _hookwire_mod.hook_runner() if _hookwire_mod is not None else None
    if hooks is not None and (
        hooks.runs("pytest_fixture_setup")
        or hooks.runs_any(_PER_TEST_HOOKS, _directory_key(plan.path))
    ):
        return "a conftest hook runs per test"
    found = _body_blocker(func)
    return f"its body uses {found}" if bool(found) else None


@functools.lru_cache(maxsize=None)
def _body_blocker(func: Callable[..., object]) -> str | None:
    """The first :data:`_SERIAL_NAMES` name (or ``sys.stdout =``) in *func*'s source."""
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    except (OSError, TypeError, SyntaxError):
        return "source rustest cannot read"
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in _SERIAL_NAMES:
            return node.id
        if isinstance(node, ast.Attribute):
            if node.attr in _SERIAL_NAMES:
                return node.attr
            if node.attr in ("stdout", "stderr") and isinstance(node.ctx, ast.Store):
                return f"sys.{node.attr} ="
    return None


def _window_at(ids: Sequence[str], start: int, runner: FixtureRunner) -> list[ExecutionPlan]:
    """The longest run of eligible tests from *start* that share a :func:`_window_key`."""
    window: list[ExecutionPlan] = []
    key: tuple[object, ...] = ()
    for index in range(start, len(ids)):
        plan = _execution_plans.get(ids[index])
        if plan is None or _concurrency_blocker(plan, runner) is not None:
            break
        plan_key = _window_key(plan)
        try:
            if window and plan_key != key:
                break
        except Exception:  # noqa: BLE001 - a param that cannot compare is a boundary
            break
        key = plan_key
        window.append(plan)
    return window


def _concurrent_results(ids: Sequence[str], k: int) -> Iterator[ResultResponse]:
    """:func:`execute_batch`'s results under ``asyncio_concurrency`` *k*: windows overlap
    (:func:`_overlap_window`); every other test runs through :func:`execute_test`, and a
    ``concurrent``-marked one says why."""
    runner = _execution_runner()
    index = 0
    while index < len(ids):
        window = _window_at(ids, index, runner)
        if len(window) > 1:
            yield from _overlap_window(window, k)
            index += len(window)
            continue
        plan = _execution_plans.get(ids[index])
        reason = _concurrency_blocker(plan, runner) if plan is not None else None
        if plan is not None and reason is not None and reason != "":
            _serial_notes.append((plan.id, reason))
        yield execute_test(ids[index])
        index += 1


@dataclass
class _Outcome:
    """One overlapped test's phases, run on a pool thread."""

    reports: list[PhaseReport]
    started: float
    ended: float
    handoff: list[str]
    failed: bool
    neighbours: int = 0


def _no_phase(when: str) -> AbstractContextManager[None]:
    del when
    return contextlib.nullcontext()


def _overlapped_one(
    plan: ExecutionPlan, runner: FixtureRunner, sink: _Sink, capture: _Capture
) -> _Outcome:
    """A pool thread's job: *plan*'s three phases on its own runner, routed to *sink*."""
    _ = _route.set(sink)
    mark = _hookwire_mod.fault_mark() if _hookwire_mod is not None else None
    started = time.perf_counter()
    if getattr(sys.flags, "context_aware_warnings", False):
        # This thread's own record, safe when warnings are per context (the window's filters
        # are inherited); otherwise `_show_routed` sorts them.
        with warnings.catch_warnings(record=True) as log:
            reports = _phases(plan, runner, capture, _no_phase)
        sink.recorded.extend({"location": plan.id, "message": _warning_text(r)} for r in log)
    else:
        reports = _phases(plan, runner, capture, _no_phase)
    ended = time.perf_counter()
    handoff = _faults_since(mark)
    failed = bool(handoff) or any(report.outcome == "failed" for report in reports)
    return _Outcome(reports, started, ended, handoff, failed)


def _run_overlapped(
    plans: Sequence[ExecutionPlan],
    sinks: Sequence[_Sink],
    todo: Sequence[int],
    k: int,
    capture: _Capture,
) -> dict[int, _Outcome]:
    """Run *todo* (indices into *plans*) *k* at a time. The first failure stops new starts;
    what already started finishes. Returns what ran."""
    from concurrent.futures import Future, ThreadPoolExecutor

    runner = _execution_runner()
    stopping = threading.Event()
    futures: list[Future[_Outcome]] = []

    def stop_at_failure(future: Future[_Outcome]) -> None:
        if future.cancelled() or (future.exception() is None and not future.result().failed):
            return
        stopping.set()
        for other in futures:
            _ = other.cancel()

    with (
        _window_io(capture, sinks[todo[0]]),
        ThreadPoolExecutor(min(k, len(todo)), "rustest-overlap") as pool,
    ):
        for index in todo:
            if stopping.is_set():
                break
            plan = plans[index]
            future = pool.submit(
                contextvars.copy_context().run,
                _overlapped_one,
                plan,
                runner.child(plan),
                sinks[index],
                capture,
            )
            futures.append(future)
            future.add_done_callback(stop_at_failure)
    done = {index: f.result() for index, f in zip(todo, futures) if not f.cancelled()}
    for outcome in done.values():
        outcome.neighbours = sum(
            other is not outcome and other.started < outcome.ended and other.ended > outcome.started
            for other in done.values()
        )
    return done


def _overlap_window(plans: list[ExecutionPlan], k: int) -> Iterator[ResultResponse]:
    """One window: wide fixtures on this thread, then the tests *k* at a time, emitted in
    collection order. A failure is never reported as it happened overlapped: the test reruns
    serially and that outcome is the one reported, with a note (``batch_done.serial``)."""
    global _previous_plan, _overlapped
    runner = _execution_runner()
    capture = _worker_capture()
    sinks = [_Sink(plan) for plan in plans]
    drained: list[RecordedWarningDict] = []
    late = _drain_previous(plans[0], runner, drained)
    token = _route.set(sinks[0])
    try:
        with _window_io(capture, sinks[0]):
            for plan in plans:
                try:
                    if evaluate_skip_marks(plan.marks, _condition_namespace(plan)) is None:
                        runner.setup_wide(plan)
                except ABORT_EXCEPTIONS:
                    raise
                except BaseException:  # noqa: BLE001 - cached with its error, or rebuilt serially
                    pass
    finally:
        _route.reset(token)
    outcomes: dict[int, _Outcome] = {}
    emitted = 0
    while emitted < len(plans):
        todo = [index for index in range(emitted, len(plans)) if index not in outcomes]
        if todo:
            outcomes.update(_run_overlapped(plans, sinks, todo, k, capture))
        while emitted in outcomes:
            outcome, plan, sink = outcomes.pop(emitted), plans[emitted], sinks[emitted]
            _previous_plan = plan
            if outcome.failed:
                result = execute_test(plan.key)
                _serial_notes.append(
                    (
                        plan.id,
                        f"failed overlapped; serial rerun after {outcome.neighbours}"
                        + f" overlapped neighbours: {result['status']}",
                    )
                )
                if result["status"] == "passed":
                    # Shown on the test itself: a pass that needed the rerun may be a real
                    # race in the code under test, and a stderr note alone would bury it.
                    flaky: RecordedWarningDict = {
                        "location": plan.id,
                        "message": "rustest: failed while overlapped (asyncio_concurrency),"
                        + " passed when rerun alone",
                    }
                    result["warnings"] = [flaky, *result.get("warnings", [])]
            else:
                _overlapped += 1
                # ponytail: each test reports its own wall time, so a file's duration record
                # sums to more than the file took and routing (LPT, the -n split) over-weights
                # it; safe, only an imbalance. Charge the window's wall if it matters.
                duration = outcome.ended - outcome.started
                captured = ("".join(sink.out), "".join(sink.err))
                result = _result_for(
                    plan, outcome.reports, duration, duration, captured, sink.recorded, []
                )
            if emitted == 0:
                if drained:
                    result["warnings"] = [*drained, *result.get("warnings", [])]
                if late is not None:
                    result["previous_teardown"] = late
            yield result
            emitted += 1


def execute_batch(
    ids: Sequence[str],
    stop_on_failure: bool,
    emit: Callable[[Mapping[str, object]], None],
    max_fail: int | None = None,
    stop_on_handoff: bool = False,
    ship_reports: bool = False,
    session: Mapping[str, object] | None = None,
    nth: Sequence[int] = (),
) -> BatchDoneResponse:
    """Run one module instance's tests, emitting one ``test_result`` each, then ``batch_done``.

    ``nth`` says which test of each id is meant, where some of them share one (protocol v22).

    The results are *streamed* — :func:`main`'s ``emit`` is called per test rather than a
    list being returned — so the orchestrator can start reading before the batch finishes,
    and so a batch of a thousand parametrized cases does not build a thousand-line string in
    memory before anything is written. The saving that motivates the op comes from the
    **request** side (one write and one blocking read per batch instead of per test) and from
    flushing rarely: ``emit`` here is ``emit_buffered``, which flushes only when
    :data:`LIVE_FLUSH_SECONDS` have passed, so fast tests share one write and a slow one is
    seen as it finishes.

    ``stop_on_failure`` is ``-x`` reaching inside the batch. Checked *after* each result is
    emitted, because pytest reports the failing test and then stops: the failure is data the
    user needs, and only what comes after it is cancelled. See
    ``src/engine/protocol.rs::WorkerRequest::ExecuteBatch``.

    ``max_fail`` is ``--maxfail``'s **remaining budget** for this batch (protocol v7), which
    is why it is a count and not the configured ``N``: the orchestrator has already
    subtracted what the rest of the pool failed. Same "emit, then decide" rule as
    ``stop_on_failure``, so the Nth failure is still reported.

    :class:`UnknownTestError` propagates rather than being answered, exactly as it does for a
    single ``execute_test``: an id this worker never collected is a routing bug, and the
    results already emitted stay on the wire for the orchestrator to keep.
    """
    global _ship_reports, _session_base, _overlapped
    _ship_reports = ship_reports
    _session_base = dict(session) if session is not None else None
    _execution_runner().start_module_instance()
    executed = 0
    stopped = False
    failures = 0
    _overlapped = 0
    _serial_notes.clear()
    if nth:
        ids = [_plan_key(test_id, n) for test_id, n in zip(ids, nth, strict=True)]
    k = _asyncio_concurrency()
    results = _concurrent_results(ids, k) if k > 1 and not ship_reports else map(execute_test, ids)
    try:
        for result in results:
            emit(result)
            executed += 1
            if stop_on_handoff and "handoff" in result:
                # The session is going to pytest: nothing after this test is worth running.
                stopped = True
                break
            if result["status"] in ("failed", "error"):
                failures += 1
                if stop_on_failure or (max_fail is not None and failures >= max_fail):
                    stopped = True
                    break
    finally:
        if isinstance(results, Generator):
            results.close()  # what an overlapped window ran past a stop is discarded
    response: BatchDoneResponse = {"op": "batch_done", "executed": executed, "stopped": stopped}
    if _overlapped:  # ty: ignore[redundant-condition-strict] - counted by `results` as it runs
        response["overlapped"] = _overlapped
    if _serial_notes:
        response["serial"] = list(_serial_notes)
    return response


def encode_response(response: Mapping[str, object]) -> str:
    """Encode one response as a protocol line (no trailing newline).

    ``separators`` is compact because serde_json is compact and the golden strings in
    ``src/engine/protocol.rs`` are byte contracts.  ``ensure_ascii`` stays on so the line
    is pure ASCII whatever the console encoding happens to be on Windows; serde
    decodes ``\\uXXXX`` escapes back to the same string.
    """
    return json.dumps(response, separators=(",", ":"))


def install_pytest_shim() -> None:
    """Point ``import pytest`` at rustest's compat layer, process-wide.

    Two reasons this is not
    optional: the worker must not pull real pytest into the process, and the
    enumeration reads the ``__rustest_*`` metadata that only rustest's decorators
    attach — real pytest's ``@pytest.mark.parametrize`` would leave none.

    The ``_pytest.*`` stubs go in too, installed through
    ``compat/pytest.py::install_pytest_stubs``.
    Test modules and conftests that import pytest's *internal* API — ``from
    _pytest.outcomes import Failed``, ``from _pytest.monkeypatch import MonkeyPatch``
    — are common enough in real suites, and without the stubs those files would fail
    to import and be reported as collection errors instead of collecting.
    ``install_pytest_stubs`` no-ops when real pytest is already loaded, so this is
    safe even if something upstream imported it.

    Process-global by nature, so it is called from :func:`main` only, never from the
    collection helpers (a unit test importing this module must not have its own
    ``pytest`` swapped out from under it).
    """
    from rustest.compat import pytest as compat_pytest
    from rustest.compat import pytest_asyncio as compat_pytest_asyncio

    sys.modules["pytest"] = compat_pytest
    sys.modules["pytest_asyncio"] = compat_pytest_asyncio
    compat_pytest.install_pytest_stubs()


def _reconfigure(stream: object) -> None:
    """Force UTF-8 and ``\\n`` line endings on a stream the orchestrator reads.

    Windows would otherwise encode with the console codepage and translate ``\\n`` to
    ``\\r\\n``: on the protocol streams that corrupts the framing, and on stderr, which the
    orchestrator decodes as UTF-8 and prints again, it garbles non-ASCII text and turns every
    forwarded line ending into ``\\r\\r\\n``.
    """
    if isinstance(stream, io.TextIOWrapper):
        stream.reconfigure(encoding="utf-8", newline="\n")


def _detach_protocol_stream(stream: TextIO) -> TextIO:
    """Move the protocol channel off **fd 1**, and point fd 1 at the worker's stderr.

    This is the structural half of closing the raw-fd-write hazard, and it has to happen
    before anything else can write.  Were the protocol ``sys.stdout``
    itself, rebinding the *name* stopped a stray ``print``, and stopped nothing else.  A test
    doing ``os.write(1, b"...")`` — or a C extension, or a subprocess inheriting the fd —
    wrote straight into the JSON-lines stream the orchestrator was parsing.

    Both halves are needed:

    * ``os.dup`` gives the protocol a **private** descriptor, so :class:`_Capture`'s
      ``dup2`` onto fd 1 cannot redirect the protocol into a test's capture file;
    * ``os.dup2(stderr, 1)`` makes fd 1 harmless *outside* a capture window too — during
      collection, between tests, and under ``-s``.  Without it the window would be the only
      protection and an import-time ``os.write(1, ...)`` would still corrupt the stream.

    Returns the original *stream* unchanged when it has no file descriptor at all — a
    ``StringIO`` under a unit test, a pipe replacement under an embedded run.  Detaching is an
    optimisation for those callers and a correctness property only for a real worker, so a
    failure to do it is not worth refusing to start over.
    """
    try:
        fd = stream.fileno()
        err_fd = sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):  # pragma: no cover - not a real worker
        return stream
    stream.flush()
    private = os.dup(fd)
    _ = os.dup2(err_fd, fd)
    detached = cast(TextIO, os.fdopen(private, "w", encoding="utf-8", newline="\n"))
    return detached


class _DontReadFromInput(TextIO):
    """``sys.stdin`` while output is captured: reads raise pytest's ``OSError``.

    Port of ``_pytest.capture.DontReadFromInput``.  The ``TextIO`` base is part of the port: it
    is where ``closed``, ``errors``, ``name`` and ``mode`` come from.
    """

    @property
    @override
    def encoding(self) -> str:
        stdin = sys.__stdin__
        return "utf-8" if stdin is None else stdin.encoding

    @override
    def read(self, size: int = -1) -> str:  # noqa: ARG002
        raise OSError("pytest: reading from stdin while output is captured!  Consider using `-s`.")

    readline = read

    @override
    def __next__(self) -> str:
        return self.readline()

    @override
    def readlines(self, hint: int | None = -1) -> list[str]:  # noqa: ARG002
        raise OSError("pytest: reading from stdin while output is captured!  Consider using `-s`.")

    @override
    def __iter__(self) -> Iterator[str]:
        return self

    @override
    def fileno(self) -> int:
        raise io.UnsupportedOperation("redirected stdin is pseudofile, has no fileno()")

    @override
    def flush(self) -> None:
        raise io.UnsupportedOperation("redirected stdin is pseudofile, has no flush()")

    @override
    def isatty(self) -> bool:
        return False

    @override
    def close(self) -> None:
        pass

    @override
    def readable(self) -> bool:
        return False

    @override
    def seek(self, offset: int, whence: int = 0) -> int:  # noqa: ARG002
        raise io.UnsupportedOperation("redirected stdin is pseudofile, has no seek(int)")

    @override
    def seekable(self) -> bool:
        return False

    @override
    def tell(self) -> int:
        raise io.UnsupportedOperation("redirected stdin is pseudofile, has no tell()")

    @override
    def truncate(self, size: int | None = None) -> int:  # noqa: ARG002
        raise io.UnsupportedOperation("cannot truncate stdin")

    @override
    def write(self, data: str) -> int:  # noqa: ARG002
        raise io.UnsupportedOperation("cannot write to stdin")

    @override
    def writelines(self, lines: Iterable[str]) -> None:  # noqa: ARG002
        raise io.UnsupportedOperation("Cannot write to stdin")

    @override
    def writable(self) -> bool:
        return False

    @override
    def __enter__(self) -> _DontReadFromInput:
        return self

    @override
    def __exit__(
        self,
        type: type[BaseException] | None,
        value: BaseException | None,
        traceback: types.TracebackType | None,
    ) -> None:
        pass

    @property
    @override
    def buffer(self) -> BinaryIO:
        return cast(BinaryIO, cast(object, self))


def _detach_protocol_stdin() -> TextIO:
    """Move the instruction channel off **fd 0**, and point fd 0 at the null device.

    The request half of :func:`_detach_protocol_stream`.  Were the protocol ``sys.stdin``
    itself, a test calling ``input()`` would wait on the instruction pipe, one closing
    ``sys.stdin`` would end the worker's loop, and a child process would inherit the pipe
    (issue #173).

    ``sys.stdin`` itself is left alone, and now reads end of file.  Under ``-s`` that is what a
    test gets; under capture the ``init`` request replaces it with :class:`_DontReadFromInput`.
    Not here: a worker started before the run is configured learns of ``-s`` only from the
    ``environ`` request that precedes ``init`` (``src/engine/prestart.rs``).

    Returns ``sys.stdin`` unchanged when it has no file descriptor, as
    :func:`_detach_protocol_stream` does.
    """
    try:
        fd = sys.stdin.fileno()
    except (AttributeError, OSError, ValueError):  # pragma: no cover - not a real worker
        return cast(TextIO, sys.stdin)
    private = os.dup(fd)
    null = os.open(os.devnull, os.O_RDONLY)
    try:
        _ = os.dup2(null, fd)
    finally:
        os.close(null)
    return cast(TextIO, os.fdopen(private, "r", encoding="utf-8", newline="\n"))


def main() -> int:
    """Run the protocol loop: read a request per line, write a response per line.

    stdout is reserved for protocol traffic, and it is reserved at the
    **descriptor** level: :func:`_detach_protocol_stream` dups the real stdout onto a private
    fd and repoints fd 1 at stderr, so neither a stray ``print`` nor a raw ``os.write(1, …)``
    can reach the JSON-lines stream.  ``sys.stdout`` is rebound to stderr on top of that,
    before any test module is imported, so import-time output is forwarded rather than lost.
    stdin is reserved the same way, by :func:`_detach_protocol_stdin`, so a test cannot block
    on, swallow, or close the instruction pipe (issue #173).

    **Exit codes**, and they are three distinct diagnoses:

    * **0** — the run completed and every scope unwound cleanly.
    * **2** — *protocol drift*: an unparseable line, an unknown ``op``, a ``collect_file``
      with no ``path``, a ``collect_file`` before ``init``, an ``execute_test`` with no
      ``id``, or an ``execute_test`` for an id this worker never collected.  The protocol is
      internal, so drift means a bug and must be loud (``src/engine/protocol.rs`` module docs) —
      and it must be *distinguishable*, which an uncaught traceback (exit 1, no framing) is
      not.  A file that merely fails to import is NOT drift: it is data, and it comes back as
      a ``collected`` error entry.
    * **3** (:data:`SHUTDOWN_TEARDOWN_EXIT`) — every response was written, ``bye`` included,
      but a fixture teardown failed in :func:`drain_at_shutdown`.  Not drift, and not green:
      see the constant.
    * **4** (:data:`SESSION_EXIT_EXIT`) — a test called ``pytest.exit()`` or raised
      ``KeyboardInterrupt``.  The session is over; the orchestrator keeps every result
      already reported and exits 2, which is pytest's answer for both (probed: ``1 passed``,
      exit 2, the test that ended it unreported and the tests after it never run).

    In every abort case the test that raised gets no ``test_result``, on purpose: the run did
    not finish, and reporting it as a failure would imply the rest ran.
    """
    install_pytest_shim()

    _reconfigure(sys.stdout)
    _reconfigure(sys.stderr)
    protocol_out = _detach_protocol_stream(sys.stdout)
    sys.stdout = sys.stderr
    protocol_in = _detach_protocol_stdin()

    flushed_at = time.monotonic()

    def flush() -> None:
        nonlocal flushed_at
        protocol_out.flush()
        flushed_at = time.monotonic()

    def emit(response: Mapping[str, object]) -> None:
        """Write one response line and flush, so the orchestrator sees it immediately."""
        _ = protocol_out.write(encode_response(response) + "\n")
        flush()

    def emit_buffered(response: Mapping[str, object]) -> None:
        """Write one response line, flushing only if :data:`LIVE_FLUSH_SECONDS` have passed.

        Used inside a batch only, and it is where the batch op's saving actually lands: a
        file of fast tests costs one pipe write-through instead of one per test. A test that
        took longer than the interval is flushed as it finishes, so the live display moves
        with the run rather than a file at a time. The line also reaches the pipe when the
        wrapper's buffer fills, and :func:`_protocol_loop` flushes after ``batch_done``.

        There is no deadlock in the "worker fills the pipe" case: the orchestrator is
        already blocked reading this batch's results and drains as they arrive.
        """
        _ = protocol_out.write(encode_response(response) + "\n")
        if time.monotonic() - flushed_at >= LIVE_FLUSH_SECONDS:
            flush()

    try:
        try:
            return _protocol_loop(protocol_in, emit, emit_buffered, flush)
        except _Exit as exc:
            # `pytest.exit()`.  The banner is pytest's own wording
            # (`_pytest/main.py::wrap_session`:
            # `sys.stderr.write(f"{type(exc).__name__}: {exc}")`), and the orchestrator forwards
            # this worker's stderr, so the user sees the reason they wrote.  No `test_result` is
            # emitted for the test that called it — the run did not finish, and a fabricated
            # outcome is exactly the false green this replaces.
            print(f"Exit: {exc}", file=sys.stderr)
            _exit_session(emit, exc.returncode)
            return SESSION_EXIT_EXIT
        except _UsageError as exc:
            # A session hook rejected its options (#160): pytest's `main` prints each argument
            # as `ERROR: <msg>` and exits 4 (`ExitCode.USAGE_ERROR`), running no test.
            for msg in exc.args:
                print(f"ERROR: {msg}\n", file=sys.stderr)
            _exit_session(emit, 4)
            return SESSION_EXIT_EXIT
        except _hook_raised() as exc:
            # A session hook raised under `--no-pytest-fallback` (#159): pytest's
            # `wrap_session` runs no test, prints the traceback as `INTERNALERROR>` lines and
            # exits 3.
            cause = exc.__cause__ if exc.__cause__ is not None else exc
            for line in "".join(traceback.format_exception(cause)).rstrip().splitlines():
                print(f"INTERNALERROR> {line}", file=sys.stderr)
            _exit_session(emit, 3)
            return SESSION_EXIT_EXIT
        except KeyboardInterrupt as exc:
            # A test raised it, or Ctrl-C reached this worker; pytest does not tell the two
            # apart.  The session ends exactly as for `pytest.exit()`: the results so far are
            # kept, nothing after the test runs, the run exits 2 -- with pytest's banner.
            print(keyboard_interrupt_banner(exc), file=sys.stderr)
            _exit_session(emit, None)
            return SESSION_EXIT_EXIT
    finally:
        # Coverage is stopped and written on **every** exit path, for the same reason the
        # flush below covers every exit path: `pytest.exit()` and a propagating
        # `KeyboardInterrupt` both leave through here, and a worker that measured a thousand
        # tests and wrote nothing is indistinguishable from one that never ran.  Guarded on a
        # plain flag so a run without `--cov` imports nothing here.
        #
        # It runs **before** the flush, and after `drain_at_shutdown` on the ordinary path, so
        # module- and session-scoped fixture teardowns are measured — as they are under pytest.
        if _coverage_started:
            from . import _coverage

            try:
                _ = _coverage.stop_and_write()
            except Exception as exc:  # noqa: BLE001 - a broken write must not hide the results
                print(f"rustest worker: could not write coverage data: {exc}", file=sys.stderr)
        # **Every** exit path flushes, including the two that leave through an exception:
        # `pytest.exit()` above and a `KeyboardInterrupt` that propagates out of `main`.  A
        # batch writes its results with `emit_buffered`, so an abort mid-batch can be holding
        # results the orchestrator has *earned* — tests that ran and reported — in an 8 KB
        # buffer.  `protocol_out` is a private descriptor
        # (:func:`_detach_protocol_stream`), so nothing flushes it at interpreter shutdown the
        # way CPython flushes `sys.stdout`; without this the loss is silent — probed: a file whose first test fails and whose
        # second calls `pytest.exit()` reported `no tests ran` instead of `1 failed`.
        with contextlib.suppress(ValueError, OSError):
            protocol_out.flush()


def _protocol_loop(
    protocol_in: TextIO,
    emit: Callable[[Mapping[str, object]], None],
    emit_buffered: Callable[[Mapping[str, object]], None],
    flush: Callable[[], object],
) -> int:
    """The request/response loop.  Split out of :func:`main` so the session-exit handler
    there wraps every op — collection included — rather than only the execute arm.

    The three writers are separate arguments rather than one object because they are used at
    different granularities and confusing them is silent: ``emit`` flushes (every op outside
    a batch), ``emit_buffered`` flushes only once :data:`LIVE_FLUSH_SECONDS` have passed
    (results inside a batch), and ``flush`` closes a batch.  A batch that used ``emit`` would work and buy nothing; one that never called
    ``flush`` would hang."""
    while True:
        line = protocol_in.readline()
        if not line:
            return 0
        if not line.strip():
            continue

        try:
            request = cast(Mapping[str, object], json.loads(line))
        except ValueError as exc:
            print(f"rustest worker: undecodable request line: {exc}: {line!r}", file=sys.stderr)
            return 2

        op = request.get("op")
        if op == "init":
            # Before any conftest is imported, and after the `environ` request that may set `-s`.
            if capture_enabled():
                sys.stdin = _DontReadFromInput()
            emit(handle_init(request))
        elif op == "environ":
            # This worker started before the run did (`src/engine/prestart.rs`): make its
            # environment what it would be had it started now.
            for name in cast("list[str]", request.get("unset") or []):
                _ = os.environ.pop(name, None)
            os.environ.update(cast("dict[str, str]", request.get("set") or {}))
        elif op == "collect_file":
            path = request.get("path")
            if not isinstance(path, str):
                print(
                    f"rustest worker: collect_file without a path: {line!r}",
                    file=sys.stderr,
                )
                return 2
            assert_key = request.get("assert_key")
            if assert_key is not None and not isinstance(assert_key, str):
                print(
                    f"rustest worker: collect_file with a non-string assert_key: {line!r}",
                    file=sys.stderr,
                )
                return 2
            try:
                response = collect_file(path, assert_key)
            except NotInitializedError as exc:
                print(f"rustest worker: {exc}", file=sys.stderr)
                return 2
            if hooks := new_hooks():
                response["hooks"] = hooks
            emit(response)
        elif op == "import_conftests":
            dirs = request.get("dirs")
            if not isinstance(dirs, list) or not all(
                isinstance(item, str) for item in cast("list[object]", dirs)
            ):
                print(
                    f"rustest worker: import_conftests without a list of dirs: {line!r}",
                    file=sys.stderr,
                )
                return 2
            try:
                emit(import_conftests(cast("list[str]", dirs)))
            except NotInitializedError as exc:
                print(f"rustest worker: {exc}", file=sys.stderr)
                return 2
        elif op == "modify_items":
            stage = request.get("stage")
            records = request.get("records")
            if stage not in (1, 2) or not isinstance(records, list):
                print(
                    f"rustest worker: modify_items without a stage and records: {line!r}",
                    file=sys.stderr,
                )
                return 2
            try:
                emit(
                    modify_items(
                        int(cast(int, stage)),
                        cast("list[Mapping[str, Any]]", records),
                        request.get("commit") is True,
                    )
                )
            except NotInitializedError as exc:
                print(f"rustest worker: {exc}", file=sys.stderr)
                return 2
        elif op == "execute_test":
            test_id = request.get("id")
            if not isinstance(test_id, str):
                print(
                    f"rustest worker: execute_test without an id: {line!r}",
                    file=sys.stderr,
                )
                return 2
            try:
                emit(execute_test(test_id))
            except UnknownTestError as exc:
                print(f"rustest worker: {exc}", file=sys.stderr)
                return 2
        elif op == "replay_reports":
            # The controller process (v18): workers' phase reports, in the order the
            # orchestrator received them, through `pytest_runtest_logreport`.
            records = request.get("reports")
            if _hookwire_mod is not None and isinstance(records, list):
                _hookwire_mod.replay(cast("list[Mapping[str, Any]]", records))
        elif op == "execute_batch":
            ids = request.get("ids")
            stop_on_failure = request.get("stop_on_failure")
            if not isinstance(ids, list) or not all(
                isinstance(item, str) for item in cast("list[object]", ids)
            ):
                print(
                    f"rustest worker: execute_batch without a list of ids: {line!r}",
                    file=sys.stderr,
                )
                return 2
            if not isinstance(stop_on_failure, bool):
                # Deliberately not defaulted to False: a missing flag would silently turn
                # `-x` off inside every batch, and "kept going after a failure" is exactly
                # the behaviour `-x` exists to prevent.
                print(
                    f"rustest worker: execute_batch without stop_on_failure: {line!r}",
                    file=sys.stderr,
                )
                return 2
            commit_marks(request.get("commit_marks") is True)
            try:
                raw_max_fail = request.get("max_fail")
                done = execute_batch(
                    cast("list[str]", ids),
                    stop_on_failure,
                    emit_buffered,
                    int(cast(int, raw_max_fail)) if raw_max_fail is not None else None,
                    request.get("stop_on_handoff") is True,
                    request.get("ship_reports") is True,
                    cast("Mapping[str, object] | None", request.get("session"))
                    if isinstance(request.get("session"), dict)
                    else None,
                    cast("Sequence[int]", request.get("nth", ())),
                )
            except UnknownTestError as exc:
                # Whatever the batch already wrote is flushed before the worker dies, so the
                # orchestrator keeps the results it earned and reports the drift against the
                # right test instead of losing the whole file.
                _ = flush()
                print(f"rustest worker: {exc}", file=sys.stderr)
                return 2
            emit_buffered(done)
            _ = flush()
        elif op in ("shutdown", "end_session"):
            # Drain first, answer second: `bye` must not claim the worker is finished while
            # a session fixture is still open.  The exit code carries the drain's verdict.
            # The fault mark brackets the drain: a session fixture's finalizer can use what a
            # hook kept, and a failed shutdown teardown is a report no hook saw (see
            # `_wide_teardown_failed`). Either is a hand-off reason, carried on `bye`.
            mark = _hookwire_mod.fault_mark() if _hookwire_mod is not None else None
            shutdown_failure = drain_at_shutdown()
            if shutdown_failure is not None:
                _wide_teardown_failed(_previous_plan)
            facts = request.get("session")
            ended = _session_end(
                cast("Mapping[str, object] | None", facts) if isinstance(facts, dict) else None,
                shutdown_failure is not None,
            )
            bye: ByeResponse = {**handle_shutdown(), **ended}
            if _hookwire_mod is not None and mark is not None:
                handoff = [
                    *_hookwire_mod.replay_faults,
                    *(_hookwire_mod.REASON_PREFIX + r for r in _hookwire_mod.faults_since(mark)),
                ]
                if handoff:
                    bye["handoff"] = handoff
            last = _previous_plan
            if shutdown_failure is not None and last is not None:
                # The last test's `nextitem=None` teardown: its error, as pytest counts it.
                bye["teardown"] = _late_teardown(last, shutdown_failure)
                shutdown_failure = None
            elif shutdown_failure is not None:
                print(
                    "rustest worker: errors while tearing down fixtures at shutdown:\n"
                    + _format_exception(shutdown_failure),
                    file=sys.stderr,
                )
            emit(bye)
            return SHUTDOWN_TEARDOWN_EXIT if shutdown_failure is not None else 0
        else:
            print(f"rustest worker: unknown op {op!r} in line: {line!r}", file=sys.stderr)
            return 2


if __name__ == "__main__":
    sys.exit(main())
