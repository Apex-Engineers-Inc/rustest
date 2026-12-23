"""Run a conftest's own hooks against a strict shim of pytest's objects, or say why not.

The rule that makes this safe is the one every shim object here follows: **anything outside the
supported surface records what was touched, then raises** :class:`HookUnsupported`.  It is a
``BaseException`` so that a hook's own ``except Exception`` (pillow's conftest has one around
``config.addinivalue_line``) cannot swallow it, and the violation is recorded *before* it is
raised, so even a bare ``except:`` leaves the evidence behind.  A recorded violation is a
hand-off reason: the session goes to pytest.  A gap in this module therefore costs speed, never
a wrong answer.

Standalone on purpose: no ``pytest`` import, nothing from the worker at import time.  The worker
builds an :class:`HookRunner`, registers each conftest or plugin module it imported, and calls the
hooks at the points listed below.  What is supported, and where each piece comes from, is in the
table in ``python/tests/test_hookshim.py``.

What runs, and what does not
============================

Natively (:data:`NATIVE_HOOKS`), in two sets:

* :data:`_HOOKS` -- ``pytest_addoption``, ``pytest_configure``, ``pytest_sessionstart`` and
  ``pytest_collection_modifyitems``, whose every effect lands **before any test has executed**:
  a violation is answered by handing the session to pytest, which is free while nothing has run.
  A wrapper, generator or coroutine here is refused, as a violation.
* :data:`_RUN_HOOKS` -- the per-test ``pytest_runtest_*`` hooks, ``pytest_fixture_setup``,
  ``pytest_generate_tests`` (called by the collector, once per test function) and the session's
  end (``pytest_sessionfinish``, ``pytest_terminal_summary``, ``pytest_unconfigure``), run in
  every worker as an xdist worker runs them, through :meth:`HookRunner.run_hook`; these may be
  wrappers (``wrapper=True`` / ``hookwrapper=True``).  :data:`CONTROLLER_HOOKS` says which of
  them also run in xdist's controller.

Every other ``pytest_*`` name is ignored here: the worker names it as a hook rustest does not
run, which is itself a hand-off reason, and the hooks above still run beside it (so
``--no-pytest-fallback`` keeps them).  Refused, as violations: a hook through ``specname=``, or
asking for an argument outside its specification (pluggy raises ``PluginValidationError`` for
that).  Hooks are called exactly as pluggy calls them: only the parameters *without* defaults,
positionally.

What the shim objects are
=========================

``config``: ``getoption`` / ``option`` for the options conftests declared in ``pytest_addoption``
(with their declared defaults) or the worker supplied, ``getini`` for ``addini`` declarations
and ``markers``, ``addinivalue_line("markers", ...)``, ``rootpath``, ``invocation_params.dir``,
``hook.pytest_deselected(items=...)``, and plain user attributes (networkx's ``config.backend``).
Every public name of pytest's ``Config`` is reserved: assigning to one violates.  ``workerinput``,
``workeroutput`` and ``slaveinput`` are plain ``AttributeError`` (the "am I an xdist worker"
idiom).  ``parser``: ``addoption``, ``getgroup().addoption``, ``addini``, with pytest's
validation (malformed and lowercase short options, duplicate names or ``dest``, ``required=``,
unknown ``add_argument`` keywords and ``type`` given as a string all violate).  ``session``:
``config``.  ``item``: ``nodeid``, ``name``, ``path``, ``config``, ``keywords`` (membership
only), ``get_closest_marker``, ``iter_markers``, ``add_marker``; a real instance of the classes
``pytest.Function`` / ``pytest.Item`` / ``pytest.Node`` resolve to under rustest, named
``Function`` with pytest's ``repr``.  Everything else on any of them violates.

**Lifetime.**  A shim is valid only for the phase that made it (a registration, ``configure``,
``sessionstart`` or one ``modifyitems`` stage; ``config`` and ``session`` are the same objects in
every hook).  Using one from an earlier phase inside a later hook is a violation.  A hook that
*keeps* a shim -- ``CFG = config`` in ``pytest_configure``, a closure, an attribute, an item or
``item.keywords`` in a list, a parser group -- is a **hand-off before any test runs**: after every
hook returns the runner compares the reference count of everything it handed out with what it was
before the call (collecting garbage first, so a dead reference cycle is not a retention), and
checks that nothing created during the call is still alive.  That is CPython's reference counting
(verified on 3.13 and 3.14, with and without the GIL; 3.12 is the same mechanism but was not
available here), so it is exact for frames, closures, default arguments, attributes, stored
exceptions and unexhausted generators.  It cannot see a reference kept without holding the object
(there is none a later *use* could rely on) and would be wrong on an interpreter without reference
counts (PyPy), where ``_kept`` must be replaced by hand-off-on-any-hook.

The backstop, for anything that slips through: a shim used after its phase raises
:class:`HookUnsupported` inside the user and is listed in :attr:`HookRunner.late_reasons`.  A user
can swallow that exception (``except BaseException``, a bare ``except:``, a ``__del__``), so the
worker **must compare** ``len(runner.late_reasons)`` before and after each test, each teardown and
each finalizer, and error the one during which it grew -- even though the test saw no exception;
growth outside any test is an internal error.

What *survives* a hook is data, exported by the runner and applied by the worker to **its own**
objects: :attr:`~HookRunner.user_attributes` (``config.backend = ...``; copy each onto the
``Config`` the fixtures' ``request.config`` / ``pytestconfig`` returns, after every call) and
:attr:`~HookRunner.markers`.  ``request.config`` is the worker's own config object, never a shim,
and for a *declared* option it must answer exactly as pytest and the shim do: with the declared
value, **ignoring a call-site ``default=``** (:meth:`HookRunner.lookup_option`;
:meth:`HookRunner.lookup_ini` converts ini values as pytest does).  Marks added to a record's
items are returned as :class:`MarkAdded` effects for the worker to apply to its plan.

What the caller must guarantee
==============================

1. **The record** (:class:`ItemRecord`).  Built from the worker's plan exactly as pytest builds the
   item; ``python/tests/test_hookshim.py::record_from_pytest_item`` is the executable statement
   of that mapping, compared against real pytest.
2. **Environment.**  Before importing any conftest: ``os.environ["PYTEST_VERSION"]`` set (pytest
   sets it for the whole run) and ``sys.argv`` as pytest's would be (``--runslow`` in
   ``sys.argv`` is a real pattern).  Neither is something a shim can supply.
3. **Options.**  ``builtin_options`` holds the *effective* values after ``addopts`` and
   ``PYTEST_ADDOPTS``, keyed by flag and by ``dest``.  ``plugins`` names the loaded ``pytest11``
   plugins, because a conftest declaring an option string pytest or a plugin already registers
   (``--lf``, ``--cov``, ``-n``, ``--asyncio-mode``, ...) must be refused here as argparse refuses
   it: pytest's own set is frozen in :data:`_PYTEST_CORE_FLAGS`, each allowed plugin's in
   :data:`_PLUGIN_FLAGS`.  ``ini`` already includes
   ``-o`` overrides.
4. **Registration order.**  Conftests in pytest's order: the initial ones (the argument paths'
   conftests and ``anchor/test*/conftest.py``, which decides LIFO order) with ``initial=True``,
   ``pytest_plugins`` modules after their conftest, later conftests (the collection walk) with
   ``initial=False``.  Call :meth:`HookRunner.configure` once the initial ones are registered.
5. **The hook set.**  The Rust side's "this session needs the hook runtime" trigger must cover
   ``NATIVE_HOOKS`` -- and **every other ``pytest_*`` name must stay a direct hand-off trigger**
   (``pytest_generate_tests``, ``pytest_sessionfinish``, ...).  The runner ignores names it does
   not know, so a name no side acts on would be silently ignored by both.
6. **After every call** check :attr:`HookRunner.reasons`; a non-empty list means hand the session
   to pytest, and the effects returned alongside it are empty.
7. **Once per what.**  ``configure`` and ``sessionstart`` run in *every worker process*, before
   that worker's first test, because what they leave behind lives in that process (attrs'
   hypothesis profile, a user attribute, an option default).  A hook with an *external* effect
   (creates a database, writes a file, ``atexit.register``) therefore does it once per worker
   where plain ``pytest`` does it once; pytest-xdist does exactly that too, and the oracle here is
   a serial run.  ``modify_collection`` produces data (an order, deselections, marks): run it
   once per session wherever the collection list is formed; a hook that also sets process state
   in ``modifyitems`` must run in each worker, over the same list, and must be deterministic.

The order contract
==================

pluggy orders every hook as: ``tryfirst`` implementations, then plain ones, then ``trylast``
ones, each group last-registered first.  pytest's own selection (``-k``, ``-m``,
``--deselect``) is a *plain* ``pytest_collection_modifyitems`` implementation registered before
any conftest.  ``--lf`` acts in **two** places:

* a **collection filter** (``LFPluginCollWrapper``), before any hook, that only switches on when a
  last-failed file has a failing *module-level* test: it then skips files without a known failure
  and keeps a last-failed file's failures *and every collector* (class-level tests survive it);
* a **deselection** (``LFPlugin``, a ``tryfirst`` wrapper) that runs after every implementation,
  ``trylast`` included, and drops everything that did not fail.  With a class-only failure the
  filter never switches on, every hook sees every test, and pytest ends with ``N deselected``.

``--ff`` / ``--nf`` are wrappers too, reordering after every implementation.  So the order is,
each step proved against real pytest by ``test_modifyitems_runs_around_selection_as_pytest_does``
and ``test_lf_acts_twice_...``:

1. ``pytest_addoption`` at registration, ``pytest_configure``, ``pytest_sessionstart``.
2. The ``--lf`` collection filter (when switched on; it keeps collectors).
3. :meth:`HookRunner.modify_collection_before_selection`: the ``tryfirst`` and plain hooks, over
   what step 2 left.  A mark they add is visible to ``-m`` **and to ``-k``** (the keyword matcher
   reads marker names).
4. ``-k`` / ``-m`` / ``--deselect`` (rustest's selection engine).
5. :meth:`HookRunner.modify_collection_after_selection`: the ``trylast`` hooks, over what step 4
   left (a hook that filters by file is one: it splits the *filtered* files).  Marks added in
   step 3 are applied to these items by the runner; marks added here reach neither ``-m`` nor
   ``-k``.
6. The ``--lf`` deselection of every test that did not fail last time.
7. ``--ff`` / ``--nf`` reordering.

One runner per session, each stage once per session: the marks stage one added are remembered for
stage two, and a second stage one starts from nothing.

Where this deliberately differs from pytest, always towards handing off: an option or ini key
nobody declared is *not* answered with its ``default=`` (pytest answers that only for options
it does not have, and this module cannot know which those are); ``config.option`` raises
instead of ``AttributeError``; an option declared by a conftest the walk reached after
argparse ran, with no explicit default, has no value in pytest and so none here.  Residual, not
fixable here: ``_pytest.*`` stubs accept writes silently, so a monkeypatch of pytest's internals
has no effect.
"""

# The shim classes set their slots with `object.__setattr__` because their own `__setattr__`
# is what refuses a hook's writes, so the checker cannot see the initialisation.

from __future__ import annotations

import copy
import functools
import gc
import inspect
import os
import shlex
import sys
import warnings
import weakref
from collections import Counter
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final, NoReturn, cast, override

from ._runtest import Stash

__all__ = [
    "CONTROLLER_HOOKS",
    "NATIVE_HOOKS",
    "NO_FALLBACK_ENV",
    "SESSION_END_HOOKS",
    "CollectionEffects",
    "HookRaised",
    "HookRunner",
    "HookUnsupported",
    "ItemRecord",
    "Mark",
    "MarkAdded",
]


class HookUnsupported(BaseException):
    """A hook touched something the shim does not provide.

    ``BaseException`` by design (see the module docstring).  ``reason`` is the hand-off text.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason: str = reason


#: ``"1"`` in a worker's environment under ``--no-pytest-fallback``, ``"0"`` otherwise
#: (``src/engine/collect.rs`` ``NO_FALLBACK_ENV``; rename both together).
NO_FALLBACK_ENV: Final = "RUSTEST_NO_PYTEST_FALLBACK"

#: The session hooks an ordinary exception from which is pytest's INTERNALERROR (exit 3).
_INTERNAL_ERROR_HOOKS: Final = frozenset(
    {"pytest_configure", "pytest_sessionstart", "pytest_collection_modifyitems"}
)


class HookRaised(BaseException):
    """A session hook raised, and nothing will hand the session to pytest: the worker reports
    the cause (``__cause__``) as pytest's ``wrap_session`` does, an INTERNALERROR with its
    traceback, and ends the session with exit 3.  ``pytest.fail()`` and ``pytest.skip()`` are
    no exception there: ``wrap_session``'s ``except Failed`` is ``_pytest.main.Failed``.

    ``BaseException`` so a hook's own ``except Exception`` cannot swallow it on its way out of a
    nested call (a ``pytest_configure`` that registers a plugin replays the plugin's).
    """


@dataclass(frozen=True)
class Mark:
    """pytest's ``Mark``: what ``get_closest_marker`` returns and ``add_marker`` takes."""

    name: str
    args: tuple[Any, ...] = ()
    kwargs: Mapping[str, Any] = field(default_factory=dict[str, Any])


@dataclass(frozen=True)
class ItemRecord:
    """What the worker knows about one collected test: pytest's item, as data.

    ``markers`` is ``item.iter_markers()`` in pytest's order, closest first: the function's own
    decorators bottom-up *including* the ``parametrize`` mark itself, then the callspec's
    ``pytest.param(..., marks=)``, then each enclosing class's marks (with its MRO), then the
    module's ``pytestmark``.  ``own_marker_count`` is how many of the leading entries are the
    item's own marks (``len(item.own_markers)``); without it ``add_marker`` cannot place a new
    mark and hands off unless there is nothing to place it among.

    The rest builds ``item.keywords`` exactly as pytest's ``NodeKeywords`` chain does:
    ``name`` (``test_p[a-1]``), ``param_id`` (``a-1``, the callspec id), ``function_attrs`` (the
    keys of the test function's ``__dict__`` -- including ``pytestmark`` when it has marks),
    ``class_names`` (outermost first), ``module_name`` (``test_k.py``), ``dir_names`` (the
    directories between the rootdir and the module, outermost first), ``rootdir_name`` (the
    rootdir's basename), and the names of every mark in ``markers``.  ``kind`` is ``"function"``
    or ``"unittest"``; any other kind of item hands off.  ``path`` is the absolute path of the
    test file.
    """

    nodeid: str
    name: str
    path: str
    markers: tuple[Mark, ...] = ()
    own_marker_count: int | None = None
    rootdir_name: str = ""
    dir_names: tuple[str, ...] = ()
    module_name: str = ""
    class_names: tuple[str, ...] = ()
    function_attrs: frozenset[str] = frozenset()
    param_id: str | None = None
    kind: str = "function"
    #: The test is parametrized.  pytest's ``iter_markers`` then holds a ``parametrize`` mark at
    #: the position of each decorator, which the worker cannot rebuild: reading every marker, or
    #: the ``parametrize`` one, from such an item is a violation.
    parametrized: bool = False
    #: The test draws a parameter of a fixture wider than function scope, so pytest's
    #: ``FixtureManager`` (a plain hook registered at ``pytest_sessionstart``) may reorder it
    #: before later-run hooks see the list.  ponytail: shown to such a hook it is a violation;
    #: porting ``_pytest/fixtures.py::reorder_items`` between those impls is the upgrade.
    reordered: bool = False
    #: Where the test stands in its file before that reordering, which the worker has already
    #: applied to the records it sends: what a hook pytest runs *before* it is shown.
    position: int = 0

    def to_wire(self) -> dict[str, Any]:
        """The JSON-able form the worker sends and receives (see :func:`wire_exact`)."""
        return {
            "nodeid": self.nodeid,
            "name": self.name,
            "path": self.path,
            "markers": [
                [
                    m.name,
                    [_to_wire(a) for a in m.args],
                    {k: _to_wire(v) for k, v in m.kwargs.items()},
                ]
                for m in self.markers
            ],
            "own_marker_count": self.own_marker_count,
            "rootdir_name": self.rootdir_name,
            "dir_names": list(self.dir_names),
            "module_name": self.module_name,
            "class_names": list(self.class_names),
            "function_attrs": sorted(self.function_attrs),
            "param_id": self.param_id,
            "kind": self.kind,
            "parametrized": self.parametrized,
            "reordered": self.reordered,
            "position": self.position,
        }

    @staticmethod
    def from_wire(data: Mapping[str, Any]) -> ItemRecord:
        return ItemRecord(
            nodeid=str(data["nodeid"]),
            name=str(data["name"]),
            path=str(data["path"]),
            markers=tuple(
                Mark(
                    str(n), tuple(map(_from_wire, a)), {key: _from_wire(v) for key, v in k.items()}
                )
                for n, a, k in data["markers"]
            ),
            own_marker_count=data["own_marker_count"],
            rootdir_name=str(data["rootdir_name"]),
            dir_names=tuple(data["dir_names"]),
            module_name=str(data["module_name"]),
            class_names=tuple(data["class_names"]),
            function_attrs=frozenset(data["function_attrs"]),
            param_id=data["param_id"],
            kind=str(data["kind"]),
            parametrized=bool(data["parametrized"]),
            reordered=bool(data["reordered"]),
            position=int(data["position"]),
        )


def wire_exact(value: object) -> bool:
    """Does *value* survive JSON unchanged?  ``None``, bool, int, float, str, and lists and dicts
    (string keys) of those.  A tuple, a class or anything else would come back as something
    else, which a hook must not be shown: such a mark makes the record unusable."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return True
    if isinstance(value, list):
        return all(wire_exact(v) for v in cast("list[object]", value))
    if isinstance(value, dict):
        return all(
            isinstance(k, str) and wire_exact(v)
            for k, v in cast("dict[object, object]", value).items()
        )
    return False


#: The key a mark argument JSON cannot carry is sent under (``xfail(raises=KeyError)``).
_OPAQUE_KEY: Final = "__rustest_opaque__"


class _Opaque:
    """A mark argument the record could not carry exactly: reading it is a violation (a hook
    that only reads the mark's other arguments, or its name, still runs natively)."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        super().__init__()
        self.text = text

    @override
    def __repr__(self) -> str:
        return self.text


def _to_wire(value: object) -> object:
    return value if wire_exact(value) else {_OPAQUE_KEY: repr(value)}


def _from_wire(value: object) -> object:
    data = cast("dict[str, object]", value) if isinstance(value, dict) else None
    if data is not None and set(data) == {_OPAQUE_KEY}:
        return _Opaque(str(data[_OPAQUE_KEY]))
    return value


def mark_is_wire_exact(mark: Mark) -> bool:
    """A mark whose arguments reach a hook in another process exactly as they are here."""
    return all(wire_exact(a) for a in mark.args) and wire_exact(dict(mark.kwargs))


@dataclass(frozen=True)
class MarkAdded:
    """One ``item.add_marker(...)`` a hook made."""

    nodeid: str
    mark: Mark
    append: bool = True


@dataclass(frozen=True)
class CollectionEffects:
    """What one ``pytest_collection_modifyitems`` stage did to the list it was given.

    ``order`` is the surviving node ids in their final order.  ``deselected`` were removed and
    reported through ``config.hook.pytest_deselected`` (pytest counts them as deselected, once per
    report, so an item reported twice appears twice); ``vanished`` were removed without it (pytest
    does not count those at all).
    """

    order: list[str]
    deselected: list[str]
    vanished: list[str]
    marks: list[MarkAdded]


_NOTSET: Final = object()
_MISSING: Final = object()

#: The hooks that run before the session starts, where a `pytest.exit()` ends it as pytest's
#: `wrap_session` does: `Exit: <reason>` on stderr and its return code (else 2).
_SESSION_START_HOOKS: Final = frozenset({"pytest_configure", "pytest_sessionstart"})


def _is_exit(exc: BaseException) -> bool:
    """``pytest.exit()`` or ``pytest.UsageError``: each ends the session with its own code, which
    the worker (``_worker.main``) says, rather than handing it to pytest."""
    from .compat.pytest import Exit, UsageError

    return isinstance(exc, (Exit, UsageError))


#: The hooks this module runs, and the arguments each is offered (pluggy's specification).
_HOOKS: Final = {
    "pytest_addoption": ("parser", "pluginmanager"),
    "pytest_configure": ("config",),
    "pytest_sessionstart": ("session",),
    "pytest_collection_modifyitems": ("session", "config", "items"),
}
#: The hooks the worker calls around execution, and the arguments each is offered.  Unlike
#: :data:`_HOOKS` these may be wrappers (``wrapper=True`` / ``hookwrapper=True``): they run in
#: every worker as an xdist worker runs them, through :meth:`HookRunner.run_hook`.
_RUN_HOOKS: Final = {
    "pytest_runtest_logstart": ("nodeid", "location"),
    "pytest_runtest_logfinish": ("nodeid", "location"),
    "pytest_runtest_setup": ("item",),
    "pytest_runtest_call": ("item",),
    "pytest_runtest_teardown": ("item", "nextitem"),
    "pytest_runtest_makereport": ("item", "call"),
    "pytest_runtest_logreport": ("report",),
    "pytest_fixture_setup": ("fixturedef", "request"),
    # Called by the worker's collector, once per test function (`HookRunner.generate_tests`).
    "pytest_generate_tests": ("metafunc",),
    # The session's end: once per session in a pool of one (the worker is the session), and
    # in every worker plus the controller process in a pool of two or more, as under xdist.
    "pytest_sessionfinish": ("session", "exitstatus"),
    "pytest_terminal_summary": ("terminalreporter", "exitstatus", "config"),
    "pytest_unconfigure": ("config",),
}
#: Hooks xdist's controller also runs: under the xdist model one on a conftest or a registered
#: object starts the controller process. Without it, only `SESSION_END_HOOKS` (and a
#: `workerinput` check) put the session on one worker; the per-test ones run in each worker.
CONTROLLER_HOOKS: Final = frozenset(
    {
        "pytest_runtest_logstart",
        "pytest_runtest_logfinish",
        "pytest_runtest_logreport",
        "pytest_terminal_summary",
        "pytest_sessionfinish",
        "pytest_unconfigure",
    }
)
#: The ones that run when the session ends.
SESSION_END_HOOKS: Final = frozenset(
    {"pytest_terminal_summary", "pytest_sessionfinish", "pytest_unconfigure"}
)
#: pluggy's ``firstresult=True`` specifications among them.
_FIRSTRESULT: Final = frozenset({"pytest_runtest_makereport", "pytest_fixture_setup"})
NATIVE_HOOKS: Final = frozenset(_HOOKS) | frozenset(_RUN_HOOKS)

#: Absent on an xdist controller and on a serial run, which is what a conftest checks for.
_ABSENT_CONFIG_ATTRS: Final = frozenset({"workerinput", "workeroutput", "slaveinput"})

#: Every public name of pytest 8.4.2's ``Config`` class and of a configured instance (``vars``),
#: plus ``cache`` (set by the cache plugin).  Assigning to one must violate, not be stored as a
#: user attribute: ``config.args = [...]`` changes what pytest collects.  Taken once from a real
#: pytest; do not import pytest here.
_RESERVED_CONFIG: Final = frozenset(
    {
        "ArgsSource",
        "InvocationParams",
        "VERBOSITY_ASSERTIONS",
        "VERBOSITY_TEST_CASES",
        "add_cleanup",
        "addinivalue_line",
        "cwd_relative_nodeid",
        "fromdictargs",
        "get_terminal_writer",
        "get_verbosity",
        "getini",
        "getoption",
        "getvalue",
        "getvalueorskip",
        "inifile",
        "inipath",
        "invocation_dir",
        "issue_config_time_warning",
        "notify_exception",
        "parse",
        "pytest_cmdline_parse",
        "pytest_collection",
        "pytest_load_initial_conftests",
        "rootdir",
        "rootpath",
        "args",
        "args_source",
        "hook",
        "inicfg",
        "invocation_params",
        "known_args_namespace",
        "option",
        "pluginmanager",
        "stash",
        "trace",
        "cache",
    }
)

#: Every option string pytest 8.4.2's core (plugins autoload disabled) registers: a conftest
#: declaring one is an argparse conflict in pytest.  Plugins add their own: the worker puts
#: those in ``builtin_options``.  Frozen from a real pytest; do not import pytest here.
_PYTEST_CORE_FLAGS: Final = frozenset(
    {
        "--assert",
        "--basetemp",
        "--cache-clear",
        "--cache-show",
        "--capture",
        "--co",
        "--code-highlight",
        "--collect-in-virtualenv",
        "--collect-only",
        "--collectonly",
        "--color",
        "--confcutdir",
        "--config-file",
        "--continue-on-collection-errors",
        "--debug",
        "--deselect",
        "--disable-plugin-autoload",
        "--disable-pytest-warnings",
        "--disable-warnings",
        "--doctest-continue-on-failure",
        "--doctest-glob",
        "--doctest-ignore-import-errors",
        "--doctest-modules",
        "--doctest-report",
        "--durations",
        "--durations-min",
        "--exitfirst",
        "--failed-first",
        "--ff",
        "--fixtures",
        "--fixtures-per-test",
        "--force-short-summary",
        "--full-trace",
        "--fulltrace",
        "--funcargs",
        "--help",
        "--ignore",
        "--ignore-glob",
        "--import-mode",
        "--junit-prefix",
        "--junit-xml",
        "--junitprefix",
        "--junitxml",
        "--keep-duplicates",
        "--keepduplicates",
        "--last-failed",
        "--last-failed-no-failures",
        "--lf",
        "--lfnf",
        "--log-auto-indent",
        "--log-cli-date-format",
        "--log-cli-format",
        "--log-cli-level",
        "--log-date-format",
        "--log-disable",
        "--log-file",
        "--log-file-date-format",
        "--log-file-format",
        "--log-file-level",
        "--log-file-mode",
        "--log-format",
        "--log-level",
        "--markers",
        "--maxfail",
        "--new-first",
        "--nf",
        "--no-fold-skipped",
        "--no-header",
        "--no-showlocals",
        "--no-summary",
        "--noconftest",
        "--override-ini",
        "--pastebin",
        "--pdb",
        "--pdbcls",
        "--pyargs",
        "--pythonwarnings",
        "--quiet",
        "--rootdir",
        "--runxfail",
        "--setup-only",
        "--setup-plan",
        "--setup-show",
        "--setuponly",
        "--setupplan",
        "--setupshow",
        "--show-capture",
        "--showlocals",
        "--stepwise",
        "--stepwise-reset",
        "--stepwise-skip",
        "--strict",
        "--strict-config",
        "--strict-markers",
        "--sw",
        "--sw-reset",
        "--sw-skip",
        "--tb",
        "--trace",
        "--trace-config",
        "--traceconfig",
        "--verbose",
        "--verbosity",
        "--version",
        "--xfail-tb",
        "-V",
        "-W",
        "-c",
        "-h",
        "-k",
        "-l",
        "-m",
        "-o",
        "-p",
        "-q",
        "-r",
        "-s",
        "-v",
        "-x",
    }
)

#: The option strings each ``pytest11`` plugin a native session can have loaded registers (the
#: hand-off allowlist, ``rustest._fallback.SAFE_PLUGINS``): a conftest declaring one is the same
#: argparse conflict.  Frozen from the installed versions (pytest-xdist 3.8, pytest-cov,
#: pytest-asyncio 1.2, pytest-icdiff, pytest-rich, pytest-codeblocks 0.17, pytest-mock: none);
#: ``test_every_option_string_an_allowed_plugin_registers_is_a_conflict`` re-checks what is
#: installed.
_PLUGIN_FLAGS: Final[Mapping[str, frozenset[str]]] = {
    "xdist": frozenset(
        {
            "--dist",
            "--loadscope-reorder",
            "--max-worker-restart",
            "--maxprocesses",
            "--maxschedchunk",
            "--no-loadscope-reorder",
            "--numprocesses",
            "--px",
            "--rsyncdir",
            "--rsyncignore",
            "--testrunuid",
            "--tx",
            "-d",
            "-n",
        }
    ),
    "xdist.looponfail": frozenset({"--looponfail", "-f"}),
    "pytest_cov": frozenset(
        {
            "--cov",
            "--cov-append",
            "--cov-branch",
            "--cov-config",
            "--cov-context",
            "--cov-fail-under",
            "--cov-precision",
            "--cov-report",
            "--cov-reset",
            "--no-cov",
            "--no-cov-on-fail",
        }
    ),
    "asyncio": frozenset({"--asyncio-debug", "--asyncio-mode"}),
    "icdiff": frozenset(
        {
            "--icdiff-cols",
            "--icdiff-highlight",
            "--icdiff-line-numbers",
            "--icdiff-show-all-spaces",
            "--icdiff-strip-trailing-cr",
            "--icdiff-tabsize",
            "--icdiff-truncate",
        }
    ),
    "rich": frozenset({"--rich", "--rich-capture"}),
    "codeblocks": frozenset({"--codeblocks"}),
    "pytest_mock": frozenset(),
    "anyio": frozenset({"--anyio-mode"}),
    "timeout": frozenset(
        {
            "--session-timeout",
            "--timeout",
            "--timeout-disable-debugger-detection",
            "--timeout-method",
            "--timeout_method",
        }
    ),
    "syrupy": frozenset(
        {
            "--snapshot-default-extension",
            "--snapshot-details",
            "--snapshot-diff-mode",
            "--snapshot-no-colors",
            "--snapshot-patch-pycharm-diff",
            "--snapshot-update",
            "--snapshot-warn-unused",
        }
    ),
    "textual-snapshot": frozenset({"--snapshot-report"}),
    "platformdirs": frozenset(),
    "hydra_pytest": frozenset(),
    "faker": frozenset(),
    "typeguard": frozenset(
        {
            "--typeguard-collection-check-strategy",
            "--typeguard-debug-instrumentation",
            "--typeguard-forward-ref-policy",
            "--typeguard-packages",
            "--typeguard-packages-ignore",
            "--typeguard-typecheck-fail-callback",
        }
    ),
    "hypothesispytest": frozenset(
        {
            "--hypothesis-explain",
            "--hypothesis-profile",
            "--hypothesis-seed",
            "--hypothesis-show-statistics",
            "--hypothesis-verbosity",
        }
    ),
    # Probed with pytest 8.4.2: pytest-rerunfailures 16.7, pytest-benchmark 5.3.1, pytest-sugar
    # 1.1.1, pytest-instafail 0.5.0, pytest-repeat 0.9.4, pytest-order 1.5.0, pytest-env 1.2.0.
    "rerunfailures": frozenset(
        {
            "--fail-on-flaky",
            "--force-reruns",
            "--max-suite-reruns",
            "--only-rerun",
            "--rerun-except",
            "--rerun-exclude-path",
            "--rerun-show-tracebacks",
            "--reruns",
            "--reruns-delay",
            "--reruns-delay-backoff-factor",
            "--reruns-mode",
        }
    ),
    "benchmark": frozenset(
        {
            "--benchmark-autosave",
            "--benchmark-calibration-precision",
            "--benchmark-columns",
            "--benchmark-compare",
            "--benchmark-compare-fail",
            "--benchmark-confidence",
            "--benchmark-cprofile",
            "--benchmark-cprofile-dump",
            "--benchmark-cprofile-loops",
            "--benchmark-cprofile-top",
            "--benchmark-disable",
            "--benchmark-disable-gc",
            "--benchmark-enable",
            "--benchmark-group-by",
            "--benchmark-histogram",
            "--benchmark-json",
            "--benchmark-max-time",
            "--benchmark-min-rounds",
            "--benchmark-min-time",
            "--benchmark-name",
            "--benchmark-netrc",
            "--benchmark-only",
            "--benchmark-precision",
            "--benchmark-quiet",
            "--benchmark-save",
            "--benchmark-save-data",
            "--benchmark-skip",
            "--benchmark-sort",
            "--benchmark-storage",
            "--benchmark-time-unit",
            "--benchmark-timer",
            "--benchmark-verbose",
            "--benchmark-warmup",
            "--benchmark-warmup-iterations",
        }
    ),
    "sugar": frozenset({"--force-sugar", "--old-summary", "--sugar-no-trace", "--sugar-trace-dir"}),
    "instafail": frozenset({"--instafail"}),
    "repeat": frozenset({"--count", "--repeat-scope"}),
    "pytest_order": frozenset(
        {
            "--error-on-failed-ordering",
            "--fail-all-on-failed-ordering",
            "--indulgent-ordering",
            "--order-after-ff",
            "--order-dependencies",
            "--order-group-scope",
            "--order-marker-prefix",
            "--order-scope",
            "--order-scope-level",
            "--sparse-ordering",
        }
    ),
    "env": frozenset(),
    # pytest-socket 0.8.1
    "socket": frozenset(
        {"--allow-hosts", "--allow-unix-socket", "--disable-socket", "--force-enable-socket"}
    ),
    # time-machine 3.6.0, pytest-run-parallel 0.10.0
    "time_machine": frozenset(),
    "run-parallel": frozenset(
        {
            "--forever",
            "--ignore-gil-enabled",
            "--iterations",
            "--mark-ctypes-as-unsafe",
            "--mark-hypothesis-as-unsafe",
            "--mark-warnings-as-unsafe",
            "--parallel-threads",
            "--skip-thread-unsafe",
        }
    ),
}

#: The ``dest`` of each option a plugin in :data:`_PLUGIN_FLAGS` registers: pytest's
#: ``config.option`` has these attributes when the plugin is loaded, so a hook reading one
#: is not reading an undeclared name.  Probed from the latest release of each (2026-12-16);
#: a plugin with no option strings registers none.
#: ponytail: one probe of the latest releases, not of every version `CHECKED` accepts; a dest
#: another release adds reads as undeclared (its `getattr` default, not the plugin's) until
#: it is added here.
#: ``test_every_option_string_an_allowed_plugin_registers_is_a_conflict`` re-checks what is
#: installed.
_PLUGIN_DESTS: Final[Mapping[str, frozenset[str]]] = {
    "xdist": frozenset(
        {
            "dist",
            "distload",
            "loadscopereorder",
            "maxprocesses",
            "maxschedchunk",
            "maxworkerrestart",
            "numprocesses",
            "px",
            "ramp",
            "rsyncdir",
            "rsyncignore",
            "testrunuid",
            "tx",
        }
    ),
    "xdist.looponfail": frozenset(
        {
            "looponfail",
        }
    ),
    "pytest_cov": frozenset(
        {
            "cov_append",
            "cov_branch",
            "cov_config",
            "cov_context",
            "cov_fail_under",
            "cov_precision",
            "cov_report",
            "cov_source",
            "no_cov",
            "no_cov_on_fail",
        }
    ),
    "asyncio": frozenset(
        {
            "asyncio_debug",
            "asyncio_mode",
        }
    ),
    "icdiff": frozenset(
        {
            "icdiff_cols",
            "icdiff_highlight",
            "icdiff_line_numbers",
            "icdiff_show_all_spaces",
            "icdiff_strip_trailing_cr",
            "icdiff_tabsize",
            "icdiff_truncate",
        }
    ),
    "rich": frozenset(
        {
            "rich",
            "rich_capture",
        }
    ),
    "codeblocks": frozenset(
        {
            "codeblocks",
        }
    ),
    "pytest_mock": frozenset(),
    "anyio": frozenset(
        {
            "anyio_mode",
        }
    ),
    "timeout": frozenset(
        {
            "session_timeout",
            "timeout",
            "timeout_disable_debugger_detection",
            "timeout_method",
        }
    ),
    "syrupy": frozenset(
        {
            "default_extension",
            "diff_mode",
            "disable_unused_snapshots",
            "ignore_file_extensions",
            "include_snapshot_details",
            "no_cleanup",
            "no_colors",
            "patch_pycharm_diff",
            "snapshot_declaration_order",
            "snapshot_dirname",
            "snapshot_file_lock_timeout",
            "update_new_snapshots_only",
            "update_snapshots",
            "warn_unused_snapshots",
        }
    ),
    "textual-snapshot": frozenset(
        {
            "snapshot_report",
        }
    ),
    "platformdirs": frozenset(),
    "hydra_pytest": frozenset(),
    "faker": frozenset(),
    "typeguard": frozenset(
        {
            "typeguard_collection_check_strategy",
            "typeguard_debug_instrumentation",
            "typeguard_forward_ref_policy",
            "typeguard_packages",
            "typeguard_packages_ignore",
            "typeguard_typecheck_fail_callback",
        }
    ),
    "hypothesispytest": frozenset(
        {
            "hypothesis_explain",
            "hypothesis_profile",
            "hypothesis_seed",
            "hypothesis_show_statistics",
            "hypothesis_verbosity",
        }
    ),
    "rerunfailures": frozenset(
        {
            "fail_on_flaky",
            "force_reruns",
            "max_suite_reruns",
            "only_rerun",
            "rerun_except",
            "rerun_exclude_path",
            "rerun_show_tracebacks",
            "reruns",
            "reruns_delay",
            "reruns_delay_backoff_factor",
            "reruns_mode",
        }
    ),
    "benchmark": frozenset(
        {
            "benchmark_autosave",
            "benchmark_calibration_precision",
            "benchmark_columns",
            "benchmark_compare",
            "benchmark_compare_fail",
            "benchmark_confidence",
            "benchmark_cprofile",
            "benchmark_cprofile_dump",
            "benchmark_cprofile_loops",
            "benchmark_cprofile_top",
            "benchmark_disable",
            "benchmark_disable_gc",
            "benchmark_enable",
            "benchmark_group_by",
            "benchmark_histogram",
            "benchmark_json",
            "benchmark_max_time",
            "benchmark_min_rounds",
            "benchmark_min_time",
            "benchmark_name",
            "benchmark_netrc",
            "benchmark_only",
            "benchmark_precision",
            "benchmark_quiet",
            "benchmark_save",
            "benchmark_save_data",
            "benchmark_skip",
            "benchmark_sort",
            "benchmark_storage",
            "benchmark_time_unit",
            "benchmark_timer",
            "benchmark_verbose",
            "benchmark_warmup",
            "benchmark_warmup_iterations",
        }
    ),
    "sugar": frozenset(
        {
            "force_sugar",
            "sugar_no_trace",
            "sugar_trace_dir",
            "tb_summary",
        }
    ),
    "instafail": frozenset(
        {
            "instafail",
        }
    ),
    "repeat": frozenset(
        {
            "count",
            "repeat_scope",
        }
    ),
    "pytest_order": frozenset(
        {
            "error_on_failed_ordering",
            "fail_all_on_failed_ordering",
            "indulgent_ordering",
            "order_after_ff",
            "order_dependencies",
            "order_group_scope",
            "order_marker_prefix",
            "order_scope",
            "order_scope_level",
            "sparse_ordering",
        }
    ),
    "env": frozenset(),
    "socket": frozenset(
        {
            "allow_hosts",
            "allow_unix_socket",
            "disable_socket",
            "force_enable_socket",
        }
    ),
    "time_machine": frozenset(),
    "run-parallel": frozenset(
        {
            "forever",
            "ignore_gil_enabled",
            "iterations",
            "mark_ctypes_as_unsafe",
            "mark_hypothesis_as_unsafe",
            "mark_warnings_as_unsafe",
            "parallel_threads",
            "skip_thread_unsafe",
        }
    ),
}

#: What ``getoption`` and ``config.option`` answer for a loaded plugin's options: their
#: defaults, since the CLI hands a session that sets one to pytest. Option string -> (dest,
#: default), as the plugin declares them (xdist 3.8's ``-n``/``--numprocesses`` is rustest's
#: own and left out).
_PLUGIN_OPTION_DEFAULTS: Final[Mapping[str, Mapping[str, tuple[str, object]]]] = {
    "hypothesispytest": {
        "--hypothesis-profile": ("hypothesis_profile", None),
        "--hypothesis-verbosity": ("hypothesis_verbosity", None),
        "--hypothesis-show-statistics": ("hypothesis_show_statistics", False),
        "--hypothesis-seed": ("hypothesis_seed", None),
        "--hypothesis-explain": ("hypothesis_explain", False),
    },
    "xdist": {
        "--maxprocesses": ("maxprocesses", None),
        "--max-worker-restart": ("maxworkerrestart", None),
        "--dist": ("dist", "no"),
        "--loadscope-reorder": ("loadscopereorder", True),
        "--tx": ("tx", []),
        "--px": ("px", []),
        "-d": ("distload", False),
        "--rsyncdir": ("rsyncdir", []),
        "--rsyncignore": ("rsyncignore", []),
        "--testrunuid": ("testrunuid", None),
        "--maxschedchunk": ("maxschedchunk", None),
    },
    "xdist.looponfail": {"--looponfail": ("looponfail", False)},
}

#: The ``markers`` lines pytest 8.4.2's own plugins add in their ``pytest_configure``, in the
#: order ``getini("markers")`` lists them (after the ini's, a conftest's and the plugins').
_PYTEST_MARKER_LINES: Final = (
    "filterwarnings(warning): add a warning filter to the given test. see "
    + "https://docs.pytest.org/en/stable/how-to/capture-warnings.html#pytest-mark-filterwarnings ",
    "skip(reason=None): skip the given test function with an optional reason. Example: "
    + 'skip(reason="no way of currently testing this") skips the test.',
    "skipif(condition, ..., *, reason=...): skip the given test function if any of the conditions"
    + " evaluate to True. Example: skipif(sys.platform == 'win32') skips the test if we are on the"
    + " win32 platform. See https://docs.pytest.org/en/stable/reference/reference.html"
    + "#pytest-mark-skipif",
    "xfail(condition, ..., *, reason=..., run=True, raises=None, strict=xfail_strict): mark the"
    + " test function as an expected failure if any of the conditions evaluate to True. Optionally"
    + " specify a reason for better reporting and run=False if you don't even want to execute the"
    + " test function. If only specific exception(s) are expected, you can list them in raises,"
    + " and if the test fails in other ways, it will be reported as a true failure. See"
    + " https://docs.pytest.org/en/stable/reference/reference.html#pytest-mark-xfail",
    "parametrize(argnames, argvalues): call a test function multiple times passing in different"
    + " arguments in turn. argvalues generally needs to be a list of values if argnames specifies"
    + " only one name or a list of tuples of values if argnames specifies multiple names. Example:"
    + " @parametrize('arg1', [1,2]) would lead to two calls of the decorated test function, one"
    + " with arg1=1 and another with arg1=2.see"
    + " https://docs.pytest.org/en/stable/how-to/parametrize.html for more info and examples.",
    "usefixtures(fixturename1, fixturename2, ...): mark tests as needing all of the specified"
    + " fixtures. see https://docs.pytest.org/en/stable/explanation/fixtures.html#usefixtures ",
    "tryfirst: mark a hook implementation function such that the plugin machinery will try to"
    + " call it first/as early as possible. DEPRECATED, use @pytest.hookimpl(tryfirst=True)"
    + " instead.",
    "trylast: mark a hook implementation function such that the plugin machinery will try to"
    + " call it last/as late as possible. DEPRECATED, use @pytest.hookimpl(trylast=True) instead.",
)

#: The ``markers`` lines each allowed plugin adds, in reverse registration order when several
#: are loaded (``_fallback.installed_plugins`` gives that order). **Every** plugin of
#: ``_fallback.SAFE_PLUGINS`` has an entry, empty when it adds none: a plugin missing here turns
#: the unknown-mark registry off (``_worker._install_mark_registry``), and
#: ``test_hookshim`` fails when the tables drift apart.
_PLUGIN_MARKER_LINES: Final[Mapping[str, tuple[str, ...]]] = {
    "xdist": (
        "xdist_group: specify group for tests should run in same session.in relation to one"
        + " another. Provided by pytest-xdist.",
    ),
    "xdist.looponfail": (),
    "pytest_cov": ("no_cover: disable coverage for this test.",),
    "asyncio": (
        "asyncio: mark the test as a coroutine, it will be run using an asyncio event loop",
    ),
    "pytest_mock": (),
    "icdiff": (),
    "rich": (),
    "codeblocks": (),
    "hypothesispytest": ("hypothesis: Tests which use hypothesis.",),
    "anyio": ("anyio: mark the (coroutine function) test to be run asynchronously via anyio.",),
    # pytest-timeout 2.4.0's line, verbatim.
    "timeout": (
        "timeout(timeout, method=None, func_only=False, disable_debugger_detection=False):"
        + " Set a timeout, timeout method and func_only evaluation on just one test item.  The"
        + " first argument, *timeout*, is the timeout in seconds while the keyword, *method*,"
        + " takes the same values as the --timeout-method option. The *func_only* keyword, when"
        + " set to True, defers the timeout evaluation to only the test function body, ignoring"
        + " the time it takes when evaluating any fixtures used in the test. The"
        + " *disable_debugger_detection* keyword, when set to True, disables debugger detection,"
        + " allowing breakpoint(), pdb.set_trace(), etc. to be interrupted",
    ),
    # syrupy 7's; 4.x registers none (`plugin_marker_lines`).
    "syrupy": ("syrupy_snapshot: test directly or indirectly uses the snapshot fixture",),
    "textual-snapshot": (),
    "platformdirs": (),
    "hydra_pytest": (),
    "faker": (),
    "typeguard": (),
    "rerunfailures": (
        "flaky(reruns=1, reruns_delay=0, reruns_delay_backoff_factor=1.0): mark test to re-run up to 'reruns' times. Add a delay of 'reruns_delay' seconds between re-runs, multiplied by 'reruns_delay_backoff_factor' after each attempt for an exponential backoff.",
    ),
    "benchmark": ("benchmark: mark a test with custom benchmark settings.",),
    "sugar": (),
    "instafail": (),
    "repeat": ("repeat(n): run the given test function `n` times.",),
    "pytest_order": (
        "order: specify ordering information for when tests should run in relation to one another. Provided by pytest-order. See also: https://pytest-order.readthedocs.io/",
    ),
    "env": (),
    "socket": (
        "disable_socket(): Disable socket connections for a specific test",
        "enable_socket(): Enable socket connections for a specific test",
        "allow_hosts([hosts]): Restrict socket connection to defined list of hosts",
    ),
    "time_machine": ("time_machine(...): set the time with time-machine",),
    "run-parallel": (
        "parallel_threads(n): run the given test function in parallel "
        + "using `n` threads. Deprecated if `n` is greater than 1. Use either "
        + "the parallel_threads_limit or force_parallel_threads marker to make "
        + "your intention clearer.",
        "parallel_threads_limit(n): run the given test function in parallel "
        + "using a maximum of `n` threads.",
        "force_parallel_threads(n): force the given test function to run in "
        + "parallel using `n` threads, overriding the --parallel-threads "
        + "command-line argument and any parallel_threads_limit marker. Use "
        + "this to ensure a test always runs with a specific number of threads.",
        "iterations(n): run the given test function `n` times in each thread",
        "thread_unsafe: mark the test function as single-threaded",
    ),
}

#: Installed plugins rustest runs without while no selected test uses them
#: (``_fallback.SAFE_PLUGINS``): entry point -> (its marks, its fixtures). Each is inert
#: otherwise; its flags, ini keys and environment are the CLI's to check. A mark of one of
#: these that a ``pytest_collection_modifyitems`` adds is a violation (:meth:`_Item.add_marker`).
_PLUGIN_USES: Final[Mapping[str, tuple[frozenset[str], frozenset[str]]]] = {
    "anyio": (
        frozenset({"anyio"}),
        frozenset(
            {
                "anyio_backend",
                "anyio_backend_name",
                "anyio_backend_options",
                "free_tcp_port",
                "free_tcp_port_factory",
                "free_udp_port",
                "free_udp_port_factory",
            }
        ),
    ),
    # Its mark runs natively (`_worker._timeout`); listed so the worker knows it is installed.
    "timeout": (frozenset(), frozenset()),
    "syrupy": (frozenset({"syrupy_snapshot"}), frozenset({"snapshot"})),
    "textual-snapshot": (frozenset(), frozenset({"snap_compare"})),
    "platformdirs": (frozenset(), frozenset({"platformdirs_isolated"})),
    "hydra_pytest": (
        frozenset(),
        frozenset({"hydra_restore_singletons", "hydra_sweep_runner", "hydra_task_runner"}),
    ),
    "faker": (frozenset(), frozenset({"faker"})),
    "rerunfailures": (frozenset({"flaky"}), frozenset()),
    "benchmark": (frozenset({"benchmark"}), frozenset({"benchmark", "benchmark_weave"})),
    "repeat": (frozenset({"repeat"}), frozenset()),
    "pytest_order": (frozenset({"order"}), frozenset({"fail_after_cannot_order"})),
    "socket": (
        frozenset({"disable_socket", "enable_socket", "allow_hosts"}),
        frozenset({"socket_disabled", "socket_enabled"}),
    ),
    "time_machine": (frozenset({"time_machine"}), frozenset({"time_machine"})),
    # One thread and one iteration unless a flag or one of these marks says otherwise;
    # `thread_unsafe` and `parallel_threads_limit` can only lower the count.
    "run-parallel": (
        frozenset({"parallel_threads", "force_parallel_threads", "iterations"}),
        frozenset(
            {
                "iteration_index",
                "num_iterations",
                "num_parallel_threads",
                "thread_comp",
                "thread_index",
            }
        ),
    ),
}

#: Plugin fixtures a plugin acts on **by name**, defined by the user or not: anyio's hooks key
#: on ``"anyio_backend" in fixturenames``, so a conftest's own ``anyio_backend`` is still anyio's.
_NAME_KEYED_FIXTURES: Final = frozenset({"anyio_backend"})


def plugin_marker_lines(name: str, distribution: str = "") -> tuple[str, ...]:
    """The ``markers`` lines plugin *name* registers, for the installed *distribution*."""
    if name == "syrupy" and distribution.partition("-")[2].split(".")[0] in tuple("0123456"):
        return ()  # syrupy < 7 registers no marker
    return _PLUGIN_MARKER_LINES.get(name, ())


#: The ``dest`` of each of pytest's core options (:data:`_PYTEST_CORE_FLAGS`).
_PYTEST_CORE_DESTS: Final = frozenset(
    {
        "file_or_dir",  # the positional arguments: no group's option, but on `config.option`
        "quiet",  # `-q` counts into `verbose`; argparse still sets `quiet`
        "assertmode",
        "basetemp",
        "cacheclear",
        "cacheshow",
        "capture",
        "code_highlight",
        "collect_in_virtualenv",
        "collectonly",
        "color",
        "confcutdir",
        "continue_on_collection_errors",
        "debug",
        "deselect",
        "disable_plugin_autoload",
        "disable_warnings",
        "doctest_continue_on_failure",
        "doctest_ignore_import_errors",
        "doctestglob",
        "doctestmodules",
        "doctestreport",
        "durations",
        "durations_min",
        "failedfirst",
        "fold_skipped",
        "force_short_summary",
        "fulltrace",
        "help",
        "ignore",
        "ignore_glob",
        "importmode",
        "inifilename",
        "junitprefix",
        "keepduplicates",
        "keyword",
        "last_failed_no_failures",
        "lf",
        "log_auto_indent",
        "log_cli_date_format",
        "log_cli_format",
        "log_cli_level",
        "log_date_format",
        "log_file",
        "log_file_date_format",
        "log_file_format",
        "log_file_level",
        "log_file_mode",
        "log_format",
        "log_level",
        "logger_disable",
        "markers",
        "markexpr",
        "maxfail",
        "newfirst",
        "no_header",
        "no_summary",
        "noconftest",
        "override_ini",
        "pastebin",
        "plugins",
        "pyargs",
        "pythonwarnings",
        "reportchars",
        "rootdir",
        "runxfail",
        "setuponly",
        "setupplan",
        "setupshow",
        "show_fixtures_per_test",
        "showcapture",
        "showfixtures",
        "showlocals",
        "stepwise",
        "stepwise_reset",
        "stepwise_skip",
        "strict",
        "strict_config",
        "strict_markers",
        "tbstyle",
        "trace",
        "traceconfig",
        "usepdb",
        "usepdb_cls",
        "verbose",
        "version",
        "xfail_tb",
        "xmlpath",
    }
)

#: Markers pytest knows without an ini declaration.
_BUILTIN_MARKS: Final = frozenset(
    {
        "skip",
        "skipif",
        "xfail",
        "parametrize",
        "usefixtures",
        "filterwarnings",
        "tryfirst",
        "trylast",
    }
)

#: What ``pytest.mark.x`` is, by class name: pytest's ``MarkDecorator``, and rustest's own
#: stand-ins for it (its ``pytest.mark.skip`` / ``xfail`` / ... is a ``BareOrFactoryMark``).
_DECORATOR_CLASSES: Final = frozenset({"MarkDecorator", "BareOrFactoryMark"})

#: ``parser.addoption`` keywords that are argparse's and understood; anything else hands off.
_OPTION_KEYS: Final = frozenset(
    {"action", "dest", "default", "type", "help", "metavar", "choices", "nargs", "const"}
)

_INI_TYPES: Final = frozenset(
    {None, "string", "paths", "pathlist", "args", "linelist", "bool", "int", "float"}
)

#: argparse's default for a dest whose ``add_argument`` gave none, by ``action``.
_ACTION_DEFAULTS: Final[dict[str, object]] = {
    "store": None,
    "store_true": False,
    "store_false": True,
    "store_const": None,
    "append": None,
    "append_const": None,
    "count": None,
}

_TRUE: Final = frozenset({"y", "yes", "t", "true", "on", "1"})
_FALSE: Final = frozenset({"n", "no", "f", "false", "off", "0"})

_getattribute: Final = object.__getattribute__


# --------------------------------------------------------------------------------------
# shared state and the strict base
# --------------------------------------------------------------------------------------


@dataclass
class _Option:
    names: tuple[str, ...]
    dest: str
    value: object  # `_MISSING` for an option declared late with no default
    attrs: Mapping[str, Any] = field(default_factory=dict[str, Any])  # `addoption`'s keywords
    initial: bool = True  # declared before argparse ran: the command line may set it


@dataclass
class _State:
    """Everything the shim objects share for one runner."""

    rootpath: Path
    ini: Mapping[str, object]
    builtin: Mapping[str, object]
    invocation_dir: Path | None = None
    reserved: frozenset[str] = _PYTEST_CORE_FLAGS  # option strings pytest and its plugins own
    #: The dests pytest and the loaded plugins own; ``None`` when a loaded plugin's are unknown.
    taken_dests: frozenset[str] | None = _PYTEST_CORE_DESTS
    where: str = ""  # "<label>::<hook>" of the call in progress, or the last one
    active: bool = False  # a hook is running: the shims are valid only now
    violations: list[str] = field(default_factory=list[str])
    late: list[str] = field(default_factory=list[str])  # uses of a shim after its hook returned
    plugin_marks: dict[str, str] = field(default_factory=dict[str, str])  # mark -> its plugin
    markers: list[str] = field(default_factory=list[str])
    options: dict[str, _Option] = field(default_factory=dict[str, _Option])  # by dest
    opt2dest: dict[str, str] = field(default_factory=dict[str, str])
    ini_decl: dict[str, tuple[str | None, object]] = field(
        default_factory=dict[str, tuple[str | None, object]]
    )
    user: dict[str, object] = field(default_factory=dict[str, object])
    deselected: list[object] = field(default_factory=list[object])
    marks: list[MarkAdded] = field(default_factory=list[MarkAdded])
    added: dict[str, list[MarkAdded]] = field(default_factory=dict[str, list[MarkAdded]])
    duplicates: set[str] = field(default_factory=set[str])  # node ids the stage's list repeats
    markers_unknown: bool = False  # the plugins' `markers` lines cannot be ordered
    after_argparse: bool = False  # options declared now were declared after argparse ran
    phase: int = 0  # bumped per registration / configure / sessionstart / modifyitems stage
    born: list[weakref.ref[_Shim]] = field(default_factory=list[weakref.ref["_Shim"]])
    #: ``config.pluginmanager.register``, wired by :class:`HookRunner`.
    register_object: Callable[[object, str | None], str] | None = None
    #: A hook asked whether this process is an xdist worker (``config.workerinput``, by
    #: ``hasattr``, ``getattr`` or attribute access): what it registers may differ between the
    #: workers and a controller, so the session needs one, or a single process.
    reads_workerinput: bool = False
    #: pytest 9's TOML mode: its values are typed and checked against each declaration.
    ini_toml: bool = False
    #: ``config.stash``: one per session, as pytest's.
    stash: Stash = field(default_factory=Stash)

    def violate(self, what: str) -> NoReturn:
        """Record a use the shim does not support and raise.  Outside a hook call it is a stale
        use: too late to hand off, so it is listed apart and raised inside whatever used it."""
        if not self.active:
            reason = (
                f"{self.where} {what} after the hook returned: the objects a hook receives are "
                "valid only while it runs, which rustest's hook runtime requires"
            )
            self.late.append(reason)
            raise HookUnsupported(reason)
        reason = f"{self.where} {what}, which rustest's hook runtime does not support"
        self.violations.append(reason)
        raise HookUnsupported(reason)

    def registered_marks(self) -> set[str]:
        names = set(_BUILTIN_MARKS)
        for line in self.markers:
            names.add(line.split(":", 1)[0].split("(", 1)[0].strip())
        return names


class _Shim:
    """Base of every object a hook can reach: unknown attributes record and raise."""

    __slots__ = ("__weakref__", "_path", "_phase", "_st")
    _st: _State
    _path: str
    _phase: int

    def __init__(self, st: _State, path: str, *, persistent: bool = False) -> None:
        super().__init__()
        object.__setattr__(self, "_st", st)
        object.__setattr__(self, "_path", path)
        # a persistent shim (config, session) is the same object for every hook; the rest are
        # valid for the phase that made them
        object.__setattr__(self, "_phase", -1 if persistent else st.phase)
        if st.active:
            st.born.append(weakref.ref(self))

    @override
    def __getattribute__(self, name: str) -> object:
        if name == "_st" or name == "_path" or name == "_phase":
            return _getattribute(self, name)
        st = cast(_State, _getattribute(self, "_st"))
        if not st.active or name == "__dict__":
            st.violate(f"uses {_getattribute(self, '_path')}.{name}")
        phase = cast(int, _getattribute(self, "_phase"))
        if phase != -1 and phase != st.phase:
            st.violate(f"uses {_getattribute(self, '_path')}.{name} from an earlier hook")
        return _getattribute(self, name)

    def __getattr__(self, name: str) -> object:
        if name in ("_st", "_path", "_phase"):  # a shim built without __init__ (copy.copy)
            raise AttributeError(name)
        self._st.violate(f"uses {self._path}.{name}")

    @override
    def __setattr__(self, name: str, value: object) -> None:
        self._st.violate(f"sets {self._path}.{name}")

    @override
    def __delattr__(self, name: str) -> None:
        self._st.violate(f"deletes {self._path}.{name}")

    # Implicit special-method lookups bypass `__getattr__`, and the `TypeError` Python would
    # raise instead is an `Exception` a hook may swallow.
    def __iter__(self) -> NoReturn:
        self._st.violate(f"iterates {self._path}")

    def __getitem__(self, key: object) -> NoReturn:
        self._st.violate(f"subscripts {self._path}")

    def __contains__(self, key: object) -> bool:
        self._st.violate(f"tests membership in {self._path}")

    def __call__(self, *args: object, **kwargs: object) -> NoReturn:
        self._st.violate(f"calls {self._path}")


# --------------------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------------------


def _dest_of(names: Sequence[str], attrs: Mapping[str, Any]) -> str:
    """argparse's rule, which pytest inherits: ``dest=``, else the first long option, else the
    first short one, with dashes turned into underscores."""
    if "dest" in attrs:
        return str(attrs["dest"])
    long_names = [n for n in names if n.startswith("--")]
    return (long_names or list(names))[0].lstrip("-").replace("-", "_")


def _bad_option_name(name: object) -> str | None:
    """Why pytest's ``Argument`` / ``OptionGroup.addoption`` would reject this name, if it would."""
    if not isinstance(name, str) or len(name) < 2:
        return "a name that is not a long or short option"
    if len(name) == 2:
        if name[0] != "-" or name[1] == "-":
            return f"the invalid short option {name!r}"
        if name[1].islower():
            return f"the lowercase short option {name!r}, which pytest reserves"
    elif name[:2] != "--" or name[2] == "-":
        return f"the invalid long option {name!r}"
    return None


def _declare(st: _State, names: Sequence[str], attrs: Mapping[str, Any]) -> None:
    """``parser.addoption``: validate as pytest does, record the option and its default value."""
    if not names:
        st.violate("declares an option with no name")
    for name in names:
        problem = _bad_option_name(name)
        if bool(problem):
            st.violate(f"declares {problem}")
        if name in st.opt2dest or name in st.builtin or name in st.reserved:
            st.violate(f"declares {name}, which is already an option")
    unknown = sorted(set(attrs) - _OPTION_KEYS)
    if unknown:
        st.violate(f"declares an option with {unknown[0]}=")
    if isinstance(attrs.get("type"), str):
        st.violate(f"declares {names[0]} with a string type")
    action = attrs.get("action", "store")
    if action not in _ACTION_DEFAULTS:
        st.violate(f"declares an option with action={action!r}")
    dest = _dest_of(names, attrs)
    if dest in st.options or dest in st.builtin or dest in _PYTEST_CORE_DESTS:
        st.violate(f"declares {names[0]} with dest {dest!r}, which another option already has")
    if "default" in attrs:
        value: object = attrs["default"]
        kind = attrs.get("type")
        if isinstance(value, str) and kind is not None:
            # argparse runs a string default through `type`, as if it came from the command line
            if kind not in (int, float, str):
                st.violate(f"declares {names[0]} with a custom type and a string default")
            value = kind(value)
    elif st.after_argparse:
        value = _MISSING
    else:
        value = _ACTION_DEFAULTS[action]
    st.options[dest] = _Option(tuple(names), dest, value, dict(attrs), not st.after_argparse)
    for name in names:
        st.opt2dest[name] = dest


class _Group(_Shim):
    __slots__ = ()

    def addoption(self, *names: str, **attrs: Any) -> None:
        _declare(self._st, names, attrs)


class _Parser(_Shim):
    """``parser``: the three calls conftests make."""

    __slots__ = ()

    def addoption(self, *names: str, **attrs: Any) -> None:
        _declare(self._st, names, attrs)

    def getgroup(self, name: str, description: str = "", after: str | None = None) -> _Group:
        return _Group(self._st, "parser.getgroup()")

    def addini(
        self, name: str, help: str, type: str | None = None, default: object = _NOTSET
    ) -> None:
        if type not in _INI_TYPES:
            self._st.violate(f"declares the ini option {name} with type {type!r}")
        if default is _NOTSET:
            default = _ini_default(type)
        self._st.ini_decl[name] = (type, default)


def _ini_default(kind: str | None) -> object:
    """`_pytest/config/argparsing.py::get_ini_default_for_type`."""
    if kind in ("paths", "pathlist", "args", "linelist"):
        return []
    return {"bool": False, "int": 0, "float": 0.0}.get(kind or "", "")


def _coerce_ini(st: _State, name: str, kind: str | None, value: object) -> object:
    """The conversions of `_pytest/config/__init__.py::Config._getini` for the supported types."""
    if kind == "args":
        return shlex.split(value) if isinstance(value, str) else value
    if kind == "linelist":
        if isinstance(value, str):
            return [t for t in (line.strip() for line in value.split("\n")) if t]
        return value
    if kind == "bool":
        word = str(value).strip().lower()
        if word in _TRUE:
            return True
        if word in _FALSE:
            return False
        raise ValueError(f"invalid truth value {word!r}")
    if kind in ("string", None):
        return value
    if kind in ("int", "float"):
        if not isinstance(value, str):
            raise TypeError(f"Expected a {kind} string for option {name}, but got: {value!r}")
        return int(value) if kind == "int" else float(value)
    st.violate(f"declares the ini option {name} with type {kind!r}")


# --------------------------------------------------------------------------------------
# config and session
# --------------------------------------------------------------------------------------


class _Options(_Shim):
    """``config.option``: declared options only."""

    __slots__ = ()

    @override
    def __getattr__(self, name: str) -> object:
        st = self._st
        option = st.options.get(name)
        if option is not None and option.value is not _MISSING:
            return option.value
        if option is None and name in st.builtin:
            return st.builtin[name]
        if option is None and _undeclared(st, name):
            # argparse's `Namespace`: `getattr(config.option, name, default)` probes for a plugin
            raise AttributeError(f"'Namespace' object has no attribute {name!r}")
        st.violate(f"reads config.option.{name}")


def _undeclared(st: _State, dest: str) -> bool:
    """No option in pytest's namespace has *dest*: not pytest's, not a loaded plugin's.  The
    caller has checked the conftests' own options and ``builtin``."""
    return st.taken_dests is not None and dest not in st.taken_dests


class _HookProxy(_Shim):
    """``config.hook``: only ``pytest_deselected``, which is how a hook reports a removal."""

    __slots__ = ()

    def pytest_deselected(self, items: Iterable[object]) -> None:
        for item in items:
            if not issubclass(type(item), _Item):
                self._st.violate(
                    "calls config.hook.pytest_deselected with something that is not an item"
                )
            self._st.deselected.append(item)


class _PluginManager(_Shim):
    """``config.pluginmanager``: ``register`` -- a plugin object whose hooks join the chains
    (:meth:`HookRunner.register_object`)."""

    __slots__ = ()

    def register(self, plugin: object, name: str | None = None) -> str:
        callback = self._st.register_object
        if callback is None:
            self._st.violate("calls config.pluginmanager.register")
        return callback(plugin, name)


class _InvocationParams(_Shim):
    """``config.invocation_params``: its ``dir``."""

    __slots__ = ("dir",)
    dir: Path

    def __init__(self, st: _State, directory: Path) -> None:
        super().__init__(st, "config.invocation_params", persistent=True)
        object.__setattr__(self, "dir", directory)


class _Config(_Shim):
    """``config``."""

    __slots__ = ("hook", "invocation", "option", "pluginmanager")
    hook: _HookProxy
    invocation: _InvocationParams | None
    option: _Options
    pluginmanager: _PluginManager

    def __init__(self, st: _State) -> None:
        super().__init__(st, "config", persistent=True)
        object.__setattr__(self, "option", _Options(st, "config.option", persistent=True))
        object.__setattr__(self, "hook", _HookProxy(st, "config.hook", persistent=True))
        object.__setattr__(
            self, "pluginmanager", _PluginManager(st, "config.pluginmanager", persistent=True)
        )
        object.__setattr__(
            self,
            "invocation",
            None if st.invocation_dir is None else _InvocationParams(st, st.invocation_dir),
        )

    @property
    def rootpath(self) -> Path:
        return self._st.rootpath

    @property
    def invocation_params(self) -> _InvocationParams:
        if self.invocation is None:
            self._st.violate("uses config.invocation_params")
        return self.invocation

    def getoption(self, name: str, default: object = _NOTSET, skip: bool = False) -> object:
        st = self._st
        dest = st.opt2dest.get(name, name)
        option = st.options.get(dest)
        if option is not None and option.value is not _MISSING:
            value = option.value
        elif option is None and dest in st.builtin:
            value = st.builtin[dest]
        elif option is None and name in st.builtin:
            value = st.builtin[name]
        elif (
            option is None
            and default is not _NOTSET
            and name not in st.reserved
            and _undeclared(st, dest)
        ):
            # Nobody declared it, not pytest nor a plugin: pytest answers with the default
            # (`Config.getoption`'s `except AttributeError` arm).
            return default
        else:
            st.violate(f"asks config.getoption({name!r}) for an option with no declared value")
        if value is None and skip:
            st.violate(f"calls config.getoption({name!r}, skip=True) on an unset option")
        return value

    def getini(self, name: str) -> object:
        st = self._st
        if name == "markers":
            if st.markers_unknown:
                st.violate(
                    "reads config.getini('markers') with a plugin loaded whose lines are not known"
                )
            return st.markers
        if name not in st.ini_decl:
            st.violate(f"asks config.getini({name!r}) for an ini key no conftest declared")
        kind, default = st.ini_decl[name]
        if name not in st.ini:
            return default
        if st.ini_toml:
            # ponytail: pytest 9 checks a TOML-mode value's type against the declaration;
            # until the shim does, a conftest key read from one is pytest's to answer.
            st.violate(f"asks config.getini({name!r}) of a pytest 9 native TOML config")
        return _coerce_ini(st, name, kind, st.ini[name])

    @property
    def stash(self) -> Stash:
        return self._st.stash

    _store = stash  # pytest's older private spelling, which suites still use (black)

    @property
    def inicfg(self) -> dict[str, object]:
        """The config file's raw values, as pytest 8 holds them (a copy: writes do not land)."""
        if self._st.ini_toml:
            # ponytail: pytest 9's native TOML wraps each value in a `ConfigValue`.
            self._st.violate("reads config.inicfg of a pytest 9 native TOML config")
        return dict(self._st.ini)

    def addinivalue_line(self, name: str, line: str) -> None:
        if name != "markers":
            self._st.violate(f"calls config.addinivalue_line({name!r}, ...)")
        self._st.markers.append(line)

    @override
    def __getattr__(self, name: str) -> object:
        if name == "_st" or name == "_path":
            raise AttributeError(name)
        st = self._st
        if name in st.user:
            return st.user[name]
        worker = os.environ.get("PYTEST_XDIST_WORKER")
        if name in _ABSENT_CONFIG_ATTRS:
            st.reads_workerinput = True
        if name == "workerinput" and worker is not None:
            # A pool of two or more is xdist's: its three keys, anything else is pytest's.
            return _WorkerInput(
                st,
                workerid=worker,
                workercount=int(os.environ.get("PYTEST_XDIST_WORKER_COUNT", "1")),
                testrunuid=os.environ.get("PYTEST_XDIST_TESTRUNUID", ""),
            )
        if name in _ABSENT_CONFIG_ATTRS and not (worker is not None and name == "workeroutput"):
            raise AttributeError(name)
        st.violate(f"uses config.{name}")

    @override
    def __setattr__(self, name: str, value: object) -> None:
        if name.startswith("_") or name in _RESERVED_CONFIG:
            self._st.violate(f"sets config.{name}")
        self._st.user[name] = value


class _WorkerInput(dict[str, object]):
    """``config.workerinput`` in a pool of two or more: xdist's ``workerid``, ``workercount``
    and ``testrunuid``; any other key is a violation."""

    def __init__(self, st: _State, **values: object) -> None:
        super().__init__(values)
        self._st = st

    def __missing__(self, key: str) -> NoReturn:
        self._st.violate(f"reads config.workerinput[{key!r}]")


class _Session(_Shim):
    """``session``: its ``config``, and at the session's end the facts pytest's ``Session``
    carries then -- ``exitstatus`` (writable: a ``pytest_sessionfinish`` that sets it changes the
    run's exit code), ``testsfailed``, ``testscollected``, ``shouldfail``, ``shouldstop``."""

    __slots__ = ("_facts", "_override", "config")
    config: _Config
    _facts: dict[str, object]
    _override: object

    def __init__(self, st: _State, config: _Config) -> None:
        super().__init__(st, "session", persistent=True)
        object.__setattr__(self, "config", config)
        object.__setattr__(self, "_facts", {})
        object.__setattr__(self, "_override", _MISSING)

    @override
    def __getattr__(self, name: str) -> object:
        facts = cast("dict[str, object]", _getattribute(self, "_facts"))
        if name in facts:
            return facts[name]
        return super().__getattr__(name)

    @override
    def __setattr__(self, name: str, value: object) -> None:
        facts = cast("dict[str, object]", _getattribute(self, "_facts"))
        if name == "exitstatus" and "exitstatus" in facts:
            facts["exitstatus"] = value
            object.__setattr__(self, "_override", value)
            return
        super().__setattr__(name, value)


class _TerminalReporter(_Shim):
    """``terminalreporter`` in ``pytest_terminal_summary``: ``section``, ``write_line``,
    ``write_sep`` and ``line``, recorded for the run's renderer to print where pytest prints a
    plugin's summary (after the failures, before the short test summary).  Nothing else."""

    __slots__ = ("_ops",)
    _ops: list[list[object]]

    def __init__(self, st: _State) -> None:
        super().__init__(st, "terminalreporter")
        object.__setattr__(self, "_ops", [])

    def section(self, title: str, sep: str = "=", **markup: object) -> None:
        _getattribute(self, "_ops").append(["sep", str(sep), str(title)])

    def write_sep(
        self, sep: str, title: str | None = None, fullwidth: int | None = None, **markup: object
    ) -> None:
        _getattribute(self, "_ops").append(["sep", str(sep), None if title is None else str(title)])

    def write_line(self, line: str | bytes, **markup: object) -> None:
        text = line.decode(errors="replace") if isinstance(line, bytes) else str(line)
        _getattribute(self, "_ops").append(["line", text])

    def line(self, msg: str = "", **markup: object) -> None:
        _getattribute(self, "_ops").append(["line", str(msg)])


# --------------------------------------------------------------------------------------
# items
# --------------------------------------------------------------------------------------


class _Keywords(_Shim):
    """``item.keywords``: ``"slow" in item.keywords``, and nothing else."""

    __slots__ = ("_rs_names",)
    _rs_names: set[str]

    def __init__(self, st: _State, names: set[str]) -> None:
        super().__init__(st, "item.keywords")
        object.__setattr__(self, "_rs_names", names)

    @override
    def __contains__(self, key: object) -> bool:
        st = self._st
        phase = cast(int, _getattribute(self, "_phase"))
        if not st.active or (phase != -1 and phase != st.phase):
            st.violate("tests membership in item.keywords")
        return key in self._rs_names

    def __bool__(self) -> bool:
        return True

    def __len__(self) -> NoReturn:
        self._st.violate("takes the length of item.keywords")


class _Kwargs(Mapping[str, Any]):
    """A mark's ``kwargs``: readable like a dict, and a write violates (a write to pytest's
    persists, and nothing here would carry it to the worker)."""

    __slots__ = ("_data", "_st")

    def __init__(self, st: _State, data: Mapping[str, Any]) -> None:
        super().__init__()
        self._st = st
        self._data = dict(data)

    @override
    def __getitem__(self, key: str) -> Any:
        value = self._data[key]
        if isinstance(value, _Opaque):
            self._st.violate(f"reads a mark's {key}= that cannot be sent between processes exactly")
        return value

    @override
    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    @override
    def __len__(self) -> int:
        return len(self._data)

    @override
    def __repr__(self) -> str:
        return repr(self._data)

    def _write(self, *args: object, **kwargs: object) -> NoReturn:
        self._st.violate("modifies the kwargs of a mark")

    __setitem__ = __delitem__ = __ior__ = _write
    update = pop = popitem = clear = setdefault = _write


class _ParametrizeView:
    """The ``parametrize`` mark, which the collector consumes and the record leaves out: its
    name is readable (``{m.name for m in item.iter_markers()}``), anything else violates."""

    __slots__ = ("_st",)
    name: Final = "parametrize"

    def __init__(self, st: _State) -> None:
        super().__init__()
        self._st = st

    def __getattr__(self, name: str) -> object:
        self._st.violate(f"reads the .{name} of a parametrized test's parametrize mark")


class _MarkView:
    """What ``get_closest_marker`` / ``iter_markers`` return: pytest's ``Mark``, read-only."""

    __slots__ = ("_args", "kwargs", "name")

    def __init__(self, st: _State, mark: Mark) -> None:
        super().__init__()
        object.__setattr__(self, "name", mark.name)
        object.__setattr__(self, "_args", tuple(mark.args))
        object.__setattr__(self, "kwargs", _Kwargs(st, mark.kwargs))

    @property
    def args(self) -> tuple[object, ...]:
        args = cast("tuple[object, ...]", _getattribute(self, "_args"))
        if any(isinstance(arg, _Opaque) for arg in args):
            self.kwargs._st.violate(
                f"reads the arguments of a {self.name!r} mark that cannot be sent between processes exactly"
            )
        return args

    def __getattr__(self, name: str) -> object:
        self.kwargs._st.violate(f"uses a mark's .{name}")

    @override
    def __setattr__(self, name: str, value: object) -> None:
        self.kwargs._st.violate(f"sets a mark's .{name}")

    @override
    def __delattr__(self, name: str) -> None:
        self.kwargs._st.violate(f"deletes a mark's .{name}")

    @override
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _MarkView):
            return NotImplemented
        if (self.name, dict(self.kwargs)) != (other.name, dict(other.kwargs)):
            return False
        return self.args == other.args  # an opaque argument decides it only here

    __hash__ = None

    @override
    def __repr__(self) -> str:
        args = _getattribute(self, "_args")  # an opaque argument's repr is the original's
        return f"Mark(name={self.name!r}, args={args!r}, kwargs={dict(self.kwargs)!r})"


def _strict_markers(st: _State) -> bool:
    """Whether an unknown ``pytest.mark.x`` is an error in pytest here (``--strict-markers``, or
    a ``filterwarnings`` line that turns ``PytestUnknownMarkWarning`` into one)."""
    from .compat import pytest as compat

    # The command line's flag, or the engine's answer from `init` (which reads the inis the
    # way the installed pytest does): never the inis read again here by other rules.
    if st.builtin.get("strict_markers") or compat._strict_markers:
        return True
    lines = st.ini.get("filterwarnings", [])
    if isinstance(lines, str):
        lines = lines.splitlines()
    return any(str(line).strip().startswith("error") for line in cast("Iterable[object]", lines))


def _mark_of(st: _State, marker: object) -> Mark:
    """The ``Mark`` ``Node.add_marker`` would store, or a violation where pytest raises or warns:
    a string must be a registered marker (an unregistered one warns, or fails under
    ``--strict-markers``), and anything but a string or a ``MarkDecorator`` is a ``ValueError``
    (a ``Mark`` read from another item included)."""
    if isinstance(marker, str):
        if marker not in st.registered_marks():
            st.violate(f"passes item.add_marker the unregistered marker {marker!r}")
        return Mark(marker)
    if any(cls.__name__ in _DECORATOR_CLASSES for cls in type(marker).__mro__):
        name = cast(Any, marker).name
        if isinstance(name, str) and _strict_markers(st) and name not in st.registered_marks():
            st.violate(
                f"passes item.add_marker the unregistered marker {name!r} under strict markers"
            )
        args = cast(Any, marker).args
        kwargs = cast(Any, marker).kwargs
        if isinstance(name, str) and isinstance(args, tuple) and isinstance(kwargs, Mapping):
            return Mark(
                name, cast("tuple[Any, ...]", args), dict(cast("Mapping[str, Any]", kwargs))
            )
    st.violate("passes item.add_marker something that is not a string or a mark decorator")


def _with_mark(
    st: _State, markers: list[Mark], own: int | None, mark: Mark, append: bool
) -> int | None:
    """Place ``mark`` as ``Node.add_marker`` does (``own_markers.append`` / ``insert(0, ...)``,
    both ahead of every enclosing node's marks); returns the new own-marker count."""
    if not append:
        markers.insert(0, mark)
        return None if own is None else own + 1
    if own is None:
        if markers:
            st.violate("calls item.add_marker with no own_marker_count to place the mark by")
        markers.append(mark)
        return None
    markers.insert(own, mark)
    return own + 1


class _Item(_Shim):
    """One collected test, as far as a hook may look at it.  Never instantiated directly: see
    :func:`_item_class`."""

    __slots__ = (
        "_rs_names",
        "_rs_own",
        "_rs_marks",
        "_rs_param",
        "_rs_views",
        "config",
        "keywords",
        "name",
        "nodeid",
        "path",
    )
    _rs_names: set[str]
    _rs_own: int | None
    _rs_param: bool
    _rs_marks: list[Mark]
    _rs_views: list[_MarkView]
    config: _Config
    keywords: _Keywords
    name: str
    nodeid: str
    path: Path

    def iter_markers(self, name: str | None = None) -> Iterator[_MarkView | _ParametrizeView]:
        for view in list(self._rs_views):
            if name is None or view.name == name:
                yield view
        if self._rs_param and (name is None or name == "parametrize"):
            # ponytail: one view, last, whatever the number and position of the test's
            # parametrize marks; a hook that counts marks or indexes them sees pytest differ.
            # Carry the marks in the record if one turns up.
            yield _ParametrizeView(self._st)

    def get_closest_marker(self, name: str, default: object = None) -> object:
        return next(self.iter_markers(name), default)

    def add_marker(self, marker: object, append: bool = True) -> None:
        st = self._st
        if self.nodeid in st.duplicates:  # the worker keeps one plan per node id
            st.violate(f"adds a mark to {self.nodeid}, which the item list holds more than once")
        mark = _mark_of(st, marker)
        if (plugin := st.plugin_marks.get(mark.name)) is not None:
            # pytest-timeout reads it when the test runs, anyio expands the test in
            # `pytest_collection_finish`: both after this hook, both pytest's to honour.
            st.violate(f"adds the {mark.name!r} mark, which the pytest plugin {plugin} acts on")
        index = (
            0 if not append else (self._rs_own if self._rs_own is not None else len(self._rs_marks))
        )
        own = _with_mark(st, self._rs_marks, self._rs_own, mark, append)
        object.__setattr__(self, "_rs_own", own)
        self._rs_views.insert(index, _MarkView(st, mark))
        self._rs_names.add(mark.name)
        st.marks.append(MarkAdded(self.nodeid, mark, append))

    @override
    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.name}>"


@functools.cache
def _item_class(kind: str) -> type[_Item]:
    """A real instance of the classes ``pytest.Function`` / ``pytest.Item`` / ``pytest.Node``
    resolve to under rustest (``isinstance`` never reaches ``__getattr__``, so a look-alike would
    answer False silently), named as pytest names it (``type(item).__name__``)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # `_pytest_stub` warns that it is private API
        from rustest._pytest_stub import nodes
        from rustest.compat import pytest as compat
    names = (
        ("Function", "Item", "Node")
        if kind == "function"
        else ("TestCaseFunction", "Function", "Item", "Node")
    )
    bases = (_Item, *(cast(type, getattr(compat, n)) for n in names), nodes.Item)
    return cast("type[_Item]", cast("object", type(names[0], bases, {"__module__": __name__})))


def _new_item(st: _State, config: _Config, record: ItemRecord) -> _Item:
    item = _item_class(record.kind)(st, "item")
    names = {
        "",
        record.rootdir_name,
        *record.dir_names,
        record.module_name,
        *record.class_names,
        record.name,
        *record.function_attrs,
        *(mark.name for mark in record.markers),
    }
    if record.param_id is not None:
        names.add(record.param_id)
    if record.parametrized:  # the `parametrize` mark the record leaves out
        names.add("parametrize")
    markers = list(record.markers)
    for slot, value in (
        ("nodeid", record.nodeid),
        ("name", record.name),
        ("path", Path(record.path)),
        ("config", config),
        ("keywords", _Keywords(st, names)),
        ("_rs_names", names),
        ("_rs_own", record.own_marker_count),
        ("_rs_marks", markers),
        ("_rs_param", record.parametrized),
        ("_rs_views", [_MarkView(st, mark) for mark in markers]),
    ):
        object.__setattr__(item, slot, value)
    return item


# --------------------------------------------------------------------------------------
# the runner
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Impl:
    label: str
    hook: str
    func: Callable[..., object]
    argnames: tuple[str, ...]
    tryfirst: bool
    trylast: bool
    initial: bool = True  # registered before `pytest_sessionstart` (so before FixtureManager)
    wrapper: bool = False  # `wrapper=True`: a generator that yields once
    hookwrapper: bool = False  # `hookwrapper=True`: yields once and receives a `_HookResult`
    builtin: bool = False  # pytest's own implementation, run by the worker (never a user's)


@dataclass
class _Plugin:
    label: str
    impls: dict[str, _Impl]
    #: A conftest's directory (``os.path.normcase``d): its hooks reach only the nodes under it,
    #: as pytest's per-node ``ihook`` does.  ``None``: a plugin, global.
    scope: str | None = None


def _impl_options(value: object) -> dict[str, object]:
    """The ``pytest_impl`` dict ``pytest.hookimpl`` left on a function, or ``{}``."""
    try:
        options = getattr(value, "pytest_impl", None) if callable(value) else None
    except Exception:  # noqa: BLE001 - a module-level object with a hostile __getattr__
        return {}
    return dict(options) if isinstance(options, dict) else {}


def _pluggy_argnames(func: Callable[..., object]) -> tuple[str, ...]:
    """pluggy's ``varnames``: the positional parameters *without* defaults; ``*args``,
    ``**kwargs`` and keyword-only parameters are not offered an argument at all."""
    positional = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    return tuple(
        p.name
        for p in inspect.signature(func).parameters.values()
        if p.kind in positional and p.default is p.empty
    )


def _insert(chain: list[_Impl], impl: _Impl) -> None:
    """pluggy's ``HookCaller._add_hookimpl`` without wrappers; the chain is called reversed."""
    if impl.trylast:
        chain.insert(0, impl)
    elif impl.tryfirst:
        chain.append(impl)
    else:
        i = len(chain) - 1
        while i >= 0 and chain[i].tryfirst:
            i -= 1
        chain.insert(i + 1, impl)


def builtin_impl(
    hook: str,
    func: Callable[..., object],
    *,
    tryfirst: bool = False,
    trylast: bool = False,
    wrapper: bool = False,
) -> _Impl:
    """One of pytest's own implementations of an execution hook, for :meth:`HookRunner.run_hook`."""
    return _Impl(
        "pytest", hook, func, _pluggy_argnames(func), tryfirst, trylast, True, wrapper, False, True
    )


#: Resumes an old-style hookwrapper's adapter, which enters the user's code itself.
_BUILTIN_STEP: Final = _Impl("pytest", "", lambda: None, (), False, False, True, False, False, True)


def _canonical_name(plugin: object) -> str:
    """pluggy's ``get_canonical_name``."""
    return str(getattr(plugin, "__name__", None) or id(plugin))


#: `_pytest/terminal.py::TerminalReporter.pytest_sessionfinish`: the statuses after which the
#: terminal summary -- and so ``pytest_terminal_summary`` -- runs.
_SUMMARY_EXIT_CODES: Final = frozenset({0, 1, 2, 4, 5})


@dataclass
class SessionEnd:
    """What :meth:`HookRunner.run_session_end` produced: ``pytest_terminal_summary``'s recorded
    output, the exit status a hook set (``session.exitstatus``, or a ``pytest.exit`` return
    code), and whether a ``pytest.exit`` ended it (pytest then prints no summary line)."""

    summary: list[list[object]] = field(default_factory=list[list[object]])
    exitstatus: int | None = None
    aborted: bool = False


class _HookResult:
    """pluggy's ``Result``: what an old-style ``hookwrapper`` receives from its ``yield``."""

    __slots__ = ("_exception", "_result")

    def __init__(self, result: object, exception: BaseException | None) -> None:
        super().__init__()
        self._result = result
        self._exception = exception

    @property
    def exception(self) -> BaseException | None:
        return self._exception

    def force_result(self, result: object) -> None:
        self._result = result
        self._exception = None

    def force_exception(self, exception: BaseException) -> None:
        self._result = None
        self._exception = exception

    def get_result(self) -> object:
        exc = self._exception
        if exc is None:
            return self._result
        raise exc.with_traceback(exc.__traceback__)


class PluggyTeardownRaisedWarning(UserWarning):
    """pluggy's warning for an old-style hookwrapper raising after its ``yield``."""


PluggyTeardownRaisedWarning.__module__ = "pluggy._warnings"


def _warn_teardown_exception(impl: _Impl, exc: BaseException) -> None:
    """`pluggy/_callers.py::_warn_teardown_exception`, with its message."""
    message = (
        "A plugin raised an exception during an old-style hookwrapper teardown.\n"
        + f"Plugin: {impl.label}, Hook: {impl.hook}\n"
        + f"{type(exc).__name__}: {exc}\n"
        + "For more information see"
        + " https://pluggy.readthedocs.io/en/stable/api_reference.html#pluggy.PluggyTeardownRaisedWarning"
    )
    warnings.warn(PluggyTeardownRaisedWarning(message), stacklevel=6)


def _wrapfail(impl: _Impl, message: str) -> RuntimeError:
    code = getattr(impl.func, "__code__", None)
    where = "" if code is None else f" {code.co_filename}:{code.co_firstlineno}"
    return RuntimeError(
        f"wrap_controller at {getattr(impl.func, '__name__', impl.func)!r}{where} {message}"
    )


def _old_style(
    runner: HookRunner, impl: _Impl, args: Sequence[object]
) -> Generator[None, object, object]:  # `return`s the result, as pluggy's adapter does
    teardown = cast("Iterator[None]", runner._invoke(impl, lambda: impl.func(*args)))
    try:
        _ = runner._invoke(impl, lambda: next(teardown))
    except StopIteration:
        raise _wrapfail(impl, "did not yield") from None
    try:
        res: object = yield
        result = _HookResult(res, None)
    except BaseException as exc:  # noqa: BLE001 - handed to the wrapper, as pluggy does
        result = _HookResult(None, exc)
    gen = cast("Any", teardown)
    try:
        _ = runner._invoke(impl, lambda: gen.send(result))
    except StopIteration:
        pass
    except BaseException as exc:
        _warn_teardown_exception(impl, exc)
        raise
    else:
        raise _wrapfail(impl, "has second yield")
    finally:
        gen.close()
    return result.get_result()


def _multicall(
    runner: HookRunner,
    hook: str,
    plain: list[_Impl],
    wrappers: list[_Impl],
    kwargs: Mapping[str, object],
) -> object:
    """Port of pluggy 1.5's ``_multicall``: wrappers outermost, then the plain implementations,
    each list called last-in-chain first; ``firstresult`` stops at the first non-``None``."""
    firstresult = hook in _FIRSTRESULT
    results: list[object] = []
    exception: BaseException | None = None
    teardowns: list[tuple[_Impl, Any]] = []
    invoke = runner._invoke
    try:
        try:
            for impl in (*reversed(wrappers), *reversed(plain)):
                args = [kwargs[name] for name in impl.argnames]
                if impl.hookwrapper:
                    adapter = _old_style(runner, impl, args)
                    next(adapter)
                    teardowns.append((_BUILTIN_STEP, adapter))
                elif impl.wrapper:
                    gen = cast("Any", invoke(impl, functools.partial(impl.func, *args)))
                    try:
                        _ = invoke(impl, functools.partial(next, gen))
                    except StopIteration:
                        raise _wrapfail(impl, "did not yield") from None
                    teardowns.append((impl, gen))
                else:
                    res = invoke(impl, functools.partial(impl.func, *args))
                    if res is not None:
                        if firstresult and not impl.builtin:
                            runner._st.where = f"{impl.label}::{impl.hook}"
                            reason = (
                                f"{impl.label}::{impl.hook} returned a result of its own, which"
                                + " rustest's hook runtime does not support"
                            )
                            runner._st.violations.append(reason)
                            raise HookUnsupported(reason)
                        results.append(res)
                        if firstresult:
                            break
        except BaseException as exc:  # noqa: BLE001 - re-raised after the wrappers saw it
            exception = exc
    finally:
        result: object = (results[0] if results else None) if firstresult else results
        for impl, gen in reversed(teardowns):
            try:
                if exception is not None:
                    _ = invoke(impl, functools.partial(gen.throw, exception))
                else:
                    _ = invoke(impl, functools.partial(gen.send, result))
                gen.close()
            except StopIteration as stop:
                result = stop.value
                exception = None
                continue
            except BaseException as exc:  # noqa: BLE001 - the next wrapper out sees it
                exception = exc
                continue
            raise _wrapfail(impl, "has second yield")
    if exception is not None:
        raise exception
    return result


class HookRunner:
    """Registers conftest / plugin modules and calls their supported hooks.

    Once a violation exists every method does nothing: the session is being handed to pytest,
    and a hook with side effects must not keep running for nothing.  ``reasons`` is that list.
    """

    def __init__(
        self,
        *,
        rootpath: str | Path,
        ini: Mapping[str, object] | None = None,
        ini_toml: bool = False,
        builtin_options: Mapping[str, object] | None = None,
        invocation_dir: str | Path | None = None,
        plugins: Iterable[str] = (),
        plugin_dists: Mapping[str, str] | None = None,
    ) -> None:
        """*plugins* are the ``pytest11`` entry-point names pytest would load: their option
        strings (:data:`_PLUGIN_FLAGS`) are as taken as pytest's own, and their ``markers``
        lines follow the conftests' in ``getini("markers")``."""
        super().__init__()
        plugins = tuple(plugins)
        defaults = {
            key: copy.copy(value)
            for name in plugins
            for flag, (dest, value) in _PLUGIN_OPTION_DEFAULTS.get(name, {}).items()
            for key in (flag, dest)
        }
        self._st = _State(
            Path(rootpath),
            ini or {},
            {**defaults, **(builtin_options or {})},
            None if invocation_dir is None else Path(invocation_dir),
            _PYTEST_CORE_FLAGS.union(*(_PLUGIN_FLAGS.get(name, ()) for name in plugins)),
        )
        self._st.ini_toml = ini_toml
        self._st.taken_dests = (
            _PYTEST_CORE_DESTS.union(*(_PLUGIN_DESTS[name] for name in plugins))
            if all(name in _PLUGIN_DESTS for name in plugins)
            else None
        )
        # each plugin's `pytest_configure` adds its line, last-registered first (pluggy's LIFO)
        dists = plugin_dists or {}
        plugin_lines = [line for n in plugins for line in plugin_marker_lines(n, dists.get(n, ""))]
        self._st.plugin_marks = {
            mark: name for name in plugins for mark in _PLUGIN_USES.get(name, ((), ()))[0]
        }
        self._marker_tail: tuple[str, ...] | None = (
            (*reversed(plugin_lines), *_PYTEST_MARKER_LINES)
            if all(n in _PLUGIN_FLAGS for n in plugins)
            else None
        )
        lines = _coerce_ini(self._st, "markers", "linelist", (ini or {}).get("markers", []))
        if isinstance(lines, list):
            self._st.markers.extend(str(line) for line in cast("list[object]", lines))
        self._config = _Config(self._st)
        self._session = _Session(self._st, self._config)
        self._plugins: list[_Plugin] = []
        self._configured = False
        self._objects: list[object] = []
        self._object_names: set[str] = set()
        self._runs_cache: dict[tuple[object, str | None], bool] = {}
        self._st.register_object = self.register_object

    # -- results ------------------------------------------------------------------------

    @property
    def reasons(self) -> list[str]:
        """Why the session must go to pytest; empty while every hook ran inside the shim."""
        return list(self._st.violations)

    @property
    def late_reasons(self) -> list[str]:
        """Uses of a shim after its hook returned.  Each was also raised, as
        :class:`HookUnsupported`, inside whatever made it (usually a test)."""
        return list(self._st.late)

    @property
    def markers(self) -> list[str]:
        """The ini ``markers`` lines plus those added with ``config.addinivalue_line``."""
        return list(self._st.markers)

    @property
    def user_attributes(self) -> dict[str, object]:
        """The attributes hooks stored on ``config``; copy them onto the worker's own config."""
        return dict(self._st.user)

    def lookup_option(self, name: str) -> tuple[bool, object]:
        """``(declared, value)`` for a flag or ``dest``.  A declared option answers with its value
        and **ignores a call-site ``default=``**, exactly as pytest (and the shim) does; the
        worker's ``getoption`` must do the same and use its own logic only when ``declared`` is
        false."""
        st = self._st
        option = st.options.get(st.opt2dest.get(name, name))
        if option is not None and option.value is not _MISSING:
            return True, option.value
        return False, None

    def lookup_ini(self, name: str) -> tuple[bool, object]:
        """``(declared, value)`` for an ``addini`` key (or ``markers``), converted as pytest
        converts it.  A type this runtime does not model raises :class:`HookUnsupported` (late)."""
        st = self._st
        if name == "markers":
            if st.markers_unknown:
                st.violate(
                    "reads config.getini('markers') with a plugin loaded whose lines are not known"
                )
            return True, list(st.markers)
        if name not in st.ini_decl:
            return False, None
        kind, default = st.ini_decl[name]
        if name not in st.ini:
            return True, default
        return True, _coerce_ini(st, name, kind, st.ini[name])

    def note_reason(self, reason: str) -> None:
        """Record a whole hand-off *reason* found outside any hook (no ``where`` prefix)."""
        self._st.violations.append(reason)

    def note_violation(self, what: str) -> None:
        """Record a reason the session must go to pytest (for a problem found outside a hook)."""
        self._violate_quietly(what)

    def implements(self, hook: str) -> bool:
        """Does any registered module or object define *hook* (one of :data:`NATIVE_HOOKS`)?"""
        return any(hook in plugin.impls for plugin in self._plugins)

    # -- registration -------------------------------------------------------------------

    def register(
        self, label: str, module: object, *, initial: bool = True, conftest: Path | None = None
    ) -> None:
        """Register one conftest or plugin module, in pytest's registration order.

        ``initial`` is true for what pytest loads before it has parsed the command line (the
        argument paths' conftests and their ``pytest_plugins``) and false for a conftest the
        collection walk reaches later.  Like pluggy's historic hooks, ``pytest_addoption``
        runs at registration, and ``pytest_configure`` too if ``configure`` already ran.
        *conftest* is the conftest's path: its execution hooks reach only the tests under it.
        """
        if self._st.violations:
            return
        self._st.phase += 1
        self._st.after_argparse = not initial
        impls: dict[str, _Impl] = {}
        for name, value in vars(module).items():
            if not self._take(impls, label, name, value, initial=initial):
                return
        scope = None if conftest is None else os.path.normcase(str(conftest.parent))
        self._add_plugin(_Plugin(label, impls, scope))

    def register_object(self, plugin: object, name: str | None = None) -> str:
        """``config.pluginmanager.register(plugin, name)``: every ``pytest_*`` attribute joins its
        chain now, globally, after everything registered so far (pluggy's order).  A
        ``pytest_*`` name this runtime does not run is a violation, as an unrun hook is."""
        st = self._st
        canonical = name if name is not None else _canonical_name(plugin)
        if canonical in self._object_names or any(p is plugin for p in self._objects):
            raise ValueError(f"Plugin name already registered: {canonical}={plugin!r}")
        self._object_names.add(canonical)
        self._objects.append(plugin)
        label = f"{st.where or 'a hook'} -> {type(plugin).__name__}"
        impls: dict[str, _Impl] = {}
        for attr in dir(plugin):
            if not attr.startswith("pytest_"):
                continue
            value = getattr(plugin, attr, None)
            if not callable(value):
                continue
            if attr not in _HOOKS and attr not in _RUN_HOOKS:
                st.violate(f"registers a plugin implementing {attr}, a hook rustest does not run")
            if attr == "pytest_addoption":
                st.violate("registers a plugin implementing pytest_addoption after argparse")
            if not self._take(impls, label, attr, value, initial=not st.after_argparse):
                raise HookUnsupported(st.violations[-1])
        self._add_plugin(_Plugin(label, impls))
        return canonical

    def _take(
        self, impls: dict[str, _Impl], label: str, name: str, value: object, *, initial: bool
    ) -> bool:
        """Add *value* to *impls* if it is a hook this runtime runs; ``False`` if refused."""
        options = _impl_options(value)
        if options.get("specname"):
            self._refuse(label, name, "implements a hook through specname=")
            return False
        run = name in _RUN_HOOKS
        if not (name in _HOOKS or run) or not callable(value):
            return True
        func = value
        wrapper = bool(options.get("wrapper"))
        old = bool(options.get("hookwrapper"))
        generator = inspect.isgeneratorfunction(func)
        if not run and (wrapper or old):
            self._refuse(label, name, "is a hook wrapper")
            return False
        if inspect.iscoroutinefunction(func) or (generator and not (wrapper or old)):
            self._refuse(label, name, "is a generator or coroutine function")
            return False
        if (wrapper or old) and not generator:
            self._refuse(label, name, "is a hook wrapper but not a generator function")
            return False
        if wrapper and old:
            self._refuse(label, name, "is both a wrapper and a hookwrapper")
            return False
        try:
            argnames = _pluggy_argnames(func)
        except (TypeError, ValueError):
            self._refuse(label, name, "has a signature that cannot be read")
            return False
        allowed = _HOOKS[name] if name in _HOOKS else _RUN_HOOKS[name]
        unknown = [a for a in argnames if a not in allowed]
        if unknown:
            self._refuse(label, name, f"asks for the argument {unknown[0]!r}")
            return False
        if name == "pytest_runtest_teardown" and (
            "nextitem" in argnames or wrapper or old or options.get("trylast")
        ):
            # ponytail: rustest tears class/module fixtures down at the next test's start, not
            # inside this teardown chain; draining them in the last test's teardown lifts it.
            self._refuse(
                label,
                name,
                "reads nextitem or runs after the item's teardown (trylast or a wrapper), where"
                + " rustest has not torn class and module fixtures down yet",
            )
            return False
        impls[name] = _Impl(
            label,
            name,
            func,
            argnames,
            bool(options.get("tryfirst")),
            bool(options.get("trylast")),
            initial,
            wrapper,
            old,
        )
        return True

    def _add_plugin(self, plugin: _Plugin) -> None:
        self._plugins.append(plugin)
        self._runs_cache.clear()
        impls = plugin.impls
        if "pytest_addoption" in impls:
            self._call(
                impls["pytest_addoption"],
                parser=_Parser(self._st, "parser"),
                pluginmanager=_Shim(self._st, "pluginmanager"),
            )
        if self._configured and "pytest_configure" in impls:
            # Outside any hook, this is a conftest collection found below the initial ones.
            late = not self._st.active
            self._call(impls["pytest_configure"], late, config=self._config)

    def _refuse(self, label: str, hook: str, why: str) -> None:
        self._st.where = f"{label}::{hook}"
        reason = f"{self._st.where} {why}, which rustest's hook runtime does not support"
        self._st.violations.append(reason)

    # -- the calls ----------------------------------------------------------------------

    def parse_args(self, segments: Sequence[Mapping[str, Any]]) -> None:
        """pytest's second argparse pass over what rustest's CLI did not know, against the
        options the initial conftests declared (after ``pytest_addoption``, before
        ``pytest_configure``), with ``argparse`` itself, so ``nargs``, types, ``choices`` and
        every action behave as under pytest, which does not abbreviate.

        Each segment is an unknown option and the words after it (``tokens``), each marked as
        the CLI took it: a value (``values``) or a path it collects. pytest gives the option
        the words its declaration takes and collects the rest, so the two must agree; where
        they do not, or an option is nobody's, that is a violation and pytest decides.
        """
        import argparse

        st = self._st
        if st.violations or not segments:
            return
        parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False, exit_on_error=False)
        _ = parser.add_argument("_rustest_words", nargs="*")
        namespace = argparse.Namespace()
        for option in st.options.values():
            if option.initial:
                _ = parser.add_argument(
                    *option.names,
                    dest=option.dest,
                    **{k: v for k, v in option.attrs.items() if k != "dest"},
                )
                setattr(namespace, option.dest, option.value)
        for segment in segments:
            tokens = [str(token) for token in segment["tokens"]]
            values = [bool(value) for value in segment["values"]]
            try:
                _, extras = parser.parse_known_args(tokens, namespace)
            except (argparse.ArgumentError, ValueError, TypeError, SystemExit) as exc:
                st.violations.append(f"the command line does not parse ({exc}); pytest says why")
                return
            if extras:
                st.violations.append(f"{extras[0]} is not an option rustest or a conftest declares")
                return
            rest = list(getattr(namespace, "_rustest_words") or [])
            taken = len(values) - len(rest)
            if values != [True] * taken + [False] * len(rest):
                word = next(
                    w for w, v, t in zip(tokens[1:], values, range(len(values))) if v != (t < taken)
                )
                st.violations.append(
                    f"pytest reads {word} after {tokens[0]} as "
                    + ("a path" if word in rest else "its value")
                    + ", where rustest's command line took the other"
                )
                return
        for option in st.options.values():
            if option.initial:
                option.value = getattr(namespace, option.dest)

    def configure(self) -> None:
        """``pytest_configure`` over everything registered so far."""
        if self._st.violations or self._configured:
            return
        self._configured = True
        self._st.phase += 1
        self._run_all("pytest_configure", config=self._config)
        # The plugins' and pytest's own `pytest_configure` run after every conftest's (LIFO).
        if self._marker_tail is None:
            self._st.markers_unknown = True
        else:
            self._st.markers.extend(self._marker_tail)

    def sessionstart(self) -> None:
        self._st.phase += 1
        self._run_all("pytest_sessionstart", session=self._session)

    def modify_collection_before_selection(
        self, records: Sequence[ItemRecord]
    ) -> CollectionEffects:
        """The ``tryfirst`` and plain ``pytest_collection_modifyitems`` hooks, over the full
        collection in collection order.  Run this *before* ``-k`` / ``-m`` / ``--deselect``."""
        return self._modify(records, late=False)

    def modify_collection_after_selection(self, records: Sequence[ItemRecord]) -> CollectionEffects:
        """The ``trylast`` hooks, over the records ``-k`` / ``-m`` / ``--deselect`` left (in
        their current order); run before ``--lf`` / ``--ff``.  Marks stage one added are
        applied to these items by the runner."""
        return self._modify(records, late=True)

    def _modify(self, records: Sequence[ItemRecord], *, late: bool) -> CollectionEffects:
        st = self._st
        st.phase += 1
        st.marks.clear()
        st.deselected.clear()
        if not late:
            st.added.clear()  # one runner per session, each stage once: nothing carries over
        empty = CollectionEffects([], [], [], [])
        chain = [i for i in self._chain("pytest_collection_modifyitems") if i.trylast == late]
        if st.violations or not chain:
            return empty if st.violations else self._unchanged(records)
        for record in records:
            if record.kind not in ("function", "unittest"):
                self._violate_quietly(
                    f"collected an item the hook runtime cannot model ({record.kind})"
                )
                return empty
        grouped = records
        if any(record.reordered for record in records):
            # pytest's FixtureManager reorders by fixture scope between the plain impls
            # registered after sessionstart and those before it; see `ItemRecord.reordered`.
            for impl in chain:
                if impl.trylast or (impl.initial and not impl.tryfirst):
                    st.where = f"{impl.label}::{impl.hook}"
                    self._violate_quietly(
                        "would be shown the items in the order pytest's fixture-scope"
                        + " reordering gives them (a parametrized fixture wider than function)"
                    )
                    return empty
            # The impls left run before that reordering, so they see each file in source order.
            files = {path: n for n, path in enumerate(dict.fromkeys(r.path for r in records))}
            records = sorted(records, key=lambda r: (files[r.path], r.position))
        counts = Counter(record.nodeid for record in records)
        st.duplicates = {nodeid for nodeid, count in counts.items() if count > 1}
        prepared = [self._with_earlier_marks(record) for record in records]
        items = [_new_item(st, self._config, record) for record in prepared]
        ids = {id(item): record.nodeid for item, record in zip(items, records, strict=True)}
        shown: list[object] = list(items)
        before = _item_refs(items, [shown])
        for impl in chain:
            if st.violations:
                break
            self._call(impl, session=self._session, config=self._config, items=shown)
        if st.violations:
            return empty
        if not self._items_released(items, shown, before):
            self._violate_quietly("kept a reference to an item after returning")
            return empty
        ordered: list[str] = []
        seen: set[int] = set()
        for item in shown:
            if id(item) not in ids or id(item) in seen:
                self._violate_quietly("left the item list with items it did not receive, or twice")
                return empty
            seen.add(id(item))
            ordered.append(ids[id(item)])
        if records is not grouped and [id(i) for i in shown] == [
            id(i) for i in items if id(i) in seen
        ]:
            # Nothing was moved, so what is left keeps the grouped order.
            # ponytail: a hook that does move items has the last word, where pytest would group
            # its result again; porting `reorder_items` here is the upgrade.
            kept = {id(r) for item, r in zip(items, records, strict=True) if id(item) in seen}
            ordered = [r.nodeid for r in grouped if id(r) in kept]
        counted = {id(item) for item in st.deselected}
        if counted & seen:
            self._violate_quietly("reported an item as deselected and kept it")
            return empty
        if any(id(item) not in ids for item in st.deselected):
            self._violate_quietly("reported an item it did not receive as deselected")
            return empty
        for added in st.marks:
            st.added.setdefault(added.nodeid, []).append(added)
        return CollectionEffects(
            order=ordered,
            deselected=[ids[id(item)] for item in st.deselected],
            vanished=[ids[id(i)] for i in items if id(i) not in seen and id(i) not in counted],
            marks=list(st.marks),
        )

    def _items_released(self, items: list[_Item], shown: list[object], before: list[int]) -> bool:
        for attempt in range(2):
            after = _item_refs(items, [shown, self._st.deselected])
            if not any(a > b for a, b in zip(after, before, strict=True)):
                return True
            if attempt == 0:
                _ = gc.collect()
        return False

    @staticmethod
    def _unchanged(records: Sequence[ItemRecord]) -> CollectionEffects:
        return CollectionEffects([r.nodeid for r in records], [], [], [])

    def _with_earlier_marks(self, record: ItemRecord) -> ItemRecord:
        added = self._st.added.get(record.nodeid)
        if not bool(added):
            return record
        markers = list(record.markers)
        own = record.own_marker_count
        for entry in added:
            own = _with_mark(self._st, markers, own, entry.mark, entry.append)
        return replace(record, markers=tuple(markers), own_marker_count=own)

    # -- machinery ----------------------------------------------------------------------

    def _violate_quietly(self, what: str) -> None:
        self._st.violations.append(
            f"{self._st.where or 'a hook'} {what}, which rustest's hook runtime does not support"
        )

    def _chain(self, hook: str) -> list[_Impl]:
        chain: list[_Impl] = []
        for plugin in self._plugins:
            impl = plugin.impls.get(hook)
            if impl is not None:
                _insert(chain, impl)
        return chain[::-1]  # pluggy calls the chain last-registered first

    def _run_all(self, hook: str, **available: object) -> None:
        for impl in self._chain(hook):
            if self._st.violations:
                return
            self._call(impl, **available)

    def _tracked(self, available: Mapping[str, object]) -> list[_Shim]:
        """The shims whose reference counts must not grow across a hook: what it was handed, and
        the persistent objects hanging off ``config``."""
        config = self._config
        found: list[_Shim] = [
            config,
            self._session,
            _getattribute(config, "option"),
            _getattribute(config, "hook"),
            _getattribute(config, "pluginmanager"),
        ]
        known = {id(o) for o in found}
        for value in available.values():
            if issubclass(type(value), _Shim) and id(value) not in known:
                known.add(id(value))
                found.append(cast(_Shim, value))
        return found

    def _kept(self, tracked: list[_Shim], before: list[int]) -> str | None:
        """The path of a shim the hook kept a reference to, or ``None``.  Before looking again it
        collects garbage, so a reference cycle that is already dead is not a retention."""
        for attempt in range(2):
            after = _refs(tracked)
            leaked = [i for i, (a, b) in enumerate(zip(after, before, strict=True)) if a > b]
            alive = [r for r in self._st.born if r() is not None]
            if not leaked and not alive:
                return None
            if attempt == 0:
                del alive
                _ = gc.collect()
                continue
            if leaked:
                return str(_getattribute(tracked[leaked[0]], "_path"))
            survivor = alive[0]()
            return str(_getattribute(survivor, "_path")) if survivor is not None else "a shim"
        return None

    def _call(self, impl: _Impl, late: bool = False, /, **available: object) -> None:
        """Call one hook as pluggy does: the parameters without defaults, positionally."""
        st = self._st
        # Re-entrant: a `pytest_configure` that registers a plugin object replays the object's
        # own `pytest_configure` from inside itself (pluggy's historic call).
        outer = (st.active, st.where, list(st.born))
        st.where = f"{impl.label}::{impl.hook}"
        args = [available[name] for name in impl.argnames]
        tracked = self._tracked(available)
        before = _refs(tracked)
        st.born.clear()
        st.active = True
        try:
            _ = impl.func(*args)
        except HookUnsupported:
            return  # already recorded
        except (KeyboardInterrupt, HookRaised):
            raise
        except BaseException as exc:  # noqa: BLE001 - `pytest.skip`/`exit`, SystemExit, errors:
            # `pytest.exit()` before the session starts ("refuse to run unless ..."): pytest
            # prints `Exit: <reason>` and exits with its return code, and so does the worker
            # (`_worker.main`). Anywhere later pytest's handling differs: hand off, below.
            if impl.hook in _SESSION_START_HOOKS and _is_exit(exc):
                raise
            # With nowhere to hand off, end the session as pytest's `wrap_session` does (#159):
            # `pytest.exit()` with its banner and code, anything else via `HookRaised`. With
            # fallback, pytest does that exactly, and also gets right a raise a shim gap caused.
            if impl.hook in _INTERNAL_ERROR_HOOKS and os.environ.get(NO_FALLBACK_ENV) == "1":
                # A late conftest's raise is that directory's collection error, as pytest
                # loads such a conftest inside the directory's collector.
                if late or _is_exit(exc):
                    raise
                raise HookRaised from exc
            # pytest treats each differently (a skip here is not a test's outcome); hand off
            self._violate_quietly(f"raised {type(exc).__name__}: {exc}")
            return
        finally:
            st.active = False
            if outer[0]:
                st.active, st.where = True, outer[1]
                st.born[:] = outer[2]
        if outer[0]:
            return  # the outer call's retention check covers this one
        kept = self._kept(tracked, before)
        st.born.clear()
        if kept is not None:
            self._violate_quietly(
                f"kept a reference to {kept} after returning (for example `CFG = config`)"
            )

    # -- execution hooks ----------------------------------------------------------------

    @property
    def hook_active(self) -> bool:
        """A user's hook implementation is running now (its objects are strict)."""
        return self._st.active

    def violate(self, what: str) -> NoReturn:
        """Record *what* as a reason to hand the session to pytest, and raise."""
        self._st.violate(what)

    def fault_mark(self) -> tuple[int, int]:
        """Where the violation lists end now; :meth:`faults_since` reads what came after."""
        return len(self._st.violations), len(self._st.late)

    def faults_since(self, mark: tuple[int, int]) -> list[str]:
        return [*self._st.violations[mark[0] :], *self._st.late[mark[1] :]]

    @property
    def config(self) -> object:
        """The ``config`` every hook receives."""
        return self._config

    @property
    def session(self) -> object:
        return self._session

    def runs(self, hook: str, directory: str | None = None) -> bool:
        """Is any implementation of *hook* reachable from *directory* (``None``: anywhere)?
        Cached per ``(hook, directory)`` until the next registration: the worker asks per test
        and per fixture, and a suite without execution hooks must not pay for the question."""
        key = (hook, directory)
        found = self._runs_cache.get(key)
        if found is None:
            found = self._runs_cache[key] = any(True for _ in self._impls_for(hook, directory))
        return found

    def implements_any(self, hooks: Iterable[str]) -> bool:
        """Does any registered module or object implement one of *hooks* (anywhere)?"""
        return any(self.runs(hook) for hook in hooks)

    def run_session_end(
        self,
        *,
        exitstatus: int,
        testscollected: int,
        testsfailed: int,
        shouldfail: str | bool = False,
    ) -> SessionEnd:
        """pytest's session end, as ``wrap_session`` and ``main`` run it.

        ``pytest_sessionfinish``, with pytest's terminal reporter as a wrapper around it that
        then calls ``pytest_terminal_summary`` -- only for the exit statuses that print a
        summary (0, 1, 2, 4, 5) -- with the status the session ended with.  A ``pytest.exit()``
        there ends the session's end with its message and, when given, its return code as the
        exit status.  ``pytest_unconfigure`` runs in a ``finally``, as ``main`` ensures it.
        Any other exception propagates after it, as pytest's does.
        """
        from .compat.pytest import Exit, ExitCode

        status: object = exitstatus
        try:
            status = ExitCode(exitstatus)
        except ValueError:
            pass
        session = self._session
        facts = cast("dict[str, object]", _getattribute(session, "_facts"))
        facts.clear()
        facts.update(
            exitstatus=status,
            testscollected=testscollected,
            testsfailed=testsfailed,
            shouldfail=shouldfail,
            shouldstop=False,  # pytest sets it for `--sw` and plugins; neither runs natively
        )
        object.__setattr__(session, "_override", _MISSING)
        end = SessionEnd()
        try:
            try:
                if self.runs("pytest_sessionfinish"):
                    _ = self.run_hook(
                        "pytest_sessionfinish", None, session=session, exitstatus=status
                    )
                if self.runs("pytest_terminal_summary") and exitstatus in _SUMMARY_EXIT_CODES:
                    reporter = _TerminalReporter(self._st)
                    try:
                        _ = self.run_hook(
                            "pytest_terminal_summary",
                            None,
                            terminalreporter=reporter,
                            exitstatus=status,
                            config=self._config,
                        )
                    finally:
                        end.summary = cast("list[list[object]]", _getattribute(reporter, "_ops"))
            except Exit as exc:
                # `wrap_session`'s words, on stderr, before `pytest_unconfigure`.
                print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
                end.aborted = True
                if exc.returncode is not None:
                    object.__setattr__(session, "_override", exc.returncode)
        finally:
            override = _getattribute(session, "_override")
            if override is not _MISSING:
                end.exitstatus = int(cast(int, override))
            if self.runs("pytest_unconfigure"):
                _ = self.run_hook("pytest_unconfigure", None, config=self._config)
        return end

    def unconfigure(self) -> None:
        """``pytest_unconfigure`` alone, for a process that ends without the session's end (a
        worker shut down at the barrier, or after collecting): what configured, unconfigures."""
        if self._configured and self.runs("pytest_unconfigure"):
            _ = self.run_hook("pytest_unconfigure", None, config=self._config)

    @property
    def reads_workerinput(self) -> bool:
        """A hook asked ``config.workerinput`` (see :class:`_State`)."""
        return self._st.reads_workerinput

    def runs_any(self, hooks: tuple[str, ...], directory: str | None) -> bool:
        """:meth:`runs` for any of *hooks*, cached as one answer."""
        key = (hooks, directory)
        found = self._runs_cache.get(key)
        if found is None:
            found = self._runs_cache[key] = any(self.runs(h, directory) for h in hooks)
        return found

    def _impls_for(self, hook: str, directory: str | None) -> Iterator[_Impl]:
        for plugin in self._plugins:
            impl = plugin.impls.get(hook)
            if impl is None:
                continue
            scope = plugin.scope
            if (
                scope is None
                or directory is None
                or directory == scope
                or directory.startswith(scope.rstrip(os.sep) + os.sep)
            ):
                yield impl

    def generate_tests(self, directory: str | None, metafunc: object, *, initial: bool) -> None:
        """Call the ``pytest_generate_tests`` implementations reachable from *directory* that
        were registered before ``pytest_sessionstart`` (*initial*) or after it, last-registered
        first.  The two halves sit either side of pytest's ``FixtureManager``, whose own
        implementation adds the fixture parameters between them."""
        plain: list[_Impl] = []
        for impl in self._impls_for("pytest_generate_tests", directory):
            if impl.initial is initial:
                _insert(plain, impl)
        if plain:
            # ponytail: a wrapper implementation of this hook is called as a plain one.
            _ = _multicall(self, "pytest_generate_tests", plain, [], {"metafunc": metafunc})

    def run_hook(
        self,
        hook: str,
        directory: str | None,
        builtins: Sequence[_Impl] = (),
        **kwargs: object,
    ) -> object:
        """Call *hook* exactly as pluggy calls it: *builtins* (pytest's own implementations,
        registered before any conftest) and every user implementation reachable from
        *directory* (the normcased directory of the node whose ``ihook`` pytest uses; ``None``
        for ``config.hook``), ordered wrappers-outermost, ``tryfirst`` / plain / ``trylast``,
        last-registered first.  Exceptions propagate as pluggy's do."""
        plain: list[_Impl] = []
        wrappers: list[_Impl] = []
        for impl in (*builtins, *self._impls_for(hook, directory)):
            _insert(wrappers if impl.wrapper or impl.hookwrapper else plain, impl)
        return _multicall(self, hook, plain, wrappers, kwargs)

    def _invoke(self, impl: _Impl, call: Callable[[], object]) -> object:
        """Run *call* (an implementation, or a wrapper's resumption) with the shims live while it
        is a user's code and not while it is pytest's own."""
        st = self._st
        outer = (st.active, st.where)
        st.active = not impl.builtin
        if not impl.builtin:
            st.where = f"{impl.label}::{impl.hook}"
        try:
            return call()
        finally:
            st.active, st.where = outer


def _refs(objs: Sequence[object]) -> list[int]:
    return [sys.getrefcount(o) for o in objs]


def _item_refs(items: Sequence[_Item], containers: Sequence[Sequence[object]]) -> list[int]:
    """Reference counts of the items and their keywords, not counting the lists that hold them."""
    counts = Counter(id(o) for c in containers for o in c)
    return [sys.getrefcount(i) - counts[id(i)] for i in items] + [
        sys.getrefcount(_getattribute(i, "keywords")) for i in items
    ]
