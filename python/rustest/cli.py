"""Command line interface helpers.

**There is one engine.**  ``rustest <paths>`` runs the engine end to end — config
resolution, the file walk, a worker pool that collects and then executes, pytest's exit
codes — with the pytest compatibility shim installed unconditionally.  Collect-only is
pytest's spelling, ``--collect-only`` / ``--co``.  A flag that has been removed exits 4
naming the change rather than being swallowed by ``nargs="*"`` as a path, which is what
``REMOVED_FLAGS`` exists for.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
from collections.abc import Callable, Generator, Mapping, Sequence
from pathlib import Path
from typing import Any, Final, TYPE_CHECKING, cast, override

from .core import NeedsPytest, terminal_columns, collect_only, run

if TYPE_CHECKING:
    # Annotation-only; see the note in `core.py` about keeping `typing` off the run-time
    # import path.
    from typing import Any, NoReturn


class _LazyHelpFormatter(argparse.HelpFormatter):
    """``argparse.HelpFormatter`` with its two eager imports taken off the hot path.

    **The problem, traced rather than guessed.** ``ArgumentParser.add_argument`` builds a
    formatter *twice per argument* — once in ``_ActionsContainer.add_argument`` to validate
    the metavar against nargs, once in ``_check_help`` to expand the help string
    (`Lib/argparse.py`, CPython 3.14). Each construction runs
    ``HelpFormatter.__init__``, which does ``import shutil; shutil.get_terminal_size()`` when
    no explicit ``width`` is given, and ``_set_color``, which does
    ``from _colorize import can_colorize, decolor, get_theme``. ``_get_formatter`` then calls
    ``_set_color`` a third time.

    So building this CLI's parser — 15 arguments — imported ``shutil`` (and behind it
    ``bz2``, ``lzma``, ``zlib``, ``zstd``) and ``_colorize`` on **every** rustest invocation,
    including ``--collect-only`` and every worker subprocess, none of which ever print
    help. Measured on the reference machine: constructing a parser with one argument cost
    ~170 ms more than constructing an empty one.

    **The fix.** Both values are needed only when help is actually *formatted*, so both are
    deferred:

    * ``width`` is supplied up front from :func:`rustest.core.terminal_columns`, a port of
      ``shutil.get_terminal_size`` over ``os`` alone — so ``__init__`` never takes its
      ``import shutil`` branch, and the width is still the real terminal's;
    * ``_set_color`` records the flag and nothing else; ``_theme`` and ``_decolor`` are
      properties that resolve on first *use*, which happens only inside the formatting
      methods.

    Nothing about the rendered help changes: the same width, the same theme, the same
    colour decision — just computed when they are needed rather than fifteen times while the
    parser is being described. ``test_help_output_is_unchanged_by_the_lazy_formatter``
    compares the full ``--help`` text against stock argparse's.
    """

    def __init__(
        self,
        prog: str,
        indent_increment: int = 2,
        max_help_position: int = 24,
        width: int | None = None,
        color: bool = True,
    ) -> None:
        #: ``(theme, decolor)`` once `_colorization` has resolved them; `None` until then.
        #: Assigned before `super().__init__`, which calls `_set_color` on the way through.
        self._resolved: tuple[Any, Any] | None = None
        self._color: bool = color
        self._file: object = None
        if width is None:
            # argparse's own arithmetic: `get_terminal_size().columns - 2`.
            width = terminal_columns() - 2
        # `color` reaches this class through `_set_color` rather than through
        # `super().__init__`: the parameter exists on CPython 3.13+ but not in every typeshed
        # stub, and the base constructor's only use of it is the `_set_color` call this class
        # overrides anyway.
        super().__init__(prog, indent_increment, max_help_position, width)

    def _set_color(self, color: bool, *, file: object = None) -> None:
        """Record the flag (and, from 3.15, the stream help is written to) and resolve nothing.

        The base class does the ``_colorize`` import here; deferring it is half the point of
        this subclass. ``_get_formatter`` calls this a second time after construction, so a
        formatter that *is* about to render help still gets the parser's real setting.
        """
        self._color = color
        self._file = file
        self._resolved = None

    def _colorization(self) -> tuple[Any, Any]:
        """The theme and decolor function, importing ``_colorize`` on first use only.

        **``_colorize`` is version-gated stdlib private API**, which is why it is reached
        through :func:`importlib.import_module` rather than an ``import`` statement. Measured
        across the supported floor: it does not exist at all on 3.12, and on 3.13 it exists
        *without* ``decolor`` or ``get_theme``. Only 3.14 has all three.

        The branch is nevertheless unreachable below 3.14, because the ``_theme``/``_decolor``
        properties that call it are read only by 3.14's ``argparse`` formatting methods —
        3.12 and 3.13 ship a ``HelpFormatter`` that has never heard of them. Verified end to
        end on a real 3.12 install: ``--help``, ``--help --color always``, a usage error and
        a full run all behave.

        **A plain ``import`` cannot be made to type-check in both places.** The type check
        targets 3.12 (``[tool.ty.environment]``), where the module is missing and the import
        is an error; on 3.14 it resolves, which makes a ``# ty: ignore[unresolved-import]``
        *unused* — and an unused suppression is an error too, so the suppression fails
        wherever the bare import would have passed. A dynamic import is honest about what is
        actually happening and is stable in both environments.

        ``AttributeError`` joins ``ImportError`` in the guard because 3.13's failure mode is
        the *names*, not the module.
        """
        colorless = getattr(argparse, "_colorless_theme", None)
        if self._resolved is None and not self._color and colorless is not None:
            # 3.15 reads the theme while validating each `add_argument`, colour off, and has a
            # colourless theme of its own for exactly that: no `_colorize` import.
            self._resolved = (colorless, _identity)
        if self._resolved is None:
            try:
                import importlib

                colorize = importlib.import_module("_colorize")
                can_colorize = colorize.can_colorize
                decolor = colorize.decolor
                get_theme = colorize.get_theme
            except (ImportError, AttributeError):
                # No theme object to hand back; `None` is what argparse's own pre-3.14
                # formatter effectively has, and `_identity` leaves the text alone.
                self._resolved = (None, _identity)
                return self._resolved

            if self._color and can_colorize(file=self._file):
                self._resolved = (get_theme(force_color=True).argparse, decolor)
            else:
                self._resolved = (get_theme(force_no_color=True).argparse, _identity)
        return self._resolved

    # Properties rather than lazily-assigned attributes: argparse reads `self._theme` and
    # `self._decolor` from inside its formatting methods, and a property is the one form
    # that keeps them resolvable without ever existing until something asks.
    @property
    def _theme(self) -> Any:
        return self._colorization()[0]

    @property
    def _decolor(self) -> Any:
        return self._colorization()[1]


def _identity(text: str) -> str:
    """``decolor``'s no-op counterpart, named so the stored value stays an ordinary function."""
    return text


#: Flags that once existed and are now refused **loudly** rather than ignored — a CI file
#: still passing one deserves to be told what changed, not to have the argument silently
#: swallowed by ``nargs="*"`` as a path.
#:
#: ``--pytest-compat`` went at the flip: the shim it enabled is now always installed, so the
#: flag could only ever be a no-op or a lie.  ``--v1`` went with the engine it selected —
#: and it is listed here rather than left to argparse precisely because "unrecognised flag"
#: does not tell a reader whose CI has run ``--v1`` for months what to do about it.
REMOVED_FLAGS: dict[str, str] = {
    "--pytest-compat": (
        "--pytest-compat has been removed: the pytest compatibility shim is now always"
        + " installed, so every run is a compat run. Drop the flag."
        + " See CHANGELOG.md (0.17.0, 'the flip')."
    ),
    "--v1": (
        "--v1 has been removed: the legacy engine it selected is deleted. Drop the flag --"
        + " the default engine is the only engine, and it is the one every conformance gate"
        + " measures. See CHANGELOG.md."
    ),
}


#: pytest flags rustest **accepts and ignores**, with the value they take.
#:
#: Every one of these changes how pytest *reports*, not what it runs, and every one of them
#: is the kind of thing that lives in a project's `addopts` forever. Before Phase 4 Task 1's
#: review they were unrecognised, so `addopts = "-ra --tb=short"` -- an entirely ordinary
#: line -- made `rustest` exit 4 on a repo pytest runs happily. Erroring on a *cosmetic*
#: flag is the wrong trade: the run it describes is one rustest can do, just with its own
#: output.
#:
#: The value is how many following tokens the flag consumes when it is written separately
#: (`--tb short`), so the argument is dropped with it rather than left behind to be read as
#: a path.
#:
#: **Dropping is loud.** One stderr line per flag, naming it, so a reader is never wondering
#: why `--durations=10` produced no timing table. Anything *not* on this list is still exit 4
#: (`_Parser.error`), because a flag that changes what runs must never be silently ignored.
IGNORED_PYTEST_FLAGS: dict[str, int] = {
    "--tb": 1,
    "--durations": 1,
    "--durations-min": 1,
    "--import-mode": 1,
    "--strict-config": 0,
    "-p": 1,
    "--showlocals": 0,
    "-l": 0,
    "--full-trace": 0,
    "--pdbcls": 1,  # the debugger class for `--pdb`, which is not a rustest option
}

#: pytest-benchmark options that tune or present a benchmark (flag -> takes a value). With the
#: plugin installed they are dropped without a note: a test that uses the ``benchmark``
#: fixture takes the session to pytest, these flags with it, and no other test reads them.
#: Left out: ``--benchmark-only`` (it skips every other test) and the options that write or
#: compare saved runs.
_BENCHMARK_TUNING_FLAGS: dict[str, int] = {
    "--benchmark-calibration-precision": 1,
    "--benchmark-columns": 1,
    "--benchmark-disable-gc": 0,
    "--benchmark-group-by": 1,
    "--benchmark-max-time": 1,
    "--benchmark-min-rounds": 1,
    "--benchmark-min-time": 1,
    "--benchmark-name": 1,
    "--benchmark-quiet": 0,
    "--benchmark-sort": 1,
    "--benchmark-time-unit": 1,
    "--benchmark-timer": 1,
    "--benchmark-verbose": 0,
    "--benchmark-warmup": 1,
    "--benchmark-warmup-iterations": 1,
}


def _fail_under(text: str) -> float:
    """``--cov-fail-under``'s value: pytest-cov's ``validate_fail_under``."""
    try:
        value = int(text)
    except ValueError:
        try:
            value = float(text)
        except ValueError:
            raise argparse.ArgumentTypeError("An integer or float value is required.") from None
    if value > 100:
        raise argparse.ArgumentTypeError("The maximum value is 100.")
    return value


def _drop_ignored_pytest_flags(raw: list[str]) -> tuple[list[str], list[str]]:
    """Split *raw* into (what the parser sees, what was dropped and is worth a note).

    ``-rA``/``-ra``/``-rfE`` are handled apart from the table because ``-r``'s characters
    are nearly always **attached**; ``-r a`` (two tokens) is accepted too.
    """
    kept: list[str] = []
    dropped: list[str] = []
    quiet: dict[str, int] = {}
    if any(token.startswith("--benchmark-") for token in raw):
        from ._fallback import installed_plugins

        if "benchmark" not in _blocked_plugins(raw) and any(
            name == "benchmark" for name, _ in installed_plugins()
        ):
            quiet = _BENCHMARK_TUNING_FLAGS
    index = 0
    while index < len(raw):
        token = raw[index]
        index += 1
        # `-r` + report characters, always attached (`-ra`, `-rfEsxX`).
        if token.startswith("-r") and not token.startswith("--"):
            dropped.append(token)
            index += token == "-r" and index < len(raw)  # `-r a`: the characters follow
            continue
        name, _, inline = token.partition("=")
        takes = IGNORED_PYTEST_FLAGS.get(name, quiet.get(name))
        if takes is None:
            kept.append(token)
            continue
        # `-p` is read already (`_plugin_names`, `_blocked_plugins`): not ignored
        if name != "-p" and name not in quiet:
            dropped.append(token)
        # `--tb short` (separate token) as well as `--tb=short`; only consume when the flag
        # takes a value and did not already carry one, and never consume another flag.
        if takes and not inline and index < len(raw) and not raw[index].startswith("-"):
            index += 1
    return kept, dropped


class _ArgError(Exception):
    """A usage error the parser would have exited on, raised instead while pytest may take over."""


class _Parser(argparse.ArgumentParser):
    """``ArgumentParser`` whose usage errors exit **4**, and can name where the flag came from.

    Two reasons, and they point the same way.

    *pytest exits 4 for a usage error* — ``UsageError`` is ``ExitCode.USAGE_ERROR``. Measured
    on pytest 8.4.2: an unrecognised flag, whether typed on the command line or read out of
    ``addopts``, prints ``error: unrecognized arguments: --bogus-flag`` and exits 4. argparse's
    stock ``error`` exits **2**, which in this CLI already means "collection error" — the
    exact collision ``REMOVED_FLAGS`` was given its own branch to avoid.

    *And the flag may not be the user's.* When a bad option arrives through ``addopts``,
    pytest appends the config file and rootdir to the message so the reader knows which file
    to edit (``Config._validate_args`` sets ``_config_source_hint``). :attr:`config_source_hint`
    is that, under a different name.
    """

    config_source_hint: str | None = None
    #: ``True`` while a usage error should be handed to pytest instead of ending the run.
    fallback: bool = False
    #: The ini file sets `cache_dir`, which both runners then use (`_fallback.run`).
    cache_dir_set: bool = False
    #: The `-n` a handed-off session gives pytest when nothing asked for one (`_fallback.run`).
    default_workers: int | None = None

    @override
    def error(self, message: str) -> "NoReturn":
        if self.fallback:
            raise _ArgError(message)
        self.print_usage(sys.stderr)
        hint = (
            f"\n{self.config_source_hint}"
            if self.config_source_hint is not None and self.config_source_hint
            else ""
        )
        self.exit(4, f"{self.prog}: error: {message}{hint}\n")


def _worker_count(value: str) -> int:
    """``-n``'s value: an integer, or pytest-xdist's ``auto`` / ``logical``, which both mean
    one worker per CPU here (xdist's ``auto`` counts physical cores when psutil is installed;
    rustest does not depend on psutil, so both read ``os.cpu_count()``)."""
    if value in ("auto", "logical"):
        return os.cpu_count() or 1
    try:
        return int(value)
    except ValueError:
        msg = f"invalid value {value!r}: expected an integer, 'auto' or 'logical'"
        raise argparse.ArgumentTypeError(msg) from None


def build_parser() -> _Parser:
    parser = _Parser(
        prog="rustest",
        # pytest's parser does not abbreviate either, and an abbreviation would swallow a
        # conftest option that happens to be a prefix of a rustest flag (`--report`).
        allow_abbrev=False,
        description="Run your pytest suite with a Rust-powered engine.",
        # See :class:`_LazyHelpFormatter`: without it, describing the arguments below
        # imports `shutil` and `_colorize` on every rustest invocation.
        formatter_class=_LazyHelpFormatter,
    )
    _ = parser.add_argument(
        "paths",
        nargs="*",
        default=(".",),
        help="Files or directories to collect tests from.",
    )
    _ = parser.add_argument(
        "-k",
        "--pattern",
        help="Substring to filter tests by (case insensitive).",
    )
    _ = parser.add_argument(
        "-m",
        "--marks",
        dest="mark_expr",
        help='Run tests matching the given mark expression (e.g., "slow", "not slow", "slow and integration").',
    )
    _ = parser.add_argument(
        "--deselect",
        action="append",
        metavar="NODEID_PREFIX",
        help="Deselect tests whose node id starts with this prefix (repeatable), as pytest does.",
    )
    _ = parser.add_argument(
        "--ignore",
        action="append",
        metavar="PATH",
        help="Ignore this file or directory during collection (repeatable), as pytest does.",
    )
    _ = parser.add_argument(
        "--ignore-glob",
        action="append",
        metavar="PATTERN",
        help="Ignore paths matching this glob during collection (repeatable), as pytest does.",
    )
    _ = parser.add_argument(
        "-n",
        "--workers",
        type=_worker_count,
        help=(
            "Number of worker processes to use (default: 4, capped by CPU count); "
            "'auto' or 'logical' (pytest-xdist's spellings) mean one per CPU."
        ),
    )
    _ = parser.add_argument(
        "-s",
        "--no-capture",
        dest="capture_output",
        action="store_false",
        help="Do not capture stdout/stderr during test execution.",
    )
    _ = parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="List every test with its outcome (one PASSED/FAILED line per test when piped).",
    )
    _ = parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help=(
            "Show only the overall progress bar (bare letters when piped). Failures are still"
            " reported."
        ),
    )
    _ = parser.add_argument(
        "--ascii",
        action="store_true",
        help="Draw the terminal display with ASCII characters only.",
    )
    _ = parser.add_argument(
        "--color",
        # pytest spells these `yes`/`no`/`auto` (`_pytest/terminal.py::pytest_addoption`);
        # rustest shipped `always`/`never`/`auto`. Both spellings are accepted.
        choices=["auto", "always", "never", "yes", "no"],
        default="auto",
        help="Colorize the output (default: auto).",
    )
    _ = parser.add_argument(
        "--watch",
        action="store_true",
        help=(
            "Run the tests, then rerun on every save (changed test files plus last time's"
            " failures; for a source file, the tests that call what changed, then everything)."
            " Keys: Enter rerun, a all, f failed, p file filter, t name filter, q quit. Needs a"
            " terminal."
        ),
    )
    _ = parser.add_argument(
        "--affected",
        action="store_true",
        help=(
            "Run only the tests that failed last time or call code that changed since they"
            " passed; everything when that cannot be told. The first use runs everything."
        ),
    )
    _ = parser.add_argument(
        "--strict-markers",
        "--strict",
        dest="strict_markers",
        action="store_true",
        help="An unregistered mark is an error (a PytestUnknownMarkWarning otherwise).",
    )
    _ = parser.add_argument(
        "--no-pytest-fallback",
        dest="pytest_fallback",
        action="store_false",
        help=(
            "Run with rustest even when the session needs pytest (a conftest hook that changes"
            " what runs, -p PLUGIN, or an option rustest does not have). Without it such a"
            " session is handed to pytest."
        ),
    )
    _ = parser.add_argument(
        "-o",
        "--override-ini",
        action="append",
        default=None,
        metavar="OPTION=VALUE",
        dest="override_ini",
        help=(
            "Override an ini option, e.g. -o addopts=. Supported keys: addopts, cache_dir;"
            " any other key hands the session to pytest."
        ),
    )
    _ = parser.add_argument(
        "--maxfail",
        type=int,
        default=0,
        metavar="NUM",
        help="Exit after the first NUM failures or errors (0 means no limit).",
    )
    _ = parser.add_argument(
        "--asyncio-concurrency",
        type=int,
        default=None,
        metavar="N",
        help=(
            "Overlap up to N consecutive `concurrent`-marked async tests"
            " (overrides [tool.rustest] asyncio_concurrency; 0 is off)."
        ),
    )
    _ = parser.add_argument(
        "--codeblocks",
        dest="enable_codeblocks",
        action="store_true",
        default=None,
        help="Collect and run python code blocks in markdown files named as arguments.",
    )
    _ = parser.add_argument(
        "--no-codeblocks",
        dest="enable_codeblocks",
        action="store_false",
        help="Do not collect code blocks, overriding any config setting.",
    )
    _ = parser.add_argument(
        "--lf",
        "--last-failed",
        action="store_true",
        dest="last_failed",
        help="Rerun only the tests that failed in the last run.",
    )
    _ = parser.add_argument(
        "--ff",
        "--failed-first",
        action="store_true",
        dest="failed_first",
        help="Run previously failed tests first, then all other tests.",
    )
    _ = parser.add_argument(
        "-x",
        "--exitfirst",
        action="store_true",
        dest="fail_fast",
        help="Exit instantly on first error or failed test.",
    )
    _ = parser.add_argument(
        "--report-json",
        dest="report_json",
        metavar="PATH",
        help="Write a machine-readable JSON report to PATH.",
    )
    # `nargs="?"` + `const=""` is pytest-cov's `--cov [SOURCE]` shape: the flag takes an
    # optional value, and `""` (bare `--cov`) means the rootdir. `append` because the option
    # is multi-allowed there too, and a project with two source trees is ordinary.
    _ = parser.add_argument(
        "--cov",
        dest="cov",
        nargs="?",
        const="",
        default=None,
        action="append",
        metavar="SOURCE",
        help=(
            "Measure line coverage of SOURCE (a directory; repeatable). "
            "With no value, measures the rootdir. Needs the `cov` extra."
        ),
    )
    _ = parser.add_argument(
        "--cov-report",
        dest="cov_report",
        action="append",
        metavar="TYPE",
        help=(
            "Coverage report to produce (pytest-cov's types): `term` (default), `term-missing`,"
            " `html`, `xml`, `json`, `lcov`, `annotate`, `markdown`. Repeatable."
        ),
    )
    _ = parser.add_argument(
        "--cov-fail-under",
        dest="cov_fail_under",
        type=_fail_under,
        metavar="MIN",
        help="Fail the run if the total coverage is less than MIN percent.",
    )
    _ = parser.add_argument(
        "--no-cov",
        dest="no_cov",
        action="store_true",
        help="Switch coverage off, whatever other --cov options say.",
    )
    _ = parser.add_argument(
        "--cov-branch",
        dest="cov_branch",
        action="store_true",
        help="Branch coverage, which rustest does not measure: the session goes to pytest.",
    )
    # `--llm` and its two satellites. The flag *surface* is 0.18's, deliberately -- a project
    # that already scripts `rustest --llm`, `--llm-full` or `--llm-schema` keeps working -- while
    # the JSONL the first of them emits is schema 3 and shaped to the v2 report. See
    # `docs/guide/llm-output.md` for the contract and `_llm_schema.SCHEMA_VERSION` for why the
    # major version moved.
    _ = parser.add_argument(
        "--llm",
        action="store_true",
        dest="llm",
        help=(
            "Emit the run as JSONL on stdout for LLM tooling: one object per line, "
            "meta first and a summary sentinel last. Replaces the human output entirely."
        ),
    )
    _ = parser.add_argument(
        "--llm-full",
        action="store_true",
        dest="llm_full",
        help=(
            "With --llm: attach captured output whole, instead of the last 50 lines. "
            "Refused on its own, because it would be inert."
        ),
    )
    _ = parser.add_argument(
        "--llm-schema",
        action="store_true",
        dest="llm_schema",
        help=(
            "Print the JSON Schema for --llm output on stdout and exit 0. "
            "Runs nothing; every other option is ignored."
        ),
    )
    # Deliberately `store_true` and not argparse's `action="version"`. The stock action wants
    # the version *string* at parser-construction time, which would put an
    # `importlib.metadata` scan on every single rustest invocation -- the same cost
    # `_LazyHelpFormatter` exists to keep off this path. Answered from `raw` in `main`.
    _ = parser.add_argument(
        "--version",
        action="store_true",
        dest="version",
        help="Print the rustest version on stdout and exit 0. Runs nothing.",
    )
    # `--co` is spelled out rather than left to argparse's prefix matching, which would call
    # it ambiguous against `--color`, `--codeblocks` and the three `--cov*` flags. An exact
    # option string wins over abbreviation, so declaring it is what makes pytest's short
    # spelling usable at all.
    _ = parser.add_argument(
        "--collect-only",
        "--co",
        action="store_true",
        dest="collect_only",
        help=(
            "Collect tests and print their node ids one per line, without running anything. "
            "Honours -k, -m and -n. Exits 0 with tests, 5 with none, 2 on collection errors. "
            "None of the other options apply."
        ),
    )
    parser.set_defaults(
        capture_output=True,
        last_failed=False,
        failed_first=False,
        fail_fast=False,
        maxfail=0,
        quiet=False,
        report_json=None,
        collect_only=False,
        cov=None,
        cov_report=None,
        cov_branch=False,
        cov_fail_under=None,
        no_cov=False,
        llm=False,
        llm_full=False,
        llm_schema=False,
        version=False,
    )
    return parser


def _run_with(
    args: argparse.Namespace, paths: list[str], *, keyword: str | None, report_json: str | None
) -> int:
    """:func:`rustest.core.run` with everything from the parsed command line, but for the
    paths, the ``-k`` expression and the report path, which ``--watch`` varies per run."""
    return run(
        paths=paths,
        workers=args.workers,
        keyword=keyword,
        mark_expr=args.mark_expr,
        report_json=report_json,
        # `-x` is `--maxfail=1`, which is how pytest defines it
        # (`_pytest/main.py::pytest_addoption`: `-x` is `--maxfail=1`'s alias). Passing both
        # is not an error there either; the stricter of the two wins.
        max_fail=1 if args.fail_fast else args.maxfail,
        fail_fast=args.fail_fast or args.maxfail == 1,
        last_failed_mode=_last_failed_mode(args),
        capture=args.capture_output,
        codeblocks=args.enable_codeblocks,
        verbosity=_verbosity(args),
        cov=args.cov,
        cov_report=args.cov_report,
        cov_fail_under=args.cov_fail_under,
        llm=args.llm,
        llm_full=args.llm_full,
        color=args.color,
        ascii=args.ascii,
        pytest_fallback=args.pytest_fallback,
        hook_context=getattr(args, "hook_context", None),
        strict_markers=args.strict_markers,
        conftest_args=getattr(args, "conftest_args", ()),
        hand_files=getattr(args, "hand_files", None),
    )


def _without_targets(parser: argparse.ArgumentParser, argv: Sequence[str]) -> list[str]:
    """*argv* without the words rustest's parser took as targets (the path arguments), by
    position: an option's value stays even when it spells a path (``-k slow slow``). A word
    after an option rustest does not know stays a target: pytest gets it, and a value that was
    in fact the option's becomes pytest's usage error, which hands the whole session over."""
    known = parser._option_string_actions
    kept: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        index += 1
        if token == "--":
            break
        if not token.startswith("-") or token == "-":
            continue  # a target
        kept.append(token)
        name = token.split("=", 1)[0]
        action = known.get(name) or (None if token.startswith("--") else known.get(token[:2]))
        attached = "=" in token or (not token.startswith("--") and len(token) > 2)
        if action is not None and not attached and action.nargs in (None, "?"):
            if index < len(argv) and (action.nargs is None or not argv[index].startswith("-")):
                kept.append(argv[index])
                index += 1
    return kept


def _hand_files(
    args: argparse.Namespace,
    user_argv: Sequence[str],
    parser: argparse.ArgumentParser,
    resolved: Any,
) -> Callable[[list[str], str, tuple[str, int, str, bool] | None], str | None] | None:
    """B-lite's runner for this session (``_fallback.run_files``), or ``None`` when a file that
    uses ``pytester`` must take the whole session to pytest: ``--lf``/``--ff`` (the cache's
    filter spans both runners), ``--cov`` or a coverage environment (two processes would write
    one data file). ``-s`` is the engine's to decide: outside the xdist model it is whole too."""
    if (
        not args.pytest_fallback
        or _last_failed_mode(args) != "none"
        or args.cov is not None
        or bool(os.environ.get("COVERAGE_PROCESS_START"))
    ):
        return None
    from . import _fallback

    _fallback.begin_handed()
    rootdir = str(resolved.get("rootdir") or os.getcwd())
    config_file = resolved.get("config_file")
    inifile = str(config_file) if config_file else None

    argv = _without_targets(parser, user_argv)

    def run_files(
        files: list[str], cache_dir: str, worker: tuple[str, int, str, bool] | None
    ) -> str | None:
        return _fallback.run_files(
            argv, files, cache_dir, rootdir=rootdir, inifile=inifile, worker=worker
        )

    return run_files


def _cache_dir(args: argparse.Namespace, resolved: Mapping[str, Any]) -> str | None:
    """This session's cache directory; ``None`` under ``-p no:cacheprovider``."""
    if "cacheprovider" in args.hook_context["blocked_plugins"]:
        return None
    cache = args.hook_context.get("cache_dir") or _raw_ini(resolved.get("config_file")).get(
        "cache_dir"
    )
    rootdir = str(resolved.get("rootdir") or os.getcwd())
    return os.path.join(rootdir, str(cache or ".rustest_cache"))


@contextlib.contextmanager
def _recording(cache_dir: str | None) -> Generator[str]:
    """The workers started in here record what each test file calls, into the directory
    answered: one in the cache directory.  (Not ``tempfile``'s: importing that costs a run
    40 ms.)"""
    from ._affected import ENV

    directory = os.path.join(cache_dir or "", f"affected-{os.getpid()}.parts")
    try:
        if cache_dir is None:
            raise OSError
        os.makedirs(directory, exist_ok=True)
    except OSError:
        import tempfile

        directory = tempfile.mkdtemp(prefix="rustest-affected-")
    os.environ[ENV] = directory
    try:
        yield directory
    finally:
        del os.environ[ENV]
        if keep := os.environ.get("RUSTEST_AFFECTED_KEEP", ""):  # for checking the selection
            import shutil

            _ = shutil.copytree(directory, keep, dirs_exist_ok=True)
        with contextlib.suppress(OSError):
            for name in os.listdir(directory):
                os.remove(os.path.join(directory, name))
            os.rmdir(directory)


#: The options that change which tests run or what they do, so each value has its own record,
#: and those that do not.  (``conftest_args``: what a conftest's own options were given.)
_OTHER_TESTS: Final = (
    "asyncio_concurrency", "capture_output", "conftest_args", "cov", "cov_branch", "cov_fail_under", "cov_report",
    "deselect", "enable_codeblocks", "failed_first", "ignore", "ignore_glob", "last_failed",
    "mark_expr", "no_cov", "override_ini", "pattern", "pytest_fallback", "strict_markers",
)  # fmt: skip
_SAME_TESTS: Final = frozenset(
    {
        "affected", "ascii", "collect_only", "color", "fail_fast", "llm",
        "llm_full", "llm_schema", "maxfail", "paths", "quiet", "report_json", "verbose",
        "version", "watch", "workers",
    }
)  # fmt: skip


#: Read by the engine: the pool a run of one worker says it is part of.
_POOL_ENV = "RUSTEST_AFFECTED_POOL"


def _affected_main(args: argparse.Namespace, paths: list[str], resolved: dict[str, Any]) -> int:
    """``--affected``: run the test files that call what changed since they last passed."""
    import io
    import json
    import time

    from . import _affected, _watch, core, rust
    from ._boot import install_times
    from .core import _pool_size

    cwd = os.getcwd()
    rootdir = str(resolved.get("rootdir") or cwd)
    cache_dir = _cache_dir(args, resolved)
    problem = None
    if args.last_failed or args.failed_first or args.cov is not None:
        problem = "cannot be combined with --lf, --ff or --cov"
    elif any("::" in path for path in paths):
        problem = "chooses the tests itself; give it files or directories, not node ids"
    elif cache_dir is None:
        problem = "needs the cache that -p no:cacheprovider turns off"
    if problem is not None or cache_dir is None:
        print(f"ERROR: --affected {problem}.", file=sys.stderr)
        return 4

    # One record per selection: a run of one directory says nothing about the others, nor one
    # with `--deselect` about the tests it left out.  Like pytest, no path means `testpaths`
    # only from the rootdir, and the directory rustest is run from anywhere else.
    scope = paths
    if not paths and os.path.normcase(os.path.abspath(cwd)) != os.path.normcase(
        os.path.abspath(rootdir)
    ):
        scope = [cwd]
    options = [(key, getattr(args, key, None)) for key in _OTHER_TESTS]
    # One worker or several: a test can see which (`PYTEST_XDIST_WORKER`).
    several = _pool_size(args.workers) > 1
    own = (getattr(args, "hook_context", None) or {}).get("unknown_args")  # a conftest's options
    asked = repr((sorted(os.path.abspath(path) for path in scope), options, cwd, several, own))
    name = f"affected-{_affected._digest(asked)[:12]}.bin"
    snapshot = _watch.scan(
        _watch.choose_roots(rootdir, paths, cwd),
        [str(p) for p in resolved.get("norecursedirs", [])],
    )
    is_test = _watch.test_file_matcher([str(p) for p in resolved.get("python_files", [])])
    # Config files by what they say to a run; what is compiled by its stamp.  Modules by being
    # there: a new one can be what an import finds.
    layout = sorted(
        (
            path,
            None
            if path.endswith(".py")
            else _affected.settings(path)
            if os.path.basename(path) in _watch._CONFIG_FILES
            else stamp,
        )
        for path, stamp in snapshot.items()
        if not is_test(path)
    )
    record = _affected.Record(
        rootdir,
        os.path.join(cache_dir, name),
        # rustest by its files, not its version: reading that costs an `importlib.metadata`
        (sys.version, [_affected.stamp(m.__file__ or "") for m in (rust, _affected)])
        + (install_times(), layout, os.environ.get("PYTHONPATH", "")),
    )
    # A name the configuration gives (a warning class to filter by) is used by the run itself.
    record.settings = [path for path in snapshot if os.path.basename(path) in _watch._CONFIG_FILES]
    chosen = _watch.selection(rootdir, scope, [str(p) for p in resolved.get("testpaths", [])], cwd)

    def relative(path: str) -> str:
        try:
            return os.path.relpath(path, rootdir).replace(os.sep, "/")
        except ValueError:  # another drive
            return path.replace(os.sep, "/")

    files = [relative(path) for path in snapshot if is_test(path) and chosen(path)]

    def say(text: str) -> None:
        sys.stdout.flush()
        print(f"--affected: {text}", file=sys.stderr, flush=True)

    held = io.StringIO()  # `--llm`: what a run of some tests printed, until it is the answer

    def go(targets: list[str], whole: list[str] | None) -> tuple[int, str | None]:
        """Run *targets* (the test files *whole*, ``None`` for everything); the exit code, and
        why a run of only some test files was not enough."""
        reports: list[Mapping[str, Any]] = []
        core.report_sink = reports.append  # not from a file: reading one back costs 20 ms
        report = args.report_json
        # A file written from here on is the run's doing, or an edit it may not have seen.
        # (A little earlier than now: a file system's clock can run that far behind.)
        began = time.time_ns() - 10_000_000
        # A few tests of a suite recorded on a pool see a pool still (`worker_id`).
        if whole is not None and several:
            os.environ[_POOL_ENV] = str(_pool_size(args.workers))
        try:
            quiet = whole is not None and args.llm
            with contextlib.redirect_stdout(held) if quiet else contextlib.nullcontext():
                code = _run_with(args, targets, keyword=args.pattern, report_json=report)
        finally:
            _ = os.environ.pop(_POOL_ENV, None)
            core.report_sink = None
        if not reports:
            return code, None
        document = reports[-1]
        if code not in _watch.COMPLETE or document.get("stopped_early", False):
            # Interrupted, or `-x`: what it did not reach is unknown, and what it showed
            # failing is not forgotten for that.
            record.failing(_affected.statuses(document))
            _ = record.save()
            return code, None
        try:
            more = record.update(directory, _affected.statuses(document), whole, files, began)
        except _affected.Unrecorded as exc:
            say(f"could not record this run ({exc}): the next run starts from the last record")
            return code, None
        if more is None and (problem := record.save()) is not None:
            say(f"could not keep its record ({problem}): the next run starts from the last one")
        return code, more

    picked = record.select(files)
    with _recording(cache_dir) as directory:
        if not isinstance(picked, str):
            whole, ids = picked
            if not whole and not ids:
                say(f"nothing the {len(record)} tests call has changed since they passed")
                counts = dict.fromkeys(
                    ("total", "passed", "failed", "skipped", "xfailed", "xpassed", "error"), 0
                )
                document: Any = {
                    "version": 2,
                    "rootdir": rootdir.replace(os.sep, "/"),
                    "exit_code": 0,
                    "summary": counts | {"deselected": len(record), "duration": 0.0},
                    "tests": [],
                    "collection_errors": [],
                }
                if args.report_json:  # not the one an earlier run left there
                    with open(args.report_json, "w", encoding="utf-8") as handle:
                        json.dump(document, handle, indent=2)
                if args.llm:  # stdout is a JSONL document whatever ran
                    from ._llm import render

                    render(document, verbosity=_verbosity(args), full=args.llm_full)
                return 0
            chosen_files = record.ordered(whole, ids)
            targets = [_watch.argument(target, rootdir, cwd) for target in chosen_files]
            code, picked = go(targets, chosen_files)
            if code == 4:
                picked = "a recorded test file is gone"
            elif code == 5:
                picked = "an edited test file holds no test any more"
            if picked is None:
                ran = f"{len(chosen_files)} of {len(files)} test files"
                say(
                    f"ran only what calls the code changed since it last passed ({ran});"
                    + " run without --affected for the whole suite"
                )
                _ = sys.stdout.write(held.getvalue())
                return code
        say(f"running everything: {picked}")
        for part in os.scandir(directory):  # what the run of some tests wrote is not this run's
            with contextlib.suppress(OSError):
                os.unlink(part.path)
        return go(paths, None)[0]


def _watch_main(args: argparse.Namespace, paths: list[str], resolved: dict[str, Any]) -> int:
    """``--watch``: the engine behind :func:`rustest._watch.watch`, wired to this CLI's run."""
    import json
    import tempfile

    from . import _affected, _progress, _watch, rust
    from ._boot import install_times
    from .core import _pool_size

    problem = _watch.refusal(
        llm=args.llm,
        collect_only=args.collect_only,
        interactive=sys.stdin.isatty() and sys.stdout.isatty(),
    )
    if problem is not None and problem:
        print(f"ERROR: {problem}", file=sys.stderr)
        return 4
    color = _progress.use_color(sys.stdout, args.color)  # switches ANSI on for a Windows console
    # the screen clear needs escape codes even when colour is off (a legacy console may lack them)
    escapes = color or sys.platform != "win32" or _progress._enable_vt(sys.stdout)
    cwd = os.getcwd()
    rootdir = str(resolved.get("rootdir") or cwd)
    norecursedirs = [str(p) for p in resolved.get("norecursedirs", [])]
    roots = _watch.choose_roots(rootdir, paths, cwd)
    report = args.report_json
    temporary = None
    if report is None:
        handle, temporary = tempfile.mkstemp(prefix="rustest-watch-", suffix=".json")
        os.close(handle)
        report = temporary

    cache_dir = _cache_dir(args, resolved)
    installed = install_times()
    record = _affected.Record(rootdir)

    def preboot() -> None:
        """Boot the next rerun's workers while the user reads this one's result."""
        installed[:] = install_times()
        rust.prestart(sys.executable, _pool_size(args.workers), cache_dir)

    def run_spec(spec: _watch.RunSpec) -> tuple[int, list[str]]:
        if installed != install_times():  # their `sys.path` predates an install
            rust.prestart(sys.executable, 0)
        if spec.record and args.cov is None:  # recording re-arms `--cov`'s events at every test
            with _recording(cache_dir) as directory:
                code = _run_with(args, spec.paths, keyword=spec.keyword, report_json=report)
                if code in _watch.COMPLETE:
                    with open(report, encoding="utf-8") as handle:
                        document = json.load(handle)
                    # A run that could not be recorded: the last record goes on answering.
                    with contextlib.suppress(_affected.Unrecorded):
                        _ = record.update(directory, _affected.statuses(document), None)
        else:
            code = _run_with(args, spec.paths, keyword=spec.keyword, report_json=report)
        context = getattr(args, "hook_context", None)
        if isinstance(context, dict):  # every later run is a rerun: no file is split for it
            cast("dict[str, object]", context)["watch_rerun"] = True
        try:
            with open(report, encoding="utf-8") as handle:
                failed = _watch.failed_ids(json.load(handle))
        except (OSError, ValueError):
            failed = []
        return code, failed

    try:
        return _watch.watch(
            run=run_spec,
            scan_files=lambda: _watch.scan(roots, norecursedirs),
            is_test_file=_watch.test_file_matcher(
                [str(p) for p in resolved.get("python_files", [])]
            ),
            paths=paths,
            rootdir=rootdir,
            cwd=cwd,
            keyword=args.pattern,
            keys=_watch.TerminalKeys(),
            out=sys.stdout,
            selected=_watch.selection(
                rootdir, paths, [str(p) for p in resolved.get("testpaths", [])], cwd
            ),
            preboot=preboot,
            affected=record.calling,
            clear=escapes,
            dim=color,
        )
    finally:
        rust.prestart(sys.executable, 0)
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def _toml_table(path: Path) -> tuple[dict[str, object], bool]:
    """The pytest config of a TOML file, as its native values, and whether it is pytest 9's
    TOML mode (``pytest.toml`` / ``.pytest.toml``'s ``[pytest]``, or a ``[tool.pytest]``
    table with keys besides ``ini_options``, under pytest 9 or later)."""
    import tomllib

    data = tomllib.loads(path.read_text(encoding="utf-8"))
    pytest9 = os.environ.get("RUSTEST_PYTEST9") == "1"
    if pytest9 and path.name in ("pytest.toml", ".pytest.toml"):
        return dict(data.get("pytest", {})), True
    tool: dict[str, object] = dict(data.get("tool", {}).get("pytest", {}))
    native = {key: value for key, value in tool.items() if key != "ini_options"}
    if pytest9 and native:
        return native, True
    options = tool.get("ini_options", {})
    return (dict(options) if isinstance(options, dict) else {}), False


def _asyncio_concurrency(flag: int | None, rootdir: object) -> int | str:
    """``--asyncio-concurrency``, else ``[tool.rustest] asyncio_concurrency`` in the rootdir's
    ``pyproject.toml`` (where ``codeblocks`` is read), else 0; a message when not a count."""
    value: object = flag
    where = "--asyncio-concurrency"
    if flag is None:
        try:
            text = (Path(str(rootdir or os.getcwd())) / "pyproject.toml").read_text("utf-8")
        except OSError:
            return 0
        if "asyncio_concurrency" not in text:
            return 0  # not set: skip the ~7 ms `tomllib` import every run would pay
        import tomllib

        try:
            table: object = tomllib.loads(text).get("tool", {}).get("rustest", {})
        except (OSError, ValueError):
            return 0  # a broken file is the engine's config error, reported there
        if isinstance(table, dict):
            value = cast("dict[str, object]", table).get("asyncio_concurrency", 0)
        else:
            value = 0
        where = "[tool.rustest] asyncio_concurrency"
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return f"{where} must be a whole number of tests (0 turns it off), not {value!r}"
    return value


def _raw_ini(config_file: object) -> dict[str, object]:
    """The ``pytest`` section of the ini file rustest found, as strings: what a conftest's
    ``addini`` keys are read from.  Empty when there is none, or it cannot be read."""
    import configparser

    if not config_file:
        return {}
    path = Path(str(config_file))
    try:
        if path.suffix == ".toml":
            options, _ = _toml_table(path)
            # `findpaths.load_config_dict_from_file`'s `make_scalar`: a list stays a list
            return {
                str(key): value if isinstance(value, list) else str(value)
                for key, value in options.items()
            }
        parser = configparser.RawConfigParser()
        parser.optionxform = str  # ty: ignore[invalid-assignment]  # typeshed types it as a method
        _ = parser.read(path, encoding="utf-8")
        section = "tool:pytest" if path.name == "setup.cfg" else "pytest"
        return dict(parser[section]) if parser.has_section(section) else {}
    except (OSError, ValueError, configparser.Error):
        return {}


def _verbose_count(argv: Sequence[str]) -> int:
    """pytest's ``config.option.verbose``: each ``-v`` adds one and each ``-q`` takes one away
    (``-vv`` is 2, which this CLI's own ``store_true`` flags cannot say)."""
    total = 0
    for token in argv:
        if token == "--verbose":
            total += 1
        elif token == "--quiet":
            total -= 1
        elif token.startswith("-") and not token.startswith("--") and set(token[1:]) <= {"v", "q"}:
            total += token.count("v") - token.count("q")
    return total


def _hook_context(
    args: argparse.Namespace,
    user_argv: Sequence[str],
    resolved: Mapping[str, Any],
    parsed_argv: Sequence[str],
    blocked_plugins: Sequence[str],
) -> dict[str, object]:
    """What a conftest's hooks may ask that only the command line knows: ``sys.argv``, the core
    option values (by flag and by ``dest``, as ``config.getoption`` takes either), the raw ini,
    and the ``-p no:NAME`` plugins (which the worker's plugin-derived tables must leave out).
    *parsed_argv* is what was parsed (``addopts`` + ``PYTEST_ADDOPTS`` + the command line).

    Only options whose value this CLI really has are listed; a hook that reads any other core
    option is a hand-off, not a guess.
    """
    mode = _last_failed_mode(args)
    maxfail = 1 if args.fail_fast else args.maxfail
    declared: list[tuple[str, tuple[str, ...], object]] = [
        ("verbose", ("-v", "--verbose"), _verbose_count(parsed_argv)),
        ("keyword", ("-k",), args.pattern or ""),
        ("markexpr", ("-m",), args.mark_expr or ""),
        ("deselect", ("--deselect",), list(args.deselect or [])),
        ("ignore", ("--ignore",), list(args.ignore or [])),
        ("ignore_glob", ("--ignore-glob",), list(args.ignore_glob or [])),
        ("maxfail", ("--maxfail",), maxfail),
        ("collectonly", ("--collect-only", "--collectonly", "--co"), bool(args.collect_only)),
        ("lf", ("--lf", "--last-failed"), mode == "only"),
        ("failedfirst", ("--ff", "--failed-first"), mode == "first"),
    ]
    options: dict[str, object] = {}
    for dest, flags, value in declared:
        options[dest] = value
        for flag in flags:
            options[flag] = value
    from ._fallback import installed_plugins

    ini = _raw_ini(resolved.get("config_file"))

    xdist = "xdist" not in blocked_plugins and any(
        name == "xdist" for name, _ in installed_plugins()
    )
    return {
        "args": list(user_argv),
        "options": options,
        "ini": ini,
        "blocked_plugins": list(blocked_plugins),
        # `--deselect`, which the engine applies with `-k`/`-m` (`selection.rs`).
        "deselect": list(args.deselect or []),
        # `--ignore` / `--ignore-glob`, which the engine's walk applies (`collect.rs`).
        "ignore": list(args.ignore or []),
        "ignore_glob": list(args.ignore_glob or []),
        # How a pool of two or more ends its session (step 3's tier rule, `execute.rs`): the
        # xdist model when xdist is installed or `-n` was asked for, else one worker when a
        # hook only a controller sees whole exists.
        "xdist_installed": xdist,
        "workers_explicit": args.workers is not None,
        # pytest 9's strictness keys count only under pytest 9 (rustest emulates 8.4.2 without
        # one); looked up only when the ini carries one of them.
        # ponytail: a copy of RUSTEST_PYTEST9, which `plan_with_options` could read itself; and
        # the TOML file is parsed by `_raw_ini`, `_toml_mode` and `_toml_reasons` separately.
        "pytest9": os.environ.get("RUSTEST_PYTEST9") == "1",
        # pytest 9's TOML mode: a conftest's `addini` key read from it is pytest's (`_hookshim`)
        "ini_mode": "toml" if _toml_mode(resolved.get("config_file")) else "ini",
    }


def _toml_mode(config_file: object) -> bool:
    if not config_file or Path(str(config_file)).suffix != ".toml":
        return False
    try:
        return _toml_table(Path(str(config_file)))[1]
    except (OSError, ValueError):
        return False


def _last_failed_mode(args: argparse.Namespace) -> str:
    """``--lf`` / ``--ff`` as the one string the core takes.

    ``--lf`` wins when both are given, matching pytest: ``LFPlugin`` checks
    ``config.getoption("lf")`` first and only falls through to the failed-first branch
    otherwise (`_pytest/cacheprovider.py`).
    """
    if args.last_failed:
        return "only"
    if args.failed_first:
        return "first"
    return "none"


def _verbosity(args: argparse.Namespace) -> int:
    """``-q`` = -1, default = 0, ``-v`` = 1 — pytest's verbosity ladder, three rungs of it.

    pytest's own is an integer that ``-v`` increments and ``-q`` decrements
    (`_pytest/config/argparsing.py`), so passing both cancels out.  Reproduced here rather
    than made an error, because "cancels out" is what a user who wrote ``-qv`` in a Makefile
    already gets from pytest.
    """
    return int(args.verbose) - int(args.quiet)


def _config_for_addopts(raw: list[str], parser: _Parser) -> "dict[str, Any]":
    """Resolve the config that owns ``addopts``, from the *path-ish* arguments only.

    Mirrors `_pytest/config/__init__.py::Config._initini`, which parses the command line
    with ``parse_known_and_unknown_args`` and then hands ``ns.file_or_dir + unknown_args`` to
    ``determine_setup``.  Parsing first is what stops ``-k pattern`` from being read as a
    directory named ``pattern`` and resolving the config from the wrong tree.

    A config file rustest cannot use is **not** reported here: the engine resolves the same
    config a moment later and raises the same error with the same exit code, and complaining
    twice about one file is worse than complaining once.
    """
    import json

    from . import rust

    known, unknown = parser.parse_known_args(raw)
    probe: list[str] = []
    if known.paths is not parser.get_default("paths"):
        probe.extend(str(path) for path in known.paths)
    probe.extend(arg for arg in unknown if not arg.startswith("-"))
    try:
        return json.loads(rust.resolve_config(os.getcwd(), probe))
    except Exception:  # noqa: BLE001 - re-raised by the engine, with its own message
        return {}


#: The ini keys ``-o``/``--override-ini`` can actually override.
#:
#: **One key, and the restriction is honest rather than lazy.** ``addopts`` is the only ini
#: value the *Python CLI* consumes -- it is spliced onto argv by :func:`main` -- so it is the
#: only one this layer can change. Every other key (``testpaths``, ``python_files``,
#: ``norecursedirs``, ...) is read by the Rust config resolver, which has no override channel
#: and would silently ignore anything set here. Accepting ``-o python_files=...`` and doing
#: nothing with it is precisely the class of silent no-op this project refuses, so an
#: unsupported key is a **usage error (exit 4)** naming what is supported.
OVERRIDABLE_INI_KEYS: frozenset[str] = frozenset({"addopts", "cache_dir"})


def _extract_ini_overrides(raw: list[str]) -> "tuple[list[str], dict[str, str], list[str]]":
    """Split ``-o KEY=VALUE`` / ``--override-ini=KEY=VALUE`` out of *raw*.

    Returns ``(remaining_args, overrides, malformed)``.  Both attached (``-oaddopts=``,
    ``--override-ini=addopts=``) and separated (``-o addopts=``) spellings are accepted,
    which is pytest's own surface (`_pytest/config/argparsing.py` registers ``-o`` with
    ``action="append"`` and ``Config._override_ini`` splits on the first ``=``).

    Extraction happens **before** the ``addopts`` splice in :func:`main`, and that ordering is
    the whole feature: ``addopts`` is prepended to argv, so a value that arrives after the
    splice could not change what was spliced.

    Splitting on the **first** ``=`` only, so ``-o addopts=-k "a=b"`` keeps its inner ``=``.
    A token with no ``=`` at all is collected into *malformed* rather than guessed at.
    """
    remaining: list[str] = []
    overrides: dict[str, str] = {}
    malformed: list[str] = []
    index = 0
    while index < len(raw):
        arg = raw[index]
        value: str | None = None
        if arg in ("-o", "--override-ini"):
            if index + 1 < len(raw):
                value = raw[index + 1]
                index += 1
            else:
                malformed.append(arg)
        elif arg.startswith("--override-ini="):
            value = arg[len("--override-ini=") :]
        elif arg.startswith("-o") and len(arg) > 2:
            value = arg[2:]
        else:
            remaining.append(arg)
        if value is not None:
            key, sep, setting = value.partition("=")
            if not sep:
                malformed.append(value)
            else:
                overrides[key.strip()] = setting
        index += 1
    return remaining, overrides, malformed


def _plugin_names(raw: Sequence[str]) -> list[str]:
    """The plugins ``-p NAME`` / ``-pNAME`` would load; ``-p no:NAME`` only disables one."""
    names: list[str] = []
    for index, token in enumerate(raw):
        if token == "-p" and index + 1 < len(raw):
            names.append(raw[index + 1])
        elif token.startswith("-p") and not token.startswith("--") and len(token) > 2:
            names.append(token[2:].lstrip("="))
    return [name for name in names if not name.startswith("no:")]


def _blocked_plugins(raw: Sequence[str]) -> list[str]:
    """The names ``-p no:NAME`` / ``-pno:NAME`` disables, which pytest applies to entry points."""
    names: list[str] = []
    for index, token in enumerate(raw):
        if token == "-p" and index + 1 < len(raw):
            names.append(raw[index + 1])
        elif token.startswith("-p") and not token.startswith("--") and len(token) > 2:
            names.append(token[2:].lstrip("="))
    return [name[3:] for name in names if name.startswith("no:")]


def _hand_to_pytest(
    parser: _Parser,
    raw: Sequence[str],
    user_argv: Sequence[str],
    reasons: Sequence[str],
    optout: str | None = None,
) -> int:
    """Give the session to pytest, with whichever machine outputs *raw* asked for."""
    from . import _fallback, rust
    from .__main__ import POOL_FILE

    # No pool here, nor in the next run of it: end the workers started for one.
    rust.prestart(sys.executable, 0)
    with contextlib.suppress(OSError):
        os.unlink(POOL_FILE)

    try:
        known, _ = parser.parse_known_args(list(raw))
    except _ArgError:  # a bad value: pytest will say so itself
        known = argparse.Namespace(
            report_json=None,
            llm=False,
            llm_full=False,
            collect_only=False,
            verbose=False,
            quiet=False,
            watch=False,
        )
    if getattr(known, "affected", False):
        print("--affected: pytest runs this session, so everything runs", file=sys.stderr)
    if known.watch:
        from ._watch import needs_pytest

        print(needs_pytest(reasons), file=sys.stderr)
        return 4
    return _fallback.run(
        user_argv,
        reasons,
        optout,
        report_json=known.report_json,
        llm=known.llm,
        llm_full=known.llm_full,
        collect_only=known.collect_only,
        verbosity=_verbosity(known),
        cache_dir_set=parser.cache_dir_set,
        workers=parser.default_workers,
    )


def _rejected(
    parser: _Parser,
    error: _ArgError,
    raw: Sequence[str],
    user_argv: Sequence[str],
    origin: dict[str, str] | None = None,
) -> int:
    """The parser refused the arguments; if it is a flag it does not know, pytest may.

    Only ``unrecognized arguments`` goes to pytest. A rustest flag with a bad or missing
    value (``-n abc``) is rustest's own usage error, as are the removed ``--pytest-compat``
    and ``--v1``, malformed ``-o``, and the ``--llm-full`` and ``--cov-branch``
    refusals: none of those is "pytest may accept this". Without pytest installed the
    original usage error is printed too.
    """
    from . import _fallback

    message = str(error)
    prefix = "unrecognized arguments: "
    if not message.startswith(prefix) or not _fallback.pytest_available():
        parser.fallback = False
        parser.error(message)
    reasons = [
        f"{arg} is not a rustest option{(origin or {}).get(arg, '')}"
        for arg in message[len(prefix) :].split()
    ]
    return _hand_to_pytest(parser, raw, user_argv, reasons)


def _conftest_args(
    parser: _Parser, raw: Sequence[str]
) -> tuple[list[str], list[dict[str, object]], list[str]]:
    """pytest's two argparse passes, as far as the CLI can take them: ``(rustest's arguments,
    the segments the workers parse, pass one's positionals)``.

    **Pass one** (``Config._preparse``) knows only the options loaded before any conftest, so
    an unknown option goes to the extras and the words around it are positionals: they choose
    the initial conftests and suppress ``testpaths`` (``_decide_args``). That is argparse's
    ``parse_known_args`` over rustest's own options, returned third (empty: no positional).

    **Pass two** runs after ``pytest_addoption`` and knows the conftests' options, so a word
    after one may be its value instead (``--db-url x``) -- by the declaration's ``nargs``,
    which only the workers see. Each unknown option is forwarded with the words up to the next
    option, each marked a value (it does not exist as a path, ``::`` stripped) or a path; the
    paths stay in rustest's arguments. The worker re-parses the segment
    (``_hookshim.HookRunner.parse_args``) and hands off where the declaration disagrees.
    """
    known = parser._option_string_actions
    # pytest's own options and the allowed plugins' cannot be a conftest's (argparse refuses
    # the declaration), so rustest's parser rejects them here and pytest gets them at once.
    from ._hookshim import _PLUGIN_FLAGS, _PYTEST_CORE_FLAGS

    owned = _PYTEST_CORE_FLAGS.union(*_PLUGIN_FLAGS.values())
    kept: list[str] = []
    segments: list[dict[str, object]] = []
    index = 0
    while index < len(raw):
        token = raw[index]
        index += 1
        if token == "--":
            kept.extend(raw[index - 1 :])
            break
        if not token.startswith("-") or token == "-":
            kept.append(token)
            continue
        name = token.split("=", 1)[0]
        action = known.get(name) or (None if token.startswith("--") else known.get(token[:2]))
        if action is None and name in owned:
            kept.append(token)
            continue
        if action is not None:
            kept.append(token)
            attached = "=" in token or (not token.startswith("--") and len(token) > 2)
            if not attached and index < len(raw) and action.nargs in (None, "?"):
                if action.nargs is None or not raw[index].startswith("-"):
                    kept.append(raw[index])
                    index += 1
            continue
        words: list[str] = []
        while index < len(raw) and not raw[index].startswith("-"):
            words.append(raw[index])
            index += 1
        values = [not os.path.exists(word.split("::", 1)[0]) for word in words]
        kept.extend(word for word, value in zip(words, values, strict=True) if not value)
        segments.append({"tokens": [token, *words], "values": values})
    if not segments:
        return list(raw), [], []
    try:
        first, _ = parser.parse_known_args(list(raw))
    except _ArgError:  # a bad value of rustest's own: its own usage error, from parse_args
        return list(raw), [], []
    paths = first.paths
    return kept, segments, [] if paths is parser.get_default("paths") else list(paths)


def _default_workers(argv: Sequence[str], blocked: Sequence[str]) -> int | None:
    """rustest's own pool size, for pytest-xdist to use when a session goes to pytest: unless
    the arguments (``addopts`` and ``PYTEST_ADDOPTS`` included) already decide distribution,
    ask for a debugger, or turn xdist off -- then pytest is left to what it was told."""
    owned = ("-n", "--workers", "--numprocesses", "--dist", "-d", "--tx", "--pdb", "--trace", "-f")
    if "xdist" in blocked or any(
        token in owned
        or token.startswith(("-n", "--workers=", "--numprocesses=", "--dist=", "--tx="))
        for token in argv
    ):
        return None
    from .core import _pool_size

    return _pool_size(None)


#: The TOML type pytest 9.0.2 requires of every built-in key, in TOML mode (its
#: `_parser._inidict`: `args` / `linelist` / `paths` -> a list of strings, `bool`, `string`;
#: there is no int or float kind), plus pytest-asyncio's keys. pytest checks a key when it reads
#: it, and reads most at configure for every session.
_TOML_KEY_TYPES: dict[str, type] = {
    **dict.fromkeys(
        (
            "addopts",
            "doctest_optionflags",
            "filterwarnings",
            "markers",
            "norecursedirs",
            "python_classes",
            "python_files",
            "python_functions",
            "pythonpath",
            "required_plugins",
            "testpaths",
            "usefixtures",
        ),
        list,
    ),
    **dict.fromkeys(
        (
            "collect_imported_tests",
            "consider_namespace_packages",
            "disable_test_id_escaping_and_forfeit_all_rights_to_community_support",
            "enable_assertion_pass_hook",
            "faulthandler_exit_on_timeout",
            "junit_log_passing_tests",
            "log_cli",
            "strict",
            "strict_config",
            "strict_markers",
            "strict_parametrization_ids",
            "strict_xfail",
            "xfail_strict",
        ),
        bool,
    ),
    **dict.fromkeys(
        (
            "cache_dir",
            "console_output_style",
            "doctest_encoding",
            "empty_parameter_set_mark",
            "faulthandler_timeout",
            "junit_duration_report",
            "junit_family",
            "junit_logging",
            "junit_suite_name",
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
            "minversion",
            "tmp_path_retention_count",
            "tmp_path_retention_policy",
            "truncation_limit_chars",
            "truncation_limit_lines",
            "verbosity_assertions",
            "verbosity_subtests",
            "verbosity_test_cases",
            "asyncio_mode",
            "asyncio_default_fixture_loop_scope",
            "asyncio_default_test_loop_scope",
        ),
        str,
    ),
}


def _toml_reasons(config_file: object) -> list[str]:
    """pytest 9's TOML mode refuses a value of the wrong TOML type (a string where a list is
    expected, ``"true"`` for a bool), each at the point pytest reads it: the session is
    pytest's, so its own error and exit status are the ones the user sees."""
    if not config_file or Path(str(config_file)).suffix != ".toml":
        return []
    try:
        options, toml_mode = _toml_table(Path(str(config_file)))
    except (OSError, ValueError):
        return []
    if not toml_mode:
        return []
    reasons: list[str] = []
    for key, expected in _TOML_KEY_TYPES.items():
        value = options.get(key)
        if value is None:
            continue
        wrong = not isinstance(value, expected) or (
            expected is list
            and isinstance(value, list)
            and not all(isinstance(item, str) for item in value)
        )
        if wrong:
            reasons.append(
                f"the pytest 9 TOML config sets {key} to a {type(value).__name__}, where pytest"
                + f" expects a {expected.__name__} (pytest reports it)"
            )
    return reasons


def _retention_reasons(config_file: object) -> list[str]:
    """``tmp_path_retention_count`` / ``_policy`` other than pytest's defaults (3, ``all``):
    rustest keeps the defaults, so a project that changed them is pytest's."""
    ini = _raw_ini(config_file)
    reasons: list[str] = []
    for key, default in (("tmp_path_retention_count", "3"), ("tmp_path_retention_policy", "all")):
        value = str(ini.get(key, default)).strip()
        if value != default:
            reasons.append(f"{key} = {value} (rustest keeps pytest's default, {default})")
    return reasons


def _ignored_plugins(rootdir: object) -> list[str] | str:
    """``[tool.rustest] ignore_plugins`` in the rootdir's ``pyproject.toml``: plugins the
    project's tests do not need, by entry-point name; a message when not a list of names."""
    try:
        text = (Path(str(rootdir or os.getcwd())) / "pyproject.toml").read_text("utf-8")
    except OSError:
        return []
    if "ignore_plugins" not in text:
        return []  # not set: skip the `tomllib` import, as `_asyncio_concurrency` does
    import tomllib

    try:
        table: object = tomllib.loads(text).get("tool", {}).get("rustest", {})
    except (OSError, ValueError):
        return []  # a broken file is the engine's config error, reported there
    value = (
        cast("dict[str, object]", table).get("ignore_plugins", [])
        if isinstance(table, dict)
        else []
    )
    if not isinstance(value, list) or not all(
        isinstance(name, str) for name in cast("list[object]", value)
    ):
        return f'[tool.rustest] ignore_plugins must be a list of plugin names, like ["html"], not {value!r}'
    return cast("list[str]", value)


def _autoloaded_plugins(
    blocked: Sequence[str], config_file: object, rootdir: str, ignored: Sequence[str]
) -> list[str]:
    from . import _fallback

    ini = _raw_ini(config_file)
    # pytest-timeout's ini defaults, for the workers (`_worker._timeout`), which do not carry
    # the ini; process-wide like RUSTEST_PYTEST9.
    os.environ["RUSTEST_TIMEOUT_INI"] = (
        f"{ini.get('timeout') or ''}\n{ini.get('timeout_method') or ''}"
    )
    reasons = _fallback.autoload_reasons(blocked, ini, rootdir, ignored)
    if not reasons:
        _fallback.apply_pytest_env(rootdir, ini, blocked)
    return reasons


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    # pytest reads its own `addopts`, so a handed-over session gets the user's argv as typed.
    user_argv = list(raw)
    # Which pytest's config rules apply (pytest 9's `pytest.toml`, `[tool.pytest]`, strict
    # keys): the engine's config resolution reads this (`config.rs::pytest9`).
    from ._fallback import pytest_major

    # ponytail: set process-wide, so workers and tests see a variable pytest never sets; an
    # environment given to the Rust calls alone would keep it out of theirs.
    os.environ["RUSTEST_PYTEST9"] = "1" if (pytest_major() or 0) >= 9 else "0"

    parser = build_parser()
    parser.fallback = "--no-pytest-fallback" not in raw
    # `addopts` is prepended to argv, which is what `Config._preparse` does
    # (`args[:] = self._validate_args(self.getini("addopts"), "via addopts config") + args`,
    # l. 1394-1397). *Prepended*, not appended, so an explicit command-line flag still wins a
    # last-one-wins option, and paths in `addopts` come first.
    #
    # `PYTEST_ADDOPTS` is spliced after it, below, while a session may still go to pytest.
    # `-o`/`--override-ini` is pulled out **first**, because the one key it supports is the
    # one that decides what argv even is. See `OVERRIDABLE_INI_KEYS` for why the list is one
    # entry long, and `_extract_ini_overrides` for why extraction precedes the splice.
    #
    # MECHANISM M1 of the Phase 4 Task 1b sweep, and the only architectural one of the nine.
    # rustest is RIGHT to refuse a collection-changing flag it does not implement --
    # silently ignoring `--doctest-modules` would manufacture a quiet divergence, and that
    # flag stays unimplemented here. The defect was that there was no way to say "read this
    # project's config except that key": no `-o`, no `--override-ini`, no `-c`. So a project
    # with such a flag in its ini `addopts` was a hard BLOCK rather than a degraded run --
    # measured on humanize, where `--doctest-modules` is provably inert (784 tests collected
    # with and without it) and still cost the entire suite, because rustest fails while
    # parsing the ini it found by walking up from its own cwd and the target repo is
    # read-only to the caller.
    raw, ini_overrides, malformed_overrides = _extract_ini_overrides(raw)
    if malformed_overrides:
        print(
            "ERROR: -o/--override-ini takes OPTION=VALUE; got "
            + ", ".join(repr(item) for item in malformed_overrides),
            file=sys.stderr,
        )
        return 4
    unsupported = sorted(set(ini_overrides) - OVERRIDABLE_INI_KEYS)
    if unsupported and parser.fallback:
        # pytest accepts any ini key, so this is "an option rustest does not have".
        return _hand_to_pytest(
            parser,
            raw,
            user_argv,
            [f"-o {key} is an ini option rustest cannot override" for key in unsupported],
        )
    if unsupported:
        print(
            "ERROR: -o/--override-ini cannot override "
            + ", ".join(repr(key) for key in unsupported)
            + f" (supported: {', '.join(sorted(OVERRIDABLE_INI_KEYS))})."
            + " Every other ini key is read by the engine's own config resolver, which has"
            + " no override channel -- accepting the flag and ignoring it would be a silent"
            + " no-op.",
            file=sys.stderr,
        )
        return 4

    try:
        resolved = _config_for_addopts(raw, parser)
    except _ArgError as exc:
        return _rejected(parser, exc, raw, user_argv)
    if "cache_dir" in ini_overrides:
        parser.cache_dir_set = True  # the user's own `-o` reaches pytest on a hand-off
    if "addopts" in ini_overrides:
        # `shlex.split` for the same reason the engine's `getini_args` does shell-like
        # splitting: `addopts` is one ini STRING, and `-k "not slow"` has to survive as two
        # arguments rather than three.
        import shlex

        addopts = shlex.split(ini_overrides["addopts"])
    else:
        addopts = [str(opt) for opt in resolved.get("addopts", ())]
    # pytest's order (`Config._preparse`): ini `addopts`, then `PYTEST_ADDOPTS`, then the command
    # line. rustest reads the variable only while a session may still go to pytest, so that a
    # `--no-pytest-fallback` run (the conformance harness, the benchmarks) is what it was.
    import shlex

    parser.fallback = "--no-pytest-fallback" not in addopts + raw
    env_opts = shlex.split(os.environ.get("PYTEST_ADDOPTS", "")) if parser.fallback else []
    origin = {tok: " (from PYTEST_ADDOPTS)" for tok in env_opts}
    origin |= {
        tok: f" (from addopts in {resolved.get('config_file')})"
        if resolved.get("config_file")
        else " (from addopts)"
        for tok in addopts
    }
    # `-o KEY=VALUE` in `addopts` or `PYTEST_ADDOPTS` is pytest's to apply: rustest reads only
    # the command line's, so these are lifted out here rather than parsed and forgotten.
    addopts, ini_a, _ = _extract_ini_overrides(addopts)
    env_opts, ini_e, _ = _extract_ini_overrides(env_opts)
    parser.cache_dir_set |= bool(_raw_ini(resolved.get("config_file")).get("cache_dir"))
    late_ini = [
        f"-o {key} is an ini option rustest cannot apply (from {where})"
        for where, found in (("addopts", ini_a), ("PYTEST_ADDOPTS", ini_e))
        for key in found
    ]
    raw = addopts + env_opts + raw
    parser.default_workers = _default_workers(raw, _blocked_plugins(raw))
    # Without the cache plugin pytest has no `cache_dir` option, and pytest 9 refuses an
    # unknown one: the hand-off must not pass rustest's.
    parser.cache_dir_set |= "cacheprovider" in _blocked_plugins(raw)
    parser.fallback = "--no-pytest-fallback" not in raw
    # pytest appends these two lines to **every** usage error, not only to one sourced from
    # a config file: they come from `_parser.extra_info`, which `Config._initini` fills in as
    # soon as rootdir is known (l. 1254-1255). Measured — a mistyped flag typed at the prompt
    # prints them too. `inifile:` is dropped rather than printed as `None` when there is no
    # config file, which is the one place this is deliberately terser than the oracle.
    config_file = resolved.get("config_file")
    rootdir = resolved.get("rootdir")
    parser.config_source_hint = (
        "\n".join(
            line
            for line in (
                f"  inifile: {config_file}" if config_file else "",
                f"  rootdir: {rootdir}",
            )
            if line
        )
        if rootdir
        else None
    )

    # Cosmetic pytest flags are dropped **before** the removed-flag scan and before parsing,
    # so `addopts = "-ra --tb=short"` is a note rather than an exit 4. See
    # `IGNORED_PYTEST_FLAGS` for what qualifies and why the list is short.
    # `-p NAME` is on the ignored list, so its names are read before it is dropped.
    plugin_names = _plugin_names(raw)
    blocked_plugins = _blocked_plugins(raw)
    raw, ignored = _drop_ignored_pytest_flags(raw)
    # While the session may still go to pytest, which honours these flags, the NOTEs wait:
    # they are printed only once the run has stayed with rustest.
    deferred = ignored if parser.fallback else []
    for flag in () if parser.fallback else ignored:
        print(
            f"NOTE: {flag} is a pytest reporting option rustest does not implement;"
            + " it was ignored.",
            file=sys.stderr,
        )

    def finish(code: int) -> int:
        for flag in deferred:
            print(
                f"NOTE: {flag} is a pytest reporting option rustest does not implement;"
                + " it was ignored.",
                file=sys.stderr,
            )
        return code

    # Scanned *after* the splice, so a repo whose `addopts` still carries a removed flag is
    # told so instead of having it swallowed by `nargs="*"` as a path.
    for flag, message in REMOVED_FLAGS.items():
        if flag in raw or any(arg.startswith(flag + "=") for arg in raw):
            # pytest's exit 4 (USAGE_ERROR), because that is exactly what this is.  argparse
            # would say 2, which in this CLI already means "collection error".
            source = f"\n{parser.config_source_hint}" if flag in addopts else ""
            print(f"ERROR: {message}{source}", file=sys.stderr)
            return 4

    # `--llm-schema` is a **query**, not a run: it answers "what does --llm emit?" and exits,
    # which is what `--help` is and is why it is answered here rather than off `args`.
    #
    # *Before* `parse_args`, deliberately. A tool discovering the output format should not have
    # to be standing in a project rustest can run -- and after the `addopts` splice above, a
    # repo whose ini carries a flag this CLI refuses (`--doctest-modules`, say) would make
    # `parse_args` exit 4 before any `args.llm_schema` branch could fire. Scanning `raw`
    # *after* the splice rather than before also means the flag works from `addopts`, which is
    # where a project that always wants the schema would put it.
    #
    # The argument is still registered on the parser (see `build_parser`): that is what puts it
    # in `--help` and what keeps `--llm-schema` from being read as a path by `nargs="*"` on the
    # `_config_for_addopts` probe.
    if "--llm-schema" in raw:
        from ._llm_schema import schema_json

        print(schema_json())
        return 0

    # `--version` is the same kind of thing as `--llm-schema` -- a query answered without a
    # run -- so it is answered in the same place and for the same three reasons: it must work
    # from a directory holding nothing this runner can collect, it must survive an `addopts`
    # carrying a flag this CLI refuses (which would exit 4 inside `parse_args` before any
    # `args.version` branch could fire), and it is registered on the parser above so `--help`
    # lists it and `nargs="*"` does not read it as a path.
    #
    # Shaped after `pytest --version`, measured on pytest 8.4.2: `pytest 8.4.2` on stdout,
    # exit 0.
    if "--version" in raw:
        from ._version import package_version

        print(f"rustest {package_version()}")
        return 0

    ignored = _ignored_plugins(rootdir) if parser.fallback else []
    if isinstance(ignored, str):
        print(f"ERROR: {ignored}", file=sys.stderr)
        return 4

    # What rustest cannot honour and pytest can, known before anything runs: `-p NAME`, and
    # the two environment variables pytest reads and rustest does not.
    handoff = (
        late_ini
        + [
            f"-p {name} loads a pytest plugin{origin.get(name) or origin.get('-p' + name, '')}"
            for name in plugin_names
        ]
        + ["PYTEST_PLUGINS is set, and rustest ignores it"] * bool(os.environ.get("PYTEST_PLUGINS"))
        # rustest applies `filterwarnings` itself, so turning pytest's warnings plugin off
        # is a request only pytest can honour.
        + ["-p no:warnings turns off the warning filters rustest applies"]
        * ("warnings" in blocked_plugins)
        # `--lf`/`--ff` are the cache provider's own options: pytest rejects them without it.
        + ["-p no:cacheprovider removes --lf and --ff, which pytest then rejects"]
        * (
            "cacheprovider" in blocked_plugins
            and any(f in raw for f in ("--lf", "--last-failed", "--ff", "--failed-first"))
        )
        + _autoloaded_plugins(
            blocked_plugins, resolved.get("config_file"), str(rootdir or os.getcwd()), ignored
        )
        + _retention_reasons(resolved.get("config_file"))
        # ponytail: under --no-pytest-fallback a wrongly typed TOML value is read leniently,
        # without a note that pytest 9 would reject it.
        + _toml_reasons(resolved.get("config_file"))
        if parser.fallback
        else []
    )
    if handoff:
        return _hand_to_pytest(
            parser, raw, user_argv, handoff, "without what these reasons ask for"
        )

    # A conftest's own options (`--runslow`, `--db-url x`) go to the workers, which parse them
    # against the declarations (`_hookshim.HookRunner.parse_args`); what nobody declares is
    # handed to pytest from there. Only while the session may still go to pytest, and not
    # under `--watch`, which refuses such a session up front (`_watch.needs_pytest`).
    unknown_args: list[dict[str, object]] = []
    conftest_args: list[str] = []
    if parser.fallback and "--watch" not in raw:
        kept, segments, first_pass = _conftest_args(parser, raw)
        from . import _fallback

        if segments and _fallback.pytest_available():
            raw, unknown_args, conftest_args = kept, segments, first_pass

    try:
        args = parser.parse_args(raw)
    except _ArgError as exc:
        return _rejected(parser, exc, raw, user_argv, origin)

    # Inert-flag refusal: `--llm-full` alone changes nothing about a human run, and accepting it would be the
    # silent no-op this CLI refuses everywhere else.
    if args.llm_full and not args.llm:
        print(
            "ERROR: --llm-full only affects --llm output, and --llm was not given, so it"
            + " would do nothing. Add --llm or drop --llm-full.",
            file=sys.stderr,
        )
        return 4

    if args.no_cov:  # pytest-cov's switch: every other coverage option is then inert
        args.cov = args.cov_report = args.cov_fail_under = None
        args.cov_branch = False
    if args.cov is None:  # pytest-cov registers nothing without `--cov`: `--cov-branch` is inert
        args.cov_branch = False
    # Branch coverage is pytest-cov's to measure: a line percentage under a branch setting
    # would overstate. Asked for by the flag or, quietly, by the coverage configuration; the
    # session goes to pytest, and is refused only where it may not (`--no-pytest-fallback`).
    branch = "--cov-branch" if args.cov_branch else None
    if branch is None and args.cov is not None and parser.fallback:
        try:
            from ._coverage import config_requests_branch

            if config_requests_branch():
                branch = "branch = True in the coverage configuration"
        except ImportError:  # no coverage.py: `core.run` says so
            pass
    if branch is not None and parser.fallback:
        return _hand_to_pytest(
            parser,
            raw,
            user_argv,
            [f"{branch} asks for branch coverage, and rustest measures lines only"],
        )
    if args.cov_branch:
        from ._coverage import branch_refusal

        print(f"ERROR: {branch_refusal()}", file=sys.stderr)
        return 4
    # `--cov-report` and `--cov-fail-under` without `--cov` do nothing, as under pytest-cov
    # (an `addopts` line often carries them while `--cov` is given only in CI).
    concurrency = _asyncio_concurrency(args.asyncio_concurrency, resolved.get("rootdir"))
    if isinstance(concurrency, str):
        print(f"ERROR: {concurrency}", file=sys.stderr)
        return 4
    # The workers read it (`_worker.CONCURRENCY_ENV`): spawn configuration, like the capture.
    if concurrency:
        os.environ["RUSTEST_ASYNCIO_CONCURRENCY"] = str(concurrency)
    else:
        _ = os.environ.pop("RUSTEST_ASYNCIO_CONCURRENCY", None)

    # argparse hands back the *default object itself* when no positional was supplied, so
    # identity separates `rustest` (no argument, and therefore `testpaths` decides the roots,
    # as in pytest) from an explicit `.` (an argument, which suppresses `testpaths`).
    # Forwarding the default would erase that distinction and quietly diverge from pytest on
    # every `testpaths` project.
    paths = [] if args.paths is parser.get_default("paths") else list(args.paths)
    args.hook_context = _hook_context(args, user_argv, resolved, raw, blocked_plugins)
    if "cache_dir" in ini_overrides:
        # The engine resolves it against the rootdir, as pytest's `Cache.for_config` does.
        args.hook_context["cache_dir"] = ini_overrides["cache_dir"]
        cast("dict[str, object]", args.hook_context["ini"])["cache_dir"] = ini_overrides[
            "cache_dir"
        ]
    args.hook_context["unknown_args"] = unknown_args
    args.conftest_args = conftest_args

    if args.affected and args.collect_only:
        print("ERROR: --affected cannot be combined with --collect-only.", file=sys.stderr)
        return 4
    if args.affected and args.watch:
        print("ERROR: --watch already runs the affected tests first.", file=sys.stderr)
        return 4
    if args.watch:
        try:
            return _watch_main(args, paths, resolved)
        except NeedsPytest as needs:
            from ._watch import needs_pytest

            print(needs_pytest(needs.reasons), file=sys.stderr)
            return 4

    if args.collect_only:
        if args.llm:
            # Collect-only's stdout is already a machine format -- one node id per line -- and
            # it produces no result, no status and no capture, so there is nothing for a
            # `fail` or `summary` line to say. Answering with a stream of `meta` and an
            # all-zero `summary` would be a well-formed lie about a run that never happened.
            print(
                "ERROR: --llm and --collect-only ask for different things: collect-only"
                + " runs no test, so there is no result to report as JSONL. Its stdout is"
                + " already machine-readable -- one node id per line. Drop one.",
                file=sys.stderr,
            )
            return 4
        if args.cov is not None and parser.fallback:
            return _hand_to_pytest(
                parser,
                raw,
                user_argv,
                ["--cov with --collect-only measures import-time lines, which rustest does not"],
            )
        if args.cov is not None:
            # Collect-only runs no test, so the only lines it could report are import-time
            # ones. Refused rather than answered with a number that means nothing.
            print(
                "ERROR: --cov and --collect-only ask for different things: collect-only"
                + " runs no test, so there is no execution to measure. Drop one.",
                file=sys.stderr,
            )
            return 4
        if _last_failed_mode(args) != "none":
            # pytest's `--lf` filters at collection time in a way that depends on whether any
            # failure was recorded at module level (probed: three shapes differ from a plain
            # filter).  Until the engine applies its own last-failed logic to a collect, the
            # honest answer is pytest's.
            reason = (
                "--collect-only with --lf/--ff lists what pytest's last-failed filter keeps,"
                + " which rustest's collection does not reproduce yet"
            )
            if not args.pytest_fallback:
                print(
                    f"ERROR: {reason}. Drop --no-pytest-fallback to let pytest answer it.",
                    file=sys.stderr,
                )
                return 4
            return _hand_to_pytest(
                parser, raw, user_argv, [reason], "the last-failed option would be ignored"
            )
        try:
            return finish(
                collect_only(
                    paths=paths,
                    workers=args.workers,
                    keyword=args.pattern,
                    mark_expr=args.mark_expr,
                    codeblocks=args.enable_codeblocks,
                    pytest_fallback=args.pytest_fallback,
                    hook_context=getattr(args, "hook_context", None),
                    strict_markers=args.strict_markers,
                    conftest_args=getattr(args, "conftest_args", ()),
                )
            )
        except NeedsPytest as needs:
            return _hand_to_pytest(parser, raw, user_argv, needs.reasons, needs.optout)

    # A session that went to pytest after rustest had started on it goes straight there the
    # next time, while nothing it could depend on has changed (`_fallback.recall`).
    rootdir = str(resolved.get("rootdir") or os.getcwd())
    memo = ""
    if args.pytest_fallback and (cache_dir := _cache_dir(args, resolved)) is not None:
        memo = os.path.join(cache_dir, "handoff.json")
    if memo and os.path.isfile(memo):
        from . import _fallback

        if remembered := _fallback.recall(memo, rootdir, user_argv, paths):
            return _hand_to_pytest(parser, raw, user_argv, remembered)
    environ = dict(os.environ)  # as `recall` saw it: the run sets variables of its own

    try:
        args.hand_files = _hand_files(args, user_argv, parser, resolved)
        if args.affected:
            code = _affected_main(args, paths, resolved)
        else:
            code = _run_with(args, paths, keyword=args.pattern, report_json=args.report_json)
    except NeedsPytest as needs:
        if memo:
            from . import _fallback

            _fallback.remember(memo, rootdir, user_argv, paths, needs.reasons, environ)
        if needs.discarded:
            sys.stdout.flush()
            print(
                f"rustest: discarding the {needs.discarded} results so far"
                + f" ({needs.reasons[0]}); rerunning the session under pytest",
                file=sys.stderr,
            )
        return _hand_to_pytest(parser, raw, user_argv, needs.reasons, needs.optout)
    return finish(code)
