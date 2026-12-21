"""``--affected`` and a change outside the function bodies: which tests it runs, and that they
are enough.

A change to what a file defines (a new function, a docstring, a default, a constant, an import)
runs the tests that name it, ran it, or looked names up where it is; where that cannot be
told, everything.  Each case records, edits, runs ``--affected`` and then a plain run as ground
truth: no test whose result changed may be left out, and the tests run are the ones expected
(``None``: everything).

Where a test looks a name up as it runs, the name is spelled ``"fre" + "sh"``: the lookup is
what must be seen, not the word in the file.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

import pytest

from .test_affected_holes import Content, _affected_line, _make, _put, _rustest
from .test_affected_holes2 import _pad

LIB = '''"""A library."""
import os

LIMIT = 5


class Thing:
    def __init__(self, scale=1):
        self.scale = scale

    def size(self, pad=0):
        return 4 * self.scale + pad


def a():
    return 1


def b(extra=0):
    return 2 + extra


def limit():
    return LIMIT
'''

# One test file per check: a run is per file, so a file of its own is how a test is told apart.
TESTS = {
    "test_a.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
    "test_b.py": "import lib\n\ndef test_b():\n    assert lib.b() == 2\n",
    "test_limit.py": "import lib\n\ndef test_limit():\n    assert lib.limit() == 5\n",
    "test_size.py": "import lib\n\ndef test_size():\n    assert lib.Thing().size() == 4\n",
}
# Files that call nothing, so that a partial run is possible (more than half calling: everything).
PADS = {f"test_pad{i}.py": _pad(1) for i in range(8)}
FRESH = "\n\ndef fresh(x=None, *, y=LIMIT):\n    return x\n"
ERROR = "\n\nclass LibError(Exception):\n    pass\n"
UTIL = "def helper():\n    return 1\n"
KEEP = (
    "import pytest\n\nimport lib\n\nSEEN = []\n\n"
    "def test_leaves():\n    SEEN.append(1)\n    assert lib.a() == 1\n\n"
    "def test_plain():\n    assert lib.b() == 2\n"
)
TEST_UTIL = "import util\n\ndef test_helper():\n    assert util.helper() == 1\n"


def _lib(old: str = "", new: str = "", more: str = "") -> str:
    assert old in LIB
    return LIB.replace(old, new, 1) + more


def _looks(check: str, head: str = "") -> str:
    """A test file whose one test, ``test_looks``, asserts *check*."""
    return f"import lib\n{head}\ndef test_looks():\n    assert {check}\n"


class Case(NamedTuple):
    edit: dict[str, Content]
    ran: set[str] | None  # the tests `--affected` runs; None: everything
    files: dict[str, Content] = {}


A, B, LIM, SIZE = (f"test_{name}.py::test_{name}" for name in ("a", "b", "limit", "size"))
LOOKS = "test_looks.py::test_looks"
KEEP_TESTS = {f"test_keep.py::test_{name}" for name in ("leaves", "plain")}
HELPER = "test_util.py::test_helper"

CASES: dict[str, Case] = {
    # ---- narrowed: only the tests that can tell
    "comment_and_layout": Case(
        {
            "lib.py": _lib(
                "def a():\n    return 1", "def a():\n    # why\n\n    return (\n        1\n    )"
            )
        },
        set(),
    ),
    "new_function_nobody_calls": Case({"lib.py": _lib(more=FRESH)}, set()),
    # Unpickled data names a class by its module: none of the project's, nothing looked up ...
    "data_unpickled_names_nothing_of_the_project": Case(
        {"lib.py": _lib(more=FRESH)},
        set(),
        {
            "test_data.py": "import pickle\n\n"
            "def test_data():\n"
            '    assert pickle.loads(pickle.dumps({"a": [1, 2]})) == {"a": [1, 2]}\n'
        },
    ),
    # ... and one of the project's: whatever its class gains, the test can tell.
    "data_unpickled_names_a_class_of_the_project": Case(
        {
            "lib.py": _lib(
                "    def size(self, pad=0):",
                "    def __eq__(self, other):\n        return True\n\n    def size(self, pad=0):",
            )
        },
        {SIZE, "test_data.py::test_data"},
        {
            "test_data.py": "import pickle\n\n"
            "def test_data():\n"
            '    stored = b"clib\\nThing\\n(tR."\n'
            "    assert pickle.loads(stored) != pickle.loads(stored)\n"
        },
    ),
    "new_function_called": Case(
        {"lib.py": _lib("def a():\n    return 1", "def a():\n    return fresh(1)", FRESH)}, {A}
    ),
    "docstring_added": Case(
        {"lib.py": _lib("def b(extra=0):", 'def b(extra=0):\n    """Two, and more."""')}, {B}
    ),
    "parameter_added": Case({"lib.py": _lib("def b(extra=0):", "def b(extra=0, more=0):")}, {B}),
    "default_changed": Case({"lib.py": _lib("def b(extra=0):", "def b(extra=1):")}, {B}),
    "new_constant": Case({"lib.py": _lib(more="\nOTHER = 10\n")}, set()),
    "constant_changed": Case({"lib.py": _lib("LIMIT = 5", "LIMIT = 6")}, {LIM}),
    "import_added": Case({"lib.py": _lib("import os\n", "import os\nimport json\n")}, set()),
    "from_import_added": Case(
        {"lib.py": _lib("import os\n", "import os\nfrom collections import OrderedDict\n")}, set()
    ),
    "new_exception_class": Case({"lib.py": _lib(more=ERROR)}, set()),
    "new_class_with_members": Case(
        {
            "lib.py": _lib(
                more=(
                    "\n\nclass Box:\n    size = 1\n\n    def __init__(self, w=LIMIT):\n"
                    "        self.w = w\n\n    def area(self):\n        return self.w\n"
                )
            )
        },
        set(),
    ),
    "method_default_changed": Case(
        {"lib.py": _lib("def size(self, pad=0):", "def size(self, pad=1):")}, {SIZE}
    ),
    "init_default_changed": Case(
        {"lib.py": _lib("def __init__(self, scale=1):", "def __init__(self, scale=2):")}, {SIZE}
    ),
    "function_nobody_calls_removed": Case(
        {"lib.py": LIB}, set(), {"lib.py": LIB + "\n\ndef unused():\n    return 0\n"}
    ),
    "function_removed": Case({"lib.py": _lib("def b(extra=0):\n    return 2 + extra\n")}, {B}),
    "name_added_to_an_import_of_the_project": Case(
        {
            "util.py": UTIL + "\n\ndef one():\n    return 1\n",
            "lib.py": _lib("import os\n", "import os\nfrom util import helper, one\n").replace(
                "def a():\n    return 1", "def a():\n    return one()"
            ),
        },
        {A},
        {
            "util.py": UTIL,
            "test_util.py": TEST_UTIL,
            "lib.py": _lib("import os\n", "import os\nfrom util import helper\n"),
        },
    ),
    "docstring_of_a_function_with_an_attribute_default": Case(
        {
            "lib.py": _lib(
                more='\n\ndef joiner(s=os.sep):\n    """The separator."""\n    return s\n'
            )
        },
        {"test_sep.py::test_sep"},
        {
            "lib.py": _lib(more="\n\ndef joiner(s=os.sep):\n    return s\n"),
            "test_sep.py": "import lib\n\ndef test_sep():\n    assert lib.joiner()\n",
        },
    ),
    "another_tools_table_in_pyproject": Case(
        {"pyproject.toml": "[tool.ruff]\nline-length = 120\n"},
        set(),
        {"pyproject.toml": "[tool.ruff]\nline-length = 100\n"},
    ),
    "a_test_file_other_test_files_import": Case(
        {
            "test_base.py": (
                "def check(x):\n    return x\n\ndef test_base():\n    assert check(1)\n\n"
                "def test_more():\n    assert check(3)\n"
            )
        },
        {"test_base.py::test_base", "test_base.py::test_more", "test_user.py::test_user"},
        {
            "test_base.py": "def check(x):\n    return x\n\ndef test_base():\n    assert check(1)\n",
            "test_user.py": "from test_base import check\n\ndef test_user():\n    assert check(2)\n",
        },
    ),
    "new_method": Case(
        {
            "lib.py": _lib(
                "    def size(self", "    def other(self):\n        return 0\n\n    def size(self"
            )
        },
        {SIZE},  # whoever holds one of the class
    ),
    # ---- narrowed, and a test that never named the name must run: it looked
    "getattr_finds_the_new_name": Case(
        {"lib.py": _lib(more=FRESH)},
        {LOOKS},
        {"test_looks.py": _looks('getattr(lib, "fre" + "sh", None) is None')},
    ),
    "hasattr_finds_the_new_name": Case(
        {"lib.py": _lib(more=FRESH)},
        {LOOKS},
        {"test_looks.py": _looks('not hasattr(lib, "fre" + "sh")')},
    ),
    "dir_lists_the_new_name": Case(
        {"lib.py": _lib(more=FRESH)},
        {LOOKS},
        {"test_looks.py": _looks('"fre" + "sh" not in dir(lib)')},
    ),
    "vars_lists_the_new_name": Case(
        {"lib.py": _lib(more=FRESH)},
        {LOOKS},
        {"test_looks.py": _looks('"fre" + "sh" not in vars(lib)')},
    ),
    "globals_in_the_module_lists_the_new_name": Case(
        {"lib.py": _lib(more="\n\ndef names():\n    return sorted(globals())\n" + FRESH)},
        {LOOKS},
        {
            "lib.py": _lib(more="\n\ndef names():\n    return sorted(globals())\n"),
            "test_looks.py": _looks('"fre" + "sh" not in lib.names()'),
        },
    ),
    "attrgetter_finds_the_new_name": Case(
        {"lib.py": _lib(more=FRESH)},
        {LOOKS},
        {
            "test_looks.py": (
                "import operator\nimport lib\nimport pytest\n\ndef test_looks():\n"
                "    with pytest.raises(AttributeError):\n"
                '        operator.attrgetter("fre" + "sh")(lib)\n'
            )
        },
    ),
    "getattr_handed_to_map_finds_the_new_name": Case(
        {"lib.py": _lib(more=FRESH)},
        {LOOKS},
        {"test_looks.py": _looks('list(map(getattr, [lib], ["fre" + "sh"], [None])) == [None]')},
    ),
    "subclasses_lists_the_new_class": Case(
        {"lib.py": _lib(more=ERROR)},
        {LOOKS},
        {
            "test_looks.py": _looks(
                'not [c for c in Exception.__subclasses__() if c.__module__ == "lib"]'
            )
        },
    ),
    "getattr_on_an_object_sees_its_class_change": Case(
        {"lib.py": _lib("def size(self, pad=0):", "def size(self, pad=1):")},
        {SIZE, LOOKS},
        {"test_looks.py": _looks('getattr(lib.Thing(), "si" + "ze")() == 4')},
    ),
    "a_call_that_failed_now_works": Case(
        {"lib.py": _lib("def b(extra=0):", "def b(extra=0, more=0):")},
        {B, LOOKS},
        {
            "test_looks.py": (
                "import lib\nimport pytest\n\ndef test_looks():\n"
                "    with pytest.raises(TypeError):\n        lib.b(1, 2)\n"
            )
        },
    ),
    "a_class_that_could_not_be_made_now_can": Case(
        {"lib.py": _lib("def __init__(self, scale=1):", "def __init__(self, scale=1, more=0):")},
        {SIZE, LOOKS},
        {
            "test_looks.py": (
                "import lib\nimport pytest\n\ndef test_looks():\n"
                "    with pytest.raises(TypeError):\n        lib.Thing(1, 2)\n"
            )
        },
    ),
    # A test class's bases are read as it collects: the file that inherits runs.
    "a_test_inherited_from_a_changed_header": Case(
        {"helpers.py": "class Base:\n    def test_n(self, n=4):\n        assert n == 3\n"},
        {"test_inh.py::TestInh::test_n"},
        {
            "helpers.py": "class Base:\n    def test_n(self, n=3):\n        assert n == 3\n",
            "test_inh.py": "from helpers import Base\n\nclass TestInh(Base):\n    pass\n",
        },
    ),
    "constant_imported_by_name_elsewhere": Case(
        {"lib.py": _lib("LIMIT = 5", "LIMIT = 6")},
        {LIM, "test_other.py::test_lim"},
        {
            "other.py": "from lib import LIMIT\n\ndef lim():\n    return LIMIT\n",
            "test_other.py": "import other\n\ndef test_lim():\n    assert other.lim() == 5\n",
        },
    ),
    "function_imported_under_another_name": Case(
        {"lib.py": _lib("def b(extra=0):", "def b(extra=1):")},
        {B, "test_other.py::test_call"},
        {
            "other.py": "from lib import b as bee\n\ndef call():\n    return bee()\n",
            "test_other.py": "import other\n\ndef test_call():\n    assert other.call() == 2\n",
        },
    ),
    "new_function_stands_in_for_a_star_imported_one": Case(
        {
            "lib.py": _lib("import os\n", "import os\nfrom util import *\n").replace(
                "def a():\n    return 1", "def a():\n    return helper()"
            )
            + "\n\ndef helper():\n    return 2\n"
        },
        {A, HELPER},
        {
            "util.py": UTIL,
            "test_util.py": TEST_UTIL,
            "lib.py": _lib("import os\n", "import os\nfrom util import *\n").replace(
                "def a():\n    return 1", "def a():\n    return helper()"
            ),
        },
    ),
    # ---- not narrowed: everything
    "import_of_a_project_module_the_file_did_not_import": Case(
        # What `util` does when it is imported, it now does before what `lib` goes on to do.
        {
            "lib.py": _lib("import os\n", "import os\nfrom util import helper\n").replace(
                "def a():\n    return 1", "def a():\n    return helper()"
            )
        },
        None,
        {"util.py": UTIL, "test_util.py": TEST_UTIL},
    ),
    "class_bases_changed": Case({"lib.py": _lib("class Thing:", "class Thing(dict):")}, None),
    "a_default_that_is_not_defined": Case(
        {"lib.py": _lib(more="\n\ndef wait(timeout=NO_SUCH_NAME):\n    return timeout\n")}, None
    ),
    "a_default_defined_only_below": Case(
        {"lib.py": _lib(more="\n\ndef wait(timeout=LATER):\n    return timeout\n\nLATER = 1\n")},
        None,
    ),
    "an_import_that_fails": Case(
        {"lib.py": _lib("import os\n", "import os\nimport no_such_module_xyz\n")}, None
    ),
    "a_name_the_module_does_not_have": Case(
        {"lib.py": _lib("import os\n", "import os\nfrom os import no_such_name_xyz\n")}, None
    ),
    "an_import_in_a_circle": Case(
        {"pkg/a.py": "from pkg.b import fb\n\ndef fa():\n    return 1\n"},
        None,
        {
            "pkg/__init__.py": "",
            "pkg/a.py": "def fa():\n    return 1\n",
            "pkg/b.py": "from pkg import a\n\ndef fb():\n    return a.fa()\n",
            "test_pkg.py": "from pkg import b\n\ndef test_fb():\n    assert b.fb() == 1\n",
        },
    ),
    "constant_used_as_another_file_is_imported": Case(
        {"lib.py": _lib("LIMIT = 5", "LIMIT = 6")},
        None,
        {
            "other.py": "import lib\n\nDOUBLE = lib.LIMIT * 2\n",
            "test_other.py": "import other\n\ndef test_double():\n    assert other.DOUBLE == 10\n",
        },
    ),
    "constant_used_as_a_default": Case(
        {"lib.py": _lib("LIMIT = 5", "LIMIT = 6", "\n\ndef most(n=LIMIT):\n    return n\n")},
        None,
        {
            "lib.py": _lib(more="\n\ndef most(n=LIMIT):\n    return n\n"),
            "test_most.py": "import lib\n\ndef test_most():\n    assert lib.most() == 5\n",
        },
    ),
    "constant_read_by_a_session_fixture": Case(
        {"lib.py": _lib("LIMIT = 5", "LIMIT = 6")},
        None,
        {
            "conftest.py": (
                "import pytest\nimport lib\n\n@pytest.fixture(scope='session')\n"
                "def most():\n    return lib.LIMIT\n"
            ),
            "test_most.py": "def test_most(most):\n    assert most == 5\n",
        },
    ),
    "new_name_and_a_star_import": Case(
        {"lib.py": _lib(more=FRESH)},
        None,
        {
            "other.py": "from lib import *\n",
            "test_other.py": (
                "import other\n\ndef test_star():\n    assert 'fre' + 'sh' not in vars(other)\n"
            ),
        },
    ),
    "new_name_and_an_import_that_waited_for_it": Case(
        {"lib.py": _lib(more=FRESH)},
        None,
        {
            "other.py": "try:\n    from lib import fresh\nexcept ImportError:\n    fresh = None\n",
            "test_other.py": "import other\n\ndef test_none():\n    assert other.fresh is None\n",
        },
    ),
    "new_name_that_is_one_of_pythons_own": Case(
        {
            "lib.py": _lib(
                more="\n\ndef count(x):\n    return len(x)\n\n\ndef len(x):\n    return 0\n"
            )
        },
        None,
        {
            "lib.py": _lib(more="\n\ndef count(x):\n    return len(x)\n"),
            "test_count.py": "import lib\n\ndef test_count():\n    assert lib.count('ab') == 2\n",
        },
    ),
    "new_name_in_a_module_with_getattr": Case(
        {"lib.py": _lib(more="\n\ndef __getattr__(name):\n    return 42\n" + FRESH)},
        None,
        {
            "lib.py": _lib(more="\n\ndef __getattr__(name):\n    return 42\n"),
            "test_looks.py": _looks('getattr(lib, "fre" + "sh") == 42'),
        },
    ),
    "new_name_the_file_already_imports": Case(
        {
            "lib.py": _lib("import os\n", "import os\nfrom util import helper\n").replace(
                "def a():\n    return 1", "def a():\n    return helper()"
            )
            + "\n\ndef helper():\n    return 2\n"
        },
        None,
        {
            "util.py": UTIL,
            "test_util.py": TEST_UTIL,
            "lib.py": _lib("import os\n", "import os\nfrom util import helper\n").replace(
                "def a():\n    return 1", "def a():\n    return helper()"
            ),
        },
    ),
    "a_fixture_added_to_a_conftest": Case(
        {
            "conftest.py": "import pytest\n\n@pytest.fixture(autouse=True)\ndef stop():\n    assert 0\n"
        },
        None,
        {"conftest.py": "import pytest\n"},
    ),
    "the_runners_own_table_in_pyproject": Case(
        {"pyproject.toml": '[tool.pytest.ini_options]\naddopts = "-q"\n'},
        None,
        {"pyproject.toml": "[tool.pytest.ini_options]\n"},
    ),
    # ---- a test is added: the file's business, whoever else is in it
    "test_added_beside_one_that_leaves_something": Case(
        {"test_keep.py": KEEP + "\ndef test_new():\n    assert lib.limit() == 5\n"},
        KEEP_TESTS | {"test_keep.py::test_new"},
        {"test_keep.py": KEEP},
    ),
    "helper_added_beside_one_that_leaves_something": Case(
        {"test_keep.py": KEEP + "\ndef helper():\n    return 1\n"},
        KEEP_TESTS,
        {"test_keep.py": KEEP},
    ),
    "the_test_that_leaves_something_under_another_mark": Case(
        {"test_keep.py": KEEP.replace("def test_leaves", "@pytest.mark.slow\ndef test_leaves")},
        KEEP_TESTS,
        {"test_keep.py": KEEP, "pytest.ini": "[pytest]\nmarkers = slow\n"},
    ),
    "test_added_where_another_file_looks_names_up": Case(
        {"test_a.py": TESTS["test_a.py"] + "\ndef test_zz():\n    assert lib.a()\n"},
        {A, "test_a.py::test_zz", "test_scan.py::test_scan"},
        {
            "test_scan.py": "import sys\n\n"
            "def test_scan():\n"
            '    held = dir(sys.modules["test_a"])\n'
            '    assert not [name for name in held if name.startswith("test_" + "zz")]\n'
        },
    ),
    "new_function_and_a_test_that_imports_it": Case(
        {
            "lib.py": _lib(more=FRESH),
            "test_a.py": TESTS["test_a.py"].replace(
                "import lib\n", "import lib\nfrom lib import fresh\n"
            )
            + "\ndef test_fresh():\n    assert fresh(1) == 1\n",
        },
        {A, "test_a.py::test_fresh"},
    ),
    # ---- a stated limit
    "the_modules_dict_read_directly": Case(
        {"lib.py": _lib(more=FRESH)},
        {LOOKS},
        {"test_looks.py": _looks('"".join(("fre", "sh")) not in lib.__dict__')},
    ),
}

_MARKS: dict[str, list[pytest.MarkDecorator]] = {
    "the_modules_dict_read_directly": [
        pytest.mark.xfail(strict=True, reason="documented limit: `module.__dict__` read directly")
    ],
}


@pytest.mark.parametrize(
    "label", [pytest.param(label, marks=_MARKS.get(label, [])) for label in CASES]
)
def test_a_change_outside_the_bodies_runs_the_tests_that_can_tell(
    label: str, tmp_path: Path
) -> None:
    case = CASES[label]
    files: dict[str, Content] = {"lib.py": LIB, **TESTS, **PADS}
    root = _make(tmp_path / "proj", {**files, **case.files})
    first, before = _rustest(root, "--affected", "-n", "1")
    assert "no record of a complete run" in first.stderr, first.stdout + first.stderr
    for name, content in case.edit.items():
        _put(root / name, content)
    second, ran = _rustest(root, "--affected", "-n", "1")
    why = _affected_line(second)
    truth_run, truth = _rustest(root, "-n", "1")
    told = f"affected: {why} ran={sorted(ran)} exit={second.returncode}; truth: {truth}"
    if truth_run.returncode == 2:  # the edit stops a file importing
        assert second.returncode == 2, told
    missed = sorted(
        test
        for test, status in truth.items()
        if test not in ran and (before.get(test) != status or status in ("failed", "error"))
    )
    assert not missed, f"--affected did not run {missed}\n{told}"
    everything = any("running everything" in line for line in why)
    if case.ran is None:
        assert everything, told
    else:
        assert not everything and set(ran) == case.ran, told
