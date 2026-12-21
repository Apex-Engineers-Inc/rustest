"""``--affected`` as a recorder that costs milliseconds: one record per test *file*, nothing
looked at after a test, nothing parsed in a recording run.

What each of those gives up is said in ``rustest/_affected.py``; these hold what is kept: the
test files that call what changed run, the others do not, and what is every later file's
(a cache, a value made once, a session fixture) runs everything.
"""

from __future__ import annotations

import marshal
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from .test_affected_holes import _affected_line, _make, _put, _rustest

NOTHING = "nothing the"
EVERYTHING = "running everything"


def _go(root: Path, *args: str) -> tuple[str, set[str]]:
    """One ``--affected`` run: what it said, and the test files it ran."""
    proc, ran = _rustest(root, "--affected", "-n", "1", *args)
    said = " ".join(_affected_line(proc))
    assert proc.returncode in (0, 1), proc.stdout + proc.stderr
    return said, {test.partition("::")[0] for test in ran}


def _start(tmp_path: Path, files: dict[str, str]) -> Path:
    root = _make(tmp_path / "proj", dict(files))
    said, _ = _go(root)
    assert "no record of a complete run" in said, said
    said, ran = _go(root)
    assert NOTHING in said and not ran, (said, ran)
    return root


LIB = """\
def one():
    return 1

def two():
    return 2

def three():
    return 3
"""
THREE = {
    "lib.py": LIB,
    "test_one.py": "import lib\n\ndef test_one():\n    assert lib.one() == 1\n",
    "test_two.py": "import lib\n\ndef test_two():\n    assert lib.two() == 2\n",
    "test_both.py": (
        "import lib\n\ndef test_two():\n    assert lib.two() == 2\n\n"
        "def test_three():\n    assert lib.three() == 3\n"
    ),
    "test_none.py": "def test_none():\n    pass\n",
    "test_nothing.py": "def test_nothing():\n    pass\n",
}


def test_an_edit_runs_the_test_files_that_call_it_whole(tmp_path: Path) -> None:
    root = _start(tmp_path, THREE)
    _put(root / "lib.py", LIB.replace("return 3", "return 2 + 1"))
    said, ran = _go(root)
    assert "(1 of 5 test files)" in said and ran == {"test_both.py"}, (said, ran)
    assert NOTHING in _go(root)[0]
    _put(root / "lib.py", LIB.replace("return 2\n", "return 4 // 2\n"))
    said, ran = _go(root)
    assert "(2 of 5 test files)" in said and ran == {"test_two.py", "test_both.py"}, (said, ran)


def test_a_recording_run_parses_nothing(tmp_path: Path) -> None:
    """The source of each file is kept, by the hash of its bytes, and read as code only when
    the file has changed: the first run's record holds no parsed file, the run after an edit
    the two versions of the one edited."""
    root = _start(tmp_path, THREE)

    def parsed() -> int:
        (file,) = (root / ".rustest_cache").glob("affected-*.bin")
        # The record rustest wrote a moment ago, in this test's own directory.
        return len(marshal.loads(file.read_bytes())[16])

    assert parsed() == 0
    _put(root / "lib.py", LIB.replace("return 3", "return 2 + 1"))
    _ = _go(root)
    assert parsed() == 2


CACHED = """\
import functools

def price():
    return 3

@functools.lru_cache
def table():
    return {"price": price()}
"""


def test_what_runs_under_a_cache_is_every_later_files(tmp_path: Path) -> None:
    """The second file gets the value without the call: no call of ``price`` is its."""
    root = _start(
        tmp_path,
        {
            "shop.py": CACHED,
            "test_a.py": "import shop\n\ndef test_a():\n    assert shop.table()['price'] == 3\n",
            "test_b.py": "import shop\n\ndef test_b():\n    assert shop.table()['price'] == 3\n",
            "test_c.py": "def test_c():\n    pass\n",
        },
    )
    _put(root / "shop.py", CACHED.replace("return 3", "return 4"))
    said, ran = _go(root)
    assert EVERYTHING in said and "under a cache" in said, said
    assert ran == {"test_a.py", "test_b.py", "test_c.py"}


ONCE = """\
_settings = None

def read():
    return {"depth": 2}

def settings():
    global _settings
    if _settings is None:
        _settings = read()
    return _settings
"""


def test_a_value_made_once_into_a_global_is_every_later_files(tmp_path: Path) -> None:
    root = _start(
        tmp_path,
        {
            "conf.py": ONCE,
            "test_a.py": "import conf\n\ndef test_a():\n    assert conf.settings()['depth'] == 2\n",
            "test_b.py": "import conf\n\ndef test_b():\n    assert conf.settings()['depth'] == 2\n",
        },
    )
    _put(root / "conf.py", ONCE.replace('"depth": 2', '"depth": 3'))
    said, ran = _go(root)
    assert EVERYTHING in said, said
    assert ran == {"test_a.py", "test_b.py"}


PROPERTY = """\
import functools

def area(side):
    return side * side

class Square:
    def __init__(self, side):
        self.side = side

    @functools.cached_property
    def area(self):
        return area(self.side)
"""


def test_a_cached_property_is_its_objects_and_not_a_cache_between_files(tmp_path: Path) -> None:
    root = _start(
        tmp_path,
        {
            "shape.py": PROPERTY,
            "test_a.py": "import shape\n\ndef test_a():\n    assert shape.Square(2).area == 4\n",
            "test_b.py": "import shape\n\ndef test_b():\n    assert shape.Square(1).side == 1\n",
        },
    )
    _put(root / "shape.py", PROPERTY.replace("return side * side", "return side ** 2"))
    said, ran = _go(root)
    assert "(1 of 2 test files)" in said and ran == {"test_a.py"}, (said, ran)


def test_a_test_file_that_starts_many_caches_gives_its_calls_to_all(tmp_path: Path) -> None:
    """Past the budget of restarts a file has, what it calls is taken for every later file's."""
    many = "import functools\n\ndef base():\n    return 1\n\n" + "".join(
        f"@functools.cache\ndef f{n}():\n    return base()\n\n" for n in range(80)
    )
    calls = "".join(f"    assert many.f{n}() == 1\n" for n in range(80))
    root = _start(
        tmp_path,
        {
            "many.py": many,
            "other.py": "def lone():\n    return 5\n",
            "test_a.py": f"import many, other\n\ndef test_a():\n{calls}    assert other.lone() == 5\n",
            "test_b.py": "def test_b():\n    pass\n",
        },
    )
    _put(root / "other.py", "def lone():\n    return 2 + 3\n")
    said, ran = _go(root)
    assert EVERYTHING in said, said
    assert ran == {"test_a.py", "test_b.py"}


FIXTURES = """\
import pytest
import lib

@pytest.fixture(scope="session")
def wide():
    return lib.one()

@pytest.fixture(scope="module")
def narrow():
    return lib.two()
"""


def test_a_session_fixture_is_every_files_and_a_module_fixture_its_users(tmp_path: Path) -> None:
    root = _start(
        tmp_path,
        {
            "lib.py": LIB,
            "conftest.py": FIXTURES,
            "test_a.py": "def test_a(wide):\n    assert wide == 1\n",
            "test_b.py": "def test_b(narrow):\n    assert narrow == 2\n",
            "test_c.py": "def test_c(wide):\n    assert wide == 1\n",
        },
    )
    _put(root / "lib.py", LIB.replace("return 2\n", "return 4 // 2\n"))
    said, ran = _go(root)
    assert "(1 of 3 test files)" in said and ran == {"test_b.py"}, (said, ran)
    _put(root / "lib.py", LIB.replace("return 1\n", "return 3 - 2\n"))
    said, ran = _go(root)
    assert EVERYTHING in said and len(ran) == 3, (said, ran)


@pytest.mark.parametrize(
    "ask",
    [
        "os.path.exists(FLAG)",
        "os.path.isfile(FLAG)",
        "pathlib.Path(FLAG).exists()",
        "pathlib.Path(FLAG).is_file()",
        "os.access(FLAG, os.R_OK)",
        "_there(FLAG)",
    ],
)
def test_a_file_only_asked_about_counts(tmp_path: Path, ask: str) -> None:
    root = _start(
        tmp_path,
        {
            "test_flag.py": (
                "import os, pathlib\n\n"
                "FLAG = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'flag.txt')\n\n"
                "def _there(path):\n"
                "    try:\n        os.stat(path)\n    except OSError:\n        return False\n"
                "    return True\n\n"
                f"def test_no_flag():\n    assert not {ask}\n"
            ),
            "test_other.py": "def test_other():\n    pass\n",
        },
    )
    (root / "flag.txt").write_text("up", encoding="utf-8")
    said, ran = _go(root)
    assert ran == {"test_flag.py"}, (said, ran)
    (root / "flag.txt").unlink()
    said, ran = _go(root)
    assert ran == {"test_flag.py"}, (said, ran)
    assert NOTHING in _go(root)[0]


def test_what_a_test_makes_and_reads_back_is_its_own(tmp_path: Path) -> None:
    """A file a test wrote from nothing, in a directory it made or not, is not data from
    before the run: the next run has nothing to compare."""
    root = _start(
        tmp_path,
        {
            "test_out.py": (
                "import os, shutil\n\n"
                "HERE = os.path.dirname(os.path.abspath(__file__))\n\n"
                "def test_round_trip():\n"
                "    out = os.path.join(HERE, 'out')\n"
                "    os.makedirs(out, exist_ok=True)\n"
                "    path = os.path.join(out, 'made.txt')\n"
                "    with open(path, 'w') as f:\n        f.write('x')\n"
                "    shutil.copyfile(path, path + '.copy')\n"
                "    with open(path + '.copy') as f:\n        assert f.read() == 'x'\n"
                "    assert sorted(os.listdir(out)) == ['made.txt', 'made.txt.copy']\n"
                "    shutil.rmtree(out)\n"
            ),
        },
    )
    assert NOTHING in _go(root)[0]


def test_a_directory_that_is_not_there_can_be_listed_and_appear(tmp_path: Path) -> None:
    root = _start(
        tmp_path,
        {
            "test_plugins.py": (
                "import os\n\n"
                "HERE = os.path.dirname(os.path.abspath(__file__))\n\n"
                "def test_no_plugins():\n"
                "    try:\n        found = os.listdir(os.path.join(HERE, 'data', 'plugins'))\n"
                "    except OSError:\n        found = []\n"
                "    assert found == []\n"
            ),
            "test_other.py": "def test_other():\n    pass\n",
            "data/keep.txt": "",
        },
    )
    # (Not beside the test files: a new directory there is one an import can find.)
    (root / "data" / "plugins").mkdir()
    (root / "data" / "plugins" / "one.txt").write_text("", encoding="utf-8")
    said, ran = _go(root)
    assert ran == {"test_plugins.py"}, (said, ran)


DATA = {
    "data/limit.txt": "10",
    "test_limit.py": (
        "import pathlib\n\n"
        "def test_limit():\n"
        "    text = (pathlib.Path(__file__).parent / 'data' / 'limit.txt').read_text()\n"
        "    assert int(text) < 50\n"
    ),
    "test_other.py": "def test_other():\n    pass\n",
}


def test_a_data_file_is_compared_by_time_and_size_once_it_is_old_enough(tmp_path: Path) -> None:
    root = _make(tmp_path / "proj", dict(DATA))
    old = time.time_ns() - 60 * 10**9
    os.utime(root / "data" / "limit.txt", ns=(old, old))
    assert "no record" in _go(root)[0]
    assert NOTHING in _go(root)[0]
    _put(root / "data" / "limit.txt", "99")  # the same size, another time
    said, ran = _go(root)
    assert ran == {"test_limit.py"}, (said, ran)


def test_a_data_file_too_fresh_for_its_time_to_tell_is_compared_by_its_bytes(
    tmp_path: Path,
) -> None:
    """Written, read by the run and written again within the clock's grain: same size, and
    (here, put back) the same time."""
    root = _make(tmp_path / "proj", dict(DATA))
    assert "no record" in _go(root)[0]
    file = root / "data" / "limit.txt"
    before = file.stat()
    file.write_text("99", encoding="utf-8")
    os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
    said, ran = _go(root)
    assert ran == {"test_limit.py"}, (said, ran)


def test_a_program_that_cannot_run_the_project_is_not_a_reason_to_run_again(
    tmp_path: Path,
) -> None:
    root = _make(
        tmp_path / "proj",
        {
            "test_tool.py": (
                "import subprocess\n\n"
                "def test_tool():\n"
                "    assert subprocess.run(['whoami'], capture_output=True).returncode == 0\n"
            ),
            "test_child.py": (
                "import subprocess, sys\n\n"
                "def test_child():\n"
                "    assert subprocess.run([sys.executable, '-c', 'pass']).returncode == 0\n"
            ),
            "test_one.py": "def test_one():\n    pass\n",
            "test_two.py": "def test_two():\n    pass\n",
        },
    )
    _ = _go(root)
    said, ran = _go(root)  # nothing edited: the one whose child may run the project runs
    assert ran == {"test_child.py"}, (said, ran)


def test_the_engine_hands_the_recorder_only_the_audit_events_it_named() -> None:
    """Python tells a hook written in Python of every ``id()``; the engine's is asked by name.
    In a process of its own: the hook stays for the life of one."""
    code = (
        "import os\n"
        "from rustest import rust\n"
        "seen = []\n"
        "rust.audit_filter(lambda event, args: seen.append((event, args)), ['os.listdir'])\n"
        "os.listdir('.'); id(1); open(os.devnull).close()\n"
        "rust.audit_filter(None)\n"
        "os.listdir('.')\n"
        "assert seen == [('os.listdir', ('.',))], seen\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def test_the_engine_answers_for_what_is_plainly_nothing_where_it_is_asked_every_time() -> None:
    """A call through a variable is asked about every time (``live``): the engine answers for
    a function, a class or a builtin of no name the recorder keeps, and asks it about the rest."""
    code = (
        "import sys\n"
        "from rustest import rust\n"
        "seen = []\n"
        "live = object()\n"
        "slots = [type(object.__getattribute__), type(object().__getattribute__)]\n"
        "def asked(code, offset, target, first):\n"
        "    seen.append(target)\n"
        "    return live\n"
        "ask = rust.call_filter(\n"
        "    asked, [getattr], sys.monitoring.MISSING, [eval], [], live, slots,\n"
        "    ['format', '__getattribute__'], ['__getattribute__'],\n"
        ")\n"
        "class Plain:\n"
        "    pass\n"
        "get = type.__dict__['__dict__'].__get__\n"
        "cases = [\n"
        "    (len, Plain, False),\n"
        "    (Plain, 1, False),\n"
        "    (lambda: 0, 1, False),\n"
        "    (get, Plain, False),\n"
        "    ('x'.format, 1, True),\n"
        "    (print, eval, True),\n"
        "    (eval, '1', True),\n"
        "    (sys.__getattribute__, 'path', True),\n"
        "]\n"
        "for place, (target, first, again) in enumerate(cases):\n"
        "    assert ask(None, place, target, first) is None\n"
        "    count = len(seen)\n"
        "    assert ask(None, place, target, first) is None\n"
        "    assert (len(seen) > count) is again, (target, seen)\n"
        "count = len(seen)\n"
        "assert ask(None, 99, Plain().__getattribute__, 'x') is None\n"
        "assert len(seen) == count, seen\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


def test_the_engine_answers_for_a_lookup_that_is_in_no_module() -> None:
    """Every ``getattr`` comes by the recorder; the engine asks it only about those that look
    in a module, and about every other call."""
    code = (
        "import sys\n"
        "from rustest import rust\n"
        "seen = []\n"
        "missing = sys.monitoring.MISSING\n"
        "ask = rust.call_filter(lambda *args: seen.append(args[2:]) or 'asked', [getattr], missing)\n"
        "assert ask(None, 0, getattr, object()) is None\n"
        "assert ask(None, 0, getattr, sys) == 'asked'\n"
        "assert ask(None, 0, getattr, missing) == 'asked'\n"
        "assert ask(None, 0, len, object) == 'asked'\n"
        "assert seen == [(getattr, sys), (getattr, missing), (len, object)], seen\n"
        "assert rust.call_filter(None) is None\n"
        "assert ask(None, 0, getattr, sys) is None\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
