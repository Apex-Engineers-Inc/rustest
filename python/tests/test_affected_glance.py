"""``--affected``: what a test leaves behind is found by a look at what its code names.

After a test the recorder looks at the objects that outlive it.  Where a look at all of them
takes long (thousands of classes), it looks at what the code that ran reaches by a name, and at
all of them only now and then: what that finds is one of the tests' since the last such look.
``RUSTEST_AFFECTED_LOOK=names`` leaves the look at everything to the end of the run, so these
tests see what the first look finds alone; ``all`` looks at everything after every test.
"""

from __future__ import annotations

import marshal
from pathlib import Path
from typing import cast

import pytest

from .test_affected_holes import Content, _env, _make, _oracle, _rustest
from .test_affected_holes3 import _limit

_APP = """\
import sys

LIMIT = 1
CACHE = {}
_REG = []


class Config:
    debug = False
    opts = {"a": []}


class State:
    def __init__(self):
        self.n = 0


STATE = State()


def registry():
    return _REG


def count():
    return None


count.calls = 0


def _counter():
    n = 0

    def bump():
        nonlocal n
        n += 1
        return n

    return bump


bump = _counter()


def memo(key, _seen=[]):
    _seen.append(key)
    return len(_seen)


def set_limit(value):
    global LIMIT
    LIMIT = value


def put(key):
    CACHE[key] = 1


def tweak():
    return None


def restore():
    return None
"""

_CONFTEST = """\
import pytest


class Box:
    def __init__(self):
        self.items = []


@pytest.fixture(scope="session")
def reg():
    return []


@pytest.fixture(scope="session")
def box():
    return Box()
"""

#: What ``test_a`` does, by a name its code spells or by a call that asks for one.
LEAVES: dict[str, str] = {
    "global_rebound_in_a_function": "app.set_limit(2)",
    "global_dict_filled_in_a_function": "app.put('k')",
    "module_attribute_set": "app.LIMIT = 2",
    "class_attribute_set": "app.Config.debug = True",
    "container_on_a_class": "app.Config.opts['a'].append(1)",
    "setattr_with_a_made_up_name": "setattr(app.Config, 'DEBUG'.lower(), True)",
    "object_in_a_global": "app.STATE.n += 1",
    "vars_of_an_object": "vars(app.STATE)['N'.lower()] = 5",
    "list_returned_by_a_function": "app.registry().append(1)",
    "session_fixture_list": "reg.append(1)",
    "session_fixture_object": "box.items.append(1)",
    "function_attribute": "app.count.calls += 1",
    "closure_variable": "app.bump()",
    "mutable_default": "app.memo(1)",
    "name_in_a_string": "app.__dict__['LIMIT'] = 3",
    "defaults_rebound": "app.memo.__defaults__ = ([1],)",
    "new_function_attribute": "app.registry.seen = True",
    "new_global": "app.EXTRA = 1",
}


def _files(body: str) -> dict[str, Content]:
    return {
        "pytest.ini": "[pytest]\n",
        "app.py": _APP,
        "conftest.py": _CONFTEST,
        "test_1.py": "import app\n\ndef test_x(reg, box):\n    assert app.LIMIT\n",
        "test_2.py": f"import app\n\ndef test_a(reg, box):\n    {body}\n",
        "test_3.py": "import app\n\ndef test_b(reg, box):\n    assert app.registry\n",
    }


def _left(tmp_path: Path, body: str, look: str) -> dict[str, list[str]]:
    """What each test of a first run left behind, as its worker recorded it."""
    root, keep = _make(tmp_path / "proj", _files(body)), tmp_path / "keep"
    env = _env(RUSTEST_AFFECTED_KEEP=str(keep), RUSTEST_AFFECTED_LOOK=look)
    proc, _ = _rustest(root, "--affected", "-n", "1", env=env)
    assert "no record of a complete run" in proc.stderr, proc.stdout + proc.stderr
    (part,) = keep.glob("*.bin")
    return cast("dict[str, list[str]]", marshal.loads(part.read_bytes())[6])


@pytest.mark.parametrize("name", LEAVES)
def test_a_change_by_a_name_is_the_test_s_that_made_it(name: str, tmp_path: Path) -> None:
    """Found by the look at what the test's code names, so on that test and no other."""
    left = _left(tmp_path, LEAVES[name], "names")
    assert list(left) == ["test_2.py::test_a"], left
    assert not [what for what in left["test_2.py::test_a"] if what[:1] == "?"], left


def test_a_change_by_no_name_is_one_of_the_tests_since_the_last_look(tmp_path: Path) -> None:
    """``LIMIT`` is spelled nowhere in what ran: the look at everything finds it, and cannot
    say which of the three tests did it."""
    body = "app.__dict__['limit'.upper()] = 3"
    left = _left(tmp_path, body, "names")
    assert set(left) == {"test_1.py::test_x", "test_2.py::test_a", "test_3.py::test_b"}, left
    assert all(what[:1] == "?" for found in left.values() for what in found), left
    assert list(_left(tmp_path / "all", body, "all")) == ["test_2.py::test_a"]


_UNDONE: dict[str, Content] = {
    "app.py": _APP.replace(
        "def tweak():\n    return None",
        "def tweak():\n    sys.modules[__name__].__dict__['limit'.upper()] = 2",
    ).replace(
        "def restore():\n    return None",
        "def restore():\n    sys.modules[__name__].__dict__['limit'.upper()] = 1",
    )
}


@pytest.mark.parametrize(
    "look",
    [
        pytest.param("", id="a_small_suite"),
        pytest.param("all", id="all"),
        pytest.param(
            "names",
            id="names",
            marks=_limit("a change by no name, undone before the next look at everything"),
        ),
    ],
)
def test_a_change_by_no_name_that_a_later_test_undoes(look: str, tmp_path: Path) -> None:
    """test_a sets a global by a name made up as it runs, test_c sets it back, test_b between
    them reads it.  Looking at everything after every test (a suite where that is quick, or
    ``all``) sees it; looking only at what the code names does not."""
    files = _files("app.tweak()") | {
        "test_3.py": "import app\n\ndef test_b():\n    assert app.LIMIT == 1\n",
        "test_4.py": "import app\n\ndef test_c():\n    app.restore()\n",
    }
    del files["pytest.ini"]
    _oracle(tmp_path, files, _UNDONE, env=_env(RUSTEST_AFFECTED_LOOK=look))
