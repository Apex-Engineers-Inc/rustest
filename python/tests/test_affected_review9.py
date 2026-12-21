"""``--affected``: what a ninth review found, in the recorder and in the selection.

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
_READS = (
    "import functools\n"
    + _HERE
    + "def _read(name):\n"
    + "    with open(os.path.join(HERE, name)) as file:\n"
    + "        return file.read().strip()\n\n\n"
    + "read = functools.lru_cache(maxsize=None)(_read)\n"
)
_CONF = (
    _HERE
    + "_conf = None\n\n\n"
    + "def parse(name):\n"
    + "    with open(os.path.join(HERE, name)) as file:\n"
    + "        return file.read().strip()\n\n\n"
    + "def conf(name=None):\n"
    + "    global _conf\n"
    + "    if name is not None:\n"
    + "        return parse(name)\n"
    + "    if _conf is None:\n"
    + "        _conf = parse('default.txt')\n"
    + "    return _conf\n"
)
_ENSURE = (
    _HERE
    + "PATH = os.path.join(HERE, 'settings.ini')\n\n\n"
    + "def ensure():\n"
    + "    try:\n"
    + "        with open(PATH, 'x') as file:\n"
    + "            file.write('limit=1\\n')\n"
    + "    except FileExistsError:\n"
    + "        pass\n\n\n"
    + "def limit():\n"
    + "    ensure()\n"
    + "    with open(PATH) as file:\n"
    + "        return int(file.read().split('=')[1])\n"
)
_SAFE = (
    "import os\nimport pickle\n\n\n"
    "class Safe(pickle.Unpickler):\n"
    "    def find_class(self, module, name):\n"
    "        return super().find_class(module, name)\n\n\n"
    "def test_a():\n"
    "    with open(os.path.join(os.path.dirname(__file__), 'data.pkl'), 'rb') as file:\n"
    "        assert Safe(file).load().x == 1\n"
)
_THREAD = (
    "import asyncio\n"
    + _HERE
    + "async def ready():\n"
    + "    return await asyncio.to_thread(os.path.exists, os.path.join(HERE, 'flag.txt'))\n"
)
_MAPPED = (
    "import settings\n"
    + _HERE
    + "def limit():\n"
    + "    with open(os.path.join(HERE, 'expr.txt')) as file:\n"
    + "        return list(map(eval, [file.read().strip()]))[0]\n"
)
_RENDER = (
    "import settings\n\n\n"
    "def render():\n"
    '    """cap={cfg.LIMIT}"""\n'
    "    return render.__doc__.format(cfg=settings)\n"
)

#: The recorder: a test whose result changed and that was not run.
_RECORDER: dict[str, tuple[dict[str, Content], dict[str, Content | None]]] = {
    # The cache was first called by `map`, of which no event told: what it read was the
    # first test file's alone.
    "a_cache_under_another_name_filled_through_map": (
        {
            "lib.py": _READS,
            "data.txt": "1\n",
            "test_a.py": "import lib\n\n\ndef test_a():\n    assert list(map(lib.read, ['data.txt']))\n",
            "test_b.py": "import lib\n\n\ndef test_b():\n    assert lib.read('data.txt') == '1'\n",
        },
        {"data.txt": "2\n"},
    ),
    # Only `pickle.Unpickler` itself was taken for what finds a class by its name.
    "an_unpickler_of_the_project_s_own": (
        {
            "mymod.py": "class Thing:\n    x = 1\n",
            "conftest.py": "import mymod\n",
            # (the test's own data, written here: one `mymod.Thing()`)
            "data.pkl": b"cmymod\nThing\n)R.",
            "test_a.py": _SAFE,
        },
        {"mymod.py": "class Thing:\n    x = 2\n"},
    ),
    "an_unpickler_called_as_one": (
        {
            "mymod.py": "class Thing:\n    x = 1\n",
            "conftest.py": "import mymod\n",
            "data.pkl": b"cmymod\nThing\n)R.",
            "test_a.py": _SAFE.replace("Safe(file)", "pickle.Unpickler(file)"),
        },
        {"mymod.py": "class Thing:\n    x = 2\n"},
    ),
    # Handed to a function of Python's that calls it from C, in another thread.
    "a_question_about_a_file_handed_to_a_thread": (
        {
            "lib.py": _THREAD,
            "flag.txt": "",
            "test_a.py": "import asyncio\n\nimport lib\n\n\ndef test_a():\n    assert asyncio.run(lib.ready())\n",
        },
        {"flag.txt": None},
    ),
    # Only `getattr` and its like were seen handed on, not `eval`.
    "text_run_as_code_by_map": (
        {
            "settings.py": "LIMIT = 1\n",
            "expr.txt": "settings.LIMIT\n",
            "lib.py": _MAPPED,
            "test_a.py": "import lib\n\n\ndef test_a():\n    assert lib.limit() == 1\n",
        },
        {"settings.py": "LIMIT = 2\n"},
    ),
    # Opened to be made, the file was taken for the test's own though it was there.
    "a_file_opened_to_make_it_that_was_there": (
        {
            "app.py": _ENSURE,
            "settings.ini": "limit=1\n",
            "test_a.py": "import app\n\n\ndef test_a():\n    assert app.limit() == 1\n",
        },
        {"settings.ini": "limit=2\n"},
    ),
    # The first call set no global; the one that did was no longer watched.
    "a_global_set_by_a_later_call": (
        {
            "lib.py": _CONF,
            "default.txt": "1\n",
            "other.txt": "x\n",
            "test_a.py": "import lib\n\n\ndef test_a():\n    assert lib.conf('other.txt') == 'x'\n",
            "test_b.py": "import lib\n\n\ndef test_b():\n    assert lib.conf() == '1'\n",
            "test_c.py": "import lib\n\n\ndef test_c():\n    assert lib.conf() == '1'\n",
        },
        {"default.txt": "2\n"},
    ),
    # A docstring is no words of the code, unless it is read as a template.
    "a_docstring_read_as_a_template": (
        {
            "settings.py": "LIMIT = 1\n",
            "lib.py": _RENDER,
            "test_a.py": "import lib\n\n\ndef test_a():\n    assert lib.render() == 'cap=1'\n",
        },
        {"settings.py": "LIMIT = 2\n"},
    ),
}

_TAX = "\n\ndef tax(n):\n    return n * 2\n\n\ndef fee(n):\n    return n + 1\n"
_TAXED = {
    "test_a.py": "from models import tax\n\n\ndef test_a():\n    assert tax(1) == 2\n",
    "test_b.py": "from models import fee\n\n\ndef test_b():\n    assert fee(1) == 2\n",
}
_REFUND = "from dataclasses import dataclass\n\n\n@dataclass\nclass Refund:\n    order_id: int\n    amount: float = 0.0\n{more}"
_VERSION = (
    "import functools\n\n\n"
    "@functools.total_ordering\n"
    "class Version:\n"
    "    def __init__(self, n):\n        self.n = n\n\n"
    "    def __eq__(self, other):\n        return self.n == other.n\n"
    "{more}"
)
_LT = "\n    def __lt__(self, other):\n        return self.n < other.n\n"
_POINT = "from typing import NamedTuple\n\n\nclass Point(NamedTuple):\n    x: int = 0\n{more}"
_RATED = "class Rated:\n    __slots__ = ('rate',)\n{more}"
_PLUGINS = (
    "PLUGINS = []\n\n\n"
    "class Plugin:\n"
    "    priority = {priority}\n\n"
    "    def __init_subclass__(cls):\n"
    "        PLUGINS.append(cls)\n"
    "        PLUGINS.sort(key=lambda c: c.priority)\n"
)
_HANDLERS = (
    "HANDLERS = {{}}\n\n\n"
    "def handles(cls):\n    HANDLERS[cls.kind] = cls\n    return cls\n\n\n"
    "class Handler:\n    kind = '{kind}'\n"
)
_EVENTS = (
    "HANDLERS = {}\n\n\n"
    "def on(event):\n"
    "    def deco(fn):\n        HANDLERS[event] = fn.__name__\n        return fn\n\n"
    "    return deco\n"
)
_SERVICE = "from events import on\n\n\nclass Service:\n    EVENT = '{event}'\n\n    @on(EVENT)\n    def handle(self):\n        return 1\n"

#: The selection: an edit the class statement, or what is made of the class, can tell.
_SELECTION: dict[str, tuple[dict[str, Content], dict[str, Content | None]]] = {
    # No test names the class; the file no longer imports.
    "a_dataclass_field_python_refuses": (
        {"models.py": _REFUND.format(more="") + _TAX, **_TAXED},
        {"models.py": _REFUND.format(more="    reason: str\n") + _TAX},
    ),
    "a_dataclass_default_python_refuses": (
        {"models.py": _REFUND.format(more="") + _TAX, **_TAXED},
        {"models.py": _REFUND.format(more="    tags: list = []\n") + _TAX},
    ),
    "a_method_total_ordering_needs_is_gone": (
        {"models.py": _VERSION.format(more=_LT) + _TAX, **_TAXED},
        {"models.py": _VERSION.format(more="") + _TAX},
    ),
    "a_named_tuple_field_python_refuses": (
        {"models.py": _POINT.format(more="") + _TAX, **_TAXED},
        {"models.py": _POINT.format(more="    y: int\n") + _TAX},
    ),
    "a_value_under_a_name_of_the_slots": (
        {"models.py": _RATED.format(more="") + _TAX, **_TAXED},
        {"models.py": _RATED.format(more="    rate = 2\n") + _TAX},
    ),
    # The value is read as a class under it is made, by the base's own hook ...
    "a_value_a_base_s_hook_reads": (
        {
            "registry.py": _PLUGINS.format(priority=0),
            "plugins.py": "from registry import Plugin\n\n\nclass Csv(Plugin):\n    label = 'csv'\n\n\nclass Json(Plugin):\n    label = 'json'\n    priority = 1\n",
            "test_a.py": "import plugins\nfrom registry import PLUGINS\n\n\ndef test_a():\n    assert [p.label for p in PLUGINS] == ['csv', 'json']\n",
        },
        {"registry.py": _PLUGINS.format(priority=5)},
    ),
    # ... or by a decorator of the project's.
    "a_value_a_decorator_reads_of_a_class_under_it": (
        {
            "registry.py": _HANDLERS.format(kind="text"),
            "handlers.py": "from registry import Handler, handles\n\n\n@handles\nclass Csv(Handler):\n    kind = 'csv'\n\n\n@handles\nclass Txt(Handler):\n    pass\n",
            "test_a.py": "import handlers\nfrom registry import HANDLERS\n\n\ndef test_a():\n    assert sorted(HANDLERS) == ['csv', 'text']\n",
        },
        {"registry.py": _HANDLERS.format(kind="plain")},
    ),
    # The class's own body reads it as the class is made.
    "a_value_the_body_of_the_class_reads": (
        {
            "events.py": _EVENTS,
            "service.py": _SERVICE.format(event="created"),
            "test_a.py": "import service\nfrom events import HANDLERS\n\n\ndef test_a():\n    assert HANDLERS == {'created': 'handle'}\n",
        },
        {"service.py": _SERVICE.format(event="made")},
    ),
}

_ITEM = "from dataclasses import dataclass\n\n\n@dataclass(frozen=True)\nclass Item:\n    price: int = {price}\n"
_PLAIN = 'class Item:\n    """{doc}"""\n\n    price = {price}\n'
_NAMES_ITEM = "from models import Item\n\n\ndef test_a():\n    assert Item().price == 1\n"
_LISTED = (
    "import pytest\n\nfrom models import Item\n\n\n"
    "@pytest.mark.parametrize('cls', [Item])\n"
    "def test_a(cls):\n    assert cls.price == 1\n"
)
_APP = (
    "import pytest\n\nimport lib\n\n_current = None\n\n\n"
    "@pytest.fixture\n"
    "def app():\n"
    "    global _current\n"
    "    _current = lib.make()\n"
    "    yield _current\n"
    "    _current = None\n"
)
_LIB = "def make():\n    return {{}}\n\n\ndef f():\n    return {f}\n\n\ndef g():\n    return 1\n"

#: Edits that ran everything, and are one test file's: ``test_a.py``.
_ONE: dict[str, tuple[dict[str, Content], dict[str, Content | None]]] = {
    "a_default_of_a_dataclass_called_with_arguments": (
        {"models.py": _ITEM.format(price=1), "test_a.py": _NAMES_ITEM},
        {"models.py": _ITEM.format(price=2)},
    ),
    "the_docstring_of_a_class": (
        {"models.py": _PLAIN.format(doc="An item.", price=1), "test_a.py": _NAMES_ITEM},
        {"models.py": _PLAIN.format(doc="Something sold.", price=1)},
    ),
    "the_docstring_of_a_module": (
        {
            "models.py": '"""Models."""\n\n\ndef tax(n):\n    return n * 2\n',
            "test_a.py": "import models\n\n\ndef test_a():\n    assert models.__doc__ == 'Models.'\n",
            "test_b.py": "from models import tax\n\n\ndef test_b():\n    assert tax(1) == 2\n",
        },
        {"models.py": '"""What is sold."""\n\n\ndef tax(n):\n    return n * 2\n'},
    ),
    "a_class_a_test_file_lists_as_it_is_imported": (
        {"models.py": _PLAIN.format(doc="An item.", price=1), "test_a.py": _LISTED},
        {"models.py": _PLAIN.format(doc="An item.", price=2)},
    ),
    "a_name_a_test_file_imports_no_longer": (
        {
            "models.py": _TAX,
            "test_a.py": "from models import fee, tax\n\n\ndef test_a():\n    assert tax(1) == 2\n",
            "test_b.py": _TAXED["test_b.py"],
        },
        {"test_a.py": "from models import tax\n\n\ndef test_a():\n    assert tax(1) == 2\n"},
    ),
    # The test ran while the fixture waited at its `yield`: under it, as if it were kept.
    "a_function_called_under_a_fixture_that_sets_a_global": (
        {
            "conftest.py": _APP,
            "lib.py": _LIB.format(f="1"),
            "test_a.py": "import lib\n\n\ndef test_a(app):\n    assert lib.f() == 1\n",
            "test_b.py": "import lib\n\n\ndef test_b(app):\n    assert lib.g() == 1\n",
        },
        {"lib.py": _LIB.format(f="2 - 1")},
    ),
}


@pytest.mark.parametrize("case", [*_RECORDER, *_SELECTION, *_ONE])
def test_no_test_is_left_out(tmp_path: Path, case: str) -> None:
    files, edit = (_RECORDER | _SELECTION | _ONE)[case]
    _oracle(tmp_path, {**_REST, **files}, _edited(edit))


@pytest.mark.parametrize("case", list(_ONE))
def test_an_edit_one_test_file_can_tell_runs_that_file(tmp_path: Path, case: str) -> None:
    files, edit = _ONE[case]
    root = _make(tmp_path / "proj", {"pytest.ini": "[pytest]\n", **_REST, **files})
    _ = _rustest(root, "--affected", "-n", "1")
    quiet, ran = _rustest(root, "--affected", "-n", "1")
    assert not ran, _affected_line(quiet)
    _edited(edit)(root)
    run, ran = _rustest(root, "--affected", "-n", "1")
    assert "running everything" not in run.stderr, _affected_line(run)
    assert {name.partition("::")[0] for name in ran} == {"test_a.py"}, _affected_line(run)
