"""``--affected``: what an eighth review found, in the recorder and in how often everything runs.

The oracle of ``test_affected_holes.py``: record, edit, ``--affected``, then a plain run as
ground truth; every test whose result changed must have been run.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from .test_affected_holes import Content, _affected_line, _make, _oracle, _put, _rustest

_REST = {f"test_{name}.py": "def test_x():\n    assert True\n" for name in "xyz"}

_AB = {
    "test_a.py": "from lib.conf import load\n\n\ndef test_a():\n    assert load()\n",
    "test_b.py": ("from lib.conf import load\n\n\ndef test_b():\n    assert load() == [0, 2, 4]\n"),
}
_CONF = (
    "from lib.util import Memoize\n\n\n"
    "def scale():\n    return {scale}\n\n\n"
    "def _load():\n    return [i * scale() for i in range(3)]\n\n\n"
    "load = Memoize(_load)\n"
)
_CORE = (
    "import functools\n\n"
    "_settings = None\n\n\n"
    "def settings():\n"
    "    global _settings\n"
    "    if _settings is None:\n"
    "        _settings = {{'scale': 2}}\n"
    "    return _settings\n\n\n"
    "def build(s):\n    return [i * s['scale']{more} for i in range(3)]\n\n\n"
    "@functools.lru_cache\n"
    "def table():\n"
    "    s = settings()\n"
    "    return build(s)\n"
)
_LOADER = "def scale():\n    return {scale}\n\n\ndef load():\n    return [i * scale() for i in range(3)]\n"
_CLASS = (
    "import functools\n\n\n"
    "def scale():\n    return {scale}\n\n\n"
    "class Settings:\n"
    "    def __init__(self):\n"
    "        self.table = [i * scale() for i in range(3)]\n\n\n"
    "get_settings = functools.cache(Settings)\n"
)

_CASES: dict[str, tuple[dict[str, Content], dict[str, Content]]] = {
    # A function that fills a `global`, returning inside a cached call, ended that call's hold.
    "a_global_filled_inside_a_cached_call": (
        {
            "lib/__init__.py": "",
            "lib/core.py": _CORE.format(more=""),
            "test_a.py": "from lib.core import settings\n\n\ndef test_a():\n    assert settings()['scale'] == 2\n",
            "test_b.py": "from lib.core import table\n\n\ndef test_b():\n    assert table()\n",
            "test_c.py": "from lib.core import table\n\n\ndef test_c():\n    assert table() == [0, 2, 4]\n",
        },
        {"lib/core.py": _CORE.format(more=" + 1")},
    ),
    "a_cache_put_around_a_function_in_another_module": (
        {
            "lib/__init__.py": "import functools\n\nfrom lib import loader\n\nload = functools.lru_cache(loader.load)\n",
            "lib/loader.py": _LOADER.format(scale=2),
            "test_a.py": "from lib import load\n\n\ndef test_a():\n    assert load()\n",
            "test_b.py": "from lib import load\n\n\ndef test_b():\n    assert load() == [0, 2, 4]\n",
        },
        {"lib/loader.py": _LOADER.format(scale=3)},
    ),
    "a_cache_around_a_class": (
        {
            "lib/__init__.py": "",
            "lib/conf.py": _CLASS.format(scale=2),
            "test_a.py": "from lib.conf import get_settings\n\n\ndef test_a():\n    assert get_settings().table\n",
            "test_b.py": (
                "from lib.conf import get_settings\n\n\n"
                "def test_b():\n    assert get_settings().table == [0, 2, 4]\n"
            ),
        },
        {"lib/conf.py": _CLASS.format(scale=3)},
    ),
    "an_object_of_a_class_named_like_a_cache_under_another_name": (
        {
            "lib/__init__.py": "",
            "lib/util.py": (
                "class Memoize:\n"
                "    def __init__(self, fn):\n"
                "        self.fn = fn\n"
                "        self.results = {}\n\n"
                "    def __call__(self, *args):\n"
                "        if args not in self.results:\n"
                "            self.results[args] = self.fn(*args)\n"
                "        return self.results[args]\n"
            ),
            "lib/conf.py": _CONF.format(scale=2),
            **_AB,
        },
        {"lib/conf.py": _CONF.format(scale=3)},
    ),
}

#: The recorder asked every global of a module what it was (`isinstance`), which an object
#: that answers for another (`__class__` as a property) takes for its first use.
_LAZY: dict[str, Content] = {
    "lib/__init__.py": "",
    "lib/conf.py": (
        "import os\n\n\n"
        "class LazySettings:\n"
        "    _wrapped = None\n\n"
        "    def _setup(self):\n"
        "        self._wrapped = {'mode': os.environ.get('APP_MODE', 'default')}\n\n"
        "    @property\n"
        "    def __class__(self):\n"
        "        if self._wrapped is None:\n"
        "            self._setup()\n"
        "        return dict\n\n"
        "    def __getitem__(self, key):\n"
        "        if self._wrapped is None:\n"
        "            self._setup()\n"
        "        return self._wrapped[key]\n\n\n"
        "settings = LazySettings()\n\n\n"
        "def mode():\n    return settings['mode']\n\n\n"
        "def _version():\n    return '1'\n\n\n"
        "VERSION = _version()\n"
    ),
    "test_a.py": (
        "import os\n\nfrom lib.conf import mode\n\n\n"
        "def test_a():\n"
        "    os.environ['APP_MODE'] = 'test'\n"
        "    assert mode() == 'test'\n"
    ),
}

#: `importlib.metadata` makes an `attrgetter("...")` as it is imported: no lookup anywhere.
_GETTER: dict[str, Content] = {
    "lib/__init__.py": "",
    "lib/m.py": "def f():\n    return 1\n",
    "test_m.py": "from lib.m import f\n\n\ndef test_m():\n    assert f() == 1\n",
    "test_meta.py": "import importlib.metadata\n\n\ndef test_meta():\n    assert importlib.metadata\n",
}
_GETTER_EDIT: dict[str, Content] = {
    "lib/m.py": "def f():\n    return 1\n\n\ndef g():\n    return 2\n"
}


@pytest.mark.parametrize("case", list(_CASES))
def test_no_test_under_a_cache_is_left_out(tmp_path: Path, case: str) -> None:
    files, edit = _CASES[case]
    _oracle(tmp_path, {**_REST, **files}, edit)


def test_the_recorder_asks_no_object_what_it_is(tmp_path: Path) -> None:
    root = _make(tmp_path / "proj", {"pytest.ini": "[pytest]\n", **_REST, **_LAZY})
    run, ran = _rustest(root, "--affected", "-n", "1")
    assert set(ran.values()) == {"passed"}, run.stdout + run.stderr


def test_a_getter_of_a_name_written_there_is_a_lookup_of_that_name(tmp_path: Path) -> None:
    root = _make(tmp_path / "proj", {"pytest.ini": "[pytest]\n", **_REST, **_GETTER})
    _ = _rustest(root, "--affected", "-n", "1")
    for name, content in _GETTER_EDIT.items():
        _put(root / name, content)
    run, _ran = _rustest(root, "--affected", "-n", "1")
    assert "running everything" not in run.stderr, _affected_line(run)


_VALIDATE = (
    "import os\n\n"
    "RULES = {\n"
    '    "required": lambda v: bool(v),\n'
    '    "file": os.path.isfile,\n'
    "}\n\n\n"
    "def check(rule, value):\n    return RULES[rule](value)\n"
)
_OPS = (
    "OPS = {\n"
    '    "item": lambda obj, key, default: obj.get(key, default),\n'
    '    "attr": getattr,\n'
    "}\n\n\n"
    "def lookup(how, obj, key, default=None):\n    return OPS[how](obj, key, default)\n"
)
_LOGGED = (
    "import os\n\n\n"
    "def logged(fn):\n"
    "    def wrapper(*args):\n        return fn(*args)\n\n"
    "    return wrapper\n\n\n"
    "nonempty = logged(bool)\n"
    "is_file = logged(os.path.isfile)\n"
)
_MEMO = (
    "def memoize(fn):\n"
    "    store = {}\n\n"
    "    def wrapper(*a):\n"
    "        if a not in store:\n"
    "            store[a] = fn(*a)\n"
    "        return store[a]\n\n"
    "    return wrapper\n"
)
_SETTINGS = "from lib.memo import memoize\n\n\n@memoize\ndef settings():\n    return _load()\n\n\ndef _load():\n    return {{'mode': '{mode}'}}\n"
_USES = (
    "from lib.conf import settings\n\n\ndef test_{n}():\n    assert settings()['mode'] == 'fast'\n"
)
_DECO = (
    "import functools\n\n\n"
    "def log_calls(fn):\n"
    "    @functools.wraps(fn)\n"
    "    def wrapper(*args):\n        return fn(*args)\n\n"
    "    return wrapper\n"
)
_API = "from lib.deco import log_calls\n\n\n@log_calls\ndef fetch():\n    return {value}\n"
_FETCH = "from lib.api import fetch\n\n\ndef test_a():\n    assert fetch() == 1\n"
_PARAMS = (
    "import pytest\n\n"
    "CASES = {cases}\n\n\n"
    '@pytest.mark.parametrize("n", CASES)\n'
    "def test_n(n):\n    assert n\n"
)

_LATER: dict[str, tuple[dict[str, Content], dict[str, Content | None], str]] = {
    # The place that calls the table's entry saw a lambda first, and was not asked again.
    "a_file_asked_about_out_of_a_table_after_a_lambda": (
        {
            "lib/__init__.py": "",
            "lib/validate.py": _VALIDATE,
            "data/input.csv": "a,b\n",
            "test_a.py": (
                "from lib.validate import check\n\n\n"
                "def test_required():\n    assert check('required', 'x')\n\n\n"
                "def test_file():\n    assert check('file', 'data/input.csv')\n"
            ),
        },
        {"data/input.csv": None},
        "",
    ),
    "a_name_looked_up_out_of_a_table_after_a_lambda": (
        {
            "lib/__init__.py": "",
            "lib/ops.py": _OPS,
            "lib/handlers.py": "def handle_a():\n    return 'a'\n",
            "test_a.py": (
                "from lib import handlers\nfrom lib.ops import lookup\n\n\n"
                "def test_item():\n    assert lookup('item', {'x': 1}, 'x') == 1\n\n\n"
                "def test_attr():\n    kind = 'b'\n"
                "    assert lookup('attr', handlers, f'handle_{kind}') is None\n"
            ),
        },
        {
            "lib/handlers.py": "def handle_a():\n    return 'a'\n\n\ndef handle_b():\n    return 'b'\n"
        },
        "",
    ),
    "a_file_asked_about_under_a_wrapper_that_called_a_class_first": (
        {
            "lib/__init__.py": "",
            "lib/checks.py": _LOGGED,
            "data/input.csv": "a,b\n",
            "test_a.py": (
                "from lib import checks\n\n\n"
                "def test_nonempty():\n    assert checks.nonempty('x')\n\n\n"
                "def test_file():\n    assert checks.is_file('data/input.csv')\n"
            ),
        },
        {"data/input.csv": None},
        "",
    ),
    # `property` in the path to the project hid every cache that says it is one.
    "a_cache_in_a_folder_named_property": (
        {
            "lib/__init__.py": "",
            "lib/memo.py": _MEMO,
            "lib/conf.py": _SETTINGS.format(mode="fast"),
            "test_a.py": _USES.format(n="a"),
            "test_b.py": _USES.format(n="b"),
        },
        {"lib/conf.py": _SETTINGS.format(mode="slow")},
        "property-service",
    ),
    "a_constant_of_a_test_file_that_another_imports": (
        {
            "test_a.py": "EXPECTED = 1\n\n\ndef test_a():\n    assert EXPECTED\n",
            "test_b.py": "from test_a import EXPECTED\n\n\ndef test_b():\n    assert EXPECTED == 1\n",
        },
        {"test_a.py": "EXPECTED = 2\n\n\ndef test_a():\n    assert EXPECTED\n"},
        "",
    ),
    "a_case_added_to_a_list_of_a_test_file_fails": (
        {"test_a.py": _PARAMS.format(cases="[1, 2]")},
        {"test_a.py": _PARAMS.format(cases="[1, 2, 0]")},
        "",
    ),
}

_PARTIAL: dict[str, tuple[dict[str, Content], dict[str, Content | None], str]] = {
    # A path that says `memory` or `cache` made a cache of every decorated function.
    "a_decorated_function_in_a_folder_named_memory": (
        {
            "lib/__init__.py": "",
            "lib/deco.py": _DECO,
            "lib/api.py": _API.format(value="1"),
            "test_a.py": _FETCH,
        },
        {"lib/api.py": _API.format(value="2 - 1")},
        "agent-memory",
    ),
    "a_decorated_function_in_a_folder_named_cache": (
        {
            "lib/__init__.py": "",
            "lib/deco.py": _DECO,
            "lib/api.py": _API.format(value="1"),
            "test_a.py": _FETCH,
        },
        {"lib/api.py": _API.format(value="2 - 1")},
        ".cache",
    ),
    "a_case_added_to_a_list_of_a_test_file": (
        {"test_a.py": _PARAMS.format(cases="[1, 2]")},
        {"test_a.py": _PARAMS.format(cases="[1, 2, 3]")},
        "",
    ),
    "a_constant_of_a_test_file": (
        {"test_a.py": "EXPECTED = 1\n\n\ndef test_a():\n    assert EXPECTED\n"},
        {"test_a.py": "EXPECTED = 2\n\n\ndef test_a():\n    assert EXPECTED\n"},
        "",
    ),
}


def _edited(edit: dict[str, Content | None]) -> Callable[[Path], None]:
    def apply(root: Path) -> None:
        for name, content in edit.items():
            if content is None:
                (root / name).unlink()
            else:
                _put(root / name, content)

    return apply


@pytest.mark.parametrize("case", [*_LATER, *_PARTIAL])
def test_no_test_is_left_out_whatever_was_called_there_first(tmp_path: Path, case: str) -> None:
    files, edit, folder = (_LATER | _PARTIAL)[case]
    _oracle(tmp_path / folder, {**_REST, **files}, _edited(edit))


@pytest.mark.parametrize("case", list(_PARTIAL))
def test_an_edit_that_is_one_test_file_s_runs_no_other(tmp_path: Path, case: str) -> None:
    files, edit, folder = _PARTIAL[case]
    root = _make(tmp_path / folder / "proj", {"pytest.ini": "[pytest]\n", **_REST, **files})
    _ = _rustest(root, "--affected", "-n", "1")
    quiet, ran = _rustest(root, "--affected", "-n", "1")
    assert not ran, _affected_line(quiet)
    _edited(edit)(root)
    run, ran = _rustest(root, "--affected", "-n", "1")
    assert "running everything" not in run.stderr, _affected_line(run)
    assert {name.partition("::")[0] for name in ran} == {"test_a.py"}, _affected_line(run)


_MODELS = (
    "class Account:\n"
    "    rate = {rate}\n\n"
    "    def __init__(self, balance):\n        self.balance = balance\n\n"
    "    def interest(self):\n        return self.balance * self.rate\n\n\n"
    "class Savings(Account):\n    pass\n\n\n"
    "def open_account(balance):\n    return Account(balance)\n"
)
_ITEM = (
    "from dataclasses import dataclass\n\n\n"
    "@dataclass\n"
    "class Item:\n"
    "    name: str\n"
    "{more}"
    "    price: float = {price}\n"
)
_BANK: dict[str, Content] = {
    "lib/__init__.py": "",
    "lib/models.py": _MODELS.format(rate=2),
    # ... by an object the test's own code never names the class of
    "test_a.py": "from lib.models import open_account\n\n\ndef test_a():\n    assert open_account(10).interest() == 20\n",
    # ... by a class under it
    "test_b.py": "from lib.models import Savings\n\n\ndef test_b():\n    assert Savings(10).interest() == 20\n",
    "test_c.py": "from lib import models\n\n\ndef test_c():\n    assert models.Account.rate == 2\n",
    "test_d.py": "from lib.models import Account\n\n\ndef test_d():\n    assert getattr(Account(1), 'rate') == 2\n",
}
_SHOP: dict[str, Content] = {
    "lib/__init__.py": "",
    "lib/shop.py": _ITEM.format(price="1.0", more=""),
    "test_a.py": "from lib.shop import Item\n\n\ndef test_a():\n    assert Item('x').price == 1.0\n",
    "test_b.py": "from lib.shop import Item\n\n\ndef test_b():\n    assert Item('x', 2.0).price == 2.0\n",
}
_REGISTRY = (
    "KINDS = {{}}\n\n\n"
    "class Base:\n"
    "    def __init_subclass__(cls):\n        KINDS[cls.kind] = cls\n\n\n"
    "class Csv(Base):\n    kind = {kind!r}\n"
)
_COLOR = "from enum import Enum\n\n\nclass Color(Enum):\n    RED = 1\n    GREEN = {green}\n"

_USERS: dict[str, tuple[dict[str, Content], dict[str, Content]]] = {
    "a_value_of_a_class": (_BANK, {"lib/models.py": _MODELS.format(rate=3)}),
    "a_default_of_a_dataclass_field": (_SHOP, {"lib/shop.py": _ITEM.format(price="1.5", more="")}),
    "a_field_added_to_a_dataclass": (
        _SHOP,
        {"lib/shop.py": _ITEM.format(price="1.0", more="    size: int\n")},
    ),
}
_CLASSES: dict[str, tuple[dict[str, Content], dict[str, Content]]] = {
    # ... copied out of the class as another file is imported
    "a_value_of_a_class_another_module_took_when_imported": (
        {
            **_BANK,
            "lib/fees.py": "from lib.models import Account\n\nDOUBLE = Account.rate * 2\n",
            "test_e.py": "from lib import fees\n\n\ndef test_e():\n    assert fees.DOUBLE == 4\n",
        },
        {"lib/models.py": _MODELS.format(rate=3)},
    ),
    # ... of an object made once, as its module is imported
    "a_value_of_a_class_of_an_object_made_when_imported": (
        {
            **_BANK,
            "lib/main.py": "from lib.models import Account\n\nMAIN = Account(5)\n",
            "test_e.py": "from lib.main import MAIN\n\n\ndef test_e():\n    assert MAIN.interest() == 10\n",
        },
        {"lib/models.py": _MODELS.format(rate=3)},
    ),
    "a_value_a_base_class_files_its_subclasses_by": (
        {
            "lib/__init__.py": "",
            "lib/formats.py": _REGISTRY.format(kind="csv"),
            "test_a.py": "from lib.formats import KINDS\n\n\ndef test_a():\n    assert 'csv' in KINDS\n",
        },
        {"lib/formats.py": _REGISTRY.format(kind="tsv")},
    ),
    "a_value_of_an_enum": (
        {
            "lib/__init__.py": "",
            "lib/colors.py": _COLOR.format(green=2),
            "lib/paint.py": "from lib.colors import Color\n\n\ndef pick(n):\n    return Color(n).name\n",
            "test_a.py": "from lib.paint import pick\n\n\ndef test_a():\n    assert pick(2) == 'GREEN'\n",
        },
        {"lib/colors.py": _COLOR.format(green=3)},
    ),
    "two_values_of_a_class_change_places": (
        {
            "lib/__init__.py": "",
            "lib/shop.py": _ITEM.format(price="1.0", more="    size: int = 0\n"),
            "test_a.py": "from lib.shop import Item\n\n\ndef test_a():\n    assert Item('x', 3).size == 3\n",
        },
        {
            "lib/shop.py": "from dataclasses import dataclass\n\n\n@dataclass\nclass Item:\n    name: str\n    price: float = 1.0\n    size: int = 0\n"
        },
    ),
}

_PADS = {f"test_p{n}.py": "def test_p():\n    assert True\n" for n in range(5)}


@pytest.mark.parametrize("case", [*_USERS, *_CLASSES])
def test_no_user_of_a_class_is_left_out(tmp_path: Path, case: str) -> None:
    files, edit = (_USERS | _CLASSES)[case]
    _oracle(tmp_path, {**_PADS, **files}, edit)


@pytest.mark.parametrize("case", list(_USERS))
def test_a_value_of_a_class_runs_the_test_files_that_use_the_class(
    tmp_path: Path, case: str
) -> None:
    files, edit = _USERS[case]
    root = _make(tmp_path / "proj", {"pytest.ini": "[pytest]\n", **_PADS, **files})
    _ = _rustest(root, "--affected", "-n", "1")
    for name, content in edit.items():
        _put(root / name, content)
    run, ran = _rustest(root, "--affected", "-n", "1")
    assert "running everything" not in run.stderr, _affected_line(run)
    users = {name for name in files if name.startswith("test_")}
    assert {name.partition("::")[0] for name in ran} == users, _affected_line(run)


def test_a_run_of_some_test_files_gives_the_controller_no_worker_s_name(tmp_path: Path) -> None:
    """A conftest that shares the cores between the workers reads xdist's worker count.  In a
    run of some test files the controller had one too: the hook changed the environment
    there, and the session went to pytest, which ran everything."""
    conftest = (
        "import os\n\n\n"
        "def pytest_configure(config):\n"
        "    if os.environ.get('PYTEST_XDIST_WORKER_COUNT'):\n"
        "        os.environ.setdefault('APP_THREADS', '1')\n\n\n"
        "def pytest_terminal_summary(terminalreporter):\n"
        "    pass\n"
    )
    tests = {f"test_{name}.py": f"def test_{name}():\n    assert True\n" for name in "abcd"}
    root = _make(tmp_path / "proj", {"pytest.ini": "[pytest]\n", "conftest.py": conftest, **tests})
    _ = _rustest(root, "--affected", "-n", "2")
    for name in "ab":
        _put(root / f"test_{name}.py", f"def test_{name}():\n    assert 1 + 1\n")
    run, ran = _rustest(root, "--affected", "-n", "2")
    assert "pytest" not in run.stderr, run.stderr
    assert set(ran) == {"test_a.py::test_a", "test_b.py::test_b"}, _affected_line(run)
