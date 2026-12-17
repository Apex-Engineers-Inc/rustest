"""Starting a worker quickly: the bytecode bundle, and the workers started beside the CLI."""

from __future__ import annotations

import importlib.util
import os
import py_compile
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

from rustest import _boot
from rustest.__main__ import workers_to_prestart

from .helpers import clean_env, make_tree, run


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """An installed module, with its ``.pyc``."""
    source = tmp_path / "site-packages" / "lib.py"
    source.parent.mkdir()
    _edit(source, "VALUE = 1\n", 1_000_000_000)
    _ = py_compile.compile(str(source))
    return source


def _edit(source: Path, text: str, mtime: int) -> None:
    _ = source.write_text(text, encoding="utf-8")
    os.utime(source, (mtime, mtime))


def _load(source: Path, bundle: _boot.Bundle, monkeypatch: pytest.MonkeyPatch) -> object:
    """``VALUE`` of *source*, imported as a worker with *bundle* would."""
    with monkeypatch.context() as patch:
        for name in ("get_data", "set_data"):  # put back on leaving
            patch.setattr(SourceFileLoader, name, getattr(SourceFileLoader, name))
        bundle.install()
        spec = importlib.util.spec_from_file_location("lib", source)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.VALUE


def test_a_bundled_module_needs_no_pyc_and_an_edited_one_is_never_served_stale(
    library: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_boot, "_WORTH_WRITING", 1)
    path = str(tmp_path / "bytecode.bin")
    cached = importlib.util.cache_from_source(str(library))
    first = _boot.Bundle(path)
    assert _load(library, first, monkeypatch) == 1
    first.save()

    os.unlink(cached)
    second = _boot.Bundle(path)
    assert _load(library, second, monkeypatch) == 1
    assert not os.path.exists(cached)  # served from the bundle: nothing was compiled
    second.save()

    _edit(library, "VALUE = 2\n", 1_000_000_010)
    third = _boot.Bundle(path)
    assert _load(library, third, monkeypatch) == 2
    assert third.stale
    third.save()
    fourth = _boot.Bundle(path)
    assert _load(library, fourth, monkeypatch) == 2 and not fourth.stale


def test_an_install_starts_the_bundle_again(
    library: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same size, same time, new code: only the installer's deleted ``.pyc`` says so."""
    monkeypatch.setattr(_boot, "_WORTH_WRITING", 1)
    monkeypatch.setattr(sys, "path", [str(library.parent)])
    path = str(tmp_path / "bytecode.bin")
    first = _boot.Bundle(path)
    assert _load(library, first, monkeypatch) == 1
    first.save()
    assert _boot.Bundle(path).ready

    os.unlink(importlib.util.cache_from_source(str(library)))
    _edit(library, "VALUE = 2\n", 1_000_000_000)
    os.utime(library.parent, (2_000_000_000, 2_000_000_000))  # a new `.dist-info`
    assert _load(library, _boot.Bundle(path), monkeypatch) == 2


def test_bytecode_importlib_would_not_check_and_project_modules_are_not_bundled(
    library: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = py_compile.compile(
        str(library), invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH
    )
    bundle = _boot.Bundle(str(tmp_path / "bytecode.bin"))
    assert _load(library, bundle, monkeypatch) == 1
    mine = tmp_path / "mine.py"
    _edit(mine, "VALUE = 3\n", 1_000_000_000)
    assert _load(mine, bundle, monkeypatch) == 3
    assert bundle.missed == {}


@pytest.mark.parametrize("content", [b"", b"not marshal data", b"i\x01\x00\x00\x00"])
def test_a_damaged_bundle_is_an_empty_one(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "bytecode.bin"
    _ = path.write_bytes(content)
    assert _boot.Bundle(str(path)).ready == {}


@pytest.mark.parametrize(
    ("argv", "count"),
    [
        ([], 2),
        (["tests", "-k", "x"], 2),
        (["-n", "1"], 1),
        (["-n1"], 1),
        (["--workers=1"], 1),
        (["--watch"], 2),
        (["--cov=src", "--color=yes"], 2),
        (["test_a.py::test_x", "test_a.py::test_y"], 1),
        (["--collect-only"], 0),
        (["--pdb"], 0),
        (["-p", "no:cacheprovider"], 0),
    ],
)
def test_how_many_workers_start_beside_the_cli(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], count: int
) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 8)
    assert workers_to_prestart(argv, "2") == count
    assert workers_to_prestart(argv, "") == workers_to_prestart(argv, "x") == 0


@pytest.mark.parametrize("given", ["RUSTEST_", "SUITE_"])
def test_a_worker_started_early_gets_the_environment_a_fresh_one_would(
    tmp_path: Path, given: str
) -> None:
    files = {
        f"test_{name}.py": (
            f"import os\ndef test_{name}():\n    assert os.environ['{prefix}LATE'] == 'set'\n"
            f"    assert '{prefix}GONE' not in os.environ\n"
        )
        for name, prefix in (("told", "RUSTEST_"), ("fresh", "SUITE_"))
        if prefix == given
    } | {"test_b.py": "def test_b(): pass\n"}
    tree = make_tree(tmp_path, "early", files)
    code = (
        f"import os, sys\nfrom rustest import rust\nos.environ['{given}GONE'] = '1'\n"
        "rust.prestart(sys.executable, 2)\n"
        f"del os.environ['{given}GONE']\nos.environ['{given}LATE'] = 'set'\n"
        "from rustest.cli import main\nsys.argv = ['rustest', '-n', '2']\nsys.exit(main())"
    )
    result = run([sys.executable, "-c", code], tree, clean_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tree / ".rustest_cache" / "workers").read_text() == "2"


def test_watch_boots_the_next_reruns_workers_and_ends_them_on_leaving(tmp_path: Path) -> None:
    tree = make_tree(tmp_path, "watched", {"test_a.py": "def test_a(): pass\n"})
    code = """
import contextlib, sys
from rustest import _watch, rust

counts, start, pressed = [], rust.prestart, iter("\\rq")

def prestart(python, workers, cache_dir=None):
    counts.append(workers)
    start(python, workers, cache_dir)

class Keys:
    raw = staticmethod(contextlib.nullcontext)
    read = staticmethod(lambda: next(pressed))
    flush = staticmethod(lambda: None)

rust.prestart, _watch.TerminalKeys = prestart, Keys
sys.stdin.isatty = sys.stdout.isatty = lambda: True
from rustest.cli import main
sys.argv = ["rustest", "--watch", "-n", "2"]
code = main()
print("counts", counts)
sys.exit(code)
"""
    result = run([sys.executable, "-c", code], tree, clean_env())
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr.count("1 passed") == 2
    assert "counts [2, 2, 0]" in result.stdout


def test_a_suite_that_sets_its_own_environment_stops_starting_workers_early(tmp_path: Path) -> None:
    tree = make_tree(tmp_path, "env", {"test_a.py": "def test_a(): pass\n"})
    code = (
        "import os, sys\nfrom rustest import cli, __main__\nmain = cli.main\n"
        "def patched():\n    {}\n    return main()\n"
        "cli.main = patched\nsys.argv = ['rustest']\nsys.exit(__main__.main())"
    )
    for change, kept in (("pass", True), ("os.environ['TZ'] = 'UTC'", False)):
        result = run([sys.executable, "-c", code.format(change)], tree, clean_env())
        assert result.returncode == 0, result.stdout + result.stderr
        assert (tree / ".rustest_cache" / "workers").exists() is kept
