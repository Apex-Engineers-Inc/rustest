"""``--affected`` review cases, round six: imports that are not sure to work or that start a module
early, annotations a decorator reads, text run as code, and line numbers.

Each case records, then applies one or more edits; after every edit ``--affected`` runs and a
plain run gives the ground truth.  Only the oracle is asserted: a test whose result differs from
the last known one (or that fails) must have been run, and a plain run that exits 2 (collection
error) must make ``--affected`` exit 2 too.  Running more than needed is never a failure.

Cases using ``lazy import`` need Python 3.15.  ``dotted_asyncio_unix`` fails to import on Windows
only; the plain run is the truth either way.
"""

from __future__ import annotations

import py_compile
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

from .test_affected_holes import Content, _affected_line, _put, _rustest
from .test_affected_holes2 import _pad


class Case(NamedTuple):
    files: dict[str, Content | None]  # None: leave the default file out
    steps: list[dict[str, Content | None]]  # each: path -> new content, None deletes it
    args: tuple[str, ...] = ("-n", "1")
    sourceless: str = ""  # module name: compile ``<name>.py`` to ``<name>.pyc``, drop the source


CASES: dict[str, Case] = {
    "dotted_unloaded_raise": Case(
        {
            "pkg/__init__.py": "def thing():\n    return 1\n",
            "pkg/extras.py": "raise RuntimeError('boom')\n",
            "lib.py": "from pkg import thing\n\ndef a():\n    return thing()\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "from pkg import thing\n"
                "import pkg.extras\n"
                "\n"
                "def a():\n"
                "    return thing()\n",
            }
        ],
    ),
    "dotted_unloaded_env": Case(
        {
            "pkg/__init__.py": "def thing():\n    return 1\n",
            "pkg/extras.py": "import os\nos.environ['MODE'] = 'x'\n",
            "lib.py": "from pkg import thing\n\ndef a():\n    return thing()\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
            "test_env.py": "import os\n"
            "\n"
            "def test_mode():\n"
            "    assert os.environ.get('MODE') is None\n",
        },
        [
            {
                "lib.py": "from pkg import thing\n"
                "import pkg.extras\n"
                "\n"
                "def a():\n"
                "    return thing()\n",
            }
        ],
    ),
    "dotted_project_typo": Case(
        {
            "pkg/__init__.py": "def thing():\n    return 1\n",
            "pkg/extras.py": "raise RuntimeError('boom')\n",
            "lib.py": "from pkg import thing\n\ndef a():\n    return thing()\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
            "test_other.py": "def test_o():\n    assert True\n",
        },
        [
            {
                "lib.py": "from pkg import thing\n"
                "import pkg.nope\n"
                "\n"
                "def a():\n"
                "    return thing()\n",
            }
        ],
    ),
    "dotted_stdlib_nope": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "import os\nimport json.nope\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "dotted_xml_nope": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "import os\nimport xml.nope\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "dotted_asyncio_unix": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "import os\nimport asyncio.unix_events\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "n2_dotted_unloaded": Case(
        {
            "pkg/__init__.py": "def thing():\n    return 1\n",
            "pkg/extras.py": "raise RuntimeError('boom')\n",
            "lib.py": "from pkg import thing\n\ndef a():\n    return thing()\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "from pkg import thing\n"
                "import pkg.extras\n"
                "\n"
                "def a():\n"
                "    return thing()\n",
            }
        ],
        args=("-n", "2"),
    ),
    "seq_dotted_absorbed": Case(
        {
            "pkg/__init__.py": "def thing():\n    return 1\n",
            "pkg/extras.py": "raise RuntimeError('boom')\n",
            "lib.py": "from pkg import thing\n\ndef a():\n    return thing()\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
            "test_other.py": "def test_o():\n    assert True\n",
        },
        [
            {
                "lib.py": "from pkg import thing\n"
                "import pkg.extras\n"
                "\n"
                "def a():\n"
                "    return thing()\n",
            },
            {
                "test_other.py": "def test_o():\n    assert 1\n",
            },
            {},
        ],
    ),
    "reach_dotted_core": Case(
        {
            "app.py": "def first():\n"
            "    return 1\n"
            "\n"
            "import pkg.sub\n"
            "\n"
            "def later():\n"
            "    return 2\n",
            "pkg/__init__.py": "from . import core\n",
            "pkg/core.py": "from app import first\n\ndef run():\n    return first()\n",
            "pkg/sub.py": "X = 1\n",
            "test_app.py": "import app\n\ndef test_first():\n    assert app.first() == 1\n",
        },
        [
            {
                "pkg/core.py": "from app import first, later\n\ndef run():\n    return first()\n",
            }
        ],
    ),
    "reach_fromdotted_core": Case(
        {
            "app.py": "def first():\n"
            "    return 1\n"
            "\n"
            "from pkg.sub import X\n"
            "\n"
            "def later():\n"
            "    return 2\n",
            "pkg/__init__.py": "from . import core\n",
            "pkg/core.py": "from app import first\n\ndef run():\n    return first()\n",
            "pkg/sub.py": "X = 1\n",
            "test_app.py": "import app\n\ndef test_first():\n    assert app.first() == 1\n",
        },
        [
            {
                "pkg/core.py": "from app import first, later\n\ndef run():\n    return first()\n",
            }
        ],
    ),
    "n2_reach_fromdotted": Case(
        {
            "app.py": "def first():\n"
            "    return 1\n"
            "\n"
            "from pkg.sub import X\n"
            "\n"
            "def later():\n"
            "    return 2\n",
            "pkg/__init__.py": "from . import core\n",
            "pkg/core.py": "from app import first\n\ndef run():\n    return first()\n",
            "pkg/sub.py": "X = 1\n",
            "test_app.py": "import app\n\ndef test_first():\n    assert app.first() == 1\n",
        },
        [
            {
                "pkg/core.py": "from app import first, later\n\ndef run():\n    return first()\n",
            }
        ],
        args=("-n", "2"),
    ),
    "reach_deep_same_pkg": Case(
        {
            "pkg/__init__.py": "",
            "pkg/a.py": "BASE = 1\n\nfrom pkg.sub.deep import f\n\ndef later():\n    return 2\n",
            "pkg/sub/__init__.py": "from . import core\n",
            "pkg/sub/core.py": "from pkg.a import BASE\n\ndef run():\n    return BASE\n",
            "pkg/sub/deep.py": "def f():\n    return 1\n",
            "test_app.py": "import pkg.a\n\ndef test_first():\n    assert pkg.a.f() == 1\n",
        },
        [
            {
                "pkg/sub/core.py": "from pkg.a import BASE, later\n\ndef run():\n    return BASE\n",
            }
        ],
    ),
    "src_reach_relative": Case(
        {
            "pytest.ini": "[pytest]\npythonpath = src\n",
            "src/pkg/__init__.py": "",
            "src/pkg/a.py": "BASE = 1\n\nfrom .sub.deep import f\n\ndef later():\n    return 2\n",
            "src/pkg/sub/__init__.py": "from . import core\n",
            "src/pkg/sub/core.py": "from ..a import BASE\n\ndef run():\n    return BASE\n",
            "src/pkg/sub/deep.py": "def f():\n    return 1\n",
            "tests/test_app.py": "import pkg.a\n\ndef test_first():\n    assert pkg.a.f() == 1\n",
            "tests/test_pad2.py": "def test_q():\n    assert True\n",
        },
        [
            {
                "src/pkg/sub/core.py": "from ..a import BASE, later\n"
                "\n"
                "def run():\n"
                "    return BASE\n",
            }
        ],
    ),
    "lazy_to_eager": Case(
        {
            "plug.py": "import os\nos.environ['MODE'] = 'x'\n",
            "lib.py": "lazy import plug\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
            "test_env.py": "import os\n"
            "\n"
            "def test_mode():\n"
            "    assert os.environ.get('MODE') is None\n",
        },
        [
            {
                "lib.py": "import plug\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "lazy_to_eager_raise": Case(
        {
            "plug.py": "raise RuntimeError('boom')\n",
            "lib.py": "lazy import plug\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
            "test_env.py": "import os\n"
            "\n"
            "def test_mode():\n"
            "    assert os.environ.get('MODE') is None\n",
        },
        [
            {
                "lib.py": "import plug\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "eager_to_lazy": Case(
        {
            "plug.py": "import os\nos.environ['MODE'] = 'x'\n",
            "lib.py": "import plug\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
            "test_env.py": "import os\n"
            "\n"
            "def test_mode():\n"
            "    assert os.environ.get('MODE') == 'x'\n",
        },
        [
            {
                "lib.py": "lazy import plug\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "lazy_edge_started": Case(
        {
            "plug.py": "import os\nos.environ['MODE'] = 'x'\n",
            "lib.py": "lazy import plug\n"
            "\n"
            "def a():\n"
            "    return 1\n"
            "\n"
            "def use():\n"
            "    return plug.__name__\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_use():\n"
            "    import os\n"
            "    assert os.environ.get('MODE') is None\n"
            "    assert lib.use() == 'plug'\n",
        },
        [
            {
                "lib.py": "lazy import plug\n"
                "import plug as _p\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def use():\n"
                "    return plug.__name__\n",
            }
        ],
    ),
    "testfile_import_across_decorated": Case(
        {
            "registry.py": "ITEMS = []\n\ndef register(name):\n    ITEMS.append(name)\n",
            "plug_b.py": "import registry\n\nregistry.register('b')\n",
            "test_a.py": "import registry\n"
            "\n"
            "@registry.register\n"
            "def _a():\n"
            "    pass\n"
            "\n"
            "import plug_b\n"
            "\n"
            "def test_a():\n"
            "    assert True\n",
            "test_reg.py": "import registry\n"
            "\n"
            "def test_first():\n"
            "    assert registry.ITEMS[0] != 'b'\n",
        },
        [
            {
                "test_a.py": "import registry\n"
                "import plug_b\n"
                "\n"
                "@registry.register\n"
                "def _a():\n"
                "    pass\n"
                "\n"
                "def test_a():\n"
                "    assert True\n",
            }
        ],
    ),
    "testfile_import_across_evaluated": Case(
        {
            "registry.py": "ITEMS = []\n"
            "\n"
            "def register(name):\n"
            "    ITEMS.append(name)\n"
            "    return name\n",
            "plug_b.py": "import registry\n\nregistry.register('b')\n",
            "test_a.py": "import registry\n"
            "\n"
            "def _a(tag=registry.register('t')):\n"
            "    return tag\n"
            "\n"
            "import plug_b\n"
            "\n"
            "def test_a():\n"
            "    assert True\n",
            "test_reg.py": "import registry\n"
            "\n"
            "def test_first():\n"
            "    assert registry.ITEMS[0] == 't'\n",
        },
        [
            {
                "test_a.py": "import registry\n"
                "import plug_b\n"
                "\n"
                "def _a(tag=registry.register('t')):\n"
                "    return tag\n"
                "\n"
                "def test_a():\n"
                "    assert True\n",
            }
        ],
    ),
    "testfile_swap_decorated": Case(
        {
            "registry.py": "ITEMS = []\n\ndef register(name):\n    ITEMS.append(name)\n",
            "test_a.py": "import registry\n"
            "\n"
            "@registry.register\n"
            "def _a():\n"
            "    pass\n"
            "\n"
            "@registry.register\n"
            "def _b():\n"
            "    pass\n"
            "\n"
            "def test_a():\n"
            "    assert True\n",
            "test_reg.py": "import registry\n"
            "\n"
            "def test_first():\n"
            "    assert registry.ITEMS[0].__name__ == '_a'\n",
        },
        [
            {
                "test_a.py": "import registry\n"
                "\n"
                "@registry.register\n"
                "def _b():\n"
                "    pass\n"
                "\n"
                "@registry.register\n"
                "def _a():\n"
                "    pass\n"
                "\n"
                "def test_a():\n"
                "    assert True\n",
            }
        ],
    ),
    "ns_from_testfile": Case(
        {
            "registry.py": "ITEMS = []\n\ndef register(name):\n    ITEMS.append(name)\n",
            "ns/plug_a.py": "import registry\n\nregistry.register('a')\n",
            "ns/plug_b.py": "import registry\n\nregistry.register('b')\n",
            "test_a.py": "import registry\n"
            "from ns import plug_a\n"
            "\n"
            "def test_a():\n"
            "    assert True\n",
            "test_b.py": "from ns import plug_b\n\ndef test_b():\n    assert True\n",
            "test_c.py": "import registry\n"
            "\n"
            "def test_order():\n"
            "    assert registry.ITEMS == ['a', 'b']\n",
        },
        [
            {
                "test_a.py": "import registry\n"
                "from ns import plug_b\n"
                "from ns import plug_a\n"
                "\n"
                "def test_a():\n"
                "    assert True\n",
            }
        ],
    ),
    "ns_from_new_testfile": Case(
        {
            "registry.py": "ITEMS = []\n"
            "\n"
            "def register(name):\n"
            "    ITEMS.append(name)\n"
            "    return name\n",
            "ns/plug_a.py": "import registry\n\nregistry.register('a')\n",
            "ns/plug_b.py": "import registry\n\nregistry.register('b')\n",
            "test_b.py": "from ns import plug_a\n\ndef test_b():\n    assert True\n",
            "test_c.py": "from ns import plug_b\n"
            "import registry\n"
            "\n"
            "def test_order():\n"
            "    assert registry.ITEMS == ['a', 'b']\n",
        },
        [
            {
                "test_a.py": "from ns import plug_b\n\ndef test_a():\n    assert True\n",
            }
        ],
    ),
    "fake_module_alias": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
            "driver.py": "import fakehw\n\ndef d():\n    return 1\n",
            "test_z.py": "import sys\n"
            "import types\n"
            "\n"
            "sys.modules['fakehw'] = types.ModuleType('fakehw')\n"
            "import driver\n"
            "\n"
            "def test_d():\n"
            "    assert driver.d() == 1\n",
        },
        [
            {
                "lib.py": "import os\nimport fakehw as hw\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "blocked_module_alias": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
            "conftest.py": "import sys\n\nsys.modules['colorsys'] = None\n",
        },
        [
            {
                "lib.py": "import os\nimport colorsys as cs\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "gone_testfile_shadow": Case(
        {
            "colorsys.py": "import os\nos.environ['MODE'] = 'x'\n",
            "test_s.py": "import colorsys\n\ndef test_s():\n    assert True\n",
            "test_env.py": "import os\n"
            "\n"
            "def test_mode():\n"
            "    assert os.environ.get('MODE') == 'x'\n",
        },
        [
            {
                "test_s.py": None,
            }
        ],
    ),
    "popped_module_testfile": Case(
        {
            "registry.py": "ITEMS = []\n"
            "\n"
            "def register(name):\n"
            "    ITEMS.append(name)\n"
            "    return name\n",
            "plug_a.py": "import registry\n\nregistry.register('a')\n",
            "plug_b.py": "import registry\n\nregistry.register('b')\n",
            "test_a.py": "import plug_a\n\ndef test_a():\n    assert True\n",
            "test_b.py": "import sys\n"
            "import plug_b\n"
            "import registry\n"
            "\n"
            "def test_order():\n"
            "    assert registry.ITEMS == ['a', 'b']\n"
            "\n"
            "def test_pop():\n"
            "    assert sys.modules.pop('plug_b', None) is not None\n",
        },
        [
            {
                "test_a.py": "import plug_b\nimport plug_a\n\ndef test_a():\n    assert True\n",
            }
        ],
    ),
    "sourceless_project_module": Case(
        {
            "lib.py": "import os\n\ndef a():\n    return 1\n",
            "test_lib.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
            "test_env.py": "import os\n"
            "\n"
            "def test_mode():\n"
            "    assert os.environ.get('MODE') is None\n",
            "test_z.py": "def test_z():\n    import plug\n    assert plug\n",
            "plug.py": "import os\nos.environ['MODE'] = 'x'\n",
        },
        [
            {
                "lib.py": "import os\nimport plug as _p\n\ndef a():\n    return 1\n",
            }
        ],
        sourceless="plug",
    ),
    "cycle_alias_import_module": Case(
        {
            "a.py": "from importlib import import_module as load\n"
            "\n"
            "def x():\n"
            "    return 1\n"
            "\n"
            "load('lib')\n"
            "\n"
            "def y():\n"
            "    return 2\n",
            "lib.py": "from a import x\n\ndef a():\n    return x()\n",
            "test_lib.py": "import a\nimport lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "from a import x, y\n\ndef a():\n    return x()\n",
            }
        ],
    ),
    "above_exempt_two_names": Case(
        {
            "pytest.ini": "[pytest]\npythonpath = pkg\n",
            "pkg/__init__.py": "from tools import T1\n",
            "pkg/tools.py": "T1 = 1\n\nimport pkg\n\ndef t2():\n    return 2\n",
            "test_t.py": "import tools\n\ndef test_t():\n    assert tools.T1 == 1\n",
        },
        [
            {
                "pkg/__init__.py": "from tools import T1, t2\n",
            }
        ],
    ),
    "typecheck_flag_cycle": Case(
        {
            "flags.py": "TYPE_CHECKING = True\n",
            "a.py": "from flags import TYPE_CHECKING\n"
            "\n"
            "def x():\n"
            "    return 1\n"
            "\n"
            "if TYPE_CHECKING:\n"
            "    import lib\n"
            "\n"
            "def y():\n"
            "    return 2\n",
            "lib.py": "from a import x\n\ndef a():\n    return x()\n",
            "test_lib.py": "import a\nimport lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "from a import x, y\n\ndef a():\n    return x()\n",
            }
        ],
    ),
    "decorator_signature_class_gone": Case(
        {
            "app.py": "import inspect\n"
            "\n"
            "ROUTES = {}\n"
            "\n"
            "def route(fn):\n"
            "    ROUTES[fn.__name__[2:]] = (fn, inspect.signature(fn))\n"
            "    return fn\n",
            "handlers.py": "from app import route\n"
            "\n"
            "class Special:\n"
            "    def __init__(self, v):\n"
            "        self.v = v\n"
            "\n"
            "@route\n"
            "def h_items(item: Special):\n"
            "    return 'ok'\n",
            "test_h.py": "import app\n"
            "import handlers\n"
            "\n"
            "def test_none():\n"
            "    assert app.ROUTES is not None\n",
        },
        [
            {
                "handlers.py": "from app import route\n"
                "\n"
                "class Spec:\n"
                "    def __init__(self, v):\n"
                "        self.v = v\n"
                "\n"
                "@route\n"
                "def h_items(item: Special):\n"
                "    return 'ok'\n",
            }
        ],
    ),
    "decorator_signature_attr_gone": Case(
        {
            "app.py": "import inspect\n"
            "\n"
            "ROUTES = {}\n"
            "\n"
            "def route(fn):\n"
            "    ROUTES[fn.__name__[2:]] = (fn, inspect.signature(fn))\n"
            "    return fn\n",
            "handlers.py": "import lib\n"
            "from app import route\n"
            "\n"
            "@route\n"
            "def h_items(item: lib.Special):\n"
            "    return 'ok'\n",
            "lib.py": "class Special:\n    pass\n",
            "test_h.py": "import app\n"
            "import handlers\n"
            "\n"
            "def test_none():\n"
            "    assert app.ROUTES is not None\n",
        },
        [
            {
                "lib.py": "class Spec:\n    pass\n",
            }
        ],
    ),
    "decorator_signature_const": Case(
        {
            "app.py": "import inspect\n"
            "\n"
            "ROUTES = {}\n"
            "\n"
            "def route(fn):\n"
            "    ROUTES[fn.__name__[2:]] = (fn, inspect.signature(fn).parameters['limit'].annotation.__metadata__[0])\n"
            "    return fn\n"
            "\n"
            "def call(name, value):\n"
            "    fn, most = ROUTES[name]\n"
            "    if value > most:\n"
            "        return 'rejected'\n"
            "    return fn(value)\n",
            "handlers.py": "from typing import Annotated\n"
            "from app import route\n"
            "\n"
            "MAX = 10\n"
            "\n"
            "@route\n"
            "def h_items(limit: Annotated[int, MAX]):\n"
            "    return 'ok'\n",
            "test_h.py": "import app\n"
            "import handlers\n"
            "\n"
            "def test_ok():\n"
            "    assert app.call('items', 5) == 'ok'\n"
            "\n"
            "def test_rejected():\n"
            "    assert app.call('items', 50) == 'rejected'\n",
        },
        [
            {
                "handlers.py": "from typing import Annotated\n"
                "from app import route\n"
                "\n"
                "MAX = 100\n"
                "\n"
                "@route\n"
                "def h_items(limit: Annotated[int, MAX]):\n"
                "    return 'ok'\n",
            }
        ],
    ),
    "decorator_hints_const": Case(
        {
            "app.py": "import typing\n"
            "\n"
            "ROUTES = {}\n"
            "\n"
            "def route(fn):\n"
            "    ROUTES[fn.__name__[2:]] = (fn, typing.get_type_hints(fn, include_extras=True))\n"
            "    return fn\n"
            "\n"
            "def call(name, value):\n"
            "    fn, hints = ROUTES[name]\n"
            "    if value > hints['limit'].__metadata__[0]:\n"
            "        return 'rejected'\n"
            "    return fn(value)\n",
            "handlers.py": "from typing import Annotated\n"
            "from app import route\n"
            "\n"
            "MAX = 10\n"
            "\n"
            "@route\n"
            "def h_items(limit: Annotated[int, MAX]):\n"
            "    return 'ok'\n",
            "test_h.py": "import app\n"
            "import handlers\n"
            "\n"
            "def test_ok():\n"
            "    assert app.call('items', 5) == 'ok'\n"
            "\n"
            "def test_rejected():\n"
            "    assert app.call('items', 50) == 'rejected'\n",
        },
        [
            {
                "handlers.py": "from typing import Annotated\n"
                "from app import route\n"
                "\n"
                "MAX = 100\n"
                "\n"
                "@route\n"
                "def h_items(limit: Annotated[int, MAX]):\n"
                "    return 'ok'\n",
            }
        ],
    ),
    "annotation_class_used": Case(
        {
            "lib.py": "class Money:\n    def __init__(self, raw):\n        self.raw = raw\n",
            "handlers.py": "from lib import Money\n"
            "\n"
            "def pay(amount: Money):\n"
            "    return str(amount)\n"
            "\n"
            "def call(func, raw):\n"
            "    kind = func.__annotations__['amount']\n"
            "    return func(kind(raw))\n",
            "test_h.py": "import handlers\n"
            "\n"
            "def test_pay():\n"
            "    assert handlers.call(handlers.pay, 5).startswith('<')\n",
        },
        [
            {
                "lib.py": "class Money:\n"
                "    def __init__(self, raw):\n"
                "        self.raw = raw\n"
                "\n"
                "    def __str__(self):\n"
                "        return str(self.raw)\n",
            }
        ],
    ),
    "annotation_class_level_used": Case(
        {
            "lib.py": "class Money:\n    def __init__(self, raw):\n        self.raw = raw\n",
            "models.py": "from lib import Money\n"
            "\n"
            "class Order:\n"
            "    amount: Money\n"
            "\n"
            "    def __init__(self, **raw):\n"
            "        for name, kind in type(self).__annotations__.items():\n"
            "            self.__dict__[name] = kind(raw[name])\n",
            "test_h.py": "import models\n"
            "\n"
            "def test_order():\n"
            "    assert str(models.Order(amount=5).amount).startswith('<')\n",
        },
        [
            {
                "lib.py": "class Money:\n"
                "    def __init__(self, raw):\n"
                "        self.raw = raw\n"
                "\n"
                "    def __str__(self):\n"
                "        return str(self.raw)\n",
            }
        ],
    ),
    "dataclass_field_type_used": Case(
        {
            "lib.py": "class Money:\n    def __init__(self, raw):\n        self.raw = raw\n",
            "models.py": "from dataclasses import dataclass, fields\n"
            "from lib import Money\n"
            "\n"
            "@dataclass\n"
            "class Order:\n"
            "    amount: Money\n"
            "\n"
            "def load(raw):\n"
            "    return Order(**{f.name: f.type(raw[f.name]) for f in fields(Order)})\n",
            "test_m.py": "import models\n"
            "\n"
            "def test_load():\n"
            "    assert models.load({'amount': 5}) != models.load({'amount': 5})\n",
        },
        [
            {
                "lib.py": "class Money:\n"
                "    def __init__(self, raw):\n"
                "        self.raw = raw\n"
                "\n"
                "    def __eq__(self, other):\n"
                "        return self.raw == other.raw\n",
            }
        ],
    ),
    "annotation_class_init_sig": Case(
        {
            "lib.py": "class Money:\n    def __init__(self, raw):\n        self.raw = raw\n",
            "handlers.py": "from lib import Money\n"
            "\n"
            "def pay(amount: Money):\n"
            "    return amount.raw\n"
            "\n"
            "def call(func, raw):\n"
            "    kind = func.__annotations__['amount']\n"
            "    try:\n"
            "        return func(kind())\n"
            "    except TypeError:\n"
            "        return 'bad'\n",
            "test_h.py": "import handlers\n"
            "\n"
            "def test_pay():\n"
            "    assert handlers.call(handlers.pay, 5) == 'bad'\n",
        },
        [
            {
                "lib.py": "class Money:\n    def __init__(self, raw=0):\n        self.raw = raw\n",
            }
        ],
    ),
    "lazy_keyword_removed": Case(
        {
            "lib.py": "lazy import broken\n\ndef a():\n    return 1\n",
            "broken.py": "raise ImportError('not on this platform')\n",
            "test_l.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "import broken\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "lazy_from_removed": Case(
        {
            "lib.py": "lazy from helper import nope\n\ndef a():\n    return 1\n",
            "helper.py": "def yes():\n    return 1\n",
            "test_l.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "from helper import nope\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "lazy_keyword_added": Case(
        {
            "registry.py": "ITEMS = []\n",
            "plugins.py": "import registry\nregistry.ITEMS.append('p')\n",
            "lib.py": "import plugins\n\ndef a():\n    return 1\n",
            "test_l.py": "import lib\n"
            "import registry\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_items():\n"
            "    assert registry.ITEMS == ['p']\n",
        },
        [
            {
                "lib.py": "lazy import plugins\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "lazy_from_project_added": Case(
        {
            "registry.py": "ITEMS = []\n",
            "plugins.py": "import registry\n"
            "registry.ITEMS.append('p')\n"
            "\n"
            "def name():\n"
            "    return 'p'\n",
            "lib.py": "from plugins import name\n\ndef a():\n    return 1\n",
            "test_l.py": "import lib\n"
            "import registry\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_items():\n"
            "    assert registry.ITEMS == ['p']\n",
        },
        [
            {
                "lib.py": "lazy from plugins import name\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "lazy_name_in_default": Case(
        {
            "lib.py": "lazy import notinstalled_anywhere\n\ndef a():\n    return 1\n",
            "test_l.py": "import lib\n\ndef test_a():\n    assert lib.a() == 1\n",
        },
        [
            {
                "lib.py": "lazy import notinstalled_anywhere\n"
                "\n"
                "def a():\n"
                "    return 1\n"
                "\n"
                "def fresh(dep=notinstalled_anywhere):\n"
                "    return dep\n",
            }
        ],
    ),
    "doctest_testfile_const": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "README.txt": ">>> import lib\n>>> lib.LIMIT\n5\n",
            "test_d.py": "import doctest\n"
            "import lib\n"
            "\n"
            "def test_doc():\n"
            "    assert doctest.testfile('README.txt', module_relative=False).failed == 0\n",
        },
        [
            {
                "lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "doctest_docstring_runner": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "docs.py": 'def explain():\n    """\n    >>> lib.LIMIT\n    5\n    """\n    return 1\n',
            "test_d.py": "import doctest\n"
            "import docs\n"
            "import lib\n"
            "\n"
            "def test_doc():\n"
            "    test = doctest.DocTestParser().get_doctest(docs.explain.__doc__, {'lib': lib}, 'explain', None, 0)\n"
            "    assert doctest.DocTestRunner(verbose=False).run(test).failed == 0\n",
        },
        [
            {
                "lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "eval_datafile_other_module": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "expr.txt": "lib.LIMIT + 1\n",
            "test_e.py": "import lib\n"
            "\n"
            "def test_e():\n"
            "    with open('expr.txt') as f:\n"
            "        assert eval(f.read()) == 6\n",
        },
        [
            {
                "lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "timeit_string_const": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "test_t.py": "import lib\n"
            "\n"
            "def test_t():\n"
            "    scope = {'lib': lib, 'seen': []}\n"
            "    exec(open('snippet.txt').read(), scope)\n"
            "    assert scope['seen'] == [5]\n",
            "snippet.txt": "seen.append(lib.LIMIT)\n",
        },
        [
            {
                "lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "eval_computed_other_module": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "test_l.py": "import lib\n"
            "\n"
            "def test_e():\n"
            "    name = 'limit'\n"
            "    assert eval(f'lib.{name.upper()}') == 5\n",
        },
        [
            {
                "lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "format_datafile_const": Case(
        {
            "lib.py": "LIMIT = 5\n\ndef a():\n    return 1\n",
            "msg.txt": "limit is {cfg.LIMIT}",
            "test_e.py": "import lib\n"
            "\n"
            "def test_e():\n"
            "    with open('msg.txt') as f:\n"
            "        assert f.read().format(cfg=lib) == 'limit is 5'\n",
        },
        [
            {
                "lib.py": "LIMIT = 6\n\ndef a():\n    return 1\n",
            }
        ],
    ),
    "pickle_datafile_eq": Case(
        {
            "lib.py": "class C:\n"
            "    def __init__(self, v):\n"
            "        self.v = v\n"
            "\n"
            "def other():\n"
            "    return 1\n",
            "a.pkl": "ccopy_reg\n"
            "_reconstructor\n"
            "p0\n"
            "(clib\n"
            "C\n"
            "p1\n"
            "c__builtin__\n"
            "object\n"
            "p2\n"
            "Ntp3\n"
            "Rp4\n"
            "(dp5\n"
            "Vv\n"
            "p6\n"
            "I1\n"
            "sb.",
            "test_lib.py": "import pickle\n"
            "import lib\n"
            "\n"
            "def test_o():\n"
            "    assert lib.other() == 1\n"
            "\n"
            "def test_load():\n"
            "    with open('a.pkl', 'rb') as f:\n"
            "        a = pickle.load(f)\n"
            "    with open('a.pkl', 'rb') as f:\n"
            "        b = pickle.load(f)\n"
            "    assert a != b\n",
        },
        [
            {
                "lib.py": "class C:\n"
                "    def __init__(self, v):\n"
                "        self.v = v\n"
                "\n"
                "    def __eq__(self, other):\n"
                "        return self.v == other.v\n"
                "\n"
                "def other():\n"
                "    return 1\n",
            }
        ],
    ),
    "dedent_class_stmt": Case(
        {
            "lib.py": "import threading\n"
            "\n"
            "class A:\n"
            "    def m(self):\n"
            "        return 1\n"
            "    lock = threading.Lock()\n"
            "\n"
            "def other():\n"
            "    return 1\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_o():\n"
            "    assert lib.other() == 1\n"
            "\n"
            "def test_lock():\n"
            "    assert lib.A.lock is not None\n",
        },
        [
            {
                "lib.py": "import threading\n"
                "\n"
                "class A:\n"
                "    def m(self):\n"
                "        return 1\n"
                "lock = threading.Lock()\n"
                "\n"
                "def other():\n"
                "    return 1\n"
                "\n"
                "def fresh():\n"
                "    return 3\n",
            }
        ],
    ),
    "indent_stmt_into_class": Case(
        {
            "lib.py": "import threading\n"
            "\n"
            "class A:\n"
            "    def m(self):\n"
            "        return 1\n"
            "lock = threading.Lock()\n"
            "\n"
            "def other():\n"
            "    return 1\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_o():\n"
            "    assert lib.other() == 1\n"
            "\n"
            "def test_lock():\n"
            "    assert lib.lock is not None\n",
        },
        [
            {
                "lib.py": "import threading\n"
                "\n"
                "class A:\n"
                "    def m(self):\n"
                "        return 1\n"
                "    lock = threading.Lock()\n"
                "\n"
                "def other():\n"
                '    """Now described."""\n'
                "    return 1\n",
            }
        ],
    ),
    "stmt_moves_to_new_class": Case(
        {
            "lib.py": "import collections\n"
            "\n"
            "class A:\n"
            "    def m(self):\n"
            "        return 1\n"
            "    table = collections.OrderedDict()\n"
            "\n"
            "def other():\n"
            "    return 1\n",
            "test_lib.py": "import lib\n"
            "\n"
            "def test_o():\n"
            "    assert lib.other() == 1\n"
            "\n"
            "def test_table():\n"
            "    assert lib.A.table == {}\n",
        },
        [
            {
                "lib.py": "import collections\n"
                "\n"
                "class A:\n"
                "    def m(self):\n"
                "        return 1\n"
                "class B:\n"
                "    table = collections.OrderedDict()\n"
                "\n"
                "def other():\n"
                "    return 1\n",
            }
        ],
    ),
    "co_firstlineno": Case(
        {
            "lib.py": "def a():\n    return 1\n\ndef b():\n    return 2\n",
            "test_l.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_line():\n"
            "    assert lib.b.__code__.co_firstlineno == 4\n",
        },
        [
            {
                "lib.py": "def a():\n"
                '    """One.\n'
                "\n"
                "    More.\n"
                '    """\n'
                "    return 1\n"
                "\n"
                "def b():\n"
                "    return 2\n",
            }
        ],
    ),
    "co_firstlineno_blank": Case(
        {
            "lib.py": "def a():\n    return 1\n\ndef b():\n    return 2\n",
            "test_l.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_line():\n"
            "    assert lib.b.__code__.co_firstlineno == 4\n",
        },
        [
            {
                "lib.py": "\n# a comment\ndef a():\n    return 1\n\ndef b():\n    return 2\n",
            }
        ],
    ),
    "tb_lineno": Case(
        {
            "lib.py": "def a():\n    return 1\n\ndef boom():\n    raise ValueError('x')\n",
            "test_l.py": "import lib\n"
            "\n"
            "def test_a():\n"
            "    assert lib.a() == 1\n"
            "\n"
            "def test_line():\n"
            "    try:\n"
            "        lib.boom()\n"
            "    except ValueError as exc:\n"
            "        tb = exc.__traceback__\n"
            "        while tb.tb_next:\n"
            "            tb = tb.tb_next\n"
            "        assert tb.tb_lineno == 5\n",
        },
        [
            {
                "lib.py": "def a():\n"
                '    """One.\n'
                "\n"
                '    More."""\n'
                "    return 1\n"
                "\n"
                "def boom():\n"
                "    raise ValueError('x')\n",
            }
        ],
    ),
    "default_not_bool_raises": Case(
        {
            "lib.py": "class Flag:\n"
            "    def __bool__(self):\n"
            "        raise ValueError('ambiguous')\n"
            "\n"
            "FLAG = Flag()\n"
            "\n"
            "def other():\n"
            "    return 1\n",
            "test_lib.py": "import lib\n\ndef test_o():\n    assert lib.other() == 1\n",
        },
        [
            {
                "lib.py": "class Flag:\n"
                "    def __bool__(self):\n"
                "        raise ValueError('ambiguous')\n"
                "\n"
                "FLAG = Flag()\n"
                "\n"
                "def other():\n"
                "    return 1\n"
                "\n"
                "def fresh(quiet=not FLAG):\n"
                "    return quiet\n",
            }
        ],
    ),
}


#: A registry another test file reads, filled by the decorators of this one.
LIMITS = {"testfile_swap_decorated"}
_OWN = "stated limit: what a test file's definitions do for another test file as it is imported"


def _texts(case: Case) -> list[Content | None]:
    return [*case.files.values(), *(c for step in case.steps for c in step.values())]


def _needs_lazy(case: Case) -> bool:
    return any(
        isinstance(text, str) and ("lazy import" in text or "lazy from" in text)
        for text in _texts(case)
    )


@pytest.mark.parametrize(
    "label",
    [
        pytest.param(
            label,
            marks=pytest.mark.skipif(
                sys.version_info < (3, 15), reason="lazy imports are new in Python 3.15"
            ),
        )
        if _needs_lazy(case)
        else pytest.param(label, marks=pytest.mark.xfail(strict=True, reason=_OWN))
        if label in LIMITS
        else label
        for label, case in CASES.items()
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
    if case.sourceless:
        source = root / f"{case.sourceless}.py"
        py_compile.compile(str(source), cfile=str(root / f"{case.sourceless}.pyc"), doraise=True)
        source.unlink()
    first, known = _rustest(root, "--affected", *case.args)
    assert "no record of a complete run" in first.stderr, first.stdout + first.stderr
    for number, step in enumerate(case.steps, 1):
        for name, content in step.items():
            if content is None:
                (root / name).unlink()
            else:
                _put(root / name, content)
        second, ran = _rustest(root, "--affected", *case.args)
        truth_run, truth = _rustest(root, *case.args)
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
