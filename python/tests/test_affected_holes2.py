"""``--affected`` regression tests, round two: one per hole the second pair of reviews found.

The same oracle as ``test_affected_holes.py`` (whose helpers this file uses): record with
``rustest --affected``, apply an edit, run ``rustest --affected`` again, then a plain run as
ground truth; every test whose result changed must have been run by the second run.

Documented limits are marked ``xfail``: a line number read off a frame while a module is being
imported, and ``os.path.exists`` where the platform compiles it (no audit event).  Not tested:
which test files share a worker in the default pool, which is the scheduler's choice.
"""

from __future__ import annotations

import contextlib
import io
import marshal
import os
import py_compile
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from rustest import _watch
from rustest._watch import RunSpec

from .test_affected_holes import (
    Content,
    _affected_line,
    _env,
    _History,
    _make,
    _oracle,
    _plain_exit,
    _put,
    _rustest,
)


def _pad(count: int) -> str:
    """Tests that call nothing, so that a selection is not simply "everything"."""
    return "".join(f"def test_p{i}():\n    pass\n\n" for i in range(count))


_PAD = "def test_p1(): pass\ndef test_p2(): pass\ndef test_p3(): pass\n"


def _sqlite_db(value: int) -> bytes:
    """The bytes of a database holding one table ``t`` with one row ``v = value``."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "data.db")
        con = sqlite3.connect(path)
        try:
            _ = con.execute("create table t (v int)")
            _ = con.execute("insert into t values (?)", (value,))
            con.commit()
        finally:
            con.close()
        return Path(path).read_bytes()


def _pyc(value: int) -> bytes:
    """A sourceless ``cmod.pyc`` for this interpreter: ``def f(): return value``."""
    with tempfile.TemporaryDirectory() as tmp:
        source, compiled = os.path.join(tmp, "cmod_src.txt"), os.path.join(tmp, "cmod.pyc")
        Path(source).write_text(f"def f():\n    return {value}\n", encoding="utf-8")
        _ = py_compile.compile(source, cfile=compiled, dfile="cmod.py", doraise=True)
        return Path(compiled).read_bytes()


def _apply(edit: dict[str, Content | None]) -> Callable[[Path], None]:
    """An edit: write each file, or delete it where the content is ``None``."""

    def go(root: Path) -> None:
        for name, content in edit.items():
            if content is None:
                (root / name).unlink()
            else:
                _put(root / name, content)

    return go


def _missed(
    before: dict[str, str | None], ran: dict[str, str | None], truth: dict[str, str | None]
) -> list[str]:
    """The tests ground truth gives another result than recorded, or fails, that did not run."""
    return sorted(
        t
        for t, s in truth.items()
        if t not in ran
        and (before.get(t) != s if t in before else s not in ("passed", "skipped"))
        or (t not in ran and s in ("failed", "error"))
    )


class Case(NamedTuple):
    files: dict[str, Content]
    edit: dict[str, Content | None]
    later_args: tuple[str, ...] = ()
    subdir: str = ""


_HERE = "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"

CASES: dict[str, Case] = {
    # `-s` after recording without it: tests see the real stdout.
    "dash_s_after_a_record_without_it": Case(
        {
            "test_a.py": "import sys\ndef test_stdout_is_captured():\n"
            "    assert type(sys.stdout).__name__ != 'TextIOWrapper'\n",
            "test_p.py": _PAD,
        },
        {},
        later_args=("-s",),
    ),
    # A data file beside the rootdir (a monorepo's shared test data).
    "data_beside_rootdir": Case(
        {
            "../shared/data.txt": "1",
            "test_x.py": (
                "import os, sys, shutil, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "def test_a():\n"
                "    assert (HERE.parent / 'shared' / 'data.txt').read_text() == '1'\n\n"
            )
            + _pad(5),
        },
        {"../shared/data.txt": "2"},
    ),
    # A fixture directory copied with `shutil.copytree` (CopyFile2 on Windows, no `open`).
    "data_copied_with_copytree": Case(
        {
            "fixtures/p/input.txt": "1",
            "test_x.py": (
                "import os, sys, shutil, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "def test_a(tmp_path):\n"
                "    shutil.copytree(HERE / 'fixtures' / 'p', tmp_path / 'p')\n"
                "    assert (tmp_path / 'p' / 'input.txt').read_text() == '1'\n\n"
            )
            + _pad(5),
        },
        {"fixtures/p/input.txt": "2"},
    ),
    # A data file under a directory whose name ends in `_cache`.
    "data_in_dir_named_cache": Case(
        {
            "fixtures/warm_cache/entry.json": "1",
            "test_x.py": (
                "import os, sys, shutil, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "def test_a():\n"
                "    assert (HERE / 'fixtures' / 'warm_cache' / 'entry.json').read_text() == '1'\n"
                "\n"
            )
            + _pad(5),
        },
        {"fixtures/warm_cache/entry.json": "2"},
    ),
    # A committed data directory named `http_cache/` (recorded responses).
    "data_in_http_cache_dir": Case(
        {
            "http_cache/users.json": "[1]",
            "test_a.py": "import json, pathlib\ndef test_a():\n"
            "    assert json.loads((pathlib.Path(__file__).parent / 'http_cache' / 'users.json').read_text()) == [1]\n",
            "test_p.py": _PAD,
        },
        {"http_cache/users.json": "[2]"},
    ),
    # A database file opened by `sqlite3.connect`, in C.
    "data_opened_by_sqlite": Case(
        {
            "data.db": _sqlite_db(1),
            "test_x.py": (
                "import os, sys, shutil, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import sqlite3\n\ndef test_a():\n"
                "    c = sqlite3.connect(str(HERE / 'data.db'))\n    try:\n"
                "        assert c.execute('select v from t').fetchone()[0] == 1\n"
                "    finally:\n        c.close()\n\n"
            )
            + _pad(5),
        },
        {"data.db": _sqlite_db(2)},
    ),
    # A data file read through `open(path, 'r+')`.
    "data_read_with_open_r_plus": Case(
        {
            "data.txt": "1",
            "test_x.py": (
                "import os, sys, shutil, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "def test_a():\n    with open(HERE / 'data.txt', 'r+') as f:\n"
                "        assert f.read() == '1'\n\n"
            )
            + _pad(5),
        },
        {"data.txt": "2"},
    ),
    # A decorator recompiles the function from its source (numba.njit-like): the original never runs.
    "decorator_recompiles_function": Case(
        {
            "jit.py": "import inspect, textwrap\n\ndef jit(fn):\n"
            '    """Compile *fn* from its source (stands in for numba.njit, torch.jit.script)."""\n'
            "    source = textwrap.dedent(inspect.getsource(fn))\n"
            "    source = source[source.index('def '):]\n    scope = {}\n"
            "    exec(compile(source, '<jit>', 'exec'), fn.__globals__, scope)\n"
            "    return scope[fn.__name__]\n",
            "kernels.py": "from jit import jit\n\n@jit\ndef scale(x):\n    return x * 2\n",
            "test_x.py": "import kernels\n\ndef test_a():\n    assert kernels.scale(2) == 4\n\n"
            + _pad(6),
        },
        {"kernels.py": "from jit import jit\n\n@jit\ndef scale(x):\n    return x * 3\n"},
    ),
    # A def header whose last line also holds the body gets a default that raises.
    "def_header_ending_on_body_line": Case(
        {
            "mod.py": "def f(a,\n      b=1): return a\ndef g():\n    return 1\n",
            "test_a.py": "import mod\ndef test_g(): assert mod.g() == 1\n",
            "test_p.py": _PAD,
        },
        {"mod.py": "def f(a,\n      b=NOPE): return a\ndef g():\n    return 1\n"},
    ),
    # A deleted test file's `sys.path.insert`; another file imports through it inside a test.
    "deleted_test_file_sys_path_lazy_import": Case(
        {
            "vendor/vendored.py": "def v():\n    return 1\n",
            "test_a.py": "import os, sys\n"
            "sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'vendor'))\n\n"
            "def test_a():\n    pass\n",
            "test_p.py": _PAD,
            "test_b.py": "def test_b():\n    import vendored\n    assert vendored.v() == 1\n",
        },
        {"test_a.py": None},
    ),
    # A deleted test file's `sys.path.insert`; another file imports through it at the top.
    "deleted_test_file_sys_path_top_import": Case(
        {
            "vendor/vendored.py": "def v():\n    return 1\n",
            "test_a.py": "import os, sys\n"
            "sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'vendor'))\n\n"
            "def test_a():\n    pass\n",
            "test_p.py": _PAD,
            "test_b.py": "import vendored\ndef test_b():\n    assert vendored.v() == 1\n",
        },
        {"test_a.py": None},
    ),
    # A deleted test file's module-level `sys.path.insert` was what another file's test imported through.
    "deleted_test_file_with_sys_path_effect": Case(
        {
            "helpers/util.py": "def v():\n    return 1\n",
            "test_a.py": "import os, sys\n"
            "sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'helpers'))\n\n"
            "def test_one():\n    pass\n",
            "test_b.py": "def test_a():\n    import util\n    assert util.v() == 1\n\n" + _pad(6),
        },
        {"test_a.py": None},
    ),
    # Whether a file exists, asked through `os.path.exists`.
    "file_existence_via_os_path_exists": Case(
        {
            "test_x.py": (
                "import os, sys, shutil, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "def test_a():\n    assert not os.path.exists(HERE / 'maintenance.flag')\n\n"
            )
            + _pad(5)
        },
        {"maintenance.flag": "x"},
    ),
    # The first test file added to scripts/ puts its utils.py ahead of src/utils.py.
    "first_test_file_added_to_dir_shadows": Case(
        {
            "conftest.py": "import os, sys\n"
            "sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'src'))\n",
            "src/utils.py": "def u():\n    return 1\n",
            "scripts/utils.py": "def u():\n    return 2\n",
            "tests/test_a.py": "def test_a():\n    import utils\n    assert utils.u() == 1\n",
            "tests/test_p.py": _PAD,
        },
        {"scripts/test_smoke.py": "def test_smoke():\n    pass\n"},
    ),
    # A later test's `gen.throw` runs the edited `except` block of a generator a session fixture made.
    "generator_thrown_into_by_later_test": Case(
        {
            "conftest.py": "import pytest, names\n\n@pytest.fixture(scope='session')\ndef src():\n"
            "    g = names.source()\n    return g\n",
            "names.py": "def source():\n    n = 0\n    while True:\n        try:\n"
            "            yield n\n            n += 1\n        except ValueError:\n"
            "            n = 100\n",
            "test_x.py": (
                "def test_1(src):\n    assert next(src) == 0\n\ndef test_2(src):\n"
                "    assert src.throw(ValueError) == 100\n\n"
            )
            + _pad(6),
        },
        {
            "names.py": "def source():\n    n = 0\n    while True:\n        try:\n"
            "            yield n\n            n += 1\n        except ValueError:\n"
            "            n = 200\n"
        },
    ),
    # An import moved below the class that uses it.
    "import_moved_below_its_use": Case(
        {
            "base.py": "class Base:\n    pass\n",
            "mod.py": "from base import Base\nclass C(Base):\n    def m(self):\n        return 1\n"
            "def g():\n    return C().m()\n",
            "test_a.py": "import mod\ndef test_g(): assert mod.g() == 1\n",
            "test_p.py": _PAD,
        },
        {
            "mod.py": "class C(Base):\n    def m(self):\n        return 1\nfrom base import Base\n"
            "def g():\n    return C().m()\n"
        },
    ),
    # A test file adds an import of a module the run loaded later, moving its side effect.
    "import_of_lazily_loaded_module_added": Case(
        {
            "reg.py": "PLUGINS = []\n",
            "heavy.py": "import reg\nreg.PLUGINS.append('heavy')\n",
            "test_a.py": "import reg\ndef test_none_yet():\n    assert reg.PLUGINS == []\n",
            "test_b.py": "def test_b():\n    assert 1\n",
            "test_z.py": "def test_lazy():\n    import heavy, reg\n"
            "    assert reg.PLUGINS == ['heavy']\n",
            "test_p.py": _PAD,
        },
        {"test_b.py": "import heavy\ndef test_b():\n    assert 1\n"},
    ),
    # Two imports swapped (isort); the second read what the first set.
    "imports_swapped": Case(
        {
            "settings.py": "DEBUG = False\n",
            "first.py": "import settings\nsettings.DEBUG = True\n",
            "app.py": "import settings\nMODE = 'debug' if settings.DEBUG else 'prod'\n",
            "mod.py": "import first\nimport app\ndef g():\n"
            "    return 1 if app.MODE == 'debug' else 2\n",
            "test_a.py": "import mod\ndef test_g(): assert mod.g() == 1\n",
            "test_p.py": _PAD,
        },
        {
            "mod.py": "import app\nimport first\ndef g():\n"
            "    return 1 if app.MODE == 'debug' else 2\n"
        },
    ),
    # Project code run in a sub-interpreter (`InterpreterPoolExecutor`), out of the tracer's reach.
    "interpreter_pool_executor": Case(
        {
            "test_x.py": (
                "import os, sys, subprocess, pathlib\nHERE = pathlib.Path(__file__).parent\n"
                "\nimport concurrent.futures as cf, work\n\ndef test_a():\n"
                "    with cf.InterpreterPoolExecutor(1) as ex:\n"
                "        assert ex.submit(work.val).result() == 1\n\n"
            )
            + _pad(5),
            "work.py": "def val():\n    return 1\n",
        },
        {"work.py": "def val():\n    return 2\n"},
    ),
    # The last test file of lib/ is deleted; tests/ imported lib/helper.py through its rootdir.
    "last_test_file_of_dir_deleted": Case(
        {
            "lib/helper.py": "def h():\n    return 1\n",
            "lib/test_lib.py": "def test_lib():\n    pass\n",
            "tests/test_a.py": "import helper\ndef test_a():\n    assert helper.h() == 1\n",
            "tests/test_p.py": _PAD,
        },
        {"lib/test_lib.py": None},
    ),
    # A lazy `ABC.register` by the first test: the registry lives in C.
    "left_abc_register": Case(
        {
            "app.py": "import abc\n\nclass Shape(abc.ABC):\n    pass\n\nclass Square:\n    pass\n\n"
            "def _target():\n    return Square\n\ndef ensure():\n"
            "    if not issubclass(Square, Shape) and not issubclass(int, Shape):\n"
            "        Shape.register(_target())\n\ndef ok():\n    ensure()\n"
            "    return isinstance(Square(), Shape)\n",
            "test_x.py": (
                "import app\n\ndef test_1():\n    assert app.ok()\n\ndef test_2():\n"
                "    assert app.ok()\n\n"
            )
            + _pad(6),
        },
        {
            "app.py": "import abc\n\nclass Shape(abc.ABC):\n    pass\n\nclass Square:\n    pass\n\n"
            "def _target():\n    return int\n\ndef ensure():\n"
            "    if not issubclass(Square, Shape) and not issubclass(int, Shape):\n"
            "        Shape.register(_target())\n\ndef ok():\n    ensure()\n"
            "    return isinstance(Square(), Shape)\n"
        },
    ),
    # A hand-written `@once` decorator keeps the first result in a closure cell.
    "left_closure_cell": Case(
        {
            "app.py": "def once(fn):\n    result = []\n    def wrapper():\n        if not result:\n"
            "            result.append(fn())\n        return result[0]\n"
            "    return wrapper\n\ndef _value():\n    return 1\n\n@once\ndef use():\n"
            "    return _value()\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "def once(fn):\n    result = []\n    def wrapper():\n        if not result:\n"
            "            result.append(fn())\n        return result[0]\n"
            "    return wrapper\n\ndef _value():\n    return 2\n\n@once\ndef use():\n"
            "    return _value()\n"
        },
    ),
    # Lazy state in a module-level `collections.deque`.
    "left_deque": Case(
        {
            "app.py": "from collections import deque\n_q = deque()\n\ndef _value():\n    return 1\n"
            "\ndef use():\n    if not _q:\n        _q.append(_value())\n"
            "    return _q[0]\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "from collections import deque\n_q = deque()\n\ndef _value():\n    return 2\n"
            "\ndef use():\n    if not _q:\n        _q.append(_value())\n"
            "    return _q[0]\n"
        },
    ),
    # Lazy state set under an existing dict key: the dict keeps its id and length.
    "left_dict_value_replaced": Case(
        {
            "app.py": "_state = {'v': None}\n\ndef _value():\n    return 1\n\ndef use():\n"
            "    if _state['v'] is None:\n        _state['v'] = _value()\n"
            "    return _state['v']\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "_state = {'v': None}\n\ndef _value():\n    return 2\n\ndef use():\n"
            "    if _state['v'] is None:\n        _state['v'] = _value()\n"
            "    return _state['v']\n"
        },
    ),
    # A file the first test writes into a session temporary directory and later tests read.
    "left_file_in_session_tmp": Case(
        {
            "app.py": "def render():\n    return '1'\n\ndef built(out):\n"
            "    page = out / 'index.html'\n    if not page.exists():\n"
            "        page.write_text(render())\n    return page.read_text()\n",
            "conftest.py": "import pytest\n\n@pytest.fixture(scope='session')\n"
            "def out(tmp_path_factory):\n    return tmp_path_factory.mktemp('site')\n",
            "test_x.py": (
                "import app\n\ndef test_1(out):\n    assert app.built(out) == '1'\n\n"
                "def test_2(out):\n    assert app.built(out) == '1'\n\n"
            )
            + _pad(6),
        },
        {
            "app.py": "def render():\n    return '2'\n\ndef built(out):\n"
            "    page = out / 'index.html'\n    if not page.exists():\n"
            "        page.write_text(render())\n    return page.read_text()\n"
        },
    ),
    # A value cached as a function attribute (`use._v = ...`).
    "left_function_attribute": Case(
        {
            "app.py": "\ndef _value():\n    return 1\n\ndef use():\n"
            "    if not hasattr(use, '_v'):\n        use._v = _value()\n"
            "    return use._v\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "\ndef _value():\n    return 2\n\ndef use():\n"
            "    if not hasattr(use, '_v'):\n        use._v = _value()\n"
            "    return use._v\n"
        },
    ),
    # `@functools.cache` on a class: later tests get the cached instance, `__init__` does not run.
    "left_functools_cache_on_class": Case(
        {
            "app.py": "import functools\n\ndef _value():\n    return 1\n\n@functools.cache\n"
            "class Client:\n    def __init__(self):\n        self.v = _value()\n\n"
            "def use():\n    return Client().v\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "import functools\n\ndef _value():\n    return 2\n\n@functools.cache\n"
            "class Client:\n    def __init__(self):\n        self.v = _value()\n\n"
            "def use():\n    return Client().v\n"
        },
    ),
    # A shared `itertools.count`: an edit that draws one more id moves the id a later test sees.
    "left_itertools_count": Case(
        {
            "app.py": "import ids\n\ndef make_user():\n    return {'id': ids.new_id()}\n\n"
            "def make_order():\n    return {'id': ids.new_id()}\n",
            "ids.py": "import itertools\n_ids = itertools.count(1)\n\ndef new_id():\n"
            "    return next(_ids)\n",
            "test_x.py": (
                "import app\n\ndef test_1_user():\n    assert app.make_user()['id'] == 1\n\n"
                "def test_2_order():\n    assert app.make_order()['id'] == 2\n\n"
            )
            + _pad(6),
        },
        {
            "app.py": "import ids\n\ndef make_user():\n"
            "    ids.new_id()  # reserve one for the profile\n"
            "    return {'id': ids.new_id() - 1}\n\ndef make_order():\n"
            "    return {'id': ids.new_id()}\n"
        },
    ),
    # Idempotent logging setup: the handler the first test installs carries the value.
    "left_logging_handler": Case(
        {
            "app.py": "import logging\n\nclass Tagged(logging.Handler):\n    tag = None\n\n"
            "log = logging.getLogger('app')\n\ndef _value():\n    return 1\n\n"
            "def use():\n    if not log.handlers:\n        h = Tagged()\n"
            "        h.tag = _value()\n        log.addHandler(h)\n"
            "    return log.handlers[0].tag\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "import logging\n\nclass Tagged(logging.Handler):\n    tag = None\n\n"
            "log = logging.getLogger('app')\n\ndef _value():\n    return 2\n\n"
            "def use():\n    if not log.handlers:\n        h = Tagged()\n"
            "        h.tag = _value()\n        log.addHandler(h)\n"
            "    return log.handlers[0].tag\n"
        },
    ),
    # `functools.lru_cache(maxsize=None)(f)`: a cache applied by a call, not decorator syntax.
    "left_lru_cache_applied_by_call": Case(
        {
            "app.py": "import functools\n\ndef _value():\n    return 1\n\ndef _use():\n"
            "    return _value()\n\nuse = functools.lru_cache(maxsize=None)(_use)\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "import functools\n\ndef _value():\n    return 2\n\ndef _use():\n"
            "    return _value()\n\nuse = functools.lru_cache(maxsize=None)(_use)\n"
        },
    ),
    # Called by the test itself after one cache started, then under a second cache: the events
    # come back on once a test, so what ran outside a cache has to stay seen until it runs
    # under one.
    "left_lru_cache_after_another_and_a_plain_call": Case(
        {
            "app.py": "import functools\n\ndef _value():\n    return 1\n\n"
            "@functools.lru_cache(maxsize=None)\ndef first():\n    return 0\n\n"
            "@functools.lru_cache(maxsize=None)\ndef use():\n    return _value()\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.first() == 0\n"
                "    assert app._value() in (1, 2)\n    assert app.use() in (1, 2)\n\n"
                "def test_b():\n    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "import functools\n\ndef _value():\n    return 2\n\n"
            "@functools.lru_cache(maxsize=None)\ndef first():\n    return 0\n\n"
            "@functools.lru_cache(maxsize=None)\ndef use():\n    return _value()\n"
        },
    ),
    # A mutable default argument used as a memo (`def use(_memo={})`).
    "left_mutable_default_memo": Case(
        {
            "app.py": "\ndef _value():\n    return 1\n\ndef use(_memo={}):\n"
            "    if 'v' not in _memo:\n        _memo['v'] = _value()\n"
            "    return _memo['v']\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "\ndef _value():\n    return 2\n\ndef use(_memo={}):\n"
            "    if 'v' not in _memo:\n        _memo['v'] = _value()\n"
            "    return _memo['v']\n"
        },
    ),
    # An attribute set on a nested class (`Outer.Meta.v`).
    "left_nested_class_attribute": Case(
        {
            "app.py": "class Outer:\n    class Meta:\n        v = None\n\ndef _value():\n"
            "    return 1\n\ndef use():\n    if Outer.Meta.v is None:\n"
            "        Outer.Meta.v = _value()\n    return Outer.Meta.v\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "class Outer:\n    class Meta:\n        v = None\n\ndef _value():\n"
            "    return 2\n\ndef use():\n    if Outer.Meta.v is None:\n"
            "        Outer.Meta.v = _value()\n    return Outer.Meta.v\n"
        },
    ),
    # A cache two levels down in a module-level dict.
    "left_nested_container": Case(
        {
            "app.py": "_caches = {'a': {}, 'b': {}}\n\ndef _value():\n    return 1\n\ndef use():\n"
            "    if 'v' not in _caches['a']:\n        _caches['a']['v'] = _value()\n"
            "    return _caches['a']['v']\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "_caches = {'a': {}, 'b': {}}\n\ndef _value():\n    return 2\n\ndef use():\n"
            "    if 'v' not in _caches['a']:\n        _caches['a']['v'] = _value()\n"
            "    return _caches['a']['v']\n"
        },
    ),
    # An instance of a class without `__init__`, caching on itself, held in a list.
    "left_object_without_init": Case(
        {
            "app.py": "class Plugin:\n    _v = None\n    def get(self):\n"
            "        if self._v is None:\n            self._v = _value()\n"
            "        return self._v\n\nPLUGINS = [Plugin()]\n\ndef _value():\n"
            "    return 1\n\ndef use():\n    return PLUGINS[0].get()\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "class Plugin:\n    _v = None\n    def get(self):\n"
            "        if self._v is None:\n            self._v = _value()\n"
            "        return self._v\n\nPLUGINS = [Plugin()]\n\ndef _value():\n"
            "    return 2\n\ndef use():\n    return PLUGINS[0].get()\n"
        },
    ),
    # Project code sets an environment variable once; later tests read it.
    "left_os_environ": Case(
        {
            "app.py": "import os\n\ndef _value():\n    return 1\n\ndef use():\n"
            "    if 'APP_V' not in os.environ:\n"
            "        os.environ['APP_V'] = str(_value())\n"
            "    return int(os.environ['APP_V'])\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "import os\n\ndef _value():\n    return 2\n\ndef use():\n"
            "    if 'APP_V' not in os.environ:\n"
            "        os.environ['APP_V'] = str(_value())\n"
            "    return int(os.environ['APP_V'])\n"
        },
    ),
    # A session fixture's plain dict, filled lazily by project code.
    "left_session_dict_fixture": Case(
        {
            "app.py": "def compute(key):\n    return 1\n\ndef get(cache, key):\n"
            "    if key not in cache:\n        cache[key] = compute(key)\n"
            "    return cache[key]\n",
            "conftest.py": "import pytest\n\n@pytest.fixture(scope='session')\ndef cache():\n"
            "    return {}\n",
            "test_x.py": (
                "import app\n\ndef test_1(cache):\n    assert app.get(cache, 'k') == 1\n\n"
                "def test_2(cache):\n    assert app.get(cache, 'k') == 1\n\n"
            )
            + _pad(6),
        },
        {
            "app.py": "def compute(key):\n    return 2\n\ndef get(cache, key):\n"
            "    if key not in cache:\n        cache[key] = compute(key)\n"
            "    return cache[key]\n"
        },
    ),
    # A module-level `__slots__` object (not weakly referenceable) caching a value.
    "left_slots_object": Case(
        {
            "app.py": "class Holder:\n    __slots__ = ('v',)\n    def __init__(self):\n"
            "        self.v = None\n\n_h = Holder()\n\ndef _value():\n    return 1\n\n"
            "def use():\n    if _h.v is None:\n        _h.v = _value()\n    return _h.v\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "class Holder:\n    __slots__ = ('v',)\n    def __init__(self):\n"
            "        self.v = None\n\n_h = Holder()\n\ndef _value():\n    return 2\n\n"
            "def use():\n    if _h.v is None:\n        _h.v = _value()\n    return _h.v\n"
        },
    ),
    # A module first imported inside the test that also initialises its global.
    "left_state_in_lazily_imported_module": Case(
        {
            "app.py": "\ndef _value():\n    return 1\n\ndef use():\n    import backend\n"
            "    backend.init(_value)\n    return backend.conn\n",
            "backend.py": "conn = None\n\ndef init(make):\n    global conn\n    if conn is None:\n"
            "        conn = make()\n",
            "test_app.py": (
                "import app\n\ndef test_a():\n    assert app.use() == 1\n\ndef test_b():\n"
                "    assert app.use() == 1\n\n"
            )
            + _pad(5),
        },
        {
            "app.py": "\ndef _value():\n    return 2\n\ndef use():\n    import backend\n"
            "    backend.init(_value)\n    return backend.conn\n"
        },
    ),
    # A function adds a directory to `sys.path` once; later imports resolve through it.
    "left_sys_path": Case(
        {
            "app.py": "import os, sys\n\ndef _dir():\n"
            "    return os.path.join(os.path.dirname(__file__), 'plugins_dir')\n\n"
            "def ensure():\n    if not any(p.endswith('_dir') for p in sys.path):\n"
            "        sys.path.insert(0, _dir())\n\ndef load():\n    ensure()\n    try:\n"
            "        import extra\n        return extra.V\n    except ImportError:\n"
            "        return 0\n",
            "other_dir/x.txt": "",
            "plugins_dir/extra.py": "V = 1\n",
            "test_x.py": (
                "import app\n\ndef test_1():\n    assert app.load() == 1\n\ndef test_2():\n"
                "    assert app.load() == 1\n\n"
            )
            + _pad(6),
        },
        {
            "app.py": "import os, sys\n\ndef _dir():\n"
            "    return os.path.join(os.path.dirname(__file__), 'other_dir')\n\n"
            "def ensure():\n    if not any(p.endswith('_dir') for p in sys.path):\n"
            "        sys.path.insert(0, _dir())\n\ndef load():\n    ensure()\n    try:\n"
            "        import extra\n        return extra.V\n    except ImportError:\n"
            "        return 0\n"
        },
    ),
    # A session fixture keeps log records; a test asserts on their `lineno`.
    "line_logged_by_session_fixture": Case(
        {
            "app.py": "import logging\nlog = logging.getLogger('app')\n\ndef work():\n"
            "    log.warning('x')\n",
            "conftest.py": "import logging, pytest, app\n\nclass Keep(logging.Handler):\n"
            "    def __init__(self):\n        super().__init__()\n"
            "        self.records = []\n    def emit(self, record):\n"
            "        self.records.append(record)\n\n@pytest.fixture(scope='session')\n"
            "def records():\n    h = Keep()\n    app.log.addHandler(h)\n    app.work()\n"
            "    return h.records\n",
            "test_x.py": (
                "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "def test_a(records):\n    assert records[0].lineno == 5\n\n"
            )
            + _pad(6),
        },
        {
            "app.py": "import logging\n# a note\nlog = logging.getLogger('app')\n\ndef work():\n"
            "    log.warning('x')\n"
        },
    ),
    # `inspect.getsourcelines` of a function the test never calls.
    "line_of_uncalled_function": Case(
        {
            "app.py": "def a():\n    return 1\n\ndef b():\n    return 2\n",
            "test_x.py": (
                "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import app, inspect\n\ndef test_a():\n"
                "    assert inspect.getsourcelines(app.b)[1] == 4\n\n"
            )
            + _pad(6),
        },
        {"app.py": "# a note\ndef a():\n    return 1\n\ndef b():\n    return 2\n"},
    ),
    # A call site's line read from `sys._getframe(1).f_lineno`; a comment above moves it.
    "line_read_off_a_frame": Case(
        {
            "app.py": "import loc\n\ndef where():\n    return loc.here()\n",
            "loc.py": "import sys\n\ndef here():\n    return sys._getframe(1).f_lineno\n",
            "test_x.py": (
                "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import app\n\ndef test_a():\n    assert app.where() == 4\n\n"
            )
            + _pad(6),
        },
        {"app.py": "import loc\n# a note\n\ndef where():\n    return loc.here()\n"},
    ),
    # A decorator notes `sys._getframe(1).f_lineno` at import; a comment above moves it.
    "line_read_off_a_frame_while_importing": Case(
        {
            "cmds.py": "from reg import command\n\n@command\ndef build():\n    return 1\n",
            "reg.py": "import sys\nSITES = {}\n\ndef command(fn):\n"
            "    SITES[fn.__name__] = sys._getframe(1).f_lineno\n    return fn\n\n"
            "def describe(name):\n    return f'{name} (defined at line {SITES[name]})'\n",
            "test_x.py": (
                "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import reg, cmds\n\ndef test_a():\n"
                "    assert reg.describe('build') == 'build (defined at line 3)'\n\n"
            )
            + _pad(6),
        },
        {"cmds.py": "from reg import command\n# a note\n\n@command\ndef build():\n    return 1\n"},
    ),
    # A new `*_cache` entry in a directory a test lists.
    "listed_entry_named_cache": Case(
        {
            "cases/a.txt": "1",
            "test_a.py": "import os, pathlib\ndef test_a():\n"
            "    assert sorted(os.listdir(pathlib.Path(__file__).parent / 'cases')) == ['a.txt']\n",
            "test_p.py": _PAD,
        },
        {"cases/warm_cache": "1"},
    ),
    # A new module beside the rootdir, put on sys.path by conftest, found by an optional import.
    "new_module_beside_rootdir": Case(
        {
            "../libs/common.py": "def impl():\n    try:\n        import fastimpl\n"
            "        return fastimpl.NAME\n    except ImportError:\n"
            "        return 'slow'\n",
            "conftest.py": "import os, sys\n"
            "sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'libs'))\n",
            "test_x.py": (
                "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import common\n\ndef test_a():\n    assert common.impl() == 'slow'\n\n"
            )
            + _pad(6),
        },
        {"../libs/fastimpl.py": "NAME = 'fast'\n"},
    ),
    # A new module in `build/` (norecursedirs), picked up by a module-level optional import.
    "new_module_in_build_package_at_import": Case(
        {
            "mod.py": "try:\n    from build.fast import g\nexcept ImportError:\n    def g():\n"
            "        return 1\n",
            "build/__init__.py": "",
            "test_a.py": "import mod\ndef test_a(): assert mod.g() == 1\n",
            "test_p.py": _PAD,
        },
        {"build/fast.py": "def g():\n    return 2\n"},
    ),
    # A new module in a dot-directory on sys.path, picked up by an optional import.
    "new_module_in_dot_dir_on_sys_path": Case(
        {
            "conftest.py": "import os, sys\n"
            "sys.path.insert(0, os.path.join(os.path.dirname(__file__), '.vendor'))\n",
            "mod.py": "try:\n    from fast import g\nexcept ImportError:\n    def g():\n"
            "        return 1\n",
            ".vendor/other.py": "",
            "test_a.py": "import mod\ndef test_a(): assert mod.g() == 1\n",
            "test_p.py": _PAD,
        },
        {".vendor/fast.py": "def g():\n    return 2\n"},
    ),
    # A new module in a `build/` package (a default norecursedirs name) found by an optional import.
    "new_module_in_norecursedirs_package": Case(
        {
            "app.py": "def impl():\n    try:\n        from build import fast\n"
            "        return fast.NAME\n    except ImportError:\n        return 'slow'\n",
            "build/__init__.py": "",
            "test_x.py": (
                "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import app\n\ndef test_a():\n    assert app.impl() == 'slow'\n\n"
            )
            + _pad(6),
        },
        {"build/fast.py": "NAME = 'fast'\n"},
    ),
    # A new `test_*.py` module outside testpaths, picked up by an optional import.
    "new_module_named_like_test_outside_testpaths": Case(
        {
            "pytest.ini": "[pytest]\ntestpaths = tests\n",
            "mod.py": "try:\n    from test_support import g\nexcept ImportError:\n    def g():\n"
            "        return 1\n",
            "tests/test_a.py": "import mod\ndef test_a(): assert mod.g() == 1\n",
            "tests/test_p.py": _PAD,
        },
        {"test_support.py": "def g():\n    return 2\n"},
    ),
    # A new test file's test changes state that a later file's test asserts on.
    "new_test_file_changes_shared_state": Case(
        {
            "app.py": "STATE = {'mode': 'a'}\n\ndef set_mode(m):\n    STATE['mode'] = m\n",
            "test_b.py": "import app\n\ndef test_a():\n    assert app.STATE['mode'] == 'a'\n\n"
            + _pad(6),
        },
        {
            "test_a.py": "import app\n\ndef test_one():\n    app.set_mode('b')\n"
            "    assert app.STATE['mode'] == 'b'\n"
        },
    ),
    # A new failing test file under `.ci/`, collected because `norecursedirs` is set.
    "new_test_file_in_collected_dot_dir": Case(
        {
            "pytest.ini": "[pytest]\nnorecursedirs = legacy\n",
            ".ci/test_x.py": "def test_x():\n    pass\n",
            "test_p.py": _PAD,
        },
        {".ci/test_new.py": "def test_n():\n    assert 0\n"},
    ),
    # A new test file registers a class through `__init_subclass__` at import.
    "new_test_file_registering_base_class": Case(
        {
            "reg.py": "ITEMS = []\ndef register(f):\n    ITEMS.append(f.__name__)\n    return f\n"
            "class Plugin:\n    subs = []\n    def __init_subclass__(cls):\n"
            "        Plugin.subs.append(cls.__name__)\n",
            "test_a.py": "import reg\n@reg.register\ndef one():\n    return 1\ndef test_items():\n"
            "    assert reg.ITEMS == ['one']\ndef test_subs():\n"
            "    assert reg.Plugin.subs == []\n",
            "test_p.py": _PAD,
        },
        {
            "test_0new.py": "import reg\nclass TestP(reg.Plugin):\n    def test_new(self):\n"
            "        assert 1\n"
        },
    ),
    # A new test file registers a function through a decorator at import.
    "new_test_file_registering_decorator": Case(
        {
            "reg.py": "ITEMS = []\ndef register(f):\n    ITEMS.append(f.__name__)\n    return f\n"
            "class Plugin:\n    subs = []\n    def __init_subclass__(cls):\n"
            "        Plugin.subs.append(cls.__name__)\n",
            "test_a.py": "import reg\n@reg.register\ndef one():\n    return 1\ndef test_items():\n"
            "    assert reg.ITEMS == ['one']\ndef test_subs():\n"
            "    assert reg.Plugin.subs == []\n",
            "test_p.py": _PAD,
        },
        {
            "test_0new.py": "import reg\n@reg.register\ndef two():\n    return 2\ndef test_new():\n"
            "    assert two() == 2\n"
        },
    ),
    # A one-line `def` gets a default that raises at import.
    "one_line_def_bad_default": Case(
        {
            "mod.py": "def f(x=1): return x\ndef g():\n    return 1\n",
            "test_a.py": "import mod\ndef test_g(): assert mod.g() == 1\n",
            "test_p.py": _PAD,
        },
        {"mod.py": "def f(x=UNDEFINED): return x\ndef g():\n    return 1\n"},
    ),
    # A one-line `def` whose default another function reads through `__defaults__`.
    "one_line_def_default_read_elsewhere": Case(
        {
            "app.py": "def page(size=10): return list(range(size))\n\ndef default_size():\n"
            "    return page.__defaults__[0]\n",
            "test_x.py": (
                "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import app\n\ndef test_a():\n    assert app.default_size() == 10\n\n"
            )
            + _pad(6),
        },
        {
            "app.py": "def page(size=20): return list(range(size))\n\ndef default_size():\n"
            "    return page.__defaults__[0]\n"
        },
    ),
    # A one-line `def`'s default gains a side effect at import.
    "one_line_def_default_side_effect": Case(
        {
            "mod.py": "SEEN = []\ndef note(x):\n    SEEN.append(x)\n    return x\n"
            "def f(x=1): return x\ndef g():\n    return len(SEEN) + 1\n",
            "test_a.py": "import mod\ndef test_g(): assert mod.g() == 1\n",
            "test_p.py": _PAD,
        },
        {
            "mod.py": "SEEN = []\ndef note(x):\n    SEEN.append(x)\n    return x\n"
            "def f(x=note(1)): return x\ndef g():\n    return len(SEEN) + 1\n"
        },
    ),
    # A one-line method gets a default that raises at import.
    "one_line_method_bad_default": Case(
        {
            "mod.py": "class C:\n    def f(self, x=1): return x\ndef g():\n    return 1\n",
            "test_a.py": "import mod\ndef test_g(): assert mod.g() == 1\n",
            "test_p.py": _PAD,
        },
        {"mod.py": "class C:\n    def f(self, x=NOPE): return x\ndef g():\n    return 1\n"},
    ),
    # The first test starts a background process and drops the `Popen`; later tests use it.
    "process_handle_dropped": Case(
        {
            "app.py": "import os, sys, subprocess, tempfile, time\n"
            "OUT = os.path.join(tempfile.mkdtemp(), 'state.txt')\n_started = []\n\n"
            "def ensure():\n    if not os.path.exists(OUT):\n"
            "        subprocess.Popen([sys.executable, os.path.join(os.path.dirname(__file__), 'server.py'), OUT])\n"
            "        for _ in range(200):\n"
            "            if os.path.exists(OUT) and open(OUT).read():\n"
            "                break\n            time.sleep(0.05)\n\ndef ask():\n"
            "    ensure()\n    return open(OUT).read()\n",
            "server.py": "import sys, time, pathlib\npathlib.Path(sys.argv[1]).write_text('1')\n"
            "time.sleep(30)\n",
            "test_x.py": (
                "import os, sys, subprocess, pathlib\nHERE = pathlib.Path(__file__).parent\n"
                "\nimport app\n\ndef test_a():\n    assert app.ask() == '1'\n\n"
                "def test_b():\n    assert app.ask() == '1'\n\n"
            )
            + _pad(5),
        },
        {
            "server.py": "import sys, time, pathlib\npathlib.Path(sys.argv[1]).write_text('2')\n"
            "time.sleep(30)\n"
        },
    ),
    # conftest runs a project script in a subprocess while importing.
    "process_run_while_importing": Case(
        {
            "conftest.py": "import os, sys, subprocess, pathlib\nHERE = pathlib.Path(__file__).parent\n"
            "VERSION = subprocess.check_output([sys.executable, str(HERE / 'tool.py')], text=True).strip()\n",
            "test_x.py": (
                "import os, sys, subprocess, pathlib\nHERE = pathlib.Path(__file__).parent\n"
                "\nimport conftest\n\ndef test_a():\n    assert conftest.VERSION == '1'\n\n"
            )
            + _pad(5),
            "tool.py": "print(1)\n",
        },
        {"tool.py": "print(2)\n"},
    ),
    # A process started with `_winapi.CreateProcess` directly.
    "process_started_with_winapi": Case(
        {
            "test_x.py": (
                "import os, sys, subprocess, pathlib\nHERE = pathlib.Path(__file__).parent\n"
                "\nimport _winapi\n\ndef test_a():\n"
                '    hp, ht, pid, tid = _winapi.CreateProcess(sys.executable, f\'"{sys.executable}" "{HERE / "tool.py"}"\', None, None, False, 0, None, None, None)\n'
                "    _winapi.WaitForSingleObject(hp, 60000)\n"
                "    code = _winapi.GetExitCodeProcess(hp)\n"
                "    _winapi.CloseHandle(hp); _winapi.CloseHandle(ht)\n    assert code == 1\n"
                "\n"
            )
            + _pad(5),
            "tool.py": "import sys\nsys.exit(1)\n",
        },
        {"tool.py": "import sys\nsys.exit(2)\n"},
    ),
    # A project module named `pkgutil.py` is project code, not import machinery.
    "project_module_named_pkgutil": Case(
        {
            "cases/a.txt": "",
            "test_x.py": (
                "import os\nfrom tools import pkgutil\n\ndef test_a():\n"
                "    assert pkgutil.discover(os.path.join(os.path.dirname(__file__), 'cases')) == ['a.txt']\n"
                "\n"
            )
            + _pad(6),
            "tools/__init__.py": "",
            "tools/pkgutil.py": "import os\n\ndef discover(d):\n    return sorted(os.listdir(d))\n",
        },
        {"cases/b.txt": ""},
    ),
    # A project package named `hypothesis` is project code, not the library.
    "project_package_named_hypothesis": Case(
        {
            "app.py": "from stats.hypothesis import ALPHA\n\ndef significant(p):\n"
            "    return p < ALPHA\n",
            "stats/__init__.py": "",
            "stats/hypothesis/__init__.py": "ALPHA = 0.05\n",
            "test_x.py": (
                "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import app\n\ndef test_a():\n    assert app.significant(0.03)\n\n"
            )
            + _pad(6),
        },
        {"stats/hypothesis/__init__.py": "ALPHA = 0.01\n"},
    ),
    # A project under a directory named `*-packages` is project code, not installed code.
    "project_under_dash_packages_dir": Case(
        {
            "my-packages/app/app.py": "def f():\n    return 1\n",
            "my-packages/app/test_x.py": (
                "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import app\n\ndef test_a():\n    assert app.f() == 1\n\n"
            )
            + _pad(6),
        },
        {"my-packages/app/app.py": "def f():\n    return 2\n"},
        subdir="my-packages/app",
    ),
    # Two registered handlers swapped: the registry's order changes.
    "registered_handlers_swapped": Case(
        {
            "mod.py": "H = []\ndef reg(f):\n    H.append(f)\n    return f\n@reg\ndef a():\n"
            "    return 1\n@reg\ndef b():\n    return 2\ndef g():\n    return H[0]()\n",
            "test_a.py": "import mod\ndef test_g(): assert mod.g() == 1\n",
            "test_p.py": _PAD,
        },
        {
            "mod.py": "H = []\ndef reg(f):\n    H.append(f)\n    return f\n@reg\ndef b():\n"
            "    return 2\n@reg\ndef a():\n    return 1\ndef g():\n    return H[0]()\n"
        },
    ),
    # Two `@route` functions swap places; the registry's first match wins.
    "registered_routes_swapped": Case(
        {
            "routing.py": "ROUTES = []\n\ndef route(pattern):\n    def deco(fn):\n"
            "        ROUTES.append((pattern, fn))\n        return fn\n    return deco\n\n"
            "def dispatch(path):\n    for pattern, fn in ROUTES:\n"
            "        if path.startswith(pattern):\n            return fn()\n",
            "test_x.py": (
                "import os, sys, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import routing, views\n\ndef test_a():\n"
                "    assert routing.dispatch('/users/me') == 'me'\n\n"
            )
            + _pad(6),
            "views.py": "from routing import route\n\n@route('/users/me')\ndef me():\n"
            "    return 'me'\n\n@route('/users')\ndef users():\n    return 'users'\n\n",
        },
        {
            "views.py": "from routing import route\n\n@route('/users')\ndef users():\n"
            "    return 'users'\n\n@route('/users/me')\ndef me():\n    return 'me'\n\n"
        },
    ),
    # A test reads an uncalled function's source with `inspect.getsource`.
    "source_read_with_inspect_getsource": Case(
        {
            "shaders.py": "def blur(x):\n    return x * 0.5\n",
            "test_x.py": (
                "import os, sys, shutil, pathlib\nHERE = pathlib.Path(__file__).parent\n\n"
                "import inspect, shaders\n\ndef test_a():\n"
                "    assert '0.5' in inspect.getsource(shaders.blur)\n\n"
            )
            + _pad(5),
        },
        {"shaders.py": "def blur(x):\n    return x * 0.25\n"},
    ),
    # `x = 1` after `def f` becomes `fx = 1` before it: equal text when joined.
    "statement_moved_across_def": Case(
        {
            "mod.py": "def f():\n    return 1\nx = 1\n",
            "test_a.py": "import mod\ndef test_a():\n    assert mod.x == 1\n",
            "test_p.py": _PAD,
        },
        {"mod.py": "fx = 1\ndef f():\n    return 1\n"},
    ),
    # A test file drops `import xml.dom.minidom`, which made the attribute another file used.
    "stdlib_submodule_import_removed": Case(
        {
            "test_a.py": "import xml.dom.minidom\ndef test_a():\n    assert 1\n",
            "test_b.py": "import xml.dom\ndef test_b():\n"
            "    assert xml.dom.minidom.parseString('<a/>')\n",
            "test_p.py": _PAD,
        },
        {"test_a.py": "def test_a():\n    assert 1\n"},
    ),
    # A subclass moved above its base.
    "subclass_moved_above_base": Case(
        {
            "mod.py": "class A:\n    def m(self):\n        return 1\nclass B(A):\n"
            "    def n(self):\n        return 1\ndef g():\n    return B().m()\n",
            "test_a.py": "import mod\ndef test_g(): assert mod.g() == 1\n",
            "test_p.py": _PAD,
        },
        {
            "mod.py": "class B(A):\n    def n(self):\n        return 1\nclass A:\n"
            "    def m(self):\n        return 1\ndef g():\n    return B().m()\n"
        },
    ),
    # An edited test file's class gains a registering base class.
    "test_class_gains_registering_base": Case(
        {
            "reg.py": "ITEMS = []\ndef register(f):\n    ITEMS.append(f.__name__)\n    return f\n"
            "class Plugin:\n    subs = []\n    def __init_subclass__(cls):\n"
            "        Plugin.subs.append(cls.__name__)\n",
            "test_a.py": "import reg\n@reg.register\ndef one():\n    return 1\ndef test_items():\n"
            "    assert reg.ITEMS == ['one']\ndef test_subs():\n"
            "    assert reg.Plugin.subs == []\n",
            "test_p.py": _PAD,
            "test_0b.py": "import reg\nclass TestP:\n    def test_new(self):\n        assert 1\n",
        },
        {
            "test_0b.py": "import reg\nclass TestP(reg.Plugin):\n    def test_new(self):\n"
            "        assert 1\n"
        },
    ),
    # A test file's helper class registers itself by `__init_subclass__`; it is renamed.
    "test_file_class_renamed_registry": Case(
        {
            "plug.py": "class Plugin:\n    registry = []\n    def __init_subclass__(cls, **kw):\n"
            "        Plugin.registry.append(cls.__name__)\n",
            "test_a.py": "import plug\n\nclass FakeA(plug.Plugin):\n    def x(self):\n"
            "        return 1\n\ndef test_one():\n    assert FakeA().x() == 1\n",
            "test_b.py": (
                "import plug\n\ndef test_a():\n    assert plug.Plugin.registry == ['FakeA']\n\n"
            )
            + _pad(6),
        },
        {
            "test_a.py": "import plug\n\nclass FakeB(plug.Plugin):\n    def x(self):\n"
            "        return 1\n\ndef test_one():\n    assert FakeB().x() == 1\n"
        },
    ),
    # A test file's helper changes its default; a conftest fixture imports it lazily.
    "test_helper_imported_by_fixture": Case(
        {
            "conftest.py": "import pytest\n@pytest.fixture\ndef made():\n    from test_a import make\n"
            "    return make()\n",
            "test_a.py": "def make(n=1):\n    return n\ndef test_a():\n    assert make() == 1\n",
            "test_b.py": "def test_b(made):\n    assert made == 1\n",
            "test_p.py": _PAD,
        },
        {"test_a.py": "def make(n=2):\n    return n\ndef test_a():\n    assert make() == 2\n"},
    ),
    # A test file's helper, imported by another test inside the test, changes its default.
    "test_helper_imported_inside_test": Case(
        {
            "test_a.py": "def make(n=1):\n    return n\ndef test_a():\n    assert make() == 1\n",
            "test_b.py": "def test_b():\n    from test_a import make\n    assert make() == 1\n",
            "test_p.py": _PAD,
        },
        {"test_a.py": "def make(n=2):\n    return n\ndef test_a():\n    assert make() == 2\n"},
    ),
    # A test file's helper changes its default; another file imports it under `try:`.
    "test_helper_imported_under_try": Case(
        {
            "test_a.py": "def make(n=1):\n    return n\ndef test_a():\n    assert make() == 1\n",
            "test_b.py": "try:\n    from test_a import make\nexcept ImportError:\n    make = None\n"
            "def test_b():\n    assert make() == 1\n",
            "test_p.py": _PAD,
        },
        {"test_a.py": "def make(n=2):\n    return n\ndef test_a():\n    assert make() == 2\n"},
    ),
    # Two tests of one file swap places; the second leaned on the first.
    "tests_in_one_file_swapped": Case(
        {
            "app.py": "STATE = {'ready': False}\n\ndef setup():\n    STATE['ready'] = True\n",
            "test_x.py": (
                "import app\n\ndef test_1_setup():\n    app.setup()\n\ndef test_2_use():\n"
                "    assert app.STATE['ready']\n\n"
            )
            + _pad(6),
        },
        {
            "test_x.py": (
                "import app\n\ndef test_2_use():\n    assert app.STATE['ready']\n\n"
                "def test_1_setup():\n    app.setup()\n\n"
            )
            + _pad(6)
        },
    ),
    # Whether a file exists, asked through `pathlib.Path.exists` (seen): the test must run again.
    "file_existence_via_pathlib_exists": Case(
        {
            "test_x.py": _HERE
            + "def test_a():\n    assert not (HERE / 'maintenance.flag').exists()\n\n"
            + _pad(5)
        },
        {"maintenance.flag": "x"},
    ),
    # A monorepo's tests read `../shared/schema.json`, outside the rootdir (the package).
    "data_outside_rootdir_monorepo": Case(
        {
            "shared/schema.json": "[1]",
            "proj/test_a.py": (
                "import json, pathlib\ndef test_a():\n    assert json.loads((pathlib.Path(__file__)"
                ".parent.parent / 'shared' / 'schema.json').read_text()) == [1]\n"
            ),
            "proj/test_p.py": _PAD,
        },
        {"shared/schema.json": "[2]"},
        subdir="proj",
    ),
    # A new module in a sibling directory a conftest puts on sys.path, found by an optional import.
    "new_module_in_sibling_dir_on_sys_path": Case(
        {
            "proj/conftest.py": (
                "import os, sys\n"
                "sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'shared'))\n"
            ),
            "proj/mod.py": (
                "try:\n    from fast import g\nexcept ImportError:\n    def g():\n        return 1\n"
            ),
            "shared/other.py": "",
            "proj/test_a.py": "import mod\ndef test_a(): assert mod.g() == 1\n",
            "proj/test_p.py": _PAD,
        },
        {"shared/fast.py": "def g():\n    return 2\n"},
        subdir="proj",
    ),
    # A module shipped as a sourceless `.pyc` beside the tests is replaced by one with new code.
    "sourceless_pyc_replaced": Case(
        {
            "cmod.pyc": _pyc(1),
            "test_x.py": _HERE
            + "import cmod\n\ndef test_a():\n    assert cmod.f() == 1\n\n"
            + _pad(6),
        },
        {"cmod.pyc": _pyc(2)},
    ),
}

_MARKS: dict[str, list[pytest.MarkDecorator]] = {
    "interpreter_pool_executor": [
        pytest.mark.skipif(
            sys.version_info < (3, 14), reason="InterpreterPoolExecutor is new in Python 3.14"
        )
    ],
    "process_started_with_winapi": [
        pytest.mark.skipif(sys.platform != "win32", reason="_winapi.CreateProcess is Windows-only")
    ],
    "line_read_off_a_frame_while_importing": [
        pytest.mark.xfail(
            strict=True, reason="documented limit: a line number read off a frame while importing"
        )
    ],
    "file_existence_via_os_path_exists": [
        pytest.mark.xfail(
            strict=False, reason="documented limit: os.path.exists is compiled on some platforms"
        )
    ],
}


#: A new module that an optional import finds where nothing else is watched.
_SEARCHED = {
    "new_module_beside_rootdir",
    "new_module_in_build_package_at_import",
    "new_module_in_dot_dir_on_sys_path",
    "new_module_in_norecursedirs_package",
    "new_module_in_sibling_dir_on_sys_path",
    "new_module_named_like_test_outside_testpaths",
}


@pytest.mark.parametrize(
    "name", [pytest.param(name, id=name, marks=_MARKS.get(name, [])) for name in CASES]
)
def test_the_changed_test_is_run(name: str, tmp_path: Path) -> None:
    case = CASES[name]
    if name in _SEARCHED:
        # Where an import searched is not watched under pytest's own `pytest-of-*` temporary
        # root (taken as a test's), so these need a tree elsewhere, as the reproductions had.
        with tempfile.TemporaryDirectory(prefix="rustest-holes-") as outside:
            _oracle(Path(outside), case.files, _apply(case.edit), subdir=case.subdir)
        return
    _oracle(tmp_path, case.files, _apply(case.edit), later_args=case.later_args, subdir=case.subdir)


# ---- cases with a flow of their own -----------------------------------------------------------


def test_every_file_read_from_a_thread_pool_is_recorded(tmp_path: Path) -> None:
    """300 files read through an 8-thread pool: no thread's `open` is lost to another's."""
    count = 300
    test = (
        "import pathlib\nfrom concurrent.futures import ThreadPoolExecutor\n"
        "HERE = pathlib.Path(__file__).parent\n\n"
        "def load(i):\n    return (HERE / 'data' / f'f{i}.txt').read_text()\n\n"
        "def test_all():\n    with ThreadPoolExecutor(8) as ex:\n"
        f"        out = list(ex.map(load, range({count})))\n"
        "    assert all(v == '1' for v in out)\n\n"
    ) + _pad(5)
    root = _make(
        tmp_path / "proj", {**{f"data/f{i}.txt": "1" for i in range(count)}, "test_x.py": test}
    )
    keep = tmp_path / "keep"
    proc, _ = _rustest(root, "--affected", "-n", "1", env=_env(RUSTEST_AFFECTED_KEEP=str(keep)))
    assert "no record of a complete run" in proc.stderr, proc.stdout + proc.stderr
    seen: set[str] = set()
    for part in keep.glob("*.bin"):
        entries = marshal.loads(part.read_bytes())[0]  # [(path, name, extra), ...]
        seen |= {os.path.basename(path) for path, name, _ in entries if name == "<opened>"}
    missing = [f"f{i}.txt" for i in range(count) if f"f{i}.txt" not in seen]
    assert not missing, f"{len(missing)} of {count} opens not recorded: {missing[:5]} ..."


def test_a_thread_calling_methods_as_a_test_ends_does_not_break_the_record(tmp_path: Path) -> None:
    """A session fixture's thread calls methods on objects made at import, a new method every
    fraction of a millisecond, while tests begin and end.  The recorder looked through the
    objects met since the last test as the thread added to them: ``Set changed size during
    iteration``, and the run was no record (a suite with a database client's heartbeat)."""
    methods = "".join(f"    def m{i}(self):\n        return 1\n\n" for i in range(40))
    files: dict[str, Content] = {
        "app.py": "class Thing:\n    def __init__(self):\n        for i in range(300):\n"
        f"            setattr(self, f'a{{i}}', i)\n\n{methods}\n"
        "THINGS = [Thing() for _ in range(40)]\nOTHERS = [Thing() for _ in range(40)]\n"
        "CALLS = [getattr(thing, f'm{i}') for i, thing in enumerate(OTHERS)]\n",
        "conftest.py": "import threading\nimport time\n\nimport pytest\n\nimport app\n\n\n"
        "@pytest.fixture(scope='session', autouse=True)\ndef _busy():\n"
        "    stop = threading.Event()\n\n    def spin():\n        while not stop.is_set():\n"
        "            for call in app.CALLS:\n                call()\n"
        "                time.sleep(0.0003)\n\n"
        "    thread = threading.Thread(target=spin, daemon=True)\n    thread.start()\n"
        "    yield\n    stop.set()\n    thread.join()\n",
        "test_many.py": "import app\n\n"
        + "".join(
            f"def test_{i}():\n    assert all(thing.m0() for thing in app.THINGS)\n\n"
            for i in range(120)
        ),
    }
    root = _make(tmp_path / "proj", {"pytest.ini": "[pytest]\n", **files})
    first, ran = _rustest(root, "--affected", "-n", "1")
    assert len(ran) == 120 and set(ran.values()) == {"passed"}, first.stdout + first.stderr
    second, _ = _rustest(root, "--affected", "-n", "1")
    assert "no record of a complete run" not in second.stderr, second.stderr


def test_a_fixture_that_sweeps_the_temporary_directory_does_not_run_everything(
    tmp_path: Path,
) -> None:
    """A session fixture makes its folder in the system's temporary directory and first
    deletes the folders of its kind whose owner is gone.  Another run's folder was there
    during the first run and is gone at the second (two sessions at once, a run that was
    stopped): that it came or went ran everything, every time."""
    prefix = f"rustest-sweep-{os.getpid()}-{tmp_path.name}-"
    conftest = (
        "import os, shutil, tempfile\nfrom pathlib import Path\n\nimport pytest\n\n"
        f"PREFIX = {prefix!r}\n\n\n"
        "@pytest.fixture(scope='session')\ndef service():\n"
        "    for folder in Path(tempfile.gettempdir()).glob(PREFIX + '*'):\n"
        "        if folder.is_dir() and not (folder / 'alive').exists():\n"
        "            shutil.rmtree(folder, ignore_errors=True)\n"
        "    folder = Path(tempfile.mkdtemp(prefix=PREFIX))\n"
        "    (folder / 'alive').write_text('1')\n    yield folder\n    shutil.rmtree(folder)\n"
    )
    tests = (
        "def test_a(service):\n    assert service.is_dir()\n\n"
        "def test_b(service):\n    assert (service / 'alive').read_text() == '1'\n\n"
        "def test_c():\n    assert True\n"
    )
    root = _make(
        tmp_path / "proj", {"pytest.ini": "[pytest]\n", "conftest.py": conftest, "test_s.py": tests}
    )
    system = Path(tempfile.gettempdir())
    alive, stale = system / f"{prefix}other", system / f"{prefix}stale"
    try:
        (alive / "sub").mkdir(parents=True)
        (alive / "alive").write_text("1")
        (stale / "sub").mkdir(parents=True)
        first, ran = _rustest(root, "--affected", "-n", "1")
        assert set(ran.values()) == {"passed"} and len(ran) == 3, first.stdout + first.stderr
        assert not stale.exists()
        shutil.rmtree(alive)
        second, again = _rustest(root, "--affected", "-n", "1")
        assert not again, f"{_affected_line(second)} ran={again}"
    finally:
        shutil.rmtree(alive, ignore_errors=True)
        shutil.rmtree(stale, ignore_errors=True)


def test_cached_properties_turn_the_events_back_on_once_a_test(tmp_path: Path) -> None:
    """300 objects with two cached properties in one test.  Each start of one turned every event
    back on, the other's too, which then did the same: once a call, and that stops every thread
    (a suite of them never finished recording)."""
    files: dict[str, Content] = {
        "conftest.py": (
            "import pathlib, sys\n\nCOUNT = [0]\n_restart = sys.monitoring.restart_events\n\n"
            "def _counted():\n    COUNT[0] += 1\n    _restart()\n\n"
            "sys.monitoring.restart_events = _counted\n\n"
            "def pytest_sessionfinish(session, exitstatus):\n"
            "    pathlib.Path(__file__).with_name('restarts.txt').write_text(str(COUNT[0]))\n"
        ),
        "app.py": (
            "import functools\n\nclass Thing:\n    @functools.cached_property\n"
            "    def size(self):\n        return 1\n\n    @functools.cached_property\n"
            "    def area(self):\n        return 1\n"
        ),
        "test_app.py": (
            "import app\n\ndef test_many():\n"
            "    things = [app.Thing() for _ in range(300)]\n"
            "    assert sum(thing.size + thing.area for thing in things) == 600\n\n"
        )
        + _pad(5),
    }
    root = _make(tmp_path / "proj", files)
    proc, _ = _rustest(root, "--affected", "-n", "1")
    assert "no record of a complete run" in proc.stderr, proc.stdout + proc.stderr
    restarts = int((root / "restarts.txt").read_text())
    assert restarts < 60, f"{restarts} restarts for 6 tests"


def test_data_read_through_the_resolved_path_of_a_linked_project(tmp_path: Path) -> None:
    """The project is reached through a junction or symlink; a test reads data by the real path."""
    real, link = tmp_path / "real", tmp_path / "link"
    _ = _make(
        real,
        {
            "data.json": "1",
            "app.py": (
                "import json\nfrom pathlib import Path\n\n"
                "DATA = Path(__file__).resolve().parent / 'data.json'\n\n"
                "def load():\n    return json.loads(DATA.read_text())\n"
            ),
            "test_app.py": "import app\n\ndef test_load():\n    assert app.load() == 1\n\n"
            + _pad(5),
        },
    )
    if sys.platform == "win32":  # a junction needs no privilege, a symlink does
        _ = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(real)], check=True, capture_output=True
        )
    else:
        link.symlink_to(real, target_is_directory=True)
    first, before = _rustest(link, "--affected", "-n", "1")
    assert "no record of a complete run" in first.stderr, first.stdout + first.stderr
    _put(real / "data.json", "2")
    second, ran = _rustest(link, "--affected", "-n", "1")
    _, truth = _rustest(link, "-n", "1")
    missed = _missed(before, ran, truth)
    assert not missed, f"--affected did not run {missed}: {_affected_line(second)} ran={ran}"


_NORECORD = {
    # An object in `sys.modules` whose `__getattr__` raises something else than AttributeError.
    "sys_modules_proxy": (
        "import sys\n\nclass Lazy:\n    def __getattr__(self, name):\n"
        "        raise RuntimeError('optional dependency missing')\n\n"
        "sys.modules['app_optional'] = Lazy()\n\ndef f():\n    return 1\n",
        "import app\n\ndef test_a():\n    assert app.f() == 1\n",
    ),
    # A class whose metaclass defines `__eq__` and no `__hash__`: the class is unhashable.
    "unhashable_metaclass": (
        "class Meta(type):\n    def __eq__(cls, other):\n        return cls is other\n\n"
        "class Thing(metaclass=Meta):\n    def __init__(self):\n        self.v = 1\n"
        "    def get(self):\n        return self.v\n",
        "import app\n\ndef test_a():\n    assert app.Thing().get() == 1\n",
    ),
}


@pytest.mark.parametrize("name", list(_NORECORD))
def test_unusual_project_objects_do_not_stop_recording(name: str, tmp_path: Path) -> None:
    """The first run is recorded, so the second, with no edit, has nothing to run."""
    app, test = _NORECORD[name]
    root = _make(tmp_path / "proj", {"app.py": app, "test_x.py": test})
    _ = _rustest(root, "--affected", "-n", "1")
    second, _ = _rustest(root, "--affected", "-n", "1")
    why = " ".join(_affected_line(second))
    assert "nothing" in why and "has changed" in why, second.stdout + second.stderr


def test_deleting_every_test_file_exits_like_a_plain_run(tmp_path: Path) -> None:
    """No test file left: a plain run exits 5 (no tests), and `--affected` must too."""
    r = _make(
        tmp_path / "p",
        {
            "mod.py": "def g():\n    return 1\n",
            "test_a.py": "import mod\ndef test_a():\n    assert mod.g() == 1\n",
            "tests/test_p.py": _PAD,
        },
    )
    h = _History(r, "-n", "1")
    _ = h.affected()
    (r / "test_a.py").unlink()
    (r / "tests" / "test_p.py").unlink()
    code, _, why, _ = h.affected()
    assert code == _plain_exit(r), f"--affected exits {code} ({why})"


def test_a_record_with_one_worker_count_is_not_reused_for_another(tmp_path: Path) -> None:
    """`-n 2` sets PYTEST_XDIST_WORKER, which `-n 1` does not: a test that reads it must run."""
    r = _make(
        tmp_path / "p",
        {
            "test_a.py": (
                "import os\ndef test_db_name():\n    assert 'db_' + "
                "os.environ.get('PYTEST_XDIST_WORKER', 'master') == 'db_master'\n"
            ),
            "test_p.py": _PAD,
        },
    )
    h = _History(r)
    _ = h.affected("-n", "1")
    missed, why, st, truth = h.check("-n", "2")
    assert not missed, f"missed {missed}; affected: {why} {st}; truth: {truth}"


def test_a_failure_shown_by_a_stopped_run_is_run_again(tmp_path: Path) -> None:
    """A run `-x` stopped is not recorded; after the edit is reverted, its failure must rerun."""
    g1 = "def g():\n    return 1\ndef k():\n    return 1\n"
    g2 = "def g():\n    return 2\ndef k():\n    return 2\n"
    r = _make(
        tmp_path / "p",
        {
            "mod.py": g1,
            "test_a.py": (
                "import mod\ndef test_a1():\n    assert mod.g() == 1\n"
                "def test_a2():\n    assert mod.k() == 1\n"
            ),
            "test_p.py": _PAD,
            "test_q.py": _PAD,
        },
    )
    h = _History(r, "-n", "1")
    _ = h.affected()
    _put(r / "mod.py", g2)
    _ = h.affected("-x")
    _put(r / "mod.py", g1)
    missed, why, st, truth = h.check()
    assert not missed, f"missed {missed}; affected: {why} {st}; truth: {truth}"


class _Keys:
    """A keyboard that saves ``src.py`` on the third look and quits on the sixtieth."""

    def __init__(self, files: _watch.Snapshot, src: str) -> None:
        self.files, self.src, self.looks = files, src, 0

    def raw(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()

    def read(self) -> str | None:
        self.looks += 1
        if self.looks == 3:
            self.files[self.src] = (2, 1)
        return "q" if self.looks > 60 else None

    def flush(self) -> None:
        pass

    def prompt(self, text: str) -> str | None:
        return None


def test_watch_a_test_file_save_does_not_cancel_the_owed_whole_run() -> None:
    """--watch: a test-file save that stops the whole run after an affected-first run must not
    leave that test file as the only run; the whole run is still owed."""
    root = os.path.abspath("/proj")

    def p(name: str) -> str:
        return os.path.join(root, name)

    files: _watch.Snapshot = {
        p(n): (1, 1) for n in ("src.py", "test_a.py", "test_b.py", "test_c.py")
    }
    ran: list[RunSpec] = []
    stopped = threading.Event()

    def run(spec: RunSpec) -> tuple[int, list[str]]:
        ran.append(spec)
        if spec.record and len(ran) > 1 and not stopped.is_set():  # the whole run after the edit
            stopped.set()
            files[p("test_c.py")] = (2, 1)  # the user saves a test file while it runs
            for _ in range(200):  # ... and the watch stops it (a Ctrl-C from its own thread)
                threading.Event().wait(0.05)
            return 1, ["test_b.py::test_broken_by_module_level_edit"]
        return 0, []

    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    _ = _watch.watch(
        run=run,
        scan_files=lambda: dict(files),
        is_test_file=_watch.test_file_matcher([]),
        paths=["."],
        rootdir=root,
        cwd=root,
        keyword=None,
        keys=_Keys(files, p("src.py")),
        out=io.StringIO(),
        clock=lambda: now[0],
        sleep=sleep,
        affected=lambda edited: ["test_a.py::test_calls_the_edited_function"],
        clear=False,
        dim=False,
    )
    assert stopped.is_set(), [s.why for s in ran]
    stop = next(i for i, s in enumerate(ran) if i and s.record)
    assert any(s.record for s in ran[stop + 1 :]), (
        f"the stopped whole run never ran again: {[(s.why, s.paths) for s in ran]}"
    )
