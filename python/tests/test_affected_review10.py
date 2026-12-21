"""``--affected``: what a tenth review found, in the recorder and in the selection; and the
everyday edits it found running everything that one test file, or a few, can tell.

The oracle of ``test_affected_holes.py``: record, edit, ``--affected``, then a plain run as
ground truth; every test whose result changed must have been run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from .test_affected_holes import Content, _affected_line, _make, _oracle, _rustest
from .test_affected_review8 import _edited

_REST = {f"test_{name}.py": "def test_x():\n    assert True\n" for name in "uvwxyz"}
_HERE = "import os\n\nHERE = os.path.dirname(os.path.abspath(__file__))\n\n\n"
_TAX = "def tax(n):\n    return n * 2\n"
_TEST_TAX = "from models import tax\n\n\ndef test_tax():\n    assert tax(1) == 2\n"
_ENGINE = (
    "import os\n\n_engine = None\n\n\n"
    "def connect(url):\n"
    "    return {'url': url, 'pool': 5}\n\n\n"
    "def engine():\n"
    "    global _engine\n"
    "    if _engine is None:\n"
    "        _engine = connect(os.environ['DATABASE_URL'])\n"
    "    return _engine\n"
)
_TOTAL = (
    _HERE
    + "def total(folder):\n"
    + "    with os.scandir(os.path.join(HERE, folder)) as entries:\n"
    + "        return sum(e.stat().st_size for e in entries if e.is_file())\n"
)
_LIMIT = (
    _HERE
    + "PATH = os.path.join(HERE, 'settings.ini')\n\n\n"
    + "def limit():\n"
    + "    try:\n"
    + "        with open(PATH, 'x') as file:\n"
    + "            file.write('limit=1\\n')\n"
    + "    except FileExistsError:\n"
    + "        pass\n"
    + "    with open(PATH) as file:\n"
    + "        return int(file.read().split('=')[1])\n"
)
_DEFAULT = (
    "import functools\n"
    + _HERE
    + "def _read(name):\n"
    + "    with open(os.path.join(HERE, name)) as file:\n"
    + "        return file.read().strip()\n\n\n"
    + "default = functools.lru_cache(functools.partial(_read, 'default.txt'))\n"
)
_SOURCE = (
    "import inspect\n\nimport lib\n\n\n"
    "def test_x():\n"
    "    assert 'return 1' in inspect.getsource(lib.f)\n"
)
_ROWS = (
    _HERE
    + "_rows = None\n\n\n"
    + "def rows():\n"
    + "    global _rows\n"
    + "    if _rows is not None:\n"
    + "        yield from _rows\n"
    + "        return\n"
    + "    loaded = []\n"
    + "    with open(os.path.join(HERE, 'data.txt')) as file:\n"
    + "        for line in file:\n"
    + "            loaded.append(line.strip())\n"
    + "            yield line.strip()\n"
    + "    _rows = loaded\n"
)
_SETTINGS = (
    _HERE
    + "_settings = None\n\n\n"
    + "def _set(value):\n"
    + "    global _settings\n"
    + "    _settings = value\n"
    + "    return value\n\n\n"
    + "def load():\n"
    + "    with open(os.path.join(HERE, 'default.ini')) as file:\n"
    + "        return int(file.read())\n\n\n"
    + "def settings():\n"
    + "    return _settings if _settings is not None else _set(load())\n"
)

#: The recorder: what a test file used without it being recorded.
_RECORDER: dict[str, tuple[dict[str, Content], dict[str, Content | None]]] = {
    # `if _engine is None: _engine = connect(...)`, where the first call in the worker raises
    # on the line that would set it: the call after it is the one that makes the value.
    "a_global_whose_first_call_raises": (
        {
            "lib.py": _ENGINE,
            "conftest.py": "import os\n\nos.environ.setdefault('DATABASE_URL', 'sqlite://')\n",
            "test_a.py": (
                "import pytest\n\nimport lib\n\n\n"
                "def test_a(monkeypatch):\n"
                "    monkeypatch.delenv('DATABASE_URL')\n"
                "    with pytest.raises(KeyError):\n"
                "        lib.engine()\n"
            ),
            "test_b.py": (
                "import lib\n\n\ndef test_b():\n    assert lib.engine()['url'] == 'sqlite://'\n"
            ),
            "test_c.py": "import lib\n\n\ndef test_c():\n    assert lib.engine()['pool'] == 5\n",
        },
        {"lib.py": _ENGINE.replace("'pool': 5", "'pool': 10")},
    ),
    # `entry.stat()` of what `os.scandir` gives: the listing has only the names.
    "a_directory_entry_asked_how_long_its_file_is": (
        {
            "lib.py": _TOTAL,
            "data/a.bin": "1234\n",
            "data/b.bin": "12\n",
            "test_a.py": "import lib\n\n\ndef test_a():\n    assert lib.total('data') == 8\n",
        },
        {"data/a.bin": "123456789\n"},
    ),
    # A settings file written when there is none stays, and is read by every run after.
    "a_file_the_run_made_in_the_project": (
        {
            "lib.py": _LIMIT,
            "test_a.py": "import lib\n\n\ndef test_a():\n    assert lib.limit() == 1\n",
        },
        {"settings.ini": "limit=2\n"},
    ),
    "a_cache_around_a_partial": (
        {
            "lib.py": _DEFAULT,
            "default.txt": "1\n",
            "test_a.py": "import lib\n\n\ndef test_a():\n    assert lib.default() == '1'\n",
            "test_b.py": "import lib\n\n\ndef test_b():\n    assert lib.default() == '1'\n",
        },
        {"default.txt": "2\n"},
    ),
    # `inspect.getsource`: `linecache` reads the file once for the worker.
    "source_read_by_a_second_test_file": (
        {"lib.py": "def f():\n    return 1\n", "test_a.py": _SOURCE, "test_b.py": _SOURCE},
        {"lib.py": "def f():\n    return 2\n"},
    ),
}

#: The selection: an edit whose reach was judged too small.
_SELECTION: dict[str, tuple[dict[str, Content], dict[str, Content | None]]] = {
    # `dataclass` takes a field's default from the class above, as the class is made.
    "a_default_a_dataclass_takes_from_its_base": (
        {
            "base.py": "class Base:\n    x = 5\n",
            "models.py": (
                "from dataclasses import dataclass\n\nfrom base import Base\n\n\n"
                "@dataclass\nclass Sub(Base):\n    y: int = 0\n    x: int\n\n\n" + _TAX
            ),
            "test_a.py": _TEST_TAX,
        },
        {"base.py": "class Base:\n    pass\n"},
    ),
    "a_method_total_ordering_takes_from_its_base": (
        {
            "base.py": (
                "class Base:\n"
                "    def __init__(self, n):\n        self.n = n\n\n"
                "    def __eq__(self, other):\n        return self.n == other.n\n\n"
                "    def __lt__(self, other):\n        return self.n < other.n\n"
            ),
            "models.py": (
                "import functools\n\nfrom base import Base\n\n\n"
                "@functools.total_ordering\nclass Sub(Base):\n    pass\n\n\n" + _TAX
            ),
            "test_a.py": _TEST_TAX,
        },
        {
            "base.py": (
                "class Base:\n"
                "    def __init__(self, n):\n        self.n = n\n\n"
                "    def __eq__(self, other):\n        return self.n == other.n\n"
            )
        },
    ),
    # `email = Field()`: Python hands the class to the field's `__set_name__` as it is made.
    "a_value_a_field_reads_of_its_class": (
        {
            "fields.py": (
                "KEYS = []\n\n\nclass Field:\n"
                "    def __set_name__(self, owner, name):\n"
                "        KEYS.append(owner.PREFIX + name)\n"
            ),
            "models.py": (
                "from fields import Field\n\n\n"
                "class User:\n    PREFIX = 'u_'\n    email = Field()\n\n\n" + _TAX
            ),
            "test_a.py": (
                "import models\nfrom fields import KEYS\n\n\n"
                "def test_a():\n    assert models.tax(1) == 2\n    assert KEYS == ['u_email']\n"
            ),
        },
        {
            "models.py": (
                "from fields import Field\n\n\n"
                "class User:\n    PREFIX = 'user_'\n    email = Field()\n\n\n" + _TAX
            )
        },
    ),
    "a_value_a_field_needs_of_its_class": (
        {
            "fields.py": (
                "KEYS = []\n\n\nclass Field:\n"
                "    def __set_name__(self, owner, name):\n"
                "        KEYS.append(owner.PREFIX + name)\n"
            ),
            "models.py": (
                "from fields import Field\n\n\n"
                "class User:\n    PREFIX = 'u_'\n    email = Field()\n\n\n" + _TAX
            ),
            "test_a.py": _TEST_TAX,
        },
        {
            "models.py": (
                "from fields import Field\n\n\nclass User:\n    email = Field()\n\n\n" + _TAX
            )
        },
    ),
    "a_method_a_named_tuple_keeps_for_itself": (
        {
            "models.py": (
                "from typing import NamedTuple\n\n\n"
                "class Point(NamedTuple):\n    x: int\n    y: int\n\n\n" + _TAX
            ),
            "test_a.py": _TEST_TAX,
        },
        {
            "models.py": (
                "from typing import NamedTuple\n\n\n"
                "class Point(NamedTuple):\n    x: int\n    y: int\n\n"
                "    def _asdict(self):\n        return {}\n\n\n" + _TAX
            )
        },
    ),
}

_MODELS = (
    '"""Models."""\n\nfrom dataclasses import dataclass\n\n\n'
    "@dataclass\nclass Item:\n    name: str\n    price: float = 0.0\n\n\n"
    "class Cart:\n"
    "    def __init__(self):\n        self.items = []\n\n"
    "    def add(self, item):\n        self.items.append(item)\n\n"
    "    def total(self):\n        return sum(i.price for i in self.items)\n"
)
_PRICING = (
    "from app.models import Cart, Item\n\nTAX = 0.1\n\n\n"
    "def with_tax(amount):\n    return amount * (1 + TAX)\n\n\n"
    "def checkout(cart):\n    return round(with_tax(cart.total()), 2)\n"
)
_CART = (
    "import pytest\n\nfrom app.models import Cart, Item\n\n\n"
    "def test_total():\n"
    "    c = Cart()\n    c.add(Item('a', 1.0))\n    assert c.total() == pytest.approx(1.0)\n"
)
#: A small application whose conftest takes its classes by name, as most do.
_APP: dict[str, Content] = {
    "app/__init__.py": "",
    "app/models.py": _MODELS,
    "app/pricing.py": _PRICING,
    "conftest.py": (
        "import pytest\n\nfrom app.models import Cart, Item\n\n\n"
        "@pytest.fixture\ndef cart():\n"
        "    c = Cart()\n    c.add(Item('a', 2.0))\n    return c\n"
    ),
    "test_cart.py": _CART,
    "test_pricing.py": (
        "import pytest\n\nfrom app.pricing import checkout, with_tax\n\n\n"
        "def test_checkout(cart):\n    assert checkout(cart) == pytest.approx(2.2)\n\n\n"
        "def test_with_tax():\n    assert with_tax(0) == 0\n"
    ),
}
_COUNT = "    def count(self):\n        return len(self.items)\n\n"

#: Everyday edits a few test files can tell: the files that must be the ones run.
_FEW: dict[str, tuple[dict[str, Content | None], set[str]]] = {
    "a_method_added_to_a_class_the_conftest_takes_by_name": (
        {"app/models.py": _MODELS.replace("    def total", _COUNT + "    def total")},
        {"test_cart.py", "test_pricing.py"},
    ),
    "a_docstring_given_to_a_class_the_conftest_takes_by_name": (
        {"app/models.py": _MODELS.replace("class Cart:\n", 'class Cart:\n    """A cart."""\n\n')},
        {"test_cart.py", "test_pricing.py"},
    ),
    "a_test_file_that_drops_an_import_others_keep": (
        {
            "test_pricing.py": (
                "from app.pricing import checkout, with_tax\n\n\n"
                "def test_checkout(cart):\n    assert checkout(cart) == 2.2\n\n\n"
                "def test_with_tax():\n    assert with_tax(0) == 0\n"
            )
        },
        {"test_pricing.py"},
    ),
}

#: Stated limits (the guide, `_keeps_it`): kept here so that closing one is noticed.
_LIMITS: dict[str, tuple[dict[str, Content], dict[str, Content | None]]] = {
    "a_generator_that_keeps_what_it_read_after_its_last_yield": (
        {
            "lib.py": _ROWS,
            "data.txt": "1\n2\n",
            "test_a.py": "import lib\n\n\ndef test_a():\n    assert list(lib.rows()) == ['1', '2']\n",
            "test_b.py": "import lib\n\n\ndef test_b():\n    assert list(lib.rows()) == ['1', '2']\n",
        },
        {"data.txt": "1\n3\n"},
    ),
    "a_global_set_by_another_function_than_the_one_that_made_the_value": (
        {
            "lib.py": _SETTINGS,
            "default.ini": "1\n",
            "test_a.py": "import lib\n\n\ndef test_a():\n    assert lib.settings() == 1\n",
            "test_b.py": "import lib\n\n\ndef test_b():\n    assert lib.settings() == 1\n",
        },
        {"default.ini": "2\n"},
    ),
    "the_docstring_of_a_module_read_by_inspect": (
        {
            "models.py": '"""Models."""\n\n\n' + _TAX,
            "test_a.py": (
                "import inspect\n\nimport models\n\n\n"
                "def test_a():\n    assert inspect.getdoc(models) == 'Models.'\n"
            ),
        },
        {"models.py": '"""What is sold."""\n\n\n' + _TAX},
    ),
}


@pytest.mark.parametrize(
    "case",
    [
        *_RECORDER,
        *_SELECTION,
        *(pytest.param(case, marks=pytest.mark.xfail(strict=True)) for case in _LIMITS),
    ],
)
def test_no_test_is_left_out(tmp_path: Path, case: str) -> None:
    files, edit = (_RECORDER | _SELECTION | _LIMITS)[case]
    _oracle(tmp_path, {**_REST, **files}, _edited(edit))


@pytest.mark.parametrize("case", list(_FEW))
def test_an_everyday_edit_runs_the_test_files_that_can_tell(tmp_path: Path, case: str) -> None:
    edit, wanted = _FEW[case]
    _oracle(tmp_path / "oracle", {**_REST, **_APP}, _edited(edit))
    root = _make(tmp_path / "proj", {"pytest.ini": "[pytest]\n", **_REST, **_APP})
    _ = _rustest(root, "--affected", "-n", "1")
    quiet, ran = _rustest(root, "--affected", "-n", "1")
    assert not ran, _affected_line(quiet)
    _edited(edit)(root)
    run, ran = _rustest(root, "--affected", "-n", "1")
    assert "running everything" not in run.stderr, _affected_line(run)
    assert {name.partition("::")[0] for name in ran} == wanted, _affected_line(run)


def test_a_function_that_sets_a_flag_at_every_call_keeps_nothing(tmp_path: Path) -> None:
    """`global VERBOSE` in a command line's `main`: what it calls is not every test's."""
    files: dict[str, Content] = {
        "cli.py": (
            "import app\n\nVERBOSE = False\n\n\n"
            "def main(argv):\n"
            "    global VERBOSE\n"
            "    VERBOSE = '-v' in argv\n"
            "    return app.total(len(argv))\n"
        ),
        "app.py": "def double(n):\n    return n * 2\n\n\ndef total(n):\n    return double(n) + 1\n",
        "test_a.py": "import cli\n\n\ndef test_a():\n    assert cli.main(['x']) == 3\n",
        "test_b.py": "import cli\n\n\ndef test_b():\n    assert cli.main(['x', 'y']) == 5\n",
    }
    root = _make(tmp_path / "proj", {"pytest.ini": "[pytest]\n", **_REST, **files})
    _ = _rustest(root, "--affected", "-n", "1")
    quiet, ran = _rustest(root, "--affected", "-n", "1")
    assert not ran, _affected_line(quiet)
    _edited({"app.py": str(files["app.py"]).replace("n * 2", "n + n")})(root)
    run, ran = _rustest(root, "--affected", "-n", "1")
    assert "running everything" not in run.stderr, _affected_line(run)
    assert {name.partition("::")[0] for name in ran} == {"test_a.py", "test_b.py"}
