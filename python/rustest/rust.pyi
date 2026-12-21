"""Type stubs for the rustest Rust extension module.

The extension exposes the engine's boundary, and ``--affected``'s audit filter. The event classes,
``PyRunReport``/``PyTestResult``/``CollectionError`` and ``run``/``getfixturevalue`` that used
to be declared here belonged to the v1 engine, deleted in Phase 4 Task 2.
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

def static_stdlib_allowlist() -> list[str]:
    """The stdlib modules Tier S treats as import-safe (``src/engine/static_collect.rs``)."""
    ...

def resolve_config(invocation_dir: str, args: Sequence[str]) -> str:
    """Resolve the v2 rootdir + ini configuration, returned as a JSON object string.

    Internal debug surface for the engine core (see ``src/engine/py.rs``). ``invocation_dir`` must
    be absolute. The JSON object has the keys ``rootdir`` (absolute posix path),
    ``config_file`` (absolute posix path or ``null``), ``testpaths``, ``python_files``,
    ``python_classes``, ``python_functions``, ``norecursedirs``, ``addopts``,
    ``pythonpath`` (absolute posix paths) and ``markers``. Raises ``ValueError`` for a
    relative ``invocation_dir`` or an unusable config file.
    """
    ...

def collect(
    invocation_dir: str,
    args: Sequence[str],
    python_executable: str,
    workers: int,
    keyword: str | None = ...,
    mark_expr: str | None = ...,
    codeblocks: bool | None = ...,
    collect_tier: str = ...,
    cache_mode: str = ...,
    pytest_fallback: bool = ...,
    hook_context: str | None = ...,
    strict_markers: bool = ...,
    conftest_args: list[str] = ...,
) -> str:
    """Collect tests with the engine; returns a ``CollectionManifest`` JSON string.

    Backs ``rustest --collect-only`` (see ``python/rustest/core.py``). ``invocation_dir``
    must be absolute; ``args`` are raw CLI path arguments, and an empty list lets
    ``testpaths`` decide the roots. ``python_executable`` is the interpreter the collection
    workers run under (``sys.executable``) -- the Rust side never guesses one.
    ``workers`` is the pool size, clamped to ``[1, number of files]``. ``codeblocks`` is
    tri-state: ``None`` means neither ``--codeblocks`` nor ``--no-codeblocks`` was passed, so
    ``[tool.rustest] codeblocks`` decides, off by default. ``keyword`` and
    ``mark_expr`` are the raw ``-k`` / ``-m`` option values, applied *inside* collection
    exactly as pytest's ``pytest_collection_modifyitems`` applies them -- and, for files the
    static tier answered, before any worker is spawned, so a fully static tree whose every
    test is deselected starts no interpreter at all.

    ``collect_tier`` is the differential's control knob, not a user feature: ``"d"`` forbids
    the Rust static tier and sends every file to a worker, so a caller can collect the same
    tree twice and diff the two manifests. Anything else means the default. The CLI reads it
    from ``RUSTEST_COLLECT_TIER`` and does not advertise it.

    ``cache_mode`` is its twin for the Tier S manifest cache
    (``.rustest_cache/manifest``): ``"off"`` parses every file and writes nothing, which is
    how a caller asks "is this answer stale?". Read from ``RUSTEST_MANIFEST_CACHE``, also
    unadvertised. Only *static* results are ever cached -- a Tier D result depends on what
    importing the module did, which no key can capture.

    The JSON object is the manifest frozen in ``src/engine/manifest.rs``: ``schema_version``,
    ``rootdir`` (absolute posix), ``tests`` (each with ``id``, ``path``, ``qualname`` and
    optional ``class_name``/``param_id``/``marks``/``fixtures``/``tier``), ``errors`` (omitted when
    empty; each with ``path`` and ``message``) and ``deselected`` (omitted when zero).

    ``pytest_fallback`` (default off) hands the session to pytest when a conftest or
    ``pytest_plugins`` module defines a hook only pytest can honour -- anything but
    ``pytest_addoption``, ``pytest_report_header``, ``pytest_report_collectionfinish``,
    ``pytest_terminal_summary`` and ``pytest_assertrepr_compare``. The manifest then carries
    those hooks as ``pytest_fallback`` (``["conftest.py::pytest_configure", ...]``) and
    ``tests``/``errors`` are empty; the stderr note is not printed. Off, or with no such hook,
    the key is absent and the manifest is unchanged.

    Raises ``ValueError`` for a usage error (a bad ``invocation_dir``, a path argument that
    does not exist, an unusable config file, or a malformed ``-k``/``-m`` expression) and
    ``RuntimeError`` for an orchestration failure. A test file that fails to import raises
    nothing -- it is data in ``errors``.
    """
    ...

def audit_filter(
    callback: Callable[[str, tuple[Any, ...]], object] | None, names: Sequence[str] = ...
) -> None:
    """Call *callback* with the audit events named in *names*, and with no other; ``None`` ends it.

    ``--affected``'s recorder (``rustest._affected``): a hook written in Python is called for
    every event there is. The hook itself stays for the life of the process, and the names
    are those of the first call.
    """
    ...

def prestart(python_executable: str, workers: int, cache_dir: str | None = ...) -> None:
    """Start *workers* workers now, for the next :func:`run` in this process to use.

    ``0`` ends the ones still waiting. ``cache_dir`` is where they look for their bytecode
    bundle (``rustest._boot``). Best effort: a worker that cannot start is the run's to report.
    """
    ...

def run(
    invocation_dir: str,
    args: Sequence[str],
    python_executable: str,
    workers: int,
    keyword: str | None = ...,
    mark_expr: str | None = ...,
    fail_fast: bool = ...,
    max_fail: int = ...,
    last_failed_mode: str = ...,
    no_capture: bool = ...,
    codeblocks: bool | None = ...,
    assert_rewrite: str = ...,
    coverage: str | None = ...,
    on_event: Callable[[str, Any], object] | None = ...,
    pytest_fallback: bool = ...,
    hook_context: str | None = ...,
    strict_markers: bool = ...,
    conftest_args: list[str] = ...,
    on_handoff: Callable[[list[str], str, tuple[str, int, str, bool] | None], str | None]
    | None = ...,
) -> str:
    """Run tests with the engine; returns a schema-v2 ``RunReport`` JSON string.

    Backs ``rustest`` (see ``python/rustest/core.py``). Arguments are ``collect``'s;
    the difference is that the worker pool stays alive after collection and executes the
    selected tests, each on the worker that already imported its file.

    The JSON object is frozen in ``src/engine/execute.rs``: ``version`` (2), ``rootdir``,
    ``exit_code``, ``summary`` (``total``/``passed``/``failed``/``skipped``/``xfailed``/
    ``xpassed``/``error``/``deselected``/``duration``), ``tests`` (each with ``id``,
    ``status`` -- one of the six -- ``duration`` and optional ``message``/``stdout``/
    ``stderr``), ``collection_errors``, and the omitted-when-empty ``teardown_errors`` and
    ``worker_stderr``.

    ``exit_code`` is pytest's, for the run itself: 0 clean, 1 failures, 2 collection errors,
    5 nothing collected. Usage errors (4) and orchestration failures (3) arrive as
    ``ValueError`` and ``RuntimeError`` instead, because neither is a property of a run that
    completed.

    ``coverage`` is ``--cov``'s whole footprint on this boundary: a JSON
    ``src/engine/protocol.rs::CoverageWire`` object (``sources``, ``data_dir``), forwarded onto
    every worker's ``init`` line unchanged, or ``None``. ``None`` is not "measure and discard":
    it means no worker registers a ``sys.monitoring`` tool at all. A malformed value, or one
    with an empty ``sources``, is a ``ValueError``.

    ``on_event``, when given, is called as ``on_event(kind, payload)`` while the run is in
    progress, always on the calling thread with the GIL held, never re-entrantly:
    ``("collected", (ids, rootdir))`` once, after selection and before any result (``ids``
    in report order -- an index into it is a *slot*; ``rootdir`` absolute posix, as in the
    report); ``("results", [(slot, status, reason, duration), ...])`` zero or more times,
    each slot that produces a result exactly once, in arrival order (``reason`` is the raw
    message of a skipped/xfailed/xpassed test, else ``None``; ``duration`` is the report's,
    in seconds); ``("done", stopped)`` once, after the last result -- ``stopped`` is true
    when some selected slot never produced one, or ``-x``/``--maxfail`` was reached. No
    event is sent when the run fails before selection is final. If the callback raises,
    no further work is dispatched, the workers shut down as under ``-x``, the callback is not
    called again, and ``run`` raises that exception instead of returning the report.

    ``pytest_fallback`` (default off) is ``collect``'s: when a conftest or ``pytest_plugins``
    module defines a hook only pytest can honour, the run stops at the collection barrier --
    nothing is dispatched, ``on_event`` receives no event at all, the ``--lf`` cache is not
    written, the stderr note is not printed -- and the report carries the hooks as
    ``pytest_fallback``, with every other field describing nothing (``tests`` empty).
    """
    ...

def call_filter(
    callback: Callable[..., object] | None,
    lookups: Sequence[object] = ...,
    missing: object = ...,
    special: Sequence[object] = ...,
    kinds: Sequence[object] = ...,
    live: object = ...,
    named: Sequence[object] = ...,
    names: Sequence[str] = ...,
    finders: Sequence[str] = ...,
) -> Callable[..., object] | None:
    """The callable to register for ``sys.monitoring``'s ``CALL`` event in place of *callback*.

    It answers ``None`` itself for a call of one of *lookups* (``getattr``, ``hasattr``, ...)
    whose first argument is neither a module nor *missing*, and for one of a slot wrapper
    named in *finders* (``x.__getattribute__``) that looks at no module.  Where *callback* once
    answered *live* (a place to ask about every time), it also answers for what is plainly
    nothing to the recorder: a function, a class, an object that is called, and a builtin or
    one of the types *named* whose ``__name__`` is not in *names*; never for one of *special*
    (called, or handed on as the first argument) or of a type in *kinds*.  It asks *callback*
    about every other call; ``None`` ends it.  ``--affected``'s recorder: see ``audit_filter``.
    """
