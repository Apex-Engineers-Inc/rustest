"""``rustest._affected``: ``--affected`` end to end, and ``--watch`` running affected tests first.

Most of these try to make ``--affected`` skip a test whose result changed.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from rustest import _affected

from .helpers import clean_env, make_tree, run, write

LIB = """import os

LIMIT = 5

def a():
    return 1

def b():
    return 2

def limit():
    return LIMIT

def made():
    return 3

class Thing:
    def size(self):
        return 4

def build():
    return Thing()
"""

TREE = {
    "lib.py": LIB,
    "conftest.py": (
        "import pytest, lib\n\n@pytest.fixture(scope='module')\ndef shared():\n"
        "    return lib.made()\n"
    ),
    "test_a.py": "import lib\ndef test_a(): assert lib.a() == 1\ndef test_a2(): pass\n",
    "test_b.py": "import lib\ndef test_b(): assert lib.b() == 2\n",
    "test_c.py": (
        "import lib\ndef test_limit(): assert lib.limit() == 5\n"
        "def test_size(): assert lib.build().size() == 4\n"
    ),
    "test_d.py": "def test_d1(shared): assert shared\ndef test_d2(shared): assert shared == 3\n",
}


def _affected_run(tree: Path, *args: str) -> tuple[int, str]:
    """The exit code, and what ran: ``"1 failed, 2 passed"``, ``"everything: <why>"`` or ``""``."""
    result = run([sys.executable, "-m", "rustest", "--affected", *args], tree, clean_env())
    shown = result.stdout + result.stderr
    counts = re.findall(r"((?:\d+ (?:failed|passed|skipped|error)s?(?:, )?)+) in ", shown)
    why = re.search(r"--affected: running everything: (.*)", shown)
    assert "INTERNALERROR" not in shown and "_affected.py" not in shown, shown
    if why:
        return result.returncode, f"everything: {why[1].strip()}"
    if not counts:
        assert "--affected: nothing the" in shown, shown
    return result.returncode, str(counts[-1]) if counts else ""


def _edit(tree: Path, name: str, old: str, new: str) -> None:
    text = (tree / name).read_text(encoding="utf-8")
    assert old in text
    write(tree / name, text.replace(old, new, 1))


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    tree = make_tree(tmp_path, "project", TREE)
    assert _affected_run(tree) == (0, "everything: there is no record of a complete run yet")
    return tree


def test_only_the_callers_of_an_edited_function_run_until_they_pass(tree: Path) -> None:
    assert _affected_run(tree) == (0, "")
    _edit(tree, "lib.py", "return 1", "return 10")
    assert _affected_run(tree) == (1, "1 failed")
    assert _affected_run(tree) == (1, "1 failed")  # still failing: never forgotten
    _edit(tree, "lib.py", "return 2", "return 1 + 1")
    assert _affected_run(tree) == (1, "1 failed, 1 passed")
    _edit(tree, "lib.py", "return 10", "return 1")
    assert _affected_run(tree) == (0, "1 passed")
    assert _affected_run(tree) == (0, "")


def test_a_comment_or_a_new_name_reruns_nothing_and_a_new_statement_everything(tree: Path) -> None:
    _edit(tree, "lib.py", "def a():", "# a comment\n\ndef a():")
    assert _affected_run(tree) == (0, "")
    # A new name is seen by the code that names it and by whoever looks names up where it is
    # (`test_affected_names.py`): here, no test.
    _edit(tree, "lib.py", "import os\n", "import os\nimport json\n")
    assert _affected_run(tree) == (0, "")
    _edit(tree, "lib.py", "def b():", "def fresh():\n    return json\n\ndef b():")
    assert _affected_run(tree) == (0, "")
    # A new method is seen by whoever holds one of the class: the test that made one.
    _edit(
        tree,
        "lib.py",
        "    def size(self):",
        "    def more(self):\n        return 0\n\n    def size(self):",
    )
    assert _affected_run(tree) == (0, "1 passed")
    # What a file does when it is imported, every test may see.
    _edit(tree, "lib.py", "LIMIT = 5", "LIMIT = 5\nos.environ.setdefault('LIB', '1')")
    assert _affected_run(tree) == (
        0,
        "everything: lib.py changed outside its functions: what it runs when imported",
    )
    assert _affected_run(tree) == (0, "")


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("lib.py", "LIMIT = 5", "LIMIT = 6"),
        ("lib.py", "class Thing:", "class Thing(int):"),
        ("lib.py", "def build():", "def len(x):\n    return 0\n\ndef build():"),
        ("lib.py", "def build():", "def a():\n    return 9\n\ndef build():"),
        ("lib.py", "def build():", "@print\ndef extra():\n    return 0\n\ndef build():"),
        ("lib.py", "import os\n", "import os\nimport unseen\n"),
        ("lib.py", "    def size(self):", "    def __len__(self): return 0\n    def size(self):"),
        ("lib.py", "def b():", "def b(x=1):"),
        ("lib.py", "return 3", "return 30"),  # only a module-scoped fixture calls it
        ("conftest.py", "import pytest", "import os, pytest\nos.environ['X'] = '1'"),
        ("pytest.ini", "[pytest]", "[pytest]\naddopts = -q"),
    ],
)
def test_what_cannot_be_pinned_on_tests_runs_everything(
    tree: Path, name: str, old: str, new: str
) -> None:
    write(tree / "unseen.py", "")
    _edit(tree, name, old, new)
    assert _affected_run(tree)[1].startswith("everything: ")


def test_edited_new_and_deleted_test_files(tree: Path) -> None:
    _edit(tree, "test_a.py", "def test_a2(): pass", "def test_a3(): assert 0")
    write(tree / "test_new.py", "def test_new(): pass\n")
    (tree / "test_b.py").unlink()
    assert _affected_run(tree) == (1, "1 failed, 2 passed")  # both of test_a.py, and the new one
    _edit(tree, "test_a.py", "assert 0", "assert 1")
    assert _affected_run(tree) == (0, "1 passed")
    _edit(tree, "lib.py", "return 2", "return 3")
    assert _affected_run(tree) == (0, "")  # its only caller is gone


def test_a_run_that_stopped_early_or_broke_vouches_for_nothing(tmp_path: Path) -> None:
    tree = make_tree(tmp_path, "project", {**TREE, "test_a.py": "def test_a(): assert 0\n"})
    _ = _affected_run(tree, "-x", "-n", "1")
    assert _affected_run(tree)[1].startswith("everything: there is no record")
    _edit(tree, "test_b.py", "== 2", "== 2 and 0")
    write(tree / "test_e.py", "def test_e1(): assert 0\ndef test_e2(): assert 0\n")
    _ = _affected_run(tree, "-x", "-n", "1")
    assert _affected_run(tree) == (1, "4 failed")  # test_a, test_b, and both that -x never reached


def test_a_test_that_starts_a_process_always_runs(tmp_path: Path) -> None:
    code = "import subprocess, sys\ndef test_p(): subprocess.run([sys.executable, '-c', ''])\n"
    tree = make_tree(tmp_path, "project", {**TREE, "test_process.py": code})
    _ = _affected_run(tree)
    assert _affected_run(tree) == (0, "1 passed")


def test_a_data_file_a_test_opened_counts(tmp_path: Path) -> None:
    files = {
        "data/page.txt": "hello",
        "test_data.py": (
            "from pathlib import Path\nPAGE = Path(__file__).parent / 'data' / 'page.txt'\n"
            "def test_page(): assert PAGE.read_text() == 'hello'\n"
            "def test_missing():\n    try: open(PAGE.parent / 'more.txt')\n"
            "    except FileNotFoundError: return\n    assert 0\n"
        ),
    }
    tree = make_tree(tmp_path, "project", {**TREE, **files})
    _ = _affected_run(tree)
    assert _affected_run(tree) == (0, "")
    write(tree / "data" / "page.txt", "goodbye")
    assert _affected_run(tree) == (1, "1 failed")
    write(tree / "data" / "page.txt", "hello")
    write(tree / "data" / "more.txt", "")
    assert _affected_run(tree) == (1, "1 failed, 1 passed")


def test_a_module_first_imported_inside_a_test_is_every_tests(tmp_path: Path) -> None:
    files = {
        "lazy.py": "import table\nTABLE = table.build()\n",
        "table.py": "def build():\n    return 1\ndef other():\n    return 2\n",
        "test_lazy.py": (
            "def test_first():\n    import table\n    assert table.build()\n"
            "    import lazy\n    assert table.other() == 2\n"
            "def test_second():\n    import lazy\n    assert lazy.TABLE == 1\n"
        ),
    }
    tree = make_tree(tmp_path, "project", {**TREE, **files})
    _ = _affected_run(tree)
    _edit(tree, "table.py", "return 2", "return 1 + 1")
    assert _affected_run(tree) == (0, "1 passed")  # called by a test, not by an import
    _edit(tree, "table.py", "return 1\n", "return 3\n")
    assert _affected_run(tree)[1].startswith("everything: build in table.py changed")


def test_files_a_test_writes_and_runs_are_not_the_projects(tmp_path: Path) -> None:
    code = (
        "import pathlib, sys\n"
        "def test_here():\n    made = pathlib.Path(__file__).parent / 'made_here.py'\n"
        "    made.write_text('def f(): return 1')\n    import made_here\n"
        "    assert made_here.f()\n    made.unlink()\n"
        "def test_there(tmp_path, monkeypatch):\n    monkeypatch.syspath_prepend(tmp_path)\n"
        "    (tmp_path / 'made_there.py').write_text('def f(): return 1')\n"
        "    import made_there\n    assert made_there.f()\n"
    )
    tree = make_tree(tmp_path, "project", {**TREE, "test_write.py": code})
    _ = _affected_run(tree)
    exit_code, ran = _affected_run(tree)
    assert exit_code == 0 and not ran.startswith("everything"), ran


def test_what_runs_under_a_caching_decorator_is_every_tests(tmp_path: Path) -> None:
    files = {
        "memo.py": (
            "import functools\n\ndef deep():\n    return 1\n\ndef plain():\n    return 2\n\n"
            "@functools.cache\ndef table():\n    return deep()\n"
        ),
        "test_memo.py": (
            "import memo\ndef test_first(): assert memo.plain() and memo.table() == 1\n"
            "def test_second(): assert memo.table() == 1\n"
        ),
    }
    tree = make_tree(tmp_path, "project", {**TREE, **files})
    _ = _affected_run(tree, "-n", "1")
    _edit(tree, "memo.py", "return 2", "return 2 + 0")
    assert _affected_run(tree, "-n", "1") == (0, "1 passed")
    _edit(tree, "memo.py", "return 1", "return 5")
    assert _affected_run(tree, "-n", "1")[1].startswith("everything: deep in memo.py changed")


LEFT = {
    "lazy.py": """
class App:
    def __init__(self):
        self.stack = None

    def call(self):
        if self.stack is None:
            self.stack = build()
        return self.stack[0]

def build():
    return [1]

class Client:
    def __init__(self, app):
        self.app = app

class Words:
    _only = None

    @classmethod
    def only(cls):
        if cls._only is None:
            cls._only = cls()
            cls._only.words = words()
        return cls._only

def words():
    return [2]

_settings = None

def settings():
    global _settings
    if _settings is None:
        _settings = load()
    return _settings

def load():
    return {"n": 3}

_memo = {}

def square(n):
    if n not in _memo:
        _memo[n] = multiply(n, n)
    return _memo[n]

def multiply(a, b):
    return a * b
""",
    "conftest.py": (
        "import pytest, lazy\n\n"
        "@pytest.fixture(scope='session')\ndef app():\n    return lazy.App()\n\n"
        "@pytest.fixture(scope='session')\ndef client():\n    return lazy.Client(lazy.App())\n"
    ),
    "test_module_object.py": (
        "import lazy\napp = lazy.App()\n"
        "def test_1(): assert app.call() == 1\ndef test_2(): assert app.call() == 1\n"
    ),
    "test_fixture.py": (
        "def test_1(app): assert app.call() == 1\ndef test_2(app): assert app.call() == 1\n"
    ),
    "test_behind_fixture.py": (
        "def test_1(client): assert client.app.call() == 1\n"
        "def test_2(client): assert client.app.call() == 1\n"
    ),
    "test_on_class.py": (
        "import lazy\ndef test_1(): assert lazy.Words.only().words == [2]\n"
        "def test_2(): assert lazy.Words.only().words == [2]\n"
    ),
    "test_global.py": (
        "import lazy\ndef test_1(): assert lazy.settings()['n'] == 3\n"
        "def test_2(): assert lazy.settings()['n'] == 3\n"
    ),
    "test_memo.py": (
        "import lazy\ndef test_1(): assert lazy.square(2) == 4\n"
        "def test_2(): assert lazy.square(2) == 4\n"
    ),
    "test_none.py": "import lazy\ndef test_1(): assert lazy.multiply(1, 1) == 1\n",
}


@pytest.mark.parametrize(
    ("only", "old", "new", "function"),
    [
        ("test_module_object.py", "return [1]", "return [0]", "build"),
        ("test_fixture.py", "return [1]", "return [0]", "build"),
        ("test_behind_fixture.py", "return [1]", "return [0]", "build"),
        ("test_on_class.py", "return [2]", "return [0]", "words"),
        ("test_global.py", '{"n": 3}', '{"n": 0}', "load"),
        ("test_memo.py", "return a * b", "return 0", "multiply"),
    ],
)
def test_what_a_test_left_behind_for_the_next_is_every_tests(
    tmp_path: Path, only: str, old: str, new: str, function: str
) -> None:
    """Only the first test of each file calls *function*: the second gets what it made."""
    files = {name: text for name, text in LEFT.items() if name in ("lazy.py", "conftest.py", only)}
    tree = make_tree(tmp_path, "project", files | {"test_none.py": LEFT["test_none.py"]})
    _ = _affected_run(tree, "-n", "1")
    assert _affected_run(tree, "-n", "1") == (0, "")
    _edit(tree, "lazy.py", old, new)
    code, ran = _affected_run(tree, "-n", "1")
    assert code == 1
    assert ran.startswith(f"everything: {function} in lazy.py"), ran


def test_a_new_module_can_change_what_an_import_finds(tmp_path: Path) -> None:
    files = {
        "speed.py": "try:\n    import fast as impl\nexcept ImportError:\n    impl = None\n",
        "test_speed.py": "import speed\ndef test_speed(): assert speed.impl is None\n",
    }
    tree = make_tree(tmp_path, "project", {**TREE, **files})
    _ = _affected_run(tree)
    write(tree / "fast.py", "")
    assert _affected_run(tree)[1].startswith("everything: a module was added")


def test_a_test_that_draws_on_chance_always_runs(tmp_path: Path) -> None:
    files = {
        "test_dice.py": (
            "import random, lib\n"
            "def test_global(): assert lib.a() if random.random() < 2 else lib.b()\n"
            "def test_seeded(): assert random.Random(7).random() < 2\n"
        ),
        "test_given.py": (
            "from hypothesis import given, strategies as st\n"
            "@given(st.integers())\ndef test_given(n): assert n == n\n"
        ),
    }
    pytest.importorskip("hypothesis")
    tree = make_tree(tmp_path, "project", {**TREE, **files})
    _ = _affected_run(tree)
    for _ in range(3):  # what Hypothesis leaves in its own caches differs by what it drew
        assert _affected_run(tree) == (0, "2 passed")  # not the one with a generator of its own


def test_asking_hypothesis_about_a_test_is_not_chance(tmp_path: Path) -> None:
    """Its pytest plugin asks of every test; only a test that draws always runs."""
    pytest.importorskip("hypothesis")
    asks = (
        "from hypothesis import is_hypothesis_test\n"
        "def test_asks(): assert not is_hypothesis_test(test_asks)\n"
    )
    tree = make_tree(tmp_path, "project", {**TREE, "test_asks.py": asks})
    _ = _affected_run(tree)
    assert _affected_run(tree) == (0, "")  # nothing ran


def test_the_tests_that_leave_something_run_with_any_other(tmp_path: Path) -> None:
    files = {
        "state.py": "N = 0\n",
        "test_bump.py": (
            "import pytest, random, state\n"
            "@pytest.mark.parametrize('i', range(9))\n"
            "def test_bump(i): state.N += 1\n"
            "def test_dice(): assert random.random() < 2\n"
        ),
    }
    tree = make_tree(tmp_path, "project", {**TREE, **files})
    _ = _affected_run(tree)
    # the one that always runs may go by what the nine left: more than half, so everything
    assert _affected_run(tree)[1].startswith("everything: 10 of 17 tests would run: 9 leave")


def test_a_test_file_other_files_import_is_not_only_its_own(tmp_path: Path) -> None:
    files = {
        "test_base.py": "VALUE = 1\ndef test_base(): pass\n",
        "test_user.py": "import test_base\ndef test_user(): assert test_base.VALUE == 1\n",
    }
    tree = make_tree(tmp_path, "project", {**TREE, **files})
    _ = _affected_run(tree)
    _edit(tree, "test_base.py", "VALUE = 1", "VALUE = 2")
    assert _affected_run(tree)[1].startswith("everything: test_base.py changed")


def test_a_recorder_that_breaks_costs_the_record_and_not_the_run(tmp_path: Path) -> None:
    broken = "import rustest._affected as a\ndef boom(*args): raise ZeroDivisionError\n"
    files = {**TREE, "conftest.py": TREE["conftest.py"] + broken + "a._settle = boom\n"}
    tree = make_tree(tmp_path, "project", files)
    for _ in range(2):  # the second starts from nothing again
        result = run([sys.executable, "-m", "rustest", "--affected"], tree, clean_env())
        assert result.returncode == 0, result.stdout + result.stderr
        assert "no record of a complete run yet" in result.stderr
        assert "could not record this run (ZeroDivisionError)" in result.stderr


def test_every_option_is_known_to_change_the_tests_or_not() -> None:
    """A new option must say which: one left out of the record's name would let a run with it
    vouch for a run without."""
    from rustest import cli

    options = set(vars(cli.build_parser().parse_args([])))
    assert options - cli._SAME_TESTS == set(cli._OTHER_TESTS) - {"conftest_args"}


def test_each_selection_has_its_own_record(tree: Path) -> None:
    assert _affected_run(tree, "test_a.py")[1].startswith("everything: there is no record")
    _edit(tree, "lib.py", "return 2", "return 3")
    assert _affected_run(tree, "test_a.py") == (0, "")
    assert _affected_run(tree) == (1, "1 failed")


def test_what_it_cannot_do_is_refused(tree: Path) -> None:
    for args in (["--lf"], ["--cov=."], ["--collect-only"], ["test_a.py::test_a"], ["--watch"]):
        result = run([sys.executable, "-m", "rustest", "--affected", *args], tree, clean_env())
        assert result.returncode == 4, (args, result.stdout + result.stderr)


def test_moving_code_is_not_a_change_and_everything_else_is_seen() -> None:
    def parse(text: str) -> _affected.Parsed:
        return _affected.parse(text.encode())

    old = parse("X = 1\ndef f(a):\n    'doc'\n    return a\nclass C:\n    def m(self): return 1\n")
    moved = parse(
        "X = 1\n# c\n\ndef f(a):\n    'doc'\n    return a\nclass C:\n\n    def m(self): return 1\n"
    )
    assert old[:2] == moved[:2]
    assert old[2] != moved[2]  # where each starts: for the tests that look at line numbers
    for text in (
        "def f(a):\n    'doc'\n    return a\nX = 1\nclass C:\n    def m(self): return 1\n",
        "X = 1\ndef f(a):\n    'other'\n    return a\nclass C:\n    def m(self): return 1\n",
        "X = 1\ndef f(a):\n    'doc'\n    return a\nclass C:\n    Y = 1\n    def m(self): return 1\n",
    ):
        assert old[1] != parse(text)[1]
    changed = parse(
        "X = 1\ndef f(a):\n    'doc'\n    return 2\nclass C:\n    def m(self): return 2\n"
    )
    assert old[0]["f"] != changed[0]["f"] and old[0]["C.m"] != changed[0]["C.m"]
    assert old[1]["def f"] == changed[1]["def f"]


def test_watch_runs_the_affected_tests_first_and_a_save_stops_the_rest(tmp_path: Path) -> None:
    lib = "def a():\n    return {}\n\ndef b():\n    return 2\n"
    tree = make_tree(
        tmp_path,
        "watched",
        {
            "lib.py": lib.format(1),
            "test_a.py": "import lib\ndef test_a(): assert lib.a() < 10\n",
            "test_b.py": "import lib\ndef test_b(): assert lib.b() == 2\n",
            # Long enough for a save to land in a run of everything, and no longer: what the
            # recorder sees of a file it could ask about differs by platform.
            "test_slow.py": "import time\ndef test_slow():\n    time.sleep(4)\n",
        },
    )
    code = f"""
import contextlib, os, sys, threading
from pathlib import Path
from rustest import _watch

lib, runs = {lib!r}, 0

def edit(value):
    Path("lib.py").write_text(lib.format(value) + "#" * value)

def save_again():
    edit(3)

class Keys:
    raw = staticmethod(contextlib.nullcontext)
    waiting = 1
    def flush(self):
        global runs
        runs += 1
        print("run", runs, flush=True)
        if runs == 2:  # the affected test passed and everything is next: save during that
            threading.Timer(2, save_again).start()
    def read(self):
        if runs < self.waiting:
            return None
        if runs == 1:
            edit(2)
            self.waiting = 5   # affected, everything (stopped), affected, everything
        elif runs == 5:
            edit(10)
            self.waiting = 6   # affected, which fails
        else:
            return "q"

_watch.TerminalKeys = Keys
sys.stdin.isatty = sys.stdout.isatty = lambda: True
from rustest.cli import main
sys.argv = ["rustest", "--watch", "-n", "2"]
sys.exit(main())
"""
    result = subprocess.run(  # a sequence that slips would wait for ever
        [sys.executable, "-c", code],
        cwd=str(tree),
        capture_output=True,
        text=True,
        env=clean_env(),
        check=False,
        timeout=300,
    )
    shown = result.stdout + result.stderr
    assert result.returncode == 0, shown
    assert result.stdout.count("lib.py changed, running the tests that ran it first (1)") == 3, (
        shown
    )
    assert result.stdout.count("the affected tests pass, running everything") == 2, shown
    assert result.stderr.count("Interrupted: KeyboardInterrupt") == 1, shown
    assert result.stderr.count("3 passed") == 2, shown
    assert "1 failed" in result.stderr and "passed, 1 failed" not in result.stderr, shown
    assert result.stdout.count("Enter runs everything") == 1, shown
