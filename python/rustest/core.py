"""High level Python API wrapping the Rust extension."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from collections.abc import Callable, Generator, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final, cast

from . import rust

if TYPE_CHECKING:
    from typing import Any, NotRequired, TypedDict

    from ._progress import Progress
    from ._rich_progress import RichProgress

    class _ManifestTest(TypedDict):
        """The one manifest field the collect-only surface reads. See `src/engine/manifest.rs`."""

        id: str

    class _ManifestError(TypedDict):
        path: str
        message: str

    class _Manifest(TypedDict):
        """`errors` is omitted entirely when empty -- an omit-when-empty wire rule, not a bug."""

        tests: list[_ManifestTest]
        errors: NotRequired[list[_ManifestError]]
        deselected: NotRequired[int]
        pytest_fallback: NotRequired[list[str]]

    class _ReportSummary(TypedDict):
        """The schema-v2 summary. Six status buckets, not v1's three. See `src/engine/execute.rs`."""

        total: int
        passed: int
        failed: int
        skipped: int
        xfailed: int
        xpassed: int
        error: int
        deselected: int
        warnings: NotRequired[int]
        duration: float

    class _ReportWarning(TypedDict):
        location: str
        message: str

    class _ReportTest(TypedDict):
        id: str
        status: str
        duration: float
        message: NotRequired[str]
        line: NotRequired[int]
        stdout: NotRequired[str]
        stderr: NotRequired[str]
        warnings: NotRequired[list[_ReportWarning]]
        teardown_error: NotRequired[str]

    class _RunReport(TypedDict):
        version: int
        rootdir: str
        exit_code: int
        summary: _ReportSummary
        tests: list[_ReportTest]
        collection_errors: list[_ManifestError]
        teardown_errors: NotRequired[list[str]]
        worker_stderr: NotRequired[list[str]]
        warnings: NotRequired[list[_ReportWarning]]
        stopped_early: NotRequired[bool]
        session_exit: NotRequired[str]
        pytest_fallback: NotRequired[list[str]]
        discarded: NotRequired[int]
        terminal_summary: NotRequired[list[list[object]]]
        notes: NotRequired[list[str]]
        session_end_error: NotRequired[bool]
        split: NotRequired[list[_SplitFile]]

    class _SplitFile(TypedDict):
        file: str
        slices: list[tuple[str, int]]

# The `TypedDict`s above live under `TYPE_CHECKING`, and that is a latency decision like the
# ones below rather than a style one: on CPython 3.14 `typing` pulls `annotationlib` and
# `ast` behind it, ~15 ms that a `--collect-only` run has no use for. `from __future__
# import annotations` makes every annotation a string, so the declarations are never
# evaluated at run time; the two `cast()` calls they used to serve became annotated
# assignments, which a type checker reads identically.

# This module is on the path of every rustest invocation, and `--collect-only` is the
# latency-sensitive one, so its imports are measured decisions. `rich` (~230 ms) is not
# imported: nothing here renders through it. `datetime` and `pathlib` are deferred into the
# one function that needs each (:func:`_format_duration`, the `--report-json` write).
# `shutil` (~50-70 ms) is not needed for the terminal width at all — see
# :func:`terminal_columns` — and is imported only by coverage cleanup.

# pytest's exit codes (`_pytest.config.ExitCode`), which the engine adopts verbatim --
# "contracts are pytest's" is the v2 spec's rule. Verified against pytest 8.4.2 by running
# `pytest --collect-only -q` on each shape rather than transcribed from memory:
#   * a tree with tests            -> 0
#   * an empty tree                -> 5   (NO_TESTS_COLLECTED)
#   * one unimportable file        -> 2   (INTERRUPTED -- even when other files collected)
#   * a path argument that is gone -> 4   (USAGE_ERROR, with `ERROR: ...` on stderr)
_EXIT_OK = 0
_EXIT_INTERRUPTED = 2
_EXIT_INTERNAL_ERROR = 3
_EXIT_USAGE_ERROR = 4
_EXIT_NO_TESTS_COLLECTED = 5


def _ended_before_start(exc: BaseException) -> int | None:
    """The exit code when *exc* is a ``pytest.exit()`` from a ``pytest_configure`` or
    ``pytest_sessionstart`` (``CollectError::Exited``), after printing the worker's stderr,
    its ``Exit: <reason>`` included; ``None`` for anything else.

    pytest's ``wrap_session``: the reason on stderr, the return code (else ``INTERRUPTED``).
    The compat module is loaded whenever that ``Exit`` was raised, so it is not imported here.
    """
    module = sys.modules.get("rustest.compat.pytest")
    exit_type = getattr(module, "Exit", None)
    if exit_type is None or not isinstance(exc, exit_type):
        return None
    _flush_stdout()
    print(str(getattr(exc, "msg", "")).rstrip("\n"), file=sys.stderr)
    returncode = getattr(exc, "returncode", None)
    return _EXIT_INTERRUPTED if returncode is None else int(returncode)


def _summary(collected: int, errors: int, deselected: int = 0) -> str:
    """The one-line stderr summary, in pytest's wording (`N tests collected, M errors`)."""
    line = f"{collected} {'test' if collected == 1 else 'tests'} collected"
    if deselected:
        line += f", {deselected} deselected"
    if errors:
        line += f", {errors} {'error' if errors == 1 else 'errors'}"
    return line


def _run_summary(summary: _ReportSummary, collection_errors: int = 0) -> str:
    """The one-line stderr summary for a run, in pytest's wording and bucket order.

    The order is ``_pytest/terminal.py::KNOWN_TYPES`` (l. 63-72) and it is **failed-first**::

        failed, passed, skipped, deselected, xfailed, xpassed, warnings, error

    Probed rather than transcribed: a run with one of each prints
    ``1 failed, 1 passed, 1 skipped, 1 deselected, 1 xfailed, 1 xpassed, 1 error``.
    ``warnings`` sits where pytest puts it, after ``xpassed`` and before ``error``, spelled
    by count like ``error`` (``1 warning``, ``2 warnings``).

    Zero buckets are omitted, exactly as pytest omits them -- a run with no xfails should
    not have to say ``0 xfailed``. An entirely empty tally becomes ``no tests ran``, which
    is pytest's own wording for the exit-5 shape.

    ``collection_errors`` folds into the ``error`` bucket because **pytest puts them there**:
    a file that fails to import is reported as ``1 error``, the same words a broken fixture
    gets. Keeping them out would print ``no tests ran`` for a run that was interrupted by a
    broken import -- the wording for an *empty tree*, and the single most misleading thing
    this line could say about an exit-2 run. The JSON report keeps the two apart
    (``summary.error`` is a bucket over ``tests``; ``collection_errors`` is its own list),
    since a machine reader can afford the distinction and a terminal line cannot.

    ``error`` is spelled by count (pytest writes ``1 error`` but ``2 errors``); every other
    bucket has one spelling. The buckets are listed literally rather than looked up from a
    table because ``_ReportSummary`` is a ``TypedDict``, whose keys must be literals for the
    type checker to see them at all.
    """
    parts = [f"{count} {label}" for count, label in _summary_counts(summary, collection_errors)]
    return ", ".join(parts) if parts else "no tests ran"


def _summary_counts(summary: _ReportSummary, collection_errors: int) -> list[tuple[int, str]]:
    """The non-zero ``(count, label)`` buckets of :func:`_run_summary`, in its order."""
    errors = summary["error"] + collection_errors
    warned = summary.get("warnings", 0)
    counts = (
        (summary["failed"], "failed"),
        (summary["passed"], "passed"),
        (summary["skipped"], "skipped"),
        (summary["deselected"], "deselected"),
        (summary["xfailed"], "xfailed"),
        (summary["xpassed"], "xpassed"),
        (warned, "warning" if warned == 1 else "warnings"),
        (errors, "error" if errors == 1 else "errors"),
    )
    return [(count, label) for count, label in counts if count]


def _warning_groups(report: _RunReport) -> list[tuple[str, str]]:
    """pytest's ``warnings summary``: ``(locations, message)`` per distinct message.

    Port of `_pytest/terminal.py::TerminalReporter.summary_warnings`: grouped by message in
    the order first seen, the locations listed one per line, or, from ten of them, collapsed
    into ``<file>: N warnings`` per file. Collection's warnings come first, as they are
    recorded first.
    """
    from collections import Counter

    entries = [
        *report.get("warnings", []),
        *(entry for test in report["tests"] for entry in test.get("warnings", [])),
    ]
    grouped: dict[str, list[str]] = {}
    for entry in entries:
        grouped.setdefault(entry["message"], []).append(entry["location"])
    groups: list[tuple[str, str]] = []
    for message, locations in grouped.items():
        if len(locations) < 10:
            where = "\n".join(locations)
        else:
            per_file = Counter(location.split("::", 1)[0] for location in locations)
            where = "\n".join(
                f"{file}: {count} warning{'s' if count > 1 else ''}"
                for file, count in per_file.items()
            )
        groups.append((where, message))
    return groups


#: The line pytest closes its warnings summary with.
WARNINGS_DOCS = "-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html"


def _print_warnings_summary(groups: Sequence[tuple[str, str]]) -> None:
    """pytest's ``=== warnings summary ===`` section, on stdout like the failure sections."""
    if not groups:
        return
    print(_sep("=", "warnings summary"))
    for where, message in groups:
        print(where)
        print("\n".join("  " + line for line in message.splitlines()).rstrip())
        print()
    print(WARNINGS_DOCS)


@contextlib.contextmanager
def _escaping_unencodable_output() -> Generator[None, None, None]:
    """Print node ids that the console encoding cannot represent, exactly as pytest does.

    A test function may be named in any script Python accepts -- ``def test_測試():`` is
    legal -- so node ids are not ASCII by construction. On Windows a redirected stdout uses
    the locale encoding (cp1252 here), and a bare ``print`` of such an id raises
    ``UnicodeEncodeError``: the process would die with a traceback and exit 1, *outside* the
    0/2/3/4/5 exit-code contract this surface exists to honour.

    pytest survives the same id by escaping at write time rather than at id-construction
    time -- ``pytest --collect-only -q`` emits the bytes ``test_u.py::test_\\u6e2c\\u8a66``
    -- which is precisely ``errors="backslashreplace"``. Setting only ``errors`` and never
    ``encoding`` is what makes the output byte-identical: forcing UTF-8 would emit the raw
    characters and diverge.

    The change is scoped and restored, so importing ``rustest`` and calling
    :func:`collect_only` as a library never leaves the caller's streams reconfigured.
    Streams that are not real text wrappers (a replaced ``sys.stdout`` in an embedding host)
    are skipped: there is nothing to reconfigure, and printing is unchanged for them.
    """
    # `TextIOWrapper` is generic in its buffer type, which `isinstance` cannot infer; the
    # annotation supplies it so the list is fully typed rather than partially unknown.
    streams: list[io.TextIOWrapper[Any]] = [
        stream for stream in (sys.stdout, sys.stderr) if isinstance(stream, io.TextIOWrapper)
    ]
    previous = [stream.errors for stream in streams]
    for stream in streams:
        stream.reconfigure(errors="backslashreplace")
    try:
        yield
    finally:
        for stream, errors in zip(streams, previous):
            stream.reconfigure(errors=errors)


#: The default pool size, when the machine has at least this many CPUs.
#:
#: **Not** ``os.cpu_count()``, which is what this shipped with until Phase 4b Task 2 and
#: which was measured wrong on fifteen suites out of fifteen. The whole derivation:
#:
#: Fifteen ``-n`` curves were measured on one machine in one window -- ten real corpus suites
#: (more-itertools, cachetools, sqlparse, click, marshmallow, dateutil, attrs, rich, humanize,
#: jsonschema) and five synthetics spanning the shapes the real ones do not cover (16x1,
#: 100x50, 500x10, a body-bound suite of 32 files x 4 tests x 50 ms of CPU, and a
#: Pynite-shaped skew of 33 files whose sizes span 50x). "Regret" is how much worse a fixed
#: choice of ``-n`` is than that suite's own optimum:
#:
#: | fixed -n | mean regret | worst regret |
#: |---|---|---|
#: | 2 | 25.4% | +143% (the body-bound suite) |
#: | 3 | 13.8% | +78% |
#: | **4** | **8.3%** | **+41%** |
#: | 6 | 18.9% | +90% |
#: | 8 | 23.8% | +69% |
#: | 16 (``cpu_count`` here, the old default) | 65.7% | +153% |
#:
#: Four wins on both statistics, and it is not close: against the old default it is worth
#: 1.3-2.4x on eleven of the fifteen and costs nothing on the rest (more-itertools 0.98x is
#: the only regression, and that suite has two test files, so its pool is clamped to 2
#: whatever this says).
#:
#: **Why a small constant is the right shape and not a fudge.** Every extra worker costs a
#: process startup *and* a complete re-import of the target's stack -- the Task 1 profile
#: measured +3.32 CPU-seconds per worker on Pynite (numpy/scipy) against +0.49 s on sqlparse
#: -- and buys a share of the *body* work only. What is available to buy is capped by file
#: granularity, because a file has exactly one owner: that profile's ceiling table puts eight
#: of thirteen corpus suites under **4x** no matter how many cores exist (cachetools 1.11x,
#: jsonschema 1.57x, more-itertools 1.58x, sqlparse 1.91x, attrs 2.36x, pynite 3.64x, rich
#: 3.73x). A default above that ceiling cannot be spent, and is charged anyway.
#:
#: **What this number is not.** It is not a claim about every machine: it was measured on one
#: 16-core hybrid CPU (16 physical cores, no SMT). It is a *cap*, so
#: a smaller machine still gets ``cpu_count`` and nothing changed for it. A 64-core CI box
#: running a body-bound suite is exactly the case where it will be wrong, and the answer for
#: that case is ``-n``, which overrides it completely and always did.
_DEFAULT_POOL = 4


def _flush_stdout() -> None:
    """Drain stdout so the next write, which goes to **stderr**, lands after it.

    Both command surfaces below split the two streams deliberately -- ids or failure sections
    on stdout, every human diagnostic on stderr -- and that split is only safe if each
    hand-off between them is flushed. When stdout is a terminal it is line-buffered and the
    order comes out right by accident; redirected to a file or a pipe it is *block*-buffered
    while stderr stays unbuffered, so every stderr write reaches the shared descriptor
    immediately and the buffered stdout blocks land on top of them at interpreter exit.

    A red run redirected with ``2>&1`` therefore printed its verdict inside its own
    ``FAILURES`` block, and through a pipe the position was buffer-size dependent -- correct
    on a small suite and buried on a large one, so a consumer reading the tail of a log for
    the outcome worked until it silently did not.

    Called at *every* stdout-to-stderr transition rather than once at the end, because the
    summary line is not the only stderr write on the path: ``worker_stderr``, the teardown
    errors, the ``Exit:`` banner, the ``stopping after N failures (-x)`` banner and
    ``--collect-only``'s ``N tests collected`` were all misplaced by the same mechanism.
    """
    sys.stdout.flush()


def _pool_size(workers: int | None) -> int:
    """The pool size: the caller's ``-n`` if they gave one, else :data:`_DEFAULT_POOL`.

    Capped by ``os.cpu_count()`` so a 2-core container never starts four interpreters, and
    clamped again on the Rust side to the number of files that actually need a worker -- a
    tree Tier S answers completely starts no pool at all.
    """
    if workers is not None and workers > 0:
        return workers
    return min(_DEFAULT_POOL, os.cpu_count() or 1)


#: Forces every file through a Python worker when set to ``"d"``, disabling the Rust static
#: collection tier (``src/engine/static_collect.rs``).
#:
#: Not a documented option and deliberately not a CLI flag: it exists so the **three-way
#: differential** can collect one tree twice -- once hybrid, once Tier D only -- and diff the
#: manifests against each other and against pytest. Tier D is the oracle, so a knob that turns
#: Tier S off is the only way to ask "did the static tier change the answer?", and that
#: question has to be askable from a subprocess, which is what makes it an environment
#: variable rather than a keyword argument. An unrecognised value means the default; see
#: ``src/engine/collect.rs::TierMode::from_wire`` for why a typo is not a usage error.
_COLLECT_TIER_ENV = "RUSTEST_COLLECT_TIER"

#: Turns the Tier S manifest cache (``.rustest_cache/manifest``) off when set to ``"off"``.
#:
#: The cache's twin of :data:`_COLLECT_TIER_ENV`, and an escape hatch for the same reason: a
#: cache that can only be trusted is not a cache that can be *debugged*. A user who suspects a
#: stale manifest -- or a maintainer bisecting one -- needs a way to ask for the answer
#: recomputed from source, from a subprocess, without deleting anything. Deleting
#: ``.rustest_cache`` also works and is the documented cure; this is the diagnosis.
#:
#: Not a CLI flag, for the same reason ``--no-cache`` is not one in most build tools: the
#: correct number of users who need it is small, and a flag would imply the cache is a choice
#: rather than an invariant of a correct run.
_MANIFEST_CACHE_ENV = "RUSTEST_MANIFEST_CACHE"

#: Turns assertion rewriting off when set to ``"off"``.
#:
#: The third escape hatch, and the one with the largest claim behind it: rewriting changes
#: the **bytecode a user's tests run as** (``python/rustest/_assertion_rewrite.py``). A user
#: whose suite behaves differently under rustest than under a plain ``python -c "import
#: test_mod"`` needs a way to ask "is it the rewriter?" from a subprocess, without editing
#: anything and without deleting a cache. It is also the control leg of the message
#: differential: the same file, run twice, with and without.
#:
#: Not a CLI flag, for the same reason the other two are not: the correct number of users who
#: need it is small, and a flag would suggest rewriting is a choice rather than how the engine
#: reports a failed assertion.
_ASSERT_REWRITE_ENV = "RUSTEST_ASSERT_REWRITE"


#: Labels a worker reports that are already whole reasons: a conftest that did not import, and the
#: native hook runtime's (``rustest._hookwire.REASON_PREFIX``, pinned equal by a test).
_WHOLE_REASONS: Final = (
    "rustest could not import ",
    "rustest's hook runtime: ",
    "the pytest plugin ",
)


class NeedsPytest(Exception):
    """The session uses pytest hooks rustest does not run; *reasons* names them.

    Raised by :func:`run` and :func:`collect_only` only when asked to (``pytest_fallback``),
    after the engine stopped at the collection barrier: nothing ran and nothing was printed --
    or, when a hook touched what rustest's hook runtime cannot answer while a test ran, after
    *discarded* results that the caller must say it is throwing away.
    Public in ``rustest.core`` (it is what ``run(pytest_fallback=True)`` documents raising) but
    not re-exported from ``rustest``: library callers default to ``False`` and never see it.
    """

    def __init__(self, labels: Sequence[str], discarded: int = 0) -> None:
        super().__init__(", ".join(labels))
        self.discarded = discarded
        self.reasons = [
            label
            if label.startswith(_WHOLE_REASONS)  # already a whole reason
            else f"{label} is a pytest hook rustest does not run"
            for label in labels
        ]
        # What `--no-pytest-fallback` would do: skip the hooks, unless a conftest failed to
        # import, in which case it is a collection error rather than a run.
        # A late hand-off's hooks did run: what they touched is the test's error instead.
        self.optout = (
            None
            if any(r.startswith("rustest could not import ") for r in self.reasons)
            else "the test during which a hook touched it reports an error"
            if discarded
            else "those hooks will not run"
        )


def collect_only(
    *,
    paths: Sequence[str],
    workers: int | None = None,
    keyword: str | None = None,
    mark_expr: str | None = None,
    codeblocks: bool | None = None,
    pytest_fallback: bool = False,
    hook_context: Mapping[str, object] | None = None,
    strict_markers: bool = False,
    conftest_args: Sequence[str] = (),
) -> int:
    """Collect with the engine, print node ids, and return pytest's exit code.

    This is the whole of ``rustest --collect-only``. It runs the engine end to end:
    config resolution -> file walk -> worker pool -> manifest.

    Output is shaped so stdout is a machine-readable node id list:

    * **stdout** -- one node id per line, in manifest order (which is pytest's collection
      order). Nothing else, ever: no summary, no banner, no blank lines.
    * **stderr** -- ``ERROR collecting <path>`` plus the indented message for each file
      that failed to import, then the ``N tests collected`` summary.

    That split is a deliberate departure from pytest, which puts its summary and its
    ``ERRORS`` section on stdout; the ids are the payload here and everything else is
    diagnostics.

    ``sys.executable`` is resolved *here* and handed to the Rust orchestrator, so the
    workers always run under the interpreter the user invoked -- the Rust side never
    guesses an interpreter, which would silently collect against the wrong environment.

    Args:
        paths: Files or directories to collect from. An **empty** sequence means "no path
            argument was given", which is what lets ``testpaths`` decide the roots exactly
            as it does under pytest; passing ``["."]`` is an explicit argument and
            suppresses ``testpaths``.
        workers: Collection pool size. ``None`` (and any non-positive value) means
            :data:`_DEFAULT_POOL`, capped by the CPU count; the Rust side clamps the pool
            to the number of files found.
        keyword: The raw ``-k`` expression, or ``None``. Applied inside collection, exactly
            where pytest applies it -- and, for the files the static tier answered, *before*
            any worker is spawned, so a fully static tree whose every test is deselected
            starts no interpreter. A file that failed to import still reports its error
            however aggressively the expression deselects, which is why a file the dynamic
            tier owns is never pruned before its worker has run.
        mark_expr: The raw ``-m`` expression, or ``None``.
        codeblocks: Collect python fences from ``.md`` files named as arguments. Tri-state:
            ``None`` means neither ``--codeblocks`` nor ``--no-codeblocks`` was passed, so
            ``[tool.rustest] codeblocks`` decides, off by default.
        pytest_fallback: Stop at the collection barrier and raise :class:`NeedsPytest` if a
            conftest or plugin defines a hook that can change what runs.  The CLI sets it;
            the library default is ``False``, which runs and prints the ``NOTE``.

    Returns:
        0 with tests, 5 with none (including "everything was deselected"), 2 when any file
        failed to import, 4 for a usage error (a missing path argument, an unusable config
        file, or a malformed ``-k``/``-m`` expression) and 3 for an orchestration failure.
    """

    # Everything that writes is inside the escaping scope, not just the node ids: a file
    # path or a traceback in an error message can be just as unencodable as an id, and a
    # crash while *reporting* a failure would be the worst place to leave one.
    def fetch(keyword: str | None, mark_expr: str | None) -> _Manifest:
        payload = rust.collect(
            os.getcwd(),
            list(paths),
            sys.executable,
            _pool_size(workers),
            keyword,
            mark_expr,
            codeblocks,
            os.environ.get(_COLLECT_TIER_ENV, "auto"),
            # `-p no:cacheprovider`: no cache directory is written, the manifest store included
            "off"
            if "cacheprovider" in cast("Any", (hook_context or {}).get("blocked_plugins", ()))
            else os.environ.get(_MANIFEST_CACHE_ENV, "auto"),
            pytest_fallback=pytest_fallback,
            hook_context=_hook_context_json(hook_context),
            strict_markers=strict_markers,
            conftest_args=list(conftest_args),
        )
        manifest = cast("_Manifest", json.loads(payload))
        return manifest

    with _escaping_unencodable_output():
        try:
            manifest = fetch(keyword, mark_expr)
            if (labels := manifest.get("pytest_fallback")) is not None and labels:
                raise NeedsPytest(labels)
            ids = [test["id"] for test in manifest["tests"]]
            deselected = manifest.get("deselected", 0)
        except ValueError as exc:
            # pytest's UsageError shape, including its `ERROR: file or directory not
            # found: x` and `ERROR: Wrong expression passed to '-k': ...` wording, which
            # the Rust side produces verbatim.
            print(f"ERROR: {exc}", file=sys.stderr)
            return _EXIT_USAGE_ERROR
        except RuntimeError as exc:
            # The pool itself failed (a worker died, protocol drift, an unusable
            # interpreter). Loud and distinct from a user error -- never a quietly empty
            # collection.
            print(f"INTERNALERROR: {exc}", file=sys.stderr)
            return _EXIT_INTERNAL_ERROR
        except Exception as exc:
            if (code := _ended_before_start(exc)) is None:
                raise
            return code

        return report_collection(ids, manifest.get("errors", []), deselected)


def _hook_context_json(context: Mapping[str, object] | None) -> str | None:
    """What the CLI knows that a conftest's hook may ask (``args``, ``options``, ``ini``), as the
    JSON ``rust.run`` / ``rust.collect`` carry to every worker's ``init`` unread."""
    return None if context is None else json.dumps(context, default=str)


def report_collection(
    ids: Sequence[str], errors: Sequence[_ManifestError], deselected: int = 0
) -> int:
    """Print a collection the way ``--collect-only`` does and return pytest's exit code.

    Shared with the pytest fallback, which takes its ids from a pytest run instead of the
    engine's manifest and must print exactly the same thing.
    """
    with _escaping_unencodable_output():
        # One `write` for the whole id list rather than 5 000 `print` calls.  Byte-identical
        # output (`print` is `write(x)` + `write("\n")` on a line-buffered-or-block-buffered
        # stream), and measurably cheaper: at 5 000 ids the loop cost ~55 ms of a ~270 ms
        # command, because each `print` re-enters the `TextIOWrapper` encode/newline path.
        # `sys.stdout` is used rather than `print(..., end="")` so the empty case writes
        # nothing at all instead of an empty string.
        if ids:
            _ = sys.stdout.write("".join(f"{node_id}\n" for node_id in ids))
        # The same stdout/stderr hand-off the run path has, and the same hazard: without this
        # a redirected `--collect-only` printed `N tests collected` *above* the ids it
        # counts. Unconditional -- an empty tree writes no ids but still has the flush, which
        # costs nothing and keeps the invariant from depending on `if ids`.
        _flush_stdout()
        for error in errors:
            print(f"ERROR collecting {error['path']}", file=sys.stderr)
            for line in error["message"].splitlines():
                print(f"  {line}", file=sys.stderr)
        print(_summary(len(ids), len(errors), deselected), file=sys.stderr)

    # The same three branches as `src/engine/execute.rs::exit_code` with `failures = 0`, which
    # is what a collect-only run always has: collection errors outrank everything, then
    # "nothing left" -- counted *after* deselection, which is why `-k nomatch` is 5 and not
    # 0. Kept here rather than read back off the manifest because collection produces no
    # `exit_code` field. Each branch is diffed against real pytest in
    # `python/tests/test_collect_cli.py` (`..._exits_5`, `..._exits_2_and_names_the_file`,
    # `test_deselecting_everything_exits_5_and_says_how_many`, and
    # `test_selection_does_not_suppress_a_collection_error` for the precedence).
    if errors:
        return _EXIT_INTERRUPTED
    if not ids:
        return _EXIT_NO_TESTS_COLLECTED
    return _EXIT_OK


def terminal_columns(fallback: int = 80) -> int:
    """``shutil.get_terminal_size().columns``, **without importing shutil**.

    A line-for-line port of ``shutil.get_terminal_size`` (CPython 3.14 ``Lib/shutil.py``),
    narrowed to the columns half: read ``COLUMNS`` from the environment, and only if it is
    absent or non-positive ask ``os.get_terminal_size(sys.__stdout__.fileno())``, falling back
    when stdout is ``None``, closed, detached, not a terminal, or the platform does not
    support the query.

    **Why a port and not the import.** ``shutil`` is ~50-70 ms on the reference machine — it
    pulls ``bz2``, ``lzma``, ``zlib`` and ``zstd`` at module scope for its archive support,
    none of which has anything to do with terminal size — and the function it is wanted for is
    three lines over ``os``, which is already imported and whose ``get_terminal_size`` is a
    builtin. The measured cost mattered because ``argparse`` reaches the same function on
    *every* rustest invocation (see :class:`_LazyHelpFormatter`), so deferring the import was
    not enough; it had to stop happening.

    The semantics are shutil's, deliberately, so behaviour under ``COLUMNS=…``, under a pipe,
    and under a detached stdout is unchanged from what every previous release did.
    """
    try:
        columns = int(os.environ["COLUMNS"])
    except (KeyError, ValueError):
        columns = 0
    if columns > 0:
        return columns
    stdout = sys.__stdout__
    if stdout is None:
        return fallback
    try:
        # `sys.__stdout__` rather than `sys.stdout`: the worker rebinds `sys.stdout` to
        # stderr, and a captured stream has no fileno at all. shutil asks the same object.
        columns = os.get_terminal_size(stdout.fileno()).columns
    except (AttributeError, ValueError, OSError):
        return fallback
    return columns or fallback


def _terminal_width() -> int:
    """The console width, by pytest's own rule (`_pytest/_io/terminalwriter.py`).

    The floor is pytest's, not caution: ``get_terminal_width`` comments that "the Windows
    ``get_terminal_size`` may be bogus" and rounds anything under 40 back up to 80. Without
    it a console that reports 4 columns turns every separator into a bare ``==``.
    """
    width = terminal_columns()
    return 80 if width < 40 else width


def _sep(sepchar: str, title: str | None = None) -> str:
    """One separator line, a port of ``_pytest/_io/terminalwriter.py::TerminalWriter.sep``.

    ``=`` rules off a section (``=== FAILURES ===``) and ``_`` heads one failure inside it
    (``___ test_bad ___``) — probed from ``pytest`` 8.4.2 rather than transcribed, and the
    arithmetic is ported line for line so the result is the same *width* pytest would emit:
    the title is centred in ``fullwidth`` columns and a final ``sepchar`` is added when one
    more fits.

    **The ``win32`` subtraction is pytest's**, with pytest's reason: writing in the last
    column of a Windows console wraps invisibly, so it keeps one column in hand. Dropping it
    would put every separator one character past pytest's on the platform this repository is
    developed on, which is exactly where such a difference goes unnoticed.
    """
    fullwidth = _terminal_width()
    if sys.platform == "win32":
        fullwidth -= 1
    if title is not None:
        fill = sepchar * max((fullwidth - len(title) - 2) // (2 * len(sepchar)), 1)
        line = f"{fill} {title} {fill}"
    else:
        line = sepchar * (fullwidth // len(sepchar))
    if len(line) + len(sepchar.rstrip()) <= fullwidth:
        line += sepchar.rstrip()
    return line


def _headline(test: _ReportTest) -> str:
    """The title of one failure block: pytest's ``TestReport.head_line``.

    pytest heads each block with the report's *domain* — the node id with the file path
    removed and the remaining ``::`` separators written as ``.``, so
    ``test_a.py::TestBox::test_method`` becomes ``TestBox.test_method``
    (``_pytest/reports.py``, ``head_line``; probed: a class method prints
    ``TestX.test_fail``). The full id is not lost — the ``short test summary info`` section
    below carries it verbatim, which is also where pytest puts it.
    """
    node_id = test["id"]
    _, separator, domain = node_id.partition("::")
    return (domain if separator else node_id).replace("::", ".")


def _format_duration(seconds: float) -> str:
    """pytest's ``in <n>s`` tail, from ``_pytest/_io/terminalwriter.py::format_session_duration``.

    Two decimals under a minute; a bracketed ``H:MM:SS`` is appended above it, because
    ``in 3754.10s`` is not a number anyone reads. The threshold and both spellings are
    pytest's.
    """
    if seconds < 60:
        return f"{seconds:.2f}s"
    import datetime

    return f"{seconds:.2f}s ({datetime.timedelta(seconds=int(seconds))})"


def terminal_summary_lines(ops: Sequence[Sequence[object]]) -> list[str]:
    """A ``pytest_terminal_summary``'s output, from the operations its reporter recorded:
    ``section`` / ``write_sep`` as pytest's separator line, ``write_line`` / ``line`` as text."""
    lines: list[str] = []
    for op in ops:
        if op and op[0] == "sep":
            title = op[2] if len(op) > 2 else None
            lines.append(_sep(str(op[1]), None if title is None else str(title)))
        elif op and op[0] == "line":
            lines.append(str(op[1]) if len(op) > 1 else "")
    return lines


def _print_terminal_summary(ops: Sequence[Sequence[object]]) -> None:
    for line in terminal_summary_lines(ops):
        print(line)


def _print_failure_sections(
    tests: Sequence[_ReportTest],
    warnings: Sequence[tuple[str, str]] = (),
    summary: Sequence[Sequence[object]] = (),
) -> None:
    """pytest's failure report: ``ERRORS``, then ``FAILURES``, then the short summary.

    Structural parity, not byte parity. Each block carries the ``message`` the worker sent,
    which is a formatted traceback produced by the worker's own ``traceback`` call rather
    than by pytest's ``ExceptionInfo`` machinery — so the *frames* inside a block are worded
    rustest's way and always will be. What is reproduced is the part a reader navigates by:
    the two section rules, one underscore-headed block per failing test, and the
    ``short test summary info`` list of full node ids.

    The order is pytest's, probed on a tree with one of each: ``ERRORS`` first (a test that
    never ran is a different question from one that ran and failed), then ``FAILURES``, then
    a short summary that lists **failures before errors** — pytest's default ``-r`` value is
    ``fE`` and the section is emitted in that character order
    (``_pytest/terminal.py::short_test_summary``).

    the engine's blocks head with a phase-neutral ``ERROR <domain>`` where pytest writes
    ``ERROR at setup of <domain>``. The wire carries one *reduced* status per test and not
    the phase that produced it, so naming a phase here would be a guess; ``at setup of`` is
    right far more often than not, which is precisely what makes guessing it a bad idea.

    *warnings* (:func:`_warning_groups`) are printed between ``FAILURES`` and the short
    summary, which is where pytest's ``warnings summary`` falls.
    """
    failed = [test for test in tests if test["status"] == "failed"]
    errored = [test for test in tests if test["status"] == "error"]
    # A teardown that failed is an error of its own, beside the test's status, and pytest's
    # block says so: `ERROR at teardown of test_a`.
    torn = [test for test in tests if "teardown_error" in test]
    blocks = [
        (
            "ERRORS",
            [("ERROR ", test, test.get("message")) for test in errored]
            + [("ERROR at teardown of ", test, test.get("teardown_error")) for test in torn],
        ),
        ("FAILURES", [("", test, test.get("message")) for test in failed]),
    ]
    for title, group in blocks:
        if not group:
            continue
        print(_sep("=", title))
        for prefix, test, message in group:
            print(_sep("_", f"{prefix}{_headline(test)}"))
            if message is not None and message:
                print(message.rstrip("\n"))
    _print_warnings_summary(warnings)
    # Where pytest's terminal reporter calls `pytest_terminal_summary`: after the failures
    # and the warnings summary, before the short test summary.
    _print_terminal_summary(summary)
    if not failed and not errored and not torn:
        return
    print(_sep("=", "short test summary info"))
    for test in (*failed, *errored):
        print(f"{test['status'].upper()} {test['id']}")
    for test in torn:
        print(f"ERROR {test['id']}")


class _CoverageRun:
    """``--cov`` seen from the orchestrator: the wire value, the scratch directory, the report.

    A context manager, because the per-worker data files must outlive the run and **not**
    outlive the report: they are intermediate state in a directory this process created, and
    leaving them behind on a failed run would seed the next run's ``combine`` with a previous
    run's lines.

    :meth:`disabled` is the no-coverage instance and is what every ordinary run gets. It holds
    no directory, sends ``None`` on the wire, and renders nothing -- so the coverage path costs
    a run without ``--cov`` one object allocation and two `if`s.
    """

    def __init__(
        self,
        sources: list[str] | None,
        reports: list[tuple[str, str | None]],
        data_dir: str | None,
        fail_under: float | None = None,
    ) -> None:
        super().__init__()
        self._sources: list[str] | None = sources
        self._reports: list[tuple[str, str | None]] = reports
        self._data_dir: str | None = data_dir
        self._fail_under: float | None = fail_under

    @classmethod
    def disabled(cls) -> _CoverageRun:
        return cls(None, [], None)

    @classmethod
    def prepare(
        cls,
        cov: Sequence[str] | None,
        cov_report: Sequence[str] | None,
        paths: list[str],
        fail_under: float | None = None,
    ) -> _CoverageRun:
        """Validate the options, resolve the sources, and make the scratch directory.

        Raises `ValueError` for every user-facing mistake -- an unknown report type, a
        ``--cov=PATH`` that is not a directory, a missing ``coverage`` install -- so the caller
        can answer with pytest's usage exit code before a single worker is spawned.

        The rootdir a bare ``--cov`` resolves to is obtained from
        :func:`rustest.rust.resolve_config`, i.e. from the **same** resolver the run itself
        will use, rather than from ``os.getcwd()``. They differ for every run started below a
        config file, and a coverage report scoped to the wrong tree is not obviously wrong when
        you read it.
        """
        if cov is None:
            return cls.disabled()

        from ._coverage import (
            branch_refusal,
            config_requests_branch,
            parse_report_spec,
            require_coverage,
            resolve_sources,
        )

        require_coverage()
        # `branch = True` in `.coveragerc` / `[tool.coverage.run]` is the *second* door into a
        # request rustest cannot honour, and the dangerous one: `--cov-branch` is visible on the
        # command line, a config file set a year ago is not. Refused here, before a worker is
        # spawned, so it costs a usage error rather than a full run whose number overstates
        # coverage. `combine_and_report` passes `branch=False` explicitly as the structural half.
        if config_requests_branch():
            raise ValueError(branch_refusal("branch = True in the coverage configuration"))
        reports = [parse_report_spec(spec) for spec in (cov_report or ["term"])]
        rootdir = cast("str", json.loads(rust.resolve_config(os.getcwd(), paths))["rootdir"])
        sources = resolve_sources(cov, rootdir)

        import tempfile

        return cls(sources, reports, tempfile.mkdtemp(prefix="rustest-cov-"), fail_under)

    @property
    def wire(self) -> str | None:
        """The ``coverage`` argument for ``rust.run`` -- `None` when coverage is off.

        A JSON object matching ``src/engine/protocol.rs::CoverageWire`` exactly, because it *is*
        that object: the Rust boundary parses it with `serde` and forwards it onto every
        worker's ``init`` line unchanged, so there is one description of the shape rather than
        a Python encoder and a Rust decoder free to drift.
        """
        if self._sources is None or self._data_dir is None:
            return None
        return json.dumps(
            {
                "sources": [_posix(source) for source in self._sources],
                "data_dir": _posix(self._data_dir),
            },
            separators=(",", ":"),
        )

    def render(self, stream: Any) -> bool:
        """Combine the workers' data files and write the requested reports. Returns whether the
        total is below ``--cov-fail-under``, which fails a run that was otherwise green.

        Errors are **reported, not raised**: the exit code belongs to the tests. A coverage
        report that cannot be produced is a loud line on stderr next to a test result that is
        still true.
        """
        if self._sources is None or self._data_dir is None:
            return False
        from ._coverage import combine_and_report

        try:
            return combine_and_report(
                fail_under=self._fail_under,
                data_dir=self._data_dir,
                sources=self._sources,
                # coverage.py's own default name and location, so `coverage html` or
                # `coverage report` after a `rustest --cov` run works with no arguments.
                data_file=os.path.abspath(".coverage"),
                reports=self._reports,
                stream=stream,
            )[1]
        except Exception as exc:  # noqa: BLE001 - a broken report must not change the verdict
            print(f"ERROR: could not produce the coverage report: {exc}", file=sys.stderr)
            # pytest-cov counts an unproducible report as a total of 0: a threshold fails.
            threshold = self._fail_under
            if threshold is None:
                try:
                    import coverage

                    threshold = coverage.Coverage(data_file=None).config.fail_under
                except Exception:  # noqa: BLE001 - no config to read: no threshold
                    threshold = 0
            return bool(threshold)

    def cleanup(self) -> None:
        if self._data_dir is None:
            return
        import shutil

        shutil.rmtree(self._data_dir, ignore_errors=True)
        self._data_dir = None

    def __enter__(self) -> _CoverageRun:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.cleanup()


class _DisplayError(Exception):
    """A progress display raised: a bug in rustest, never the user's usage error."""


def _guarded(display: Callable[[str, object], None]) -> Callable[[str, object], None]:
    """*display* as the engine's callback, with its exceptions kept apart from ``rust.run``'s.

    ``rust.run`` re-raises whatever the callback raised, and ``core.run`` maps ``ValueError``
    to a usage error and ``RuntimeError`` to an internal one. A display bug must not borrow
    either meaning, so it arrives as :class:`_DisplayError` and surfaces as a traceback.
    ``KeyboardInterrupt`` is not an ``Exception`` and passes through untouched.
    """

    def on_event(kind: str, payload: object) -> None:
        try:
            display(kind, payload)
        except Exception as exc:
            raise _DisplayError(f"the progress display failed on {kind!r}") from exc

    return on_event


def _posix(path: str) -> str:
    """Absolute path with forward slashes -- the spelling every worker wire field uses."""
    return os.path.abspath(path).replace("\\", "/")


#: The public ``rustest.run()`` entry point, and a breaking change from the pre-rewrite API.
#:
#: Before the rewrite this name took ``pattern``, ``capture_output``, ``pytest_compat``,
#: ``ascii`` and ``no_color``, and returned a ``rustest.reporting.RunReport`` object. That
#: engine is deleted, and with it the report model only its Rust half could produce.
#:
#: It is the engine entry point directly rather than a translating wrapper, deliberately. A
#: shim mapping the old keywords onto the new ones would accept ``pytest_compat=False`` and
#: silently do the opposite (the compatibility shim is unconditional now), and would return
#: an exit code where the caller's type annotation says ``RunReport``. Both are the
#: quiet-wrong-answer class this project refuses. A caller on the old signature gets an
#: immediate ``TypeError`` naming the keyword instead — see CHANGELOG.md for the mapping.
#: Where ``--affected`` takes a run's report from: a file would have to be written and read back.
report_sink: Callable[[Mapping[str, Any]], None] | None = None


def run(
    *,
    paths: Sequence[str],
    workers: int | None = None,
    keyword: str | None = None,
    mark_expr: str | None = None,
    report_json: str | None = None,
    fail_fast: bool = False,
    max_fail: int = 0,
    last_failed_mode: str = "none",
    capture: bool = True,
    codeblocks: bool | None = None,
    verbosity: int = 0,
    cov: Sequence[str] | None = None,
    cov_report: Sequence[str] | None = None,
    cov_fail_under: float | None = None,
    llm: bool = False,
    llm_full: bool = False,
    color: str = "auto",
    ascii: bool = False,
    pytest_fallback: bool = False,
    hook_context: Mapping[str, object] | None = None,
    strict_markers: bool = False,
    conftest_args: Sequence[str] = (),
    hand_files: Callable[[list[str], str, tuple[str, int, str, bool] | None], str | None]
    | None = None,
) -> int:
    """Run tests with the engine and return pytest's exit code.

    This is the whole of a default ``rustest <paths>``.  It runs the engine end to end:
    config resolution, the file walk, a worker pool that collects and then stays alive to
    execute, with ``-k``/``-m`` selection and ``--lf``/``--ff`` reordering in between.

    Output is a three-rung ladder -- pytest's own verbosity ladder, narrowed to three rungs:

    * ``verbosity < 0`` (``-q``) -- the failure report and the summary line, with progress
      reduced to pytest's bare letters.  **Not** "the summary line and nothing else":
      pytest's ``-q`` keeps ``FAILURES`` and ``short test summary info``, and a quiet
      run that names no failing node is undiagnosable.
    * ``verbosity == 0`` (default) -- plus pytest's failure report: an ``ERRORS`` section, a
      ``FAILURES`` section, and a ``short test summary info`` list of node ids
      (:func:`_print_failure_sections`), which is what makes a red run diagnosable from a
      terminal without ``--report-json``.
    * ``verbosity > 0`` (``-v``) -- progress is one line per test in pytest's verbose wording
      (``PASSED``/``FAILED``/``SKIPPED (reason)``/``XFAIL``/``XPASS``/``ERROR``).

    Progress is written live to stdout while the run is in flight, by one of two displays.
    On a terminal, :class:`rustest._rich_progress.RichProgress`: a ``rich`` live region with a
    row per file in flight, each finished file as a ``✓``/``✗`` line, failures with source
    context, and a glyph summary (``-v`` lists every test, ``-q`` keeps only the overall bar).
    Anywhere else (a pipe, a file, CI), :class:`rustest._progress.Progress`: pytest's serial
    progress lines, byte for byte, in manifest order whatever the pool size -- the format
    tools parse. ``--llm`` uses neither.

    ``llm`` replaces that ladder wholesale with JSONL (:mod:`rustest._llm`); see the argument
    notes below and ``docs/guide/llm-output.md``.

    The summary line carries pytest's ``in <n>s`` tail. Everything before the tail stays
    byte-identical to pytest's own summary line, which is what the differential tests
    compare; the tail is stripped there because a duration is not a claim about outcomes.

    The stream split is deliberate and unchanged from the ``--v2`` days: **stdout** carries
    the per-test lines and the failure blocks (the payload), **stderr** carries collection
    errors, whatever the workers wrote, and the summary (the diagnostics) -- so
    ``rustest ... > results`` keeps a grep-able file.

    Args:
        paths: Files or directories to run. An **empty** sequence means "no path argument
            was given", which lets ``testpaths`` decide the roots exactly as under pytest.
        workers: Pool size. ``None`` means :data:`_DEFAULT_POOL`, capped by the CPU
            count; the Rust side clamps it to the number of files found.
        keyword: The raw ``-k`` expression, or ``None``.
        mark_expr: The raw ``-m`` expression, or ``None``.
        report_json: Where to write the schema-v2 JSON report, or ``None``.
        fail_fast: ``-x`` -- stop dispatching after the first failure.
        max_fail: ``--maxfail=N`` -- stop dispatching after N failures; 0 is no limit.
        last_failed_mode: ``"none"``, ``"only"`` (``--lf``) or ``"first"`` (``--ff``).
        capture: ``False`` for ``-s``; the workers stop redirecting a test's streams.
        codeblocks: Collect python fences from ``.md`` files named as arguments. Tri-state:
            ``None`` means neither ``--codeblocks`` nor ``--no-codeblocks`` was passed, so
            ``[tool.rustest] codeblocks`` decides, off by default.
        verbosity: ``-1`` for ``-q``, ``0`` default, ``1`` for ``-v``.
        cov: ``--cov`` values -- source directories, with ``""`` for a bare ``--cov`` (the
            rootdir).  ``None`` means no coverage at all, which is the only value that leaves
            the workers with no ``sys.monitoring`` tool registered.
        cov_report: ``--cov-report`` values, pytest-cov's grammar (``term``, ``term-missing``,
            ``html[:DIR]``, ``xml[:PATH]``, ...); ``term`` when a ``--cov`` run gives none,
            matching pytest-cov's default.
        cov_fail_under: ``--cov-fail-under``; ``None`` falls back to coverage.py's own
            ``fail_under``. A total below it turns an exit 0 or 5 into 1.
        llm: ``--llm`` -- replace **all** of the human output above with JSONL on stdout
            (:mod:`rustest._llm`).  The ladder still applies, one rung shifted: ``-q`` drops
            captures, ``-v`` adds skip lines.  Everything that has no JSONL representation --
            the workers' own stderr, a ``pytest.exit()`` banner, a coverage table -- moves to
            **stderr**, so stdout is JSONL and nothing else.
        color: ``--color`` -- ``auto``, ``yes``/``always`` or ``no``/``never``; pytest's rule
            (then ``PY_COLORS``, ``NO_COLOR``, ``FORCE_COLOR``, a terminal) when ``auto``.
        ascii: ``--ascii`` -- draw the terminal display with ASCII only. Also chosen when
            stdout's encoding cannot carry the display's glyphs.
        pytest_fallback: Stop at the collection barrier and raise :class:`NeedsPytest` if a
            conftest or plugin defines a hook that can change what runs (nothing has run
            and nothing is printed).  The CLI sets it; the library default is ``False``,
            which runs and prints the ``NOTE``.
        llm_full: ``--llm-full`` -- with *llm*, keep captures whole instead of truncating
            them to the last :data:`rustest._llm.CAPTURE_MAX_LINES` lines.  Inert without it,
            which is why the CLI refuses the combination rather than accepting it silently.
        hand_files: B-lite's runner (``_fallback.run_files`` bound to the session): test files
            that use ``pytester`` run under one pytest subprocess first. ``None``: such a file
            hands the whole session to pytest.

    Returns:
        pytest's exit code: 0 clean, 1 failures (or errors, or an unattributable teardown
        failure), 2 collection errors, 5 nothing collected, 4 for a usage error and 3 for
        an orchestration failure.
    """
    try:
        coverage = _CoverageRun.prepare(cov, cov_report, list(paths), cov_fail_under)
    except ValueError as exc:
        # `--cov` argument errors are pytest's usage errors, and they are raised **before**
        # any worker is spawned: a bad `--cov-report` spelling must cost a line, not a run.
        print(f"ERROR: {exc}", file=sys.stderr)
        return _EXIT_USAGE_ERROR

    with _escaping_unencodable_output(), coverage:
        # Live progress on stdout, fed by the engine as results arrive: the `rich` display on
        # a terminal, pytest's lines anywhere else.  Built inside the escaping scope, so the
        # streams `rich` captures are the reconfigured ones.  Imported here and nowhere else:
        # `import rustest`, `--collect-only`, `--llm` (whose stdout is JSONL and nothing else)
        # and the workers never load either, and a piped run never loads `rich`.  Both finish
        # their output on the engine's `done` event, before the failure sections below.
        display: Progress | RichProgress | None = None
        rich: RichProgress | None = None
        if not llm:
            from ._progress import is_terminal

            if is_terminal(sys.stdout):
                from ._rich_progress import RichProgress, make_console, wants_ascii

                display = rich = RichProgress(
                    make_console(sys.stdout, color),
                    make_console(sys.stderr, color),
                    verbosity=verbosity,
                    ascii=wants_ascii(sys.stdout, ascii),
                    cwd=os.getcwd(),
                )
            else:
                from ._progress import Progress, use_color

                display = Progress(
                    sys.stdout,
                    verbosity=verbosity,
                    width=_terminal_width(),
                    cwd=os.getcwd(),
                    capture=capture,
                    color=use_color(sys.stdout, color),
                )
        # The session's `pytest-<n>`, picked once here for every worker (`_basetemp`). Always
        # replaced: a rustest run inside a test must not reuse the outer session's.
        # A temp root pytest could not use either is not the session's error: it is the
        # error of the tests that use `tmp_path`, raised by their worker (pytest is lazy).
        from . import _basetemp

        outer = os.environ.get(_basetemp.ENV)
        try:
            os.environ[_basetemp.ENV] = str(_basetemp.session_basetemp())
        except OSError:
            _ = os.environ.pop(_basetemp.ENV, None)
        try:
            try:
                payload = rust.run(
                    os.getcwd(),
                    list(paths),
                    sys.executable,
                    _pool_size(workers),
                    keyword,
                    mark_expr,
                    fail_fast,
                    max_fail,
                    last_failed_mode,
                    not capture,
                    codeblocks,
                    os.environ.get(_ASSERT_REWRITE_ENV, "auto"),
                    coverage.wire,
                    on_event=None if display is None else _guarded(display),
                    pytest_fallback=pytest_fallback,
                    hook_context=_hook_context_json(hook_context),
                    strict_markers=strict_markers,
                    conftest_args=list(conftest_args),
                    on_handoff=hand_files,
                )
            finally:
                # Before anything below prints, on every way out -- a live region left
                # running would keep the cursor hidden after the process exits.
                if display is not None:
                    display.close()
                # The session's directory is released when its run ends (an unused one goes,
                # so a hand-off below costs pytest no number), and an outer run's is restored.
                _basetemp.release()
                if outer is None:
                    _ = os.environ.pop(_basetemp.ENV, None)
                else:
                    os.environ[_basetemp.ENV] = outer
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return _EXIT_USAGE_ERROR
        except RuntimeError as exc:
            print(f"INTERNALERROR: {exc}", file=sys.stderr)
            return _EXIT_INTERNAL_ERROR
        except KeyboardInterrupt:
            # Ctrl-C reaches here either out of the progress callback (the engine stops
            # dispatching, lets the workers finish their batch, and re-raises) or while
            # blocked in `rust.run` with no callback (`--llm`).  No report exists, so there is
            # nothing to render: say so on stderr and exit with pytest's INTERRUPTED code.
            _flush_stdout()
            print("Interrupted: KeyboardInterrupt", file=sys.stderr)
            return _EXIT_INTERRUPTED
        except Exception as exc:
            if (code := _ended_before_start(exc)) is None:
                raise
            return code

        report = cast("_RunReport", json.loads(payload))
        if (labels := report.get("pytest_fallback")) is not None and labels:
            raise NeedsPytest(labels, report.get("discarded", 0))
        if report_sink is not None:
            report_sink(report)

        # Written before anything is printed, so a report exists even if rendering the
        # summary somehow fails -- the conformance harness treats a missing report as a
        # harness fault rather than a case outcome.
        if report_json is not None:
            from pathlib import Path

            Path(report_json).write_text(json.dumps(report, indent=2), encoding="utf-8")

        tests = report["tests"]

        # `--llm` is a **replacement** renderer, not an addition: every branch below that
        # writes to stdout is skipped, and the three diagnostics that have no JSONL line
        # (`worker_stderr`, the `Exit:` banner, a coverage table) keep going to stderr, where
        # they already were or where they are moved to. The result is that `rustest --llm`
        # redirected to a file is a valid JSONL document with nothing to strip -- which is the
        # only property that makes the mode worth having.
        def apply_coverage(stream: Any) -> None:
            # pytest-cov's `session.testsfailed += 1`: a green (or empty) run then exits 1.
            # The JSON report was written before the verdict could change, so it is rewritten.
            if coverage.render(stream) and report["exit_code"] in (0, 5):
                report["exit_code"] = 1
                if report_json is not None:
                    from pathlib import Path

                    Path(report_json).write_text(json.dumps(report, indent=2), encoding="utf-8")

        if llm:
            from ._llm import render as _render_llm

            # Before the JSONL: its summary line carries the exit code a threshold can change.
            apply_coverage(sys.stderr)

            # Collection errors, teardown errors, the failure sections, the `stopping after N
            # failures` banner and the summary line are all *inside* the report, so the
            # renderer emits them as lines rather than this function printing them twice.
            _render_llm(report, verbosity=verbosity, full=llm_full)
            # The JSONL document is stdout's; everything below this point is stderr's.
            _flush_stdout()
        else:
            # Printed at **every** rung, including ``-q``.  pytest's ``-q`` drops the
            # session banner and condenses progress; it does not drop the failure report
            # (probed against pytest 8.4.2: `pytest -q` on a red run still emits FAILURES
            # and short test summary info).  Gating this on ``verbosity >= 0`` made
            # ``rustest -q`` print a bare summary line and nothing else, so a quiet red run
            # named no node and carried no traceback -- undiagnosable without re-running at
            # a different verbosity, and a divergence from the oracle on the one rung a CI
            # pipeline is most likely to use.
            warning_groups = _warning_groups(report)
            summary = report.get("terminal_summary", [])
            if rich is not None:
                rich.failures(tests)
                rich.warnings(warning_groups)
                _print_terminal_summary(summary)
                rich.short_summary(tests)
            else:
                _print_failure_sections(tests, warning_groups, summary)

            # Last stdout write of the human renderer; the collection errors immediately
            # below, and every diagnostic after them, are stderr's.
            _flush_stdout()

            if rich is not None:
                rich.collection_errors(report["collection_errors"])
            else:
                for error in report["collection_errors"]:
                    print(f"ERROR collecting {error['path']}", file=sys.stderr)
                    for line in error["message"].splitlines():
                        print(f"  {line}", file=sys.stderr)

        # Never graded, never discarded: boundary teardown output lands here on runs that
        # are entirely green -- and, under ``-s``, so does every test's own output.  It stays
        # on stderr under ``--llm`` too: it is arbitrary user text with no field to put it in,
        # and inventing one would make every ``print`` in a teardown a JSON line.
        for chunk in report.get("worker_stderr", []):
            print(chunk, file=sys.stderr, end="" if chunk.endswith("\n") else "\n")
        for note in report.get("notes", []):
            print(note, file=sys.stderr)
        if not llm:
            for failure in report.get("teardown_errors", []):
                print(f"ERROR {failure}", file=sys.stderr)

        session_exit = report.get("session_exit")
        if session_exit is not None and session_exit:
            # The worker already wrote pytest's `Exit: <reason>` banner into its stderr; this
            # forwards it verbatim rather than re-wording the user's own reason.
            print(session_exit, file=sys.stderr)

        if bool(report.get("stopped_early")) and not bool(session_exit) and not llm:
            # pytest's own wording, from the ``!!!! stopping after 1 failures !!!!`` banner
            # ``_pytest/main.py`` puts on the terminal when ``maxfail`` trips.  Without it a
            # ``-x`` run looks like a suite that simply has fewer tests than it does.  Under
            # ``--llm`` the same fact is the summary line's ``stopped_early`` field.
            stopped = report["summary"]["failed"] + report["summary"]["error"]
            print(f"stopping after {stopped} failures (-x)", file=sys.stderr)

        # The tail is pytest's, and so is the fact that it is *appended* rather than made
        # part of `_run_summary`: the counts are a claim about outcomes and the duration is
        # not, which is why every parity comparison in the suite strips it. `summary.duration`
        # is the orchestrator's wall clock over the staged run (`src/engine/execute.rs`), so it
        # excludes interpreter startup where pytest's includes its own session setup.
        # Rendered **before** the summary line and on **stdout**, which places it where
        # pytest-cov puts it: its `pytest_terminal_summary` hook runs after the failure
        # sections and the short test summary, and before pytest's own `= N passed =` line.
        # A report that cannot be produced is a loud line, not a verdict -- except under a
        # fail-under threshold, which it fails, as pytest-cov's does (total 0).
        #
        # Under ``--llm`` it goes to **stderr** instead: a coverage table is a human artefact
        # with no JSONL line, and writing it to stdout would put non-JSON in the middle of the
        # document. `--cov --llm` is therefore a legal, useful combination rather than a
        # refused one -- the table lands where the rest of the diagnostics do.
        #
        # That "before the summary line" ordering is a claim about two *different* streams,
        # and what makes it true is the `_flush_stdout()` below, not the order of the calls.
        # Redirected stdout is block-buffered and stderr is not, so without the flush the
        # summary reaches the descriptor first and the table lands after it -- see
        # :func:`_flush_stdout` for the full mechanism.
        if not llm:
            apply_coverage(sys.stdout)
        _flush_stdout()

        if not llm and not bool(report.get("session_end_error")):
            # A session-end hook that raised ends pytest before its summary line (the traceback
            # is in `worker_stderr`, above).
            #
            # The sentinel's job under ``--llm``; there is exactly one summary per run and it
            # is the JSONL one.
            #
            # **stderr is deliberate, and it is kept.** pytest puts its entire terminal report
            # on stdout and so has no ordering hazard here at all; rustest's summary is on
            # stderr because that is this surface's convention for every human diagnostic --
            # `--collect-only` is the load-bearing case, where node ids go to stdout and
            # its summary goes to stderr so `rustest --collect-only | xargs` gets a clean
            # list. Worth being exact about what the split does *not* buy, since it invites
            # the wrong justification: `--report-json` writes a file and never touches stdout,
            # and on a red run stdout already carries the human `FAILURES` block, so this is
            # not what keeps stdout machine-readable. `--llm` is, and it suppresses this line
            # outright rather than moving it.
            #
            # What the choice costs is that the ordering has to be maintained by hand, which
            # is the `_flush_stdout()` calls above.
            if rich is not None:
                counts = _summary_counts(report["summary"], len(report["collection_errors"]))
                rich.summary(counts, report["summary"]["duration"])
                return report["exit_code"]
            summary_line = _run_summary(report["summary"], len(report["collection_errors"]))
            tail = _format_duration(report["summary"]["duration"])
            text = f"{summary_line} in {tail}"
            from ._progress import main_color, paint, use_color

            if use_color(sys.stderr, color):
                seen = {name for name, count in report["summary"].items() if count}
                if report["collection_errors"]:
                    seen.add("error")
                text = paint(text, main_color(seen, last=True))
            print(text, file=sys.stderr)

    return report["exit_code"]
