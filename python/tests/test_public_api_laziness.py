"""The public API is bound lazily; this pins that laziness is invisible and safe.

``python -m rustest`` executes ``rustest/__init__.py`` before ``__main__``, so whatever that
module imports is on the critical path of every invocation — a collect-only run, a
``--report-json`` run, and each of the N worker subprocesses a run spawns. Phase 2 Task 3
made the exports lazy (PEP 562 ``__getattr__``) and measured the package import falling from
~390 ms above a bare interpreter to ~30 ms.

Laziness is only worth having if it is *invisible*, so the tests here are in two halves:

* the API still resolves, in every spelling a user writes it;
* the modules that made it slow are genuinely not imported any more — a regression that
  reintroduced a top-level ``import rich`` would leave every test above green.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

import rustest


def _in_fresh_interpreter(code: str) -> str:
    """Run *code* in a new interpreter and return its stdout.

    Import-graph questions cannot be answered in-process: this test session has already
    imported half of rustest, so ``sys.modules`` here says nothing about what a fresh
    ``python -m rustest`` pulls in.
    """
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


# ---------------------------------------------------------------------------
# the API still resolves
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(rustest.__all__))
def test_every_exported_name_resolves(name: str) -> None:
    """``__all__`` is a promise; a lazy module can break it without anything else noticing."""
    assert getattr(rustest, name) is not None


@pytest.mark.parametrize("name", sorted(rustest.__all__))
def test_every_exported_name_resolves_by_from_import(name: str) -> None:
    """``from rustest import x`` takes a different path through the import system than
    ``rustest.x``, and it is the spelling every test file in the wild uses."""
    out = _in_fresh_interpreter(f"from rustest import {name}; print(type({name}).__name__)")
    assert out


def test_a_missing_name_still_raises_attribute_error() -> None:
    with pytest.raises(AttributeError, match="no attribute 'not_a_real_export'"):
        _ = rustest.not_a_real_export


def test_dir_lists_the_whole_api_before_anything_is_touched() -> None:
    """Tab completion in a REPL is the one user-visible way a lazy module can differ."""
    out = _in_fresh_interpreter("import rustest; print(' '.join(sorted(dir(rustest))))")
    listed = set(out.split())
    assert set(rustest.__all__) <= listed


def test_a_resolved_name_is_cached_in_the_module_dict() -> None:
    """After first use, lookup must be an ordinary dict hit rather than a ``__getattr__`` call.

    Otherwise every ``@fixture`` in a large conftest would pay an ``import_module`` round
    trip. Asserted through ``vars()``, which sees the module ``__dict__`` directly.
    """
    out = _in_fresh_interpreter(
        "import rustest\n"
        "before = 'fixture' in vars(rustest)\n"
        "_ = rustest.fixture\n"
        "print(before, 'fixture' in vars(rustest))"
    )
    assert out == "False True"


# ---------------------------------------------------------------------------
# the collision that laziness makes possible
# ---------------------------------------------------------------------------


def test_no_lazy_export_collides_with_a_submodule() -> None:
    """A lazily exported name must not also be a module file name.

    PEP 562's ``__getattr__`` runs **only when normal lookup fails**, and importing
    ``rustest.<name>`` binds the *module* into the package ``__dict__``. From then on the
    lazy attribute is unreachable and the name silently means the module instead — which is
    exactly the bug ``approx`` hit (``rustest/compat/pytest.py`` does
    ``from rustest.approx import approx``, so the shadowing happened on every worker).

    This is the general form, so the next such export fails here instead of at a user's
    ``TypeError: 'module' object is not callable``.
    """
    package = Path(rustest.__file__).parent
    submodules = {p.stem for p in package.glob("*.py")} | {
        p.name for p in package.iterdir() if p.is_dir() and (p / "__init__.py").exists()
    }
    collisions = sorted(set(rustest._LAZY) & submodules)
    assert not collisions, (
        f"these exports are lazy but share a name with a submodule: {collisions}. "
        "Bind them eagerly in __init__.py instead (see the `approx` comment there)."
    )


def test_approx_is_the_class_even_after_its_module_is_imported() -> None:
    """The regression itself, in the order that triggered it.

    Importing the submodule first is what a worker does (via the pytest compat shim), so the
    assertion order here is not incidental.
    """
    out = _in_fresh_interpreter(
        "import rustest.approx\n"
        "import rustest\n"
        "print(callable(rustest.approx), rustest.approx([0.3, 0.3]) == [0.3, 0.3])"
    )
    assert out == "True True"


# ---------------------------------------------------------------------------
# the laziness is real
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "forbidden"),
    [
        # `rich` is ~230 ms and only the terminal display uses it.
        ("import rustest", "rich"),
        ("import rustest.cli", "rich"),
        # The worker pays its import graph N times per run; `asyncio` is ~240 ms of it and is
        # needed only by a suite that actually contains an async test.
        ("import rustest._worker", "rich"),
        ("import rustest._worker", "asyncio"),
        # The live renderer is imported inside `core.run`, orchestrator process only.
        ("import rustest", "rustest._progress"),
        ("import rustest.cli", "rustest._progress"),
        ("import rustest._worker", "rustest._progress"),
        ("import rustest", "rustest._fallback"),
        ("import rustest.cli", "rustest._fallback"),
        ("import rustest._worker", "rustest._fallback"),
        ("import rustest", "rustest._watch"),
        ("import rustest.cli", "rustest._watch"),
        ("import rustest._worker", "rustest._watch"),
        ("import rustest", "rustest._rich_progress"),
        ("import rustest.cli", "rustest._rich_progress"),
        ("import rustest._worker", "rustest._rich_progress"),
        ("import rustest", "ctypes"),
        ("import rustest.cli", "ctypes"),
        ("import rustest", "shutil"),
    ],
)
def test_the_hot_paths_do_not_import_the_expensive_modules(entry: str, forbidden: str) -> None:
    out = _in_fresh_interpreter(
        f"{entry}\n"
        "import sys\n"
        f"print(any(m == {forbidden!r} or m.startswith({forbidden!r} + '.') for m in sys.modules))"
    )
    assert out == "False", f"{entry!r} pulled in {forbidden!r}"


def test_a_piped_run_never_imports_rich(tmp_path: Path) -> None:
    """``rich`` is the terminal display's alone: a run whose stdout is a pipe -- CI, a log
    file, anything parsing pytest's lines -- pays nothing for it."""
    _ = (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    _ = (tmp_path / "test_a.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    out = _in_fresh_interpreter(
        "import sys\n"
        "from rustest import core\n"
        f"_ = core.run(paths=[{str(tmp_path)!r}], workers=1)\n"
        "print('rich-imported', 'rich' in sys.modules)"
    )
    assert out.splitlines()[-1] == "rich-imported False"


def test_importing_the_package_does_not_pull_in_the_cli_or_the_engine() -> None:
    """``import rustest`` in a user's ``conftest.py`` must not load the CLI or the extension.

    ``rustest.core`` imports the compiled extension, which is the single largest remaining
    import on any path; a library user asking only for ``@fixture`` should not pay it.
    """
    out = _in_fresh_interpreter(
        "import rustest\n"
        "import sys\n"
        "print(sorted(m for m in ('rustest.cli', 'rustest.core', 'rustest.rust')"
        " if m in sys.modules))"
    )
    assert out == "[]"


# ---------------------------------------------------------------------------
# the argparse import wall
# ---------------------------------------------------------------------------


def test_building_the_parser_imports_neither_shutil_nor_colorize() -> None:
    """The wall this exists to remove.

    ``ArgumentParser.add_argument`` builds a ``HelpFormatter`` twice per argument, and stock
    ``HelpFormatter.__init__`` imports ``shutil`` (for the terminal size) while ``_set_color``
    imports ``_colorize``. With 15 arguments that is 30 constructions on **every** rustest
    invocation — a collect-only run, a worker subprocess — none of which ever prints help.
    ``shutil`` drags ``bz2``/``lzma``/``zlib``/``zstd`` behind it for archive support that has
    nothing to do with terminal width.
    """
    out = _in_fresh_interpreter(
        "from rustest.cli import build_parser\n"
        "_ = build_parser()\n"
        "import sys\n"
        "print(sorted(m for m in ('shutil', '_colorize', 'bz2', 'lzma') if m in sys.modules))"
    )
    assert out == "[]"


def test_help_output_is_unchanged_by_the_lazy_formatter() -> None:
    """The deferral must be invisible: same text, same width, same wrapping.

    Compared against a parser built with **stock** ``argparse.HelpFormatter`` rather than
    against a transcript, so a future argparse that changes its layout moves both sides
    together and this keeps testing the only thing it is about — that our subclass is
    equivalent.

    ``COLUMNS`` is pinned so the two parsers cannot disagree merely because the terminal was
    measured at two different moments.
    """
    script = (
        "import argparse, os\n"
        "os.environ['COLUMNS'] = '100'\n"
        "from rustest.cli import build_parser\n"
        "lazy = build_parser()\n"
        "stock = build_parser()\n"
        "stock.formatter_class = argparse.HelpFormatter\n"
        "for group in stock._action_groups:\n"
        "    group.formatter_class = argparse.HelpFormatter\n"
        "print(lazy.format_help() == stock.format_help())\n"
        "print(lazy.format_usage() == stock.format_usage())\n"
    )
    assert _in_fresh_interpreter(script) == "True\nTrue"


def test_terminal_columns_matches_shutil() -> None:
    """``core.terminal_columns`` is a port of ``shutil.get_terminal_size().columns``.

    Asserted against the real ``shutil`` — importing it here is free, this is a test — across
    the three cases whose semantics differ: ``COLUMNS`` set, ``COLUMNS`` unset, and
    ``COLUMNS`` present but not a number (shutil falls through to the terminal query rather
    than raising).
    """
    script = (
        "import os, shutil\n"
        "from rustest.core import terminal_columns\n"
        "results = []\n"
        "for value in ('100', None, 'not-a-number', '0'):\n"
        "    if value is None:\n"
        "        os.environ.pop('COLUMNS', None)\n"
        "    else:\n"
        "        os.environ['COLUMNS'] = value\n"
        "    results.append(terminal_columns() == shutil.get_terminal_size().columns)\n"
        "print(all(results), results)\n"
    )
    out = _in_fresh_interpreter(script)
    assert out.startswith("True"), out


def test_the_formatter_degrades_instead_of_raising_without_colorize() -> None:
    """The fallback's actual value when ``_colorize`` cannot be imported.

    ``_colorize`` is version-gated stdlib private API: absent on 3.12, present on 3.13
    *without* ``decolor``/``get_theme``, complete only on 3.14 — all three measured. The
    ``_theme``/``_decolor`` properties that reach for it are read only by **3.14's**
    argparse, so the branch is unreachable on the versions where the import would fail.
    `_colorization` is reached through `importlib.import_module` for that reason: at the
    3.12 floor CI type-checks against, a plain `import` is unresolvable.

    This pins the fallback — ``(None, _identity)``: no theme object, and a decolor that
    leaves text alone, which is what argparse's own pre-3.14 formatter effectively carries.

    **Why this does not also assert that `format_help()` renders.** That combination does not
    exist. Blocking `_colorize` on a 3.14 interpreter leaves 3.14's argparse still reaching
    for `self._theme`, and no fallback short of a fabricated theme object would satisfy it —
    while a real 3.12, where the import genuinely fails, has an argparse that never reads the
    property at all. Full `--help`, `--help --color always`, a usage error and a complete run
    were verified against a real 3.12 build instead; simulating the shape cross-version would
    only pin a configuration no user can be in.

    Regression test: CI's Type Check job caught the unresolvable import, and nothing covered
    the runtime side of the same question.
    """
    script = (
        "import sys\n"
        "sys.modules['_colorize'] = None\n"
        "from rustest.cli import _LazyHelpFormatter, _identity\n"
        "formatter = _LazyHelpFormatter('rustest', width=80)\n"
        # As argparse's `_get_formatter` does after construction (colour on: the import path).
        "formatter._set_color(True)\n"
        "theme, decolor = formatter._colorization()\n"
        "print(theme is None)\n"
        "print(decolor is _identity)\n"
        "print(decolor('plain text'))\n"
    )
    assert _in_fresh_interpreter(script) == "True\nTrue\nplain text"
