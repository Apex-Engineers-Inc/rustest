"""``--affected`` review cases, round five: edits that change what a run does without touching a
function body.

Each case records, then applies one or more edits; after every edit ``--affected`` runs and a
plain run gives the ground truth.  Only the oracle is asserted: a test whose result differs from
the last known one (or that fails) must have been run, and a plain run that exits 2 (collection
error) must make ``--affected`` exit 2 too.  Running more than needed is never a failure.

Some cases depend on the platform (``tty``, ``curses``, ``fcntl`` exist only off Windows, ``Helper``
matches ``helper.py`` only on a case-insensitive file system); the plain run is the truth.
"""

from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

import pytest

from .test_affected_holes import Content, _affected_line, _put, _rustest
from .test_affected_holes2 import _pad


class Case(NamedTuple):
    files: dict[str, Content | None]  # None: leave the default file out
    steps: list[dict[str, Content | None]]  # each: path -> new content, None deletes it


CASES: dict[str, Case] = {
    "a_import_order": Case(
        {
            "registry.py": "ITEMS = []\n"
            "\n"
            "def register(name):\n"
            "    ITEMS.append(name)\n"
            "\n"
            "def first():\n"
            "    return ITEMS[0]\n",
            "plug_a.py": "import registry\n\nregistry.register('a')\n",
            "plug_b.py": "import registry\n\nregistry.register('b')\n",
            "lib.py": "import plug_a\n\ndef a():\n    return 1\n",
            "test_app.py": "import lib\n"
            "import plug_b\n"
            "import registry\n"
            "\n"
            "def test_first():\n"
            "    assert registry.first() == 'a'\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n",
        },
        [{"lib.py": "import plug_b\nimport plug_a\n\ndef a():\n    return 1\n"}],
    ),
    "star_chain": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "other.py": "from lib import LIMIT\n",
            "third.py": "from other import *\n\ndef lim():\n    return LIMIT\n",
            "test_third.py": "import third\n\ndef test_lim():\n    assert third.lim() == 5\n",
        },
        [{"lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n"}],
    ),
    "rel_import_nonpkg": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "util.py": "def helper():\n    return 1\n",
            "test_lib.py": "import lib\n"
            "import util\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_h():\n"
            "    assert util.helper() == 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "from .util import helper\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def unused():\n"
                "    return helper()\n"
            }
        ],
    ),
    "wrong_path_import": Case(
        {
            "app/__init__.py": "",
            "app/lib.py": "import os\n\ndef a():\n    return 1\n",
            "app/util.py": "def helper():\n    return 1\n",
            "test_lib.py": "from app import lib, util\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_h():\n"
            "    assert util.helper() == 1\n",
        },
        [
            {
                "app/lib.py": "import os\n"
                "import util\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def unused():\n"
                "    return util.helper()\n"
            }
        ],
    ),
    "cycle_partial_pkg": Case(
        {
            "pkg/__init__.py": "from pkg.a import fa\nVERSION = '1'\nfrom pkg.b import fb\n",
            "pkg/a.py": "def fa():\n    return 1\n",
            "pkg/b.py": "from pkg import VERSION\n\ndef fb():\n    return VERSION\n",
            "test_pkg.py": "import pkg\n"
            "\n"
            "def test_fb():\n"
            "    assert pkg.fb() == '1'\n"
            "\n"
            "def test_fa():\n"
            "    assert pkg.fa() == 1\n",
        },
        [
            {
                "pkg/a.py": "from pkg.b import fb\n"
                "\n"
                "def fa():\n"
                "    return 1\n"
                "\n"
                "def unused():\n"
                "    return fb()\n"
            }
        ],
    ),
    "a_future_annotations": Case(
        {
            "lib.py": "import os\n\ndef a(x: int) -> int:\n    return x\n",
            "sig.py": "def kinds(fn):\n    return {k: v for k, v in fn.__annotations__.items()}\n",
            "test_lib.py": "import lib, sig\n\ndef test_ann():\n    assert sig.kinds(lib.a)['x'] is int\n",
        },
        [
            {
                "lib.py": "from __future__ import annotations\n"
                "import os\n"
                "\n"
                "def a(x: int) -> int:\n"
                "    return x\n"
            }
        ],
    ),
    "future_mid": Case(
        {
            "lib.py": "import os\n\ndef a(x):\n    return x\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a(1) == 1\n",
        },
        [{"lib.py": "import os\nfrom __future__ import annotations\n\ndef a(x):\n    return x\n"}],
    ),
    "eval_implicit": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef calc(expr):\n    return eval(expr)\n",
            "test_lib.py": "import lib\n\ndef test_calc():\n    assert lib.calc('LIM' + 'IT + 1') == 6\n",
        },
        [{"lib.py": "LIMIT = 6\n\ndef calc(expr):\n    return eval(expr)\n"}],
    ),
    "empty_init_hasattr": Case(
        {
            "pkg/__init__.py": "",
            "pkg/m.py": "def f():\n    return 1\n",
            "test_pkg.py": "import pkg\n"
            "from pkg import m\n"
            "\n"
            "def test_has():\n"
            "    assert not hasattr(pkg, 'fre' + 'sh')\n"
            "\n"
            "def test_f():\n"
            "    assert m.f() == 1\n",
        },
        [{"pkg/__init__.py": "fresh = 1\n"}],
    ),
    "compile_error_body": Case(
        {
            "lib.py": "def a():\n    return 1\n\ndef unused():\n    return 2\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [{"lib.py": "def a():\n    return 1\n\ndef unused():\n    return await a()\n"}],
    ),
    "stdlib_import_fail": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [{"lib.py": "import os\nimport tty\n\ndef a():\n    return 1\n"}],
    ),
    "a_dup_arg": Case(
        {
            "lib.py": "def a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [{"lib.py": "def a():\n    return 1\n\ndef fresh(x, x):\n    return x\n"}],
    ),
    "rel_import_nonpkg2": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "util.py": "def helper():\n    return 1\n\ndef other():\n    return 2\n",
            "test_lib.py": "import lib\n"
            "import util\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_o():\n"
            "    assert util.other() == 2\n",
        },
        [
            {
                "lib.py": "import os\n"
                "from .util import helper\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def unused():\n"
                "    return helper()\n"
            }
        ],
    ),
    "wrong_path_import2": Case(
        {
            "app/__init__.py": "",
            "app/lib.py": "import os\n\ndef a():\n    return 1\n",
            "app/util.py": "def helper():\n    return 1\n",
            "app/other.py": "from app.util import helper\n\ndef o():\n    return helper()\n",
            "test_lib.py": "from app import lib, other\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_o():\n"
            "    assert other.o() == 1\n",
        },
        [
            {
                "app/lib.py": "import os\n"
                "import util\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def unused():\n"
                "    return util.helper()\n"
            }
        ],
    ),
    "wrong_path_from2": Case(
        {
            "app/__init__.py": "",
            "app/lib.py": "import os\n\ndef a():\n    return 1\n",
            "app/util.py": "def helper():\n    return 1\n\ndef thing():\n    return 3\n",
            "app/other.py": "from app.util import helper\n\ndef o():\n    return helper()\n",
            "test_lib.py": "from app import lib, other\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_o():\n"
            "    assert other.o() == 1\n",
        },
        [
            {
                "app/lib.py": "import os\n"
                "from util import thing\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def unused():\n"
                "    return thing()\n"
            }
        ],
    ),
    "cycle_partial_pkg2": Case(
        {
            "pkg/__init__.py": "from pkg.a import fa\nVERSION = '1'\nfrom pkg.b import fb\n",
            "pkg/a.py": "def fa():\n    return 1\n",
            "pkg/b.py": "from pkg import VERSION\n"
            "\n"
            "def fb():\n"
            "    return VERSION\n"
            "\n"
            "def extra():\n"
            "    return 7\n",
            "test_pkg.py": "import pkg\n"
            "\n"
            "def test_fb():\n"
            "    assert pkg.fb() == '1'\n"
            "\n"
            "def test_fa():\n"
            "    assert pkg.fa() == 1\n",
        },
        [
            {
                "pkg/a.py": "from pkg.b import extra\n"
                "\n"
                "def fa():\n"
                "    return 1\n"
                "\n"
                "def unused():\n"
                "    return extra()\n"
            }
        ],
    ),
    "star_chain_test_file": Case(
        {
            "pkg/__init__.py": "from .config import LIMIT\n",
            "pkg/config.py": "LIMIT = 5\n\ndef c():\n    return 1\n",
            "test_cfg.py": "from pkg import *\n\ndef test_lim():\n    assert LIMIT == 5\n",
        },
        [{"pkg/config.py": "LIMIT = 6\n\ndef c():\n    return 1\n"}],
    ),
    "duck_write": Case(
        {
            "lib.py": "class Out:\n"
            "    def __init__(self):\n"
            "        self.got = []\n"
            "\n"
            "    def write(self):\n"
            "        self.got.append(1)\n",
            "show.py": "def show(out):\n"
            "    try:\n"
            "        print('x', file=out)\n"
            "    except TypeError:\n"
            "        return 'bad'\n"
            "    return 'ok'\n",
            "test_show.py": "import show\n"
            "from lib import Out\n"
            "\n"
            "def test_show():\n"
            "    assert show.show(Out()) == 'bad'\n",
        },
        [
            {
                "lib.py": "class Out:\n"
                "    def __init__(self):\n"
                "        self.got = []\n"
                "\n"
                "    def write(self, text):\n"
                "        self.got.append(1)\n"
            }
        ],
    ),
    "doctest_new_def": Case(
        {
            "lib.py": 'def a():\n    """\n    >>> a()\n    1\n    """\n    return 1\n',
            "test_doc.py": "import doctest\n"
            "import lib\n"
            "\n"
            "def test_doc():\n"
            "    assert doctest.testmod(lib).failed == 0\n",
        },
        [
            {
                "lib.py": "def a():\n"
                '    """\n'
                "    >>> a()\n"
                "    1\n"
                '    """\n'
                "    return 1\n"
                "\n"
                "\n"
                "def fresh():\n"
                '    """\n'
                "    >>> fresh()\n"
                "    2\n"
                '    """\n'
                "    return 3\n"
            }
        ],
    ),
    "f_globals": Case(
        {
            "lib.py": "import sys\n\ndef has(name):\n    return name in sys._getframe(0).f_globals\n",
            "test_lib.py": (
                "import lib\n\ndef test_has():\n    assert not lib.has(''.join(('fre', 'sh')))\n"
            ),
        },
        [
            {
                "lib.py": "import sys\n"
                "\n"
                "def has(name):\n"
                "    return name in sys._getframe(0).f_globals\n"
                "\n"
                "def fresh():\n"
                "    return 1\n"
            }
        ],
    ),
    "setup_module_const": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "test_x.py": "import lib\n"
            "\n"
            "V = None\n"
            "\n"
            "def setup_module(module):\n"
            "    module.V = lib.LIMIT\n"
            "\n"
            "def test_one():\n"
            "    assert V == 5\n"
            "\n"
            "def test_two():\n"
            "    assert V == 5\n",
        },
        [{"lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n"}],
    ),
    "setup_class_const": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "test_x.py": "import lib\n"
            "\n"
            "class TestX:\n"
            "    @classmethod\n"
            "    def setup_class(cls):\n"
            "        cls.v = lib.LIMIT\n"
            "\n"
            "    def test_one(self):\n"
            "        assert self.v == 5\n"
            "\n"
            "    def test_two(self):\n"
            "        assert self.v == 5\n",
        },
        [{"lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n"}],
    ),
    "setUpClass_const": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "test_x.py": "import unittest\n"
            "import lib\n"
            "\n"
            "class TestX(unittest.TestCase):\n"
            "    @classmethod\n"
            "    def setUpClass(cls):\n"
            "        cls.v = lib.LIMIT\n"
            "\n"
            "    def test_one(self):\n"
            "        assert self.v == 5\n"
            "\n"
            "    def test_two(self):\n"
            "        assert self.v == 5\n",
        },
        [{"lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n"}],
    ),
    "class_fixture_const": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "test_x.py": "import pytest\n"
            "import lib\n"
            "\n"
            "@pytest.fixture(scope='class')\n"
            "def v():\n"
            "    return lib.LIMIT\n"
            "\n"
            "class TestX:\n"
            "    def test_one(self, v):\n"
            "        assert v == 5\n"
            "\n"
            "    def test_two(self, v):\n"
            "        assert v == 5\n",
        },
        [{"lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n"}],
    ),
    "match_value": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "other.py": "import lib\n"
            "\n"
            "def kind(n):\n"
            "    match n:\n"
            "        case lib.LIMIT:\n"
            "            return 'limit'\n"
            "        case _:\n"
            "            return 'other'\n",
            "test_o.py": "import other\n\ndef test_kind():\n    assert other.kind(5) == 'limit'\n",
        },
        [{"lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n"}],
    ),
    "func_attr_cache": Case(
        {
            "lib.py": "LIMIT = 5\n"
            "\n"
            "def _build():\n"
            "    return {'limit': LIMIT}\n"
            "\n"
            "def get():\n"
            "    try:\n"
            "        return get.cfg\n"
            "    except AttributeError:\n"
            "        get.cfg = _build()\n"
            "        return get.cfg\n",
            "test_x.py": "import lib\n"
            "\n"
            "def test_one():\n"
            "    assert lib.get()['limit'] == 5\n"
            "\n"
            "def test_two():\n"
            "    assert lib.get()['limit'] == 5\n",
        },
        [
            {
                "lib.py": "LIMIT = 6\n"
                "\n"
                "def _build():\n"
                "    return {'limit': LIMIT}\n"
                "\n"
                "def get():\n"
                "    try:\n"
                "        return get.cfg\n"
                "    except AttributeError:\n"
                "        get.cfg = _build()\n"
                "        return get.cfg\n"
            }
        ],
    ),
    "two_step_default": Case(
        {
            "lib.py": "def a():\n    return 1\n\ndef b():\n    return 2\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n",
        },
        [
            {
                "lib.py": "def a():\n"
                "    return fresh()\n"
                "\n"
                "def b():\n"
                "    return 2\n"
                "\n"
                "def fresh(x=1):\n"
                "    return x\n"
            },
            {
                "lib.py": "def a():\n"
                "    return fresh()\n"
                "\n"
                "def b():\n"
                "    return 2\n"
                "\n"
                "def fresh(x=3):\n"
                "    return x\n"
            },
        ],
    ),
    "two_step_import": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "util.py": "SIZE = 1\n\ndef helper():\n    return SIZE\n\ndef other():\n    return 2\n",
            "test_lib.py": "import lib\n"
            "import util\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_o():\n"
            "    assert util.other() == 2\n",
        },
        [
            {"lib.py": "import os\nfrom util import helper\n\ndef a():\n    return helper()\n"},
            {
                "util.py": "SIZE = 3\n\ndef helper():\n    return SIZE\n\ndef other():\n    return 2\n"
            },
        ],
    ),
    "sys_modules_hygiene": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import sys\n"
            "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_light():\n"
            "    assert 'wave' not in sys.modules\n",
        },
        [{"lib.py": "import os\nimport wave\n\ndef a():\n    return 1\n"}],
    ),
    "a_class_bool": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [{"lib.py": "import os\n\ndef a():\n    return 1\n\n\nclass Flag(bool):\n    pass\n"}],
    ),
    "a_class_mro": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "\n"
                "class LibError(Exception, ValueError):\n"
                "    pass\n"
            }
        ],
    ),
    "class_slots": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "\n"
                "class Point(tuple):\n"
                "    __slots__ = ('x',)\n"
            }
        ],
    ),
    "break_outside_loop": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "\n"
                "def fresh(items):\n"
                "    if not items:\n"
                "        break\n"
                "    return items\n"
            }
        ],
    ),
    "testfile_import_order": Case(
        {
            "registry.py": "ITEMS = []\n"
            "\n"
            "def register(name):\n"
            "    ITEMS.append(name)\n"
            "\n"
            "def first():\n"
            "    return ITEMS[0]\n",
            "plug_a.py": "import registry\n\nregistry.register('a')\n",
            "plug_b.py": "import registry\n\nregistry.register('b')\n",
            "test_a.py": "import plug_a\n\ndef test_x():\n    assert True\n",
            "test_b.py": "import plug_b\n"
            "import registry\n"
            "\n"
            "def test_first():\n"
            "    assert registry.first() == 'a'\n",
        },
        [{"test_a.py": "import plug_b\nimport plug_a\n\ndef test_x():\n    assert True\n"}],
    ),
    "generate_tests_hook": Case(
        {
            "lib.py": "SIZES = (1, 2)\n\ndef a():\n    return 1\n",
            "conftest.py": "import lib\n"
            "\n"
            "def pytest_generate_tests(metafunc):\n"
            "    if 'n' in metafunc.fixturenames:\n"
            "        metafunc.parametrize('n', lib.SIZES)\n",
            "test_n.py": "def test_n(n):\n    assert n < 3\n",
        },
        [{"lib.py": "SIZES = (1, 2, 3)\n\ndef a():\n    return 1\n"}],
    ),
    "modifyitems_hook": Case(
        {
            "lib.py": "SLOW = False\n\ndef a():\n    return 1\n",
            "conftest.py": "import pytest\n"
            "import lib\n"
            "\n"
            "def pytest_collection_modifyitems(config, items):\n"
            "    for item in items:\n"
            "        if lib.SLOW and 'slow' in item.name:\n"
            "            item.add_marker(pytest.mark.skip(reason='slow'))\n",
            "test_n.py": "def test_slow_one():\n    assert True\n",
        },
        [{"lib.py": "SLOW = True\n\ndef a():\n    return 1\n"}],
    ),
    "configure_hook": Case(
        {
            "lib.py": "MODE = 'x'\nSTATE = {}\n\ndef a():\n    return 1\n",
            "conftest.py": "import lib\n\ndef pytest_configure(config):\n    lib.STATE['mode'] = lib.MODE\n",
            "test_n.py": "import lib\n\ndef test_mode():\n    assert lib.STATE.get('mode', 'x') == 'x'\n",
        },
        [{"lib.py": "MODE = 'y'\nSTATE = {}\n\ndef a():\n    return 1\n"}],
    ),
    "env_setdefault_order": Case(
        {
            "settings_a.py": "import os\n\nos.environ.setdefault('R5A_MODE', 'a')\n",
            "settings_b.py": "import os\n\nos.environ.setdefault('R5A_MODE', 'b')\n",
            "lib.py": "import os\nimport settings_a\n\ndef mode():\n    return os.environ['R5A_MODE']\n",
            "other.py": "import settings_b\n\ndef o():\n    return 1\n",
            "test_app.py": "import lib\n"
            "import other\n"
            "\n"
            "def test_mode():\n"
            "    assert lib.mode() == 'a'\n"
            "\n"
            "def test_o():\n"
            "    assert other.o() == 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "import other\n"
                "import settings_a\n"
                "\n"
                "def mode():\n"
                "    return os.environ['R5A_MODE']\n"
            }
        ],
    ),
    "gc_finds_class": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "import gc\n"
            "\n"
            "def test_classes():\n"
            "    found = [o for o in gc.get_objects() if isinstance(o, type) and o.__module__ "
            "== 'lib']\n"
            "    assert not found\n",
        },
        [
            {
                "lib.py": "import os\n\ndef a():\n    return 1\n\n\nclass Fresh(Exception):\n    pass\n"
            }
        ],
    ),
    "interleaved_collection": Case(
        {
            "flags.py": "SEEN = []\n\ndef seen():\n    return list(SEEN)\n",
            "plug_z.py": "import flags\n\nflags.SEEN.append('z')\n",
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_a.py": "import lib\n"
            "import flags\n"
            "\n"
            "AT_IMPORT = flags.seen()\n"
            "\n"
            "def test_none_yet():\n"
            "    assert AT_IMPORT == []\n",
            "test_z.py": "import plug_z\n\ndef test_z():\n    assert True\n",
        },
        [{"lib.py": "import os\nimport plug_z\n\ndef a():\n    return 1\n"}],
    ),
    "ini_filterwarnings_gone": Case(
        {
            "pytest.ini": "[pytest]\nfilterwarnings =\n    error::lib.LibWarning\n",
            "lib.py": "import os\n\ndef a():\n    return 1\n\n\nclass LibWarning(UserWarning):\n    pass\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [{"lib.py": "import os\n\ndef a():\n    return 1\n"}],
    ),
    "cycle_reexport": Case(
        {
            "pkg/__init__.py": "from .a import fa\nfrom .b import fb\n",
            "pkg/a.py": "def fa():\n    return 1\n",
            "pkg/b.py": "from pkg import fa\n\ndef fb():\n    return fa() + 1\n\ndef extra():\n    return 7\n",
            "test_pkg.py": "import pkg\n\ndef test_fb():\n    assert pkg.fb() == 2\n",
        },
        [
            {
                "pkg/a.py": "from pkg.b import extra\n"
                "\n"
                "def fa():\n"
                "    return 1\n"
                "\n"
                "def unused():\n"
                "    return extra()\n"
            }
        ],
    ),
    "exec_datafile": Case(
        {
            "rules.txt": "age >= ADULT\n",
            "lib.py": "from pathlib import Path\n"
            "\n"
            "ADULT = 18\n"
            "\n"
            "def allowed(age):\n"
            "    rule = Path(__file__).with_name('rules.txt').read_text()\n"
            "    return eval(rule)\n",
            "test_lib.py": "import lib\n\ndef test_allowed():\n    assert lib.allowed(19)\n",
        },
        [
            {
                "lib.py": "from pathlib import Path\n"
                "\n"
                "ADULT = 21\n"
                "\n"
                "def allowed(age):\n"
                "    rule = Path(__file__).with_name('rules.txt').read_text()\n"
                "    return eval(rule)\n"
            }
        ],
    ),
    "future_dataclass": Case(
        {
            "lib.py": "from dataclasses import dataclass, fields\n"
            "\n"
            "@dataclass\n"
            "class P:\n"
            "    x: int = 0\n"
            "\n"
            "def coerce(p, raw):\n"
            "    return {f.name: f.type(raw[f.name]) for f in fields(p)}\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_coerce():\n"
            "    assert lib.coerce(lib.P(), {'x': '3'}) == {'x': 3}\n",
        },
        [
            {
                "lib.py": "from __future__ import annotations\n"
                "from dataclasses import dataclass, fields\n"
                "\n"
                "@dataclass\n"
                "class P:\n"
                "    x: int = 0\n"
                "\n"
                "def coerce(p, raw):\n"
                "    return {f.name: f.type(raw[f.name]) for f in fields(p)}\n"
            }
        ],
    ),
    "getattr_static": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "import inspect\n"
            "\n"
            "def test_static():\n"
            "    assert inspect.getattr_static(lib, 'fre' + 'sh', None) is None\n",
        },
        [{"lib.py": "import os\n\ndef a():\n    return 1\n\n\ndef fresh():\n    return 1\n"}],
    ),
    "reload_sees_new_name": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_r.py": "import importlib\n"
            "import lib\n"
            "\n"
            "def test_r():\n"
            "    m = importlib.reload(lib)\n"
            "    assert sorted(n for n in m.__dict__ if n.startswith('fr')) == []\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "\n"
                "def fresh(x=None):\n"
                "    return x\n"
            }
        ],
    ),
    "patch_computed_string": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_p.py": "from unittest import mock\n"
            "import pytest\n"
            "import lib\n"
            "\n"
            "def test_p():\n"
            "    with pytest.raises(AttributeError):\n"
            "        with mock.patch('lib.fre' + 'sh'):\n"
            "            pass\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "\n"
                "def fresh(x=None):\n"
                "    return x\n"
            }
        ],
    ),
    "init_header_subclass_elsewhere": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "other.py": "import lib\n\nclass Big(lib.Thing):\n    pass\n",
            "test_o.py": "import pytest\n"
            "import other\n"
            "\n"
            "def test_big():\n"
            "    with pytest.raises(TypeError):\n"
            "        other.Big(1, 2)\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1, more=0):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "type_hints_lazy_new_class": Case(
        {
            "lib.py": "def f(x: Fresh) -> None:\n    return None\n",
            "test_h.py": "import typing\n"
            "import pytest\n"
            "import lib\n"
            "\n"
            "def test_h():\n"
            "    with pytest.raises(NameError):\n"
            "        typing.get_type_hints(lib.f)\n",
        },
        [
            {
                "lib.py": "def f(x: Fresh) -> None:\n    return None\n\n\nclass Fresh(Exception):\n    pass\n"
            }
        ],
    ),
    "closure_made_at_import": Case(
        {
            "lib.py": "LIMIT = 5\n"
            "\n"
            "def make():\n"
            "    def inner():\n"
            "        return LIMIT\n"
            "    return inner\n"
            "\n"
            "get = make()\n",
            "test_c.py": "import lib\n\ndef test_get():\n    assert lib.get() == 5\n",
        },
        [
            {
                "lib.py": "LIMIT = 6\n"
                "\n"
                "def make():\n"
                "    def inner():\n"
                "        return LIMIT\n"
                "    return inner\n"
                "\n"
                "get = make()\n"
            }
        ],
    ),
    "conftest_fixture_const": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "conftest.py": "import pytest\nimport lib\n\n@pytest.fixture\ndef lim():\n    return lib.LIMIT\n",
            "test_f.py": "def test_lim(lim):\n    assert lim == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 6\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "import_in_function_waits": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "other.py": "def get():\n"
            "    try:\n"
            "        from lib import fresh\n"
            "    except ImportError:\n"
            "        return None\n"
            "    return fresh\n",
            "test_o.py": "import other\n\ndef test_get():\n    assert other.get() is None\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "\n"
                "def fresh(x=None):\n"
                "    return x\n"
            }
        ],
    ),
    "all_exports_loop": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n"
            "\n"
            "__all__ = ['a', 'b']\n",
            "test_all.py": "import lib\n"
            "\n"
            "def test_all():\n"
            "    for n in lib.__all__:\n"
            "        assert hasattr(lib, n)\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "__all__ = ['a', 'b']\n"
            }
        ],
    ),
    "type_three_args": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "other.py": "import lib\n\ndef make():\n    return type('X', (lib.Thing,), {})()\n",
            "test_o.py": "import other\n\ndef test_make():\n    assert other.make().size() == 4\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=1):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "super_chain": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "other.py": "import lib\n"
            "\n"
            "class Big(lib.Thing):\n"
            "    def size(self, pad=0):\n"
            "        try:\n"
            "            return super().size(pad, 2)\n"
            "        except TypeError:\n"
            "            return -1\n",
            "test_o.py": "import other\n\ndef test_big():\n    assert other.Big().size() == -1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0, more=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "format_literal": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "other.py": "import lib\n\ndef show():\n    return '{0.LIMIT}'.format(lib)\n",
            "test_o.py": "import other\n\ndef test_show():\n    assert other.show() == '5'\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 6\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "global_rebinding": Case(
        {
            "lib.py": "COUNT = 0\n\ndef bump():\n    global COUNT\n    COUNT += 1\n    return COUNT\n",
            "test_g.py": "import lib\n"
            "\n"
            "def test_bump():\n"
            "    start = lib.bump()\n"
            "    assert start >= 1\n"
            "\n"
            "def test_reads():\n"
            "    import lib as m\n"
            "    assert vars(m)['COU' + 'NT'] < 100\n",
        },
        [
            {
                "lib.py": "COUNT = 100\n\ndef bump():\n    global COUNT\n    COUNT += 1\n    return COUNT\n"
            }
        ],
    ),
    "singledispatch_new_class": Case(
        {
            "lib.py": "import functools\n"
            "\n"
            "@functools.singledispatch\n"
            "def show(x):\n"
            "    return 'obj'\n"
            "\n"
            "@show.register\n"
            "def _(x: int):\n"
            "    return 'int'\n",
            "test_s.py": "import lib\n\ndef test_show():\n    assert lib.show(True) == 'int'\n",
        },
        [
            {
                "lib.py": "import functools\n"
                "\n"
                "@functools.singledispatch\n"
                "def show(x):\n"
                "    return 'obj'\n"
                "\n"
                "@show.register\n"
                "def _(x: int):\n"
                "    return 'int'\n"
                "\n"
                "\n"
                "class Flag(int):\n"
                "    pass\n"
            }
        ],
    ),
    "property_header": Case(
        {
            "lib.py": "class Thing:\n    @property\n    def size(self):\n        return 4\n",
            "test_p.py": "import lib\n"
            "\n"
            "def test_doc():\n"
            "    assert vars(lib.Thing)['si' + 'ze'].__doc__ is None\n",
        },
        [
            {
                "lib.py": "class Thing:\n"
                "    @property\n"
                "    def size(self):\n"
                '        """How big."""\n'
                "        return 4\n"
            }
        ],
    ),
    "two_step_failed_stays": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_l.py": "import lib\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 6\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            },
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 6\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "\n"
                "def fresh(x=None):\n"
                "    return x\n"
            },
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "\n"
                "def fresh(x=None):\n"
                "    return x\n"
            },
        ],
    ),
    "two_step_testfile_then_name": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "class Thing:\n"
            "    def __init__(self, scale=1):\n"
            "        self.scale = scale\n"
            "\n"
            "    def size(self, pad=0):\n"
            "        return 4 * self.scale + pad\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_l.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
            "test_m.py": "import lib\n\ndef test_has():\n    assert not hasattr(lib, 'fre' + 'sh')\n",
        },
        [
            {
                "test_l.py": "import lib\n"
                "\n"
                "def test_a():\n"
                "    assert lib.a() == 1\n"
                "\n"
                "def test_b():\n"
                "    assert lib.b() == 2\n"
            },
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "class Thing:\n"
                "    def __init__(self, scale=1):\n"
                "        self.scale = scale\n"
                "\n"
                "    def size(self, pad=0):\n"
                "        return 4 * self.scale + pad\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "\n"
                "def fresh(x=None):\n"
                "    return x\n"
            },
        ],
    ),
    "reload_dir": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_r.py": "import importlib\n"
            "import lib\n"
            "\n"
            "def test_r():\n"
            "    m = importlib.reload(lib)\n"
            "    assert [n for n in dir(m) if n.startswith('fr')] == []\n",
        },
        [{"lib.py": "import os\n\ndef a():\n    return 1\n\n\ndef fresh():\n    return 1\n"}],
    ),
    "rel_import_beyond_top": Case(
        {
            "util.py": "def helper():\n    return 1\n\ndef other():\n    return 2\n",
            "pkg/__init__.py": "",
            "pkg/lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import util\n"
            "from pkg import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_o():\n"
            "    assert util.other() == 2\n",
        },
        [
            {
                "pkg/lib.py": "import os\n"
                "from ..util import helper\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def unused():\n"
                "    return helper()\n"
            }
        ],
    ),
    "b_class_bool": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "class Flag(bool):\n"
                "    pass\n"
            }
        ],
    ),
    "class_layout": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "class LoadError(ImportError, OSError):\n"
                "    pass\n"
            }
        ],
    ),
    "await_new_fn": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def fetch(x):\n"
                "    return await x\n"
            }
        ],
    ),
    "b_dup_arg": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def fresh(x, x=1):\n"
                "    return x\n"
            }
        ],
    ),
    "invert_float": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def fresh(x=~1.5):\n"
                "    return x\n"
            }
        ],
    ),
    "future_late": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "from __future__ import annotations\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "init_cycle": Case(
        {
            "pkg/__init__.py": "from .a import alpha\nfrom .b import beta\n",
            "pkg/a.py": "def alpha():\n    return 1\n",
            "pkg/b.py": "from pkg import alpha\n\ndef beta():\n    return alpha() + 1\n",
            "test_pkg.py": "import pkg\n"
            "\n"
            "def test_alpha():\n"
            "    assert pkg.alpha() == 1\n"
            "\n"
            "def test_beta():\n"
            "    assert pkg.beta() == 2\n",
        },
        [
            {
                "pkg/a.py": "from .b import beta\n"
                "\n"
                "def alpha():\n"
                "    return 1\n"
                "\n"
                "def gamma():\n"
                "    return beta()\n"
            }
        ],
    ),
    "import_by_tail": Case(
        {
            "pkg/__init__.py": "",
            "pkg/util.py": "def helper():\n    return 1\n",
            "pkg/core.py": "def run():\n    return 2\n",
            "test_pkg.py": "from pkg import core, util\n"
            "\n"
            "def test_run():\n"
            "    assert core.run() == 2\n"
            "\n"
            "def test_helper():\n"
            "    assert util.helper() == 1\n",
        },
        [{"pkg/core.py": "import util\n\ndef run():\n    return 2\n"}],
    ),
    "import_wrong_case": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "helper.py": "def h():\n    return 1\n",
            "test_h.py": "import helper\n\ndef test_h():\n    assert helper.h() == 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "import Helper\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "import_curses": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "import curses\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "import_tty": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "import tty\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "b_future_annotations": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n"
            "\n"
            "def typed(x: int) -> int:\n"
            "    return x\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n"
            "\n"
            "def test_ann():\n"
            "    assert lib.typed.__annotations__['x'] is int\n",
        },
        [
            {
                "lib.py": "from __future__ import annotations\n"
                "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def typed(x: int) -> int:\n"
                "    return x\n"
            }
        ],
    ),
    "reexport_star": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "other.py": "from lib import LIMIT\n",
            "test_o.py": "from other import *\n\ndef test_lim():\n    assert LIMIT == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 6\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "seen_failed_import": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "backend.py": "import fcntl\n\ndef lock():\n    return 1\n",
            "compat.py": "try:\n"
            "    import backend\n"
            "except ImportError:\n"
            "    backend = None\n"
            "\n"
            "def have():\n"
            "    return backend is not None\n",
            "test_c.py": "import compat\n\ndef test_have():\n    assert compat.have() is False\n",
        },
        [
            {
                "lib.py": "import os\n"
                "import fcntl\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "dynamic_cycle": Case(
        {
            "registry.py": "import importlib\n"
            "\n"
            "MODS = [importlib.import_module(n) for n in ('lib',)]\n"
            "\n"
            "def register():\n"
            "    return len(MODS)\n",
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_r.py": "import registry\n\ndef test_r():\n    assert registry.register() == 1\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "from registry import register\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "b_import_order": Case(
        {
            "registry.py": "HANDLERS = []\n\ndef register(n):\n    HANDLERS.append(n)\n",
            "lib.py": "import registry\n\nregistry.register('lib')\n\ndef a():\n    return 1\n",
            "other.py": "import registry\n\nregistry.register('other')\n\ndef o():\n    return 2\n",
            "test_a.py": "import lib, registry\n"
            "\n"
            "def test_first():\n"
            "    assert registry.HANDLERS[0] == 'lib'\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n",
            "test_b.py": "import other\n\ndef test_o():\n    assert other.o() == 2\n",
        },
        [
            {
                "lib.py": "import registry\n"
                "import other\n"
                "\n"
                "registry.register('lib')\n"
                "\n"
                "def a():\n"
                "    return 1\n"
            }
        ],
    ),
    "init_cycle2": Case(
        {
            "pkg/__init__.py": "from .a import alpha\nfrom .b import beta\n",
            "pkg/a.py": "def alpha():\n    return 1\n",
            "pkg/b.py": "from pkg import alpha\n"
            "\n"
            "def _scale():\n"
            "    return 1\n"
            "\n"
            "def beta():\n"
            "    return alpha() + _scale()\n",
            "test_pkg.py": "import pkg\n"
            "\n"
            "def test_alpha():\n"
            "    assert pkg.alpha() == 1\n"
            "\n"
            "def test_beta():\n"
            "    assert pkg.beta() == 2\n",
        },
        [{"pkg/a.py": "from .b import _scale\n\ndef alpha():\n    return 1\n"}],
    ),
    "init_cycle3": Case(
        {
            "pkg/__init__.py": "from .a import alpha\nfrom .b import beta\n",
            "pkg/a.py": "def alpha():\n    return 1\n",
            "pkg/b.py": "from pkg import alpha\n"
            "\n"
            "def _scale():\n"
            "    return 1\n"
            "\n"
            "def beta():\n"
            "    return alpha() + _scale()\n",
            "test_pkg.py": "import pkg\n"
            "\n"
            "def test_alpha():\n"
            "    assert pkg.alpha() == 1\n"
            "\n"
            "def test_beta():\n"
            "    assert pkg.beta() == 2\n",
        },
        [{"pkg/a.py": "from pkg.b import _scale\n\ndef alpha():\n    return 1\n"}],
    ),
    "import_by_tail2": Case(
        {
            "pkg/__init__.py": "",
            "pkg/util.py": "def helper():\n    return 1\n",
            "pkg/core.py": "def run():\n    return 2\n",
            "test_pkg.py": "from pkg.core import run\n"
            "from pkg.util import helper\n"
            "\n"
            "def test_run():\n"
            "    assert run() == 2\n"
            "\n"
            "def test_helper():\n"
            "    assert helper() == 1\n",
        },
        [{"pkg/core.py": "import util\n\ndef run():\n    return 2\n"}],
    ),
    "import_by_tail3": Case(
        {
            "pkg/__init__.py": "",
            "pkg/util.py": "def helper():\n    return 1\n",
            "pkg/core.py": "def run():\n    return 2\n",
            "test_pkg.py": "from pkg.core import run\n"
            "from pkg.util import helper\n"
            "\n"
            "def test_run():\n"
            "    assert run() == 2\n"
            "\n"
            "def test_helper():\n"
            "    assert helper() == 1\n",
        },
        [{"pkg/core.py": "from util import helper as _h\n\ndef run():\n    return 2\n"}],
    ),
    "import_order2": Case(
        {
            "registry.py": "HANDLERS = []\n\ndef register(n):\n    HANDLERS.append(n)\n",
            "lib.py": "import registry\n\nregistry.register('lib')\n\ndef a():\n    return 1\n",
            "other.py": "import registry\n\nregistry.register('second')\n\ndef o():\n    return 2\n",
            "test_a.py": "import lib, registry\n"
            "\n"
            "def test_first():\n"
            "    assert registry.HANDLERS[0] == 'lib'\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n",
            "test_b.py": "import other as oo\n\ndef test_o():\n    assert oo.o() == 2\n",
        },
        [
            {
                "lib.py": "import registry\n"
                "import other\n"
                "\n"
                "registry.register('lib')\n"
                "\n"
                "def a():\n"
                "    return 1\n"
            }
        ],
    ),
    "body_break_uncalled": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n"
            "\n"
            "def unused(xs):\n"
            "    for x in xs:\n"
            "        if x:\n"
            "            break\n"
            "    return 0\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def unused(xs):\n"
                "    if xs:\n"
                "        break\n"
                "    return 0\n"
            }
        ],
    ),
    "users_importlib": Case(
        {
            "test_base.py": "class Config:\n"
            "    LIMIT = 3\n"
            "\n"
            "def helper(x=1):\n"
            "    return x\n"
            "\n"
            "def test_base():\n"
            "    assert Config.LIMIT == 3\n",
            "test_other.py": "import importlib\n"
            "base = importlib.import_module('test_base')\n"
            "\n"
            "def test_other():\n"
            "    assert base.Config.LIMIT == 3\n",
        },
        [
            {
                "test_base.py": "class Config:\n"
                "    LIMIT = 4\n"
                "\n"
                "def helper(x=1):\n"
                "    return x\n"
                "\n"
                "def test_base():\n"
                "    assert Config.LIMIT == 4\n"
            }
        ],
    ),
    "users_plain": Case(
        {
            "test_base.py": "class Config:\n"
            "    LIMIT = 3\n"
            "\n"
            "def helper(x=1):\n"
            "    return x\n"
            "\n"
            "def test_base():\n"
            "    assert Config.LIMIT == 3\n",
            "test_other.py": "from test_base import Config\n"
            "\n"
            "def test_other():\n"
            "    assert Config.LIMIT == 3\n",
        },
        [
            {
                "test_base.py": "class Config:\n"
                "    LIMIT = 4\n"
                "\n"
                "def helper(x=1):\n"
                "    return x\n"
                "\n"
                "def test_base():\n"
                "    assert Config.LIMIT == 4\n"
            }
        ],
    ),
    "users_chain": Case(
        {
            "test_base.py": "class Config:\n"
            "    LIMIT = 3\n"
            "\n"
            "def helper(x=1):\n"
            "    return x\n"
            "\n"
            "def test_base():\n"
            "    assert Config.LIMIT == 3\n",
            "test_mid.py": "from test_base import Config\n\ndef test_mid():\n    assert True\n",
            "test_end.py": "import test_mid\n\ndef test_end():\n    assert test_mid.Config.LIMIT == 3\n",
        },
        [
            {
                "test_base.py": "class Config:\n"
                "    LIMIT = 4\n"
                "\n"
                "def helper(x=1):\n"
                "    return x\n"
                "\n"
                "def test_base():\n"
                "    assert Config.LIMIT == 4\n"
            }
        ],
    ),
    "users_helper_default": Case(
        {
            "test_base.py": "class Config:\n"
            "    LIMIT = 3\n"
            "\n"
            "def helper(x=1):\n"
            "    return x\n"
            "\n"
            "def test_base():\n"
            "    assert Config.LIMIT == 3\n",
            "test_other.py": "import test_base as tb\n\ndef test_other():\n    assert tb.helper() == 1\n",
        },
        [
            {
                "test_base.py": "class Config:\n"
                "    LIMIT = 3\n"
                "\n"
                "def helper(x=2):\n"
                "    return x\n"
                "\n"
                "def test_base():\n"
                "    assert Config.LIMIT == 3\n"
            }
        ],
    ),
    "users_pkg_relative": Case(
        {
            "tests/__init__.py": "",
            "tests/test_base.py": "class Config:\n"
            "    LIMIT = 3\n"
            "\n"
            "def helper(x=1):\n"
            "    return x\n"
            "\n"
            "def test_base():\n"
            "    assert Config.LIMIT == 3\n",
            "tests/test_other.py": "from . import test_base\n"
            "\n"
            "def test_other():\n"
            "    assert test_base.Config.LIMIT == 3\n",
            "tests/test_third.py": "from .test_base import Config as K\n"
            "\n"
            "def test_third():\n"
            "    assert K.LIMIT == 3\n",
        },
        [
            {
                "tests/test_base.py": "class Config:\n"
                "    LIMIT = 4\n"
                "\n"
                "def helper(x=1):\n"
                "    return x\n"
                "\n"
                "def test_base():\n"
                "    assert Config.LIMIT == 4\n"
            }
        ],
    ),
    "users_nontest_helper": Case(
        {
            "test_base.py": "class Config:\n"
            "    LIMIT = 3\n"
            "\n"
            "def helper(x=1):\n"
            "    return x\n"
            "\n"
            "def test_base():\n"
            "    assert Config.LIMIT == 3\n",
            "shim.py": "from test_base import Config\n",
            "test_other.py": "import shim\n\ndef test_other():\n    assert shim.Config.LIMIT == 3\n",
        },
        [
            {
                "test_base.py": "class Config:\n"
                "    LIMIT = 4\n"
                "\n"
                "def helper(x=1):\n"
                "    return x\n"
                "\n"
                "def test_base():\n"
                "    assert Config.LIMIT == 4\n"
            }
        ],
    ),
    "users_param_data": Case(
        {
            "test_base.py": "class Data:\n    CASES = [1, 2]\n\ndef test_base():\n    assert Data.CASES\n",
            "test_other.py": "import pytest\n"
            "from test_base import Data\n"
            "\n"
            "@pytest.mark.parametrize('v', Data.CASES)\n"
            "def test_v(v):\n"
            "    assert v < 3\n",
        },
        [
            {
                "test_base.py": "class Data:\n"
                "    CASES = [1, 2, 7]\n"
                "\n"
                "def test_base():\n"
                "    assert Data.CASES\n"
            }
        ],
    ),
    "users_fixture": Case(
        {
            "test_base.py": "import pytest\n"
            "\n"
            "@pytest.fixture\n"
            "def thing():\n"
            "    return 1\n"
            "\n"
            "def test_base(thing):\n"
            "    assert thing == 1\n",
            "test_other.py": "from test_base import thing\n\ndef test_other(thing):\n    assert thing == 1\n",
        },
        [
            {
                "test_base.py": "import pytest\n"
                "\n"
                "@pytest.fixture(params=[1, 2])\n"
                "def thing(request):\n"
                "    return request.param\n"
                "\n"
                "def test_base(thing):\n"
                "    assert thing in (1, 2)\n"
            }
        ],
    ),
    "users_same_basename": Case(
        {
            "a/test_base.py": "class Config:\n"
            "    LIMIT = 3\n"
            "\n"
            "def helper(x=1):\n"
            "    return x\n"
            "\n"
            "def test_base():\n"
            "    assert Config.LIMIT == 3\n",
            "b/test_base.py": "def test_b():\n    assert True\n",
            "b/test_other.py": "import test_base\n"
            "\n"
            "def test_other():\n"
            "    assert test_base.test_b() is None\n",
        },
        [
            {
                "a/test_base.py": "class Config:\n"
                "    LIMIT = 4\n"
                "\n"
                "def helper(x=1):\n"
                "    return x\n"
                "\n"
                "def test_base():\n"
                "    assert Config.LIMIT == 4\n"
            }
        ],
    ),
    "users_subclasses": Case(
        {
            "test_base.py": "class Err(Exception):\n    pass\n\ndef test_base():\n    assert True\n",
            "test_other.py": "def test_count():\n"
            "    assert not [c for c in LookupError.__subclasses__() if c.__name__ == "
            "'Mine']\n",
        },
        [
            {
                "test_base.py": "class Err(Exception):\n"
                "    pass\n"
                "\n"
                "class Mine(LookupError):\n"
                "    pass\n"
                "\n"
                "def test_base():\n"
                "    assert True\n"
            }
        ],
    ),
    "docstring_plus_name": Case(
        {
            "lib.py": '"""Usage: tool run"""\n'
            "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n"
            "\n"
            "def usage():\n"
            "    return __doc__\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n"
            "\n"
            "def test_usage():\n"
            "    assert lib.usage() == 'Usage: tool run'\n",
        },
        [
            {
                "lib.py": '"""Usage: tool run|sync"""\n'
                "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def usage():\n"
                "    return __doc__\n"
                "\n"
                "def sync():\n"
                "    return 0\n"
            }
        ],
    ),
    "docstring_only": Case(
        {
            "lib.py": '"""Usage: tool run"""\n'
            "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n"
            "\n"
            "def usage():\n"
            "    return __doc__\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n"
            "\n"
            "def test_usage():\n"
            "    assert lib.usage() == 'Usage: tool run'\n",
        },
        [
            {
                "lib.py": '"""Usage: tool run|sync"""\n'
                "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def usage():\n"
                "    return __doc__\n"
            }
        ],
    ),
    "resolve_name": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "test_r.py": "import pkgutil\n"
            "\n"
            "def test_r():\n"
            "    assert pkgutil.resolve_name('lib:LIM' + 'IT') == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 6\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "eval_lookup": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n"
            "\n"
            "def calc(expr):\n"
            "    return eval(expr)\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n"
            "\n"
            "def test_calc():\n"
            "    assert lib.calc('LIM' + 'IT * 2') == 10\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 6\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def calc(expr):\n"
                "    return eval(expr)\n"
            }
        ],
    ),
    "doctest_new_docstring": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "test_d.py": "import doctest, lib\n"
            "\n"
            "def test_doc():\n"
            "    assert doctest.testmod(lib).failed == 0\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                '    """\n'
                "    >>> a()\n"
                "    2\n"
                '    """\n'
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "own_property": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n"
            "\n"
            "def property(fn):\n"
            "    raise RuntimeError('no')\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def property(fn):\n"
                "    raise RuntimeError('no')\n"
                "\n"
                "@property\n"
                "def fresh(self):\n"
                "    return 1\n"
            }
        ],
    ),
    "subclasses_builtin": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "test_s.py": "def test_s():\n"
            "    assert not [c for c in LookupError.__subclasses__() if c.__name__ == 'Mine']\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "class Mine(LookupError):\n"
                "    '''mine'''\n"
            }
        ],
    ),
    "isinstance_registry": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "test_s.py": "import gc\n"
            "\n"
            "def test_s():\n"
            "    assert not [o for o in gc.get_objects() if isinstance(o, type) and o.__name__ "
            "== 'Mine']\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "class Mine(LookupError):\n"
                "    '''mine'''\n"
            }
        ],
    ),
    "cfg_test_reads": Case(
        {
            "pytest.ini": None,
            "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 1\n',
            "cfg.py": "import tomllib, pathlib\n"
            "\n"
            "def level():\n"
            "    return "
            "tomllib.loads(pathlib.Path('pyproject.toml').read_text())['tool']['myapp']['level']\n",
            "test_c.py": "import cfg\n\ndef test_level():\n    assert cfg.level() == 1\n",
        },
        [
            {
                "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 2\n'
            }
        ],
    ),
    "cfg_cached_read": Case(
        {
            "pytest.ini": None,
            "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 1\n',
            "cfg.py": "import functools\n"
            "import tomllib, pathlib\n"
            "\n"
            "@functools.cache\n"
            "def level():\n"
            "    return "
            "tomllib.loads(pathlib.Path('pyproject.toml').read_text())['tool']['myapp']['level']\n",
            "test_c.py": "import cfg\n"
            "\n"
            "def test_one():\n"
            "    assert cfg.level() == 1\n"
            "\n"
            "def test_two():\n"
            "    assert cfg.level() == 1\n",
        },
        [
            {
                "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 2\n'
            }
        ],
    ),
    "cfg_import_read": Case(
        {
            "pytest.ini": None,
            "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 1\n',
            "cfg.py": "import tomllib, pathlib\n"
            "\n"
            "def level():\n"
            "    return "
            "tomllib.loads(pathlib.Path('pyproject.toml').read_text())['tool']['myapp']['level']\n"
            "\n"
            "LEVEL = level()\n",
            "test_c.py": "import cfg\n\ndef test_one():\n    assert cfg.LEVEL == 1\n",
        },
        [
            {
                "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 2\n'
            }
        ],
    ),
    "cfg_osopen_read": Case(
        {
            "pytest.ini": None,
            "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 1\n',
            "cfg.py": "import os\n"
            "\n"
            "def level():\n"
            "    fd = os.open('pyproject.toml', os.O_RDONLY)\n"
            "    try:\n"
            "        return os.read(fd, 4096).decode().count('level = 1')\n"
            "    finally:\n"
            "        os.close(fd)\n",
            "test_c.py": "import cfg\n\ndef test_level():\n    assert cfg.level() == 1\n",
        },
        [
            {
                "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 2\n'
            }
        ],
    ),
    "cfg_pytest_table": Case(
        {
            "pytest.ini": None,
            "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 1\n',
            "test_c.py": "def test_one():\n    assert True\n\ndef check_two():\n    assert False\n",
        },
        [
            {
                "pyproject.toml": "[tool.pytest.ini_options]\n"
                'addopts = ""\n'
                'python_functions = ["test_*", "check_*"]\n'
                "\n"
                "[tool.myapp]\n"
                "level = 1\n"
            }
        ],
    ),
    "cfg_table_added": Case(
        {
            "pytest.ini": None,
            "pyproject.toml": '[project]\nname = "x"\nversion = "0"\n',
            "test_c.py": "def test_one():\n    assert True\n\ndef check_two():\n    assert False\n",
        },
        [
            {
                "pyproject.toml": "[project]\n"
                'name = "x"\n'
                'version = "0"\n'
                "\n"
                "[tool.pytest.ini_options]\n"
                'python_functions = ["test_*", "check_*"]\n'
            }
        ],
    ),
    "cfg_tox_created": Case(
        {
            "pytest.ini": None,
            "pyproject.toml": '[project]\nname = "x"\nversion = "0"\n',
            "test_c.py": "def test_one():\n    assert True\n\ndef check_two():\n    assert False\n",
        },
        [{"tox.ini": "[pytest]\npython_functions = test_* check_*\n"}],
    ),
    "cfg_malformed": Case(
        {
            "pytest.ini": None,
            "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 1\n',
            "test_c.py": "def test_one():\n    assert True\n",
        },
        [
            {
                "pyproject.toml": "[tool.pytest.ini_options]\n"
                'addopts = ""\n'
                "\n"
                "[tool.myapp]\n"
                "level = 1\n"
                "[tool.myapp\n"
            }
        ],
    ),
    "cfg_setupcfg_other": Case(
        {
            "setup.cfg": "[myapp]\nlevel = 1\n",
            "cfg.py": "import configparser\n"
            "\n"
            "def level():\n"
            "    c = configparser.ConfigParser()\n"
            "    c.read('setup.cfg')\n"
            "    return c.getint('myapp', 'level')\n",
            "test_c.py": "import cfg\n\ndef test_level():\n    assert cfg.level() == 1\n",
        },
        [{"setup.cfg": "[myapp]\nlevel = 2\n"}],
    ),
    "cfg_session_fixture": Case(
        {
            "pytest.ini": None,
            "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 1\n',
            "cfg.py": "import tomllib, pathlib\n"
            "\n"
            "def level():\n"
            "    return "
            "tomllib.loads(pathlib.Path('pyproject.toml').read_text())['tool']['myapp']['level']\n",
            "conftest.py": "import pytest, cfg\n"
            "\n"
            "@pytest.fixture(scope='session')\n"
            "def level():\n"
            "    return cfg.level()\n",
            "test_c.py": "def test_one(level):\n"
            "    assert level == 1\n"
            "\n"
            "def test_two(level):\n"
            "    assert level == 1\n",
        },
        [
            {
                "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 2\n'
            }
        ],
    ),
    "cfg_global_cache": Case(
        {
            "pytest.ini": None,
            "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 1\n',
            "cfg.py": "import tomllib, pathlib\n"
            "\n"
            "def level():\n"
            "    return "
            "tomllib.loads(pathlib.Path('pyproject.toml').read_text())['tool']['myapp']['level']\n"
            "\n"
            "_C = []\n"
            "\n"
            "def cached():\n"
            "    if not _C:\n"
            "        _C.append(level())\n"
            "    return _C[0]\n",
            "test_c.py": "import cfg\n"
            "\n"
            "def test_one():\n"
            "    assert cfg.cached() == 1\n"
            "\n"
            "def test_two():\n"
            "    assert cfg.cached() == 1\n",
        },
        [
            {
                "pyproject.toml": '[tool.pytest.ini_options]\naddopts = ""\n\n[tool.myapp]\nlevel = 2\n'
            }
        ],
    ),
    "seq_absorb_broken_import": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "lib2.py": "SCALE = 2\n\ndef scale():\n    return SCALE\n",
            "test_lib2.py": "import lib2\n\ndef test_scale():\n    assert lib2.scale() in (2, 3)\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "class Flag(bool):\n"
                "    pass\n",
                "lib2.py": "SCALE = 3\n\ndef scale():\n    return SCALE\n",
            },
            {},
            {},
        ],
    ),
    "seq_absorb_star": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "other.py": "from lib import LIMIT\n",
            "test_o.py": "from other import *\n\ndef test_lim():\n    assert LIMIT == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 6\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            },
            {},
            {
                "test_pad.py": "def test_p0():\n"
                "    assert True\n"
                "def test_q0():\n"
                "    assert True\n"
                "\n"
                "def test_q1():\n"
                "    assert True\n"
                "\n"
                "def test_q2():\n"
                "    assert True\n"
                "\n"
                "def test_q3():\n"
                "    assert True\n"
                "\n"
                "def test_q4():\n"
                "    assert True\n"
                "\n"
                "def test_q5():\n"
                "    assert True\n"
                "\n"
                "def test_q6():\n"
                "    assert True\n"
                "\n"
                "def test_q7():\n"
                "    assert True\n"
                "\n"
                "def test_q8():\n"
                "    assert True\n"
                "\n"
                "def test_q9():\n"
                "    assert True\n"
                "\n"
                "def test_q10():\n"
                "    assert True\n"
                "\n"
                "def test_q11():\n"
                "    assert True\n"
                "\n"
                "def test_q12():\n"
                "    assert True\n"
                "\n"
                "def test_q13():\n"
                "    assert True\n"
                "\n"
            },
        ],
    ),
    "seq_const_revert": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 6\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            },
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            },
            {},
        ],
    ),
    "seq_header_revert": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=1):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            },
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            },
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=LIMIT):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            },
        ],
    ),
    "seq_new_then_use": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "L2 = 1\n"
                "\n"
                "def lim2():\n"
                "    return L2\n",
                "test_n.py": "import lib\n\ndef test_lim2():\n    assert lib.lim2() == 1\n",
            },
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "L2 = 2\n"
                "\n"
                "def lim2():\n"
                "    return L2\n"
            },
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "L2 = 1\n"
                "\n"
                "def lim2():\n"
                "    return L2\n"
            },
        ],
    ),
    "seq_new_fn_then_break": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "lib2.py": "SCALE = 2\n\ndef scale():\n    return SCALE\n",
            "test_lib2.py": "import lib2\n\ndef test_scale():\n    assert lib2.scale() in (2, 3)\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def fresh(y=LIMIT):\n"
                "    return y\n",
                "lib2.py": "SCALE = 3\n\ndef scale():\n    return SCALE\n",
            },
            {
                "lib.py": "import os\n"
                "\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return 5\n"
                "\n"
                "def fresh(y=LIMIT):\n"
                "    return y\n"
            },
        ],
    ),
    "seq_import_then_cycle": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "helper.py": "def h():\n    return 1\n",
            "test_h.py": "import helper\n\ndef test_h():\n    assert helper.h() == 1\n",
            "lib2.py": "SCALE = 2\n\ndef scale():\n    return SCALE\n",
            "test_lib2.py": "import lib2\n\ndef test_scale():\n    assert lib2.scale() in (2, 3)\n",
        },
        [
            {
                "lib.py": "import os\n"
                "from helper import h as _h\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n",
                "lib2.py": "SCALE = 3\n\ndef scale():\n    return SCALE\n",
            },
            {"helper.py": "from lib import a\n\ndef h():\n    return 1\n"},
        ],
    ),
    "seq_gone_then_back": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n"
            "\n"
            "def unused(x=1):\n"
            "    return x\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "lib2.py": "SCALE = 2\n\ndef scale():\n    return SCALE\n",
            "test_lib2.py": "import lib2\n\ndef test_scale():\n    assert lib2.scale() in (2, 3)\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n",
                "lib2.py": "SCALE = 3\n\ndef scale():\n    return SCALE\n",
            },
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def unused(x=MISSING):\n"
                "    return x\n"
            },
        ],
    ),
    "cached_data_json": Case(
        {
            "data.json": '{"level": 1}',
            "cfg.py": "import functools, json\n"
            "\n"
            "@functools.cache\n"
            "def level():\n"
            "    with open('data.json') as f:\n"
            "        return json.load(f)['level']\n",
            "test_c.py": "import cfg\n"
            "\n"
            "def test_one():\n"
            "    assert cfg.level() == 1\n"
            "\n"
            "def test_two():\n"
            "    assert cfg.level() == 1\n",
        },
        [{"data.json": '{"level": 2}'}],
    ),
    "root_init_relative": Case(
        {
            "__init__.py": "",
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "helper.py": "def h():\n    return 1\n",
            "test_lib.py": "import lib, helper\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_h():\n"
            "    assert helper.h() == 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "from . import helper as _hp\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "submodule_shadow": Case(
        {
            "pkg/__init__.py": "from .core import run\n",
            "pkg/core.py": "from . import config\n\ndef run():\n    return config.X\n",
            "pkg/config.py": "X = 1\n",
            "test_pkg.py": "import pkg.config as cfg\n\ndef test_x():\n    assert cfg.X == 1\n",
        },
        [{"pkg/__init__.py": "from .core import run\n\ndef config():\n    return {}\n"}],
    ),
    "lazy_now_eager": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "heavy.py": "STATE = []\nSTATE.append(1)\n\ndef hv():\n    return 1\n",
            "test_hv.py": "def test_hv():\n    import heavy\n    assert heavy.hv() == 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "import heavy\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "fn_level_cycle": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "helper.py": "def h():\n    import lib\n    return lib.a()\n",
            "test_h.py": "import helper\n\ndef test_h():\n    assert helper.h() == 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "from helper import h as _h\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "move_fn_above_const": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef f(x=LIMIT):\n    return x\n",
            "test_lib.py": "import lib\n\ndef test_f():\n    assert lib.f() == 5\n",
        },
        [{"lib.py": "def f(x=LIMIT):\n    return x\n\nLIMIT = 5\n"}],
    ),
    "move_import_below_use": Case(
        {
            "lib.py": "import os\n\ndef f(x=os.sep):\n    return x\n",
            "test_lib.py": "import lib\n\ndef test_f():\n    assert lib.f()\n",
        },
        [{"lib.py": "def f(x=os.sep):\n    return x\n\nimport os\n"}],
    ),
    "swap_same_name": Case(
        {
            "lib.py": "def f(x=1):\n    return x\n\ndef f(x=2):\n    return x\n",
            "test_lib.py": "import lib\n\ndef test_f():\n    assert lib.f() == 2\n",
        },
        [{"lib.py": "def f(x=2):\n    return x\n\ndef f(x=1):\n    return x\n"}],
    ),
    "default_div_zero": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def fresh(x=1/0):\n"
                "    return x\n"
            }
        ],
    ),
    "default_unhashable": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "def fresh(x={[]: 1}):\n"
                "    return x\n"
            }
        ],
    ),
    "const_unhashable": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "TABLE = {[1]: 2}\n"
            }
        ],
    ),
    "class_kwargs": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "class K(int, flag=True):\n"
                "    pass\n"
            }
        ],
    ),
    "class_slots_clash": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "class K(int):\n"
                "    __slots__ = ('a',)\n"
                "    a = 1\n"
            }
        ],
    ),
    "nested_class_bool": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "class Outer:\n"
                "    class Inner(bool):\n"
                "        '''x'''\n"
            }
        ],
    ),
    "del_then_default": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n"
            "\n"
            "if LIMIT:\n"
            "    del os\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "if LIMIT:\n"
                "    del os\n"
                "\n"
                "def fresh(x=os):\n"
                "    return x\n"
            }
        ],
    ),
    "users_dynamic_base": Case(
        {
            "test_base.py": "class Base:\n"
            "    '''Shared checks.'''\n"
            "    def check(self):\n"
            "        return 1\n"
            "\n"
            "def test_base():\n"
            "    assert Base().check() == 1\n",
            "test_other.py": "import importlib\n"
            "base = importlib.import_module('test_base')\n"
            "\n"
            "class TestMore(base.Base):\n"
            "    def test_more(self):\n"
            "        assert True\n",
        },
        [
            {
                "test_base.py": "class Base:\n"
                "    '''Shared checks.'''\n"
                "    def check(self):\n"
                "        return 1\n"
                "    def test_extra(self):\n"
                "        assert False\n"
                "\n"
                "def test_base():\n"
                "    assert Base().check() == 1\n"
            }
        ],
    ),
    "users_static_base": Case(
        {
            "test_base.py": "class Base:\n"
            "    '''Shared checks.'''\n"
            "    def check(self):\n"
            "        return 1\n"
            "\n"
            "def test_base():\n"
            "    assert Base().check() == 1\n",
            "test_other.py": "from test_base import Base\n"
            "\n"
            "class TestMore(Base):\n"
            "    def test_more(self):\n"
            "        assert True\n",
        },
        [
            {
                "test_base.py": "class Base:\n"
                "    '''Shared checks.'''\n"
                "    def check(self):\n"
                "        return 1\n"
                "    def test_extra(self):\n"
                "        assert False\n"
                "\n"
                "def test_base():\n"
                "    assert Base().check() == 1\n"
            }
        ],
    ),
    "project_optional_backend": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "backend.py": "import fcntl\n\ndef lock():\n    return 1\n",
            "compat.py": "try:\n"
            "    import backend\n"
            "except ImportError:\n"
            "    backend = None\n"
            "\n"
            "def have():\n"
            "    return backend is not None\n",
            "test_c.py": "import compat\n\ndef test_have():\n    assert compat.have() is False\n",
        },
        [
            {
                "lib.py": "import os\n"
                "import backend as _be\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "b_class_mro": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
                "\n"
                "class ValidationError(Exception, ValueError):\n"
                "    '''bad input'''\n"
            }
        ],
    ),
    "future_first_dataclass": Case(
        {
            "lib.py": "import dataclasses\n"
            "\n"
            "@dataclasses.dataclass\n"
            "class P:\n"
            "    x: int = 0\n"
            "\n"
            "def kinds():\n"
            "    return [f.type for f in dataclasses.fields(P)]\n",
            "test_lib.py": "import lib\n\ndef test_kinds():\n    assert lib.kinds() == [int]\n",
        },
        [
            {
                "lib.py": "from __future__ import annotations\n"
                "import dataclasses\n"
                "\n"
                "@dataclasses.dataclass\n"
                "class P:\n"
                "    x: int = 0\n"
                "\n"
                "def kinds():\n"
                "    return [f.type for f in dataclasses.fields(P)]\n"
            }
        ],
    ),
    "reexport_star_pkg": Case(
        {
            "pkg/__init__.py": "from .consts import LIMIT\nfrom .core import limit\n",
            "pkg/consts.py": "LIMIT = 5\n",
            "pkg/core.py": "from .consts import LIMIT\n\ndef limit():\n    return LIMIT\n",
            "test_pkg.py": "from pkg import *\n\ndef test_lim():\n    assert LIMIT == 5\n",
        },
        [{"pkg/consts.py": "LIMIT = 6\n"}],
    ),
    "ns_import_tail": Case(
        {
            "ns/mod.py": "def m():\n    return 1\n",
            "ns/core.py": "def run():\n    return 2\n",
            "test_ns.py": "from ns.core import run\n"
            "from ns.mod import m\n"
            "\n"
            "def test_run():\n"
            "    assert run() == 2\n"
            "\n"
            "def test_m():\n"
            "    assert m() == 1\n",
        },
        [{"ns/core.py": "import mod as _m\n\ndef run():\n    return 2\n"}],
    ),
    "users_spellings": Case(
        {
            "tests/__init__.py": "",
            "tests/test_base.py": "def helper(x=1):\n"
            "    return x\n"
            "\n"
            "def test_base():\n"
            "    assert helper(1) == 1\n",
            "tests/test_o1.py": "from . import test_base\n"
            "\n"
            "def test_o1():\n"
            "    assert test_base.helper() == 1\n",
            "tests/test_o2.py": "from .test_base import helper as hp\n"
            "\n"
            "def test_o2():\n"
            "    assert hp() == 1\n",
            "tests/test_o3.py": "import tests.test_base as tb\n"
            "\n"
            "def test_o3():\n"
            "    assert tb.helper() == 1\n",
            "tests/test_o4.py": "from .test_o2 import hp\n"
            "\n"
            "def test_o4():\n"
            "    import inspect\n"
            "    assert inspect.signature(hp).parameters['x'].default == 1\n",
        },
        [
            {
                "tests/test_base.py": "def helper(x=2):\n"
                "    return x\n"
                "\n"
                "def test_base():\n"
                "    assert helper(1) == 1\n"
            }
        ],
    ),
    "reexport_getattr": Case(
        {
            "pkg/__init__.py": "from .consts import LIMIT\n__all__ = ['LIMIT']\n",
            "pkg/consts.py": "LIMIT = 5\n",
            "test_pkg.py": "import pkg\n"
            "\n"
            "def test_api():\n"
            "    assert [getattr(pkg, n) for n in pkg.__all__] == [5]\n",
        },
        [{"pkg/consts.py": "LIMIT = 6\n"}],
    ),
    "imp_dotted": Case(
        {
            "pkg/__init__.py": "",
            "pkg/sub/__init__.py": "",
            "pkg/sub/deep.py": "def d():\n    return 1\n",
            "pkg/core.py": "def run():\n    return 2\n",
            "test_pkg.py": "from pkg.core import run\n"
            "from pkg.sub.deep import d\n"
            "\n"
            "def test_run():\n"
            "    assert run() == 2\n"
            "\n"
            "def test_d():\n"
            "    assert d() == 1\n",
        },
        [{"pkg/core.py": "import pkg.sub.deep\n\ndef run():\n    return 2\n"}],
    ),
    "imp_from_as": Case(
        {
            "pkg/__init__.py": "",
            "pkg/sub/__init__.py": "",
            "pkg/sub/deep.py": "def d():\n    return 1\n",
            "pkg/core.py": "def run():\n    return 2\n",
            "test_pkg.py": "from pkg.core import run\n"
            "from pkg.sub.deep import d\n"
            "\n"
            "def test_run():\n"
            "    assert run() == 2\n"
            "\n"
            "def test_d():\n"
            "    assert d() == 1\n",
        },
        [{"pkg/core.py": "from pkg.sub import deep as dp\n\ndef run():\n    return 2\n"}],
    ),
    "imp_rel2": Case(
        {
            "pkg/__init__.py": "",
            "pkg/sub/__init__.py": "",
            "pkg/sub/deep.py": "def d():\n    return 1\n",
            "pkg/core.py": "def run():\n    return 2\n",
            "test_pkg.py": "from pkg.core import run\n"
            "from pkg.sub.deep import d\n"
            "\n"
            "def test_run():\n"
            "    assert run() == 2\n"
            "\n"
            "def test_d():\n"
            "    assert d() == 1\n",
        },
        [{"pkg/sub/deep.py": "from .. import core as _c\n\ndef d():\n    return 1\n"}],
    ),
    "imp_rel_missing_name": Case(
        {
            "pkg/__init__.py": "",
            "pkg/sub/__init__.py": "",
            "pkg/sub/deep.py": "def d():\n    return 1\n",
            "pkg/core.py": "def run():\n    return 2\n",
            "test_pkg.py": "from pkg.core import run\n"
            "from pkg.sub.deep import d\n"
            "\n"
            "def test_run():\n"
            "    assert run() == 2\n"
            "\n"
            "def test_d():\n"
            "    assert d() == 1\n",
        },
        [{"pkg/core.py": "from .sub.deep import nope\n\ndef run():\n    return 2\n"}],
    ),
    "imp_main": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "import __main__\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "imp_fcntl": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "import fcntl\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "imp_test_file": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "import test_pad\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "imp_conftest": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
            "conftest.py": "VALUE = 1\n",
        },
        [
            {
                "lib.py": "import os\n"
                "from conftest import VALUE\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "imp_rebinds": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "from math import floor as a\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "imp_rebinds_stmts": Case(
        {
            "lib.py": "import logging\n"
            "\n"
            "log = logging.getLogger('x')\n"
            "\n"
            "def a():\n"
            "    log.debug('a')\n"
            "    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "import logging\n"
                "\n"
                "log = logging.getLogger('x')\n"
                "from math import log\n"
                "\n"
                "def a():\n"
                "    log.debug('a')\n"
                "    return 1\n"
            }
        ],
    ),
    "future_removed": Case(
        {
            "lib.py": "from __future__ import annotations\n"
            "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
    "body_await_called": Case(
        {
            "lib.py": "import os\n"
            "\n"
            "LIMIT = 5\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def b(extra=0):\n"
            "    return 2 + extra\n"
            "\n"
            "def limit():\n"
            "    return LIMIT\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_b():\n"
            "    assert lib.b() == 2\n"
            "\n"
            "def test_limit():\n"
            "    assert lib.limit() == 5\n",
        },
        [
            {
                "lib.py": "import os\n"
                "\n"
                "LIMIT = 5\n"
                "\n"
                "def a():\n"
                "    return await 1\n"
                "\n"
                "def b(extra=0):\n"
                "    return 2 + extra\n"
                "\n"
                "def limit():\n"
                "    return LIMIT\n"
            }
        ],
    ),
}


#: Stated limits (`_affected`'s "Not seen"): a name read off a frame's globals is not a lookup
#: the recorder sees.
LIMITS = {"f_globals"}


@pytest.mark.parametrize(
    "label",
    [
        pytest.param(label, marks=pytest.mark.xfail(strict=True, reason="a stated limit"))
        if label in LIMITS
        else label
        for label in CASES
    ],
)
def test_no_changed_test_is_left_out(label: str, tmp_path: Path) -> None:
    case = CASES[label]
    root = tmp_path / "proj"
    files: dict[str, Content | None] = {"pytest.ini": "[pytest]\n", "test_pad.py": _pad(14)}
    files.update(case.files)
    for name, content in files.items():
        if content is not None:
            _put(root / name, content)
    first, known = _rustest(root, "--affected", "-n", "1")
    assert "no record of a complete run" in first.stderr, first.stdout + first.stderr
    for number, step in enumerate(case.steps, 1):
        for name, content in step.items():
            if content is None:
                (root / name).unlink()
            else:
                _put(root / name, content)
        second, ran = _rustest(root, "--affected", "-n", "1")
        truth_run, truth = _rustest(root, "-n", "1")
        told = (
            f"step {number}: affected {_affected_line(second)} ran={sorted(ran)} "
            f"exit={second.returncode}; truth exit={truth_run.returncode} {truth}"
        )
        if truth_run.returncode == 2:  # the edit stops a file importing
            assert second.returncode == 2, told
        missed = sorted(
            test
            for test, status in truth.items()
            if test not in ran
            and (
                known.get(test) != status if test in known else status not in ("passed", "skipped")
            )
            or (test not in ran and status in ("failed", "error"))
        )
        assert not missed, f"--affected did not run {missed}\n{told}"
        known.update(ran)
