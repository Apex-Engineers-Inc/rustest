"""``--affected`` regression tests, round three: the recorder, record, command-line and
``--watch`` holes the third pair of reviews found.

The same oracle as ``test_affected_holes.py`` (whose helpers this file uses): record with
``rustest --affected``, apply an edit, run ``rustest --affected`` again, then a plain run as
ground truth; every test whose result changed must have been run by the second run.  Most cases
here are one shape: ``test_a`` calls project code that leaves state behind, ``test_b`` reads it,
and the edit changes what ``test_a`` leaves.

Documented limits are marked ``xfail``: a traceback's ``tb_lineno`` read by hand, state left in
the standard library's own classes and registries, and a process started while importing (which
runs everything every time).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, override

import pytest

from rustest._watch import RunSpec

from .helpers import run
from .test_affected_holes import (
    Content,
    _affected_line,
    _env,
    _History,
    _make,
    _oracle,
    _put,
    _rustest,
)
from .test_affected_holes2 import _PAD, Case, _apply, _pad
from .test_watch import Session, _p, _snap

_PAD12 = _pad(12)
_PADQ = _PAD.replace("test_p", "test_q")


def _ab(check: str) -> str:
    """``test_a`` runs ``app.setup()``, ``test_b`` runs *check*."""
    return f"\nimport app\ndef test_a():\n    app.setup()\ndef test_b():\n    {check}\n"


def _left(
    app: str, old: str, new: str, check: str, extra: dict[str, Content] | None = None
) -> Case:
    """The ``_ab`` shape; the edit puts *new* for *old* in ``app.py``."""
    files: dict[str, Content] = {"app.py": app, "test_app.py": _ab(check), "test_pad.py": _PAD12}
    return Case({**files, **(extra or {})}, {"app.py": app.replace(old, new)})


_BOOM = "def boom():\n    raise ValueError('x')\n"
_REG = {
    "registry.py": "MODELS = []\n",
    "models.py": "import registry\nregistry.MODELS.append('user')\n",
}
_MODELS = {
    **_REG,
    "test_models.py": "import models\ndef test_user_model():\n    assert 1\n",
    "test_registry.py": (
        "import registry\ndef test_user_registered():\n    assert 'user' in registry.MODELS\n"
    ),
    "test_p.py": _PAD,
    "test_q.py": _PADQ,
}
_MODE = "import os\nMODE = os.environ.get('APP_MODE', 'prod')\n"
_SYS_PATH = "sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'lib'))\n"

CASES: dict[str, Case] = {
    # A module-level `array.array` changed in place.
    "array_counter": _left(
        "import array\nCOUNTS = array.array('i', [0, 0])\n\ndef setup():\n    COUNTS[0] += 1\n",
        "+= 1",
        "+= 2",
        "assert app.COUNTS[0] == 1",
    ),
    # An atomic write: `open('out.tmp', 'w')`, then `os.replace` to the file test_b reads.
    "atomic_write_replace": _left(
        "import os\n\ndef setup():\n    with open('out.tmp', 'w') as f:\n        f.write('1')\n"
        "    os.replace('out.tmp', 'out.txt')\n",
        "write('1')",
        "write('2')",
        "assert open('out.txt').read() == '1'",
    ),
    # A lookup table of over 2048 items changed in place.
    "budget_single_table": _left(
        "PRICES = {f'sku{i}': i for i in range(3000)}\n\ndef price(k):\n    return PRICES[k]\n\n"
        "def setup():\n    PRICES['sku1'] = 0\n",
        "PRICES['sku1'] = 0",
        "PRICES['sku1'] = 5",
        "assert app.price('sku1') == 0",
    ),
    # A big table defined first uses up what is looked at; a small dict after it changes.
    "budget_used_by_earlier_global": _left(
        "TABLE = {i: (i, i * 2) for i in range(1500)}\nSETTINGS = {'mode': 'slow'}\n\n"
        "def setup():\n    SETTINGS['mode'] = 'fast'\n\ndef mode():\n    return SETTINGS['mode']\n",
        "= 'fast'",
        "= 'quick'",
        "assert app.mode() == 'fast'",
    ),
    # A class made by a factory, kept in a registry dict, gets a class attribute set.
    "class_in_container": _left(
        "def make(name):\n    return type(name, (), {'delimiter': ','})\n\n"
        "REGISTRY = {'csv': make('Csv')}\n\ndef setup():\n    REGISTRY['csv'].delimiter = ';'\n",
        "= ';'",
        "= '|'",
        "assert app.REGISTRY['csv'].delimiter == ';'",
    ),
    # The state pattern: `__class__` assigned on a module-level object.
    "class_swapped_on_object": _left(
        "class Idle:\n    def status(self):\n        return 'idle'\n\nclass Up(Idle):\n"
        "    def status(self):\n        return 'up'\n\nclass Down(Idle):\n    def status(self):\n"
        "        return 'down'\n\nconn = Idle()\n\ndef setup():\n    conn.__class__ = Up\n",
        "= Up\n",
        "= Down\n",
        "assert app.conn.status() == 'up'",
    ),
    # A once-decorator keeps its result on a `SimpleNamespace` in a closure cell.
    "closure_holds_namespace": _left(
        "import types\n\ndef once(fn):\n    box = types.SimpleNamespace(v=None)\n"
        "    def wrapper():\n        if box.v is None:\n            box.v = fn()\n"
        "        return box.v\n    return wrapper\n\n@once\ndef config():\n    return _load()\n\n"
        "def _load():\n    return {'mode': 'a'}\n\ndef mode():\n    return config()['mode']\n\n"
        "def setup():\n    _ = mode()\n",
        "{'mode': 'a'}",
        "{'mode': 'b'}",
        "assert app.config() == {'mode': 'a'}",
    ),
    # A counter closure (`nonlocal n`) kept in a module-level dict.
    "closure_in_container": _left(
        "def make_counter():\n    n = 0\n    def inc():\n        nonlocal n\n        n += 1\n"
        "        return n\n    return inc\n\nCOUNTERS = {'req': make_counter()}\n\n"
        "def setup():\n    COUNTERS['req']()\n",
        "    COUNTERS['req']()\n",
        "    COUNTERS['req']()\n    COUNTERS['req']()\n",
        "assert app.COUNTERS['req']() == 2",
    ),
    # A `ContextVar`'s value (its default dict) changed in place.
    "contextvar_value_mutated": _left(
        "import contextvars\nctx = contextvars.ContextVar('ctx', default={})\n\n"
        "def setup():\n    ctx.get()['user'] = 'x'\n",
        "= 'x'",
        "= 'y'",
        "assert app.ctx.get()['user'] == 'x'",
    ),
    # `shutil.copy2` writes the file test_b reads (CopyFile2 on Windows, no `open`).
    "copy2_written": _left(
        "import shutil\n\ndef setup():\n    shutil.copy2('a.txt', 'out.txt')\n",
        "'a.txt'",
        "'b.txt'",
        "assert open('out.txt').read() == 'a'",
        {"a.txt": "a", "b.txt": "b"},
    ),
    # Project code calls `os.chdir` and does not restore it; test_b opens a relative path.
    "cwd": _left(
        "import os\n\ndef setup():\n    os.chdir(os.path.join(os.path.dirname(__file__), 'd1'))\n",
        "'d1'",
        "'d2'",
        "assert open('x.txt').read() == '1'",
        {"d1/x.txt": "1", "d2/x.txt": "2"},
    ),
    # A data descriptor keeps per-instance values in a `WeakKeyDictionary`.
    "descriptor_storage": _left(
        "import weakref\n\nclass Field:\n    def __init__(self, default):\n"
        "        self.default = default\n        self.values = weakref.WeakKeyDictionary()\n"
        "    def __get__(self, obj, kind=None):\n"
        "        return self if obj is None else self.values.get(obj, self.default)\n"
        "    def __set__(self, obj, value):\n        self.values[obj] = value\n\n"
        "class Settings:\n    debug = Field(False)\n\nsettings = Settings()\n\n"
        "def setup():\n    settings.debug = True\n",
        "    settings.debug = True\n",
        "    pass\n",
        "assert app.settings.debug is True",
    ),
    # `gc.disable()` from project code.
    "gc_disabled": _left(
        "import gc\n\ndef setup():\n    gc.disable()\n",
        "disable",
        "enable",
        "import gc; assert not gc.isenabled()",
    ),
    # An id sequence written as a generator.
    "generator_sequence": _left(
        "def _seq():\n    n = 0\n    while True:\n        n += 1\n        yield n\n\n"
        "_ids = _seq()\n\ndef next_id():\n    return next(_ids)\n\ndef setup():\n    next_id()\n",
        "    next_id()\n",
        "    next_id()\n    next_id()\n",
        "assert app.next_id() == 2",
    ),
    # A module-level `itertools.cycle`.
    "itertools_cycle": _left(
        "import itertools\n_colors = itertools.cycle(['red', 'green', 'blue'])\n\n"
        "def color():\n    return next(_colors)\n\ndef setup():\n    color()\n",
        "    color()\n",
        "    pass\n",
        "assert app.color() == 'green'",
    ),
    # A module first imported inside test_a, whose object test_a then changes.
    "lazy_import_object_attribute": _left(
        "def setup():\n    import backend\n    backend.CONN.url = 'db://1'\n",
        "db://1",
        "db://2",
        "import backend; assert backend.CONN.url == 'db://1'",
        {
            "backend.py": "class Conn:\n    def __init__(self):\n        self.url = None\n\nCONN = Conn()\n"
        },
    ),
    # The same, with the object in a list and changed through a method.
    "lazy_import_object_in_container": _left(
        "def setup():\n    import plugins\n    plugins.REGISTRIES[0].add('x')\n",
        "'x'",
        "'y'",
        "import plugins; assert plugins.REGISTRIES[0].items == ['x']",
        {
            "plugins.py": "class Registry:\n    def __init__(self):\n        self.items = []\n"
            "    def add(self, x):\n        self.items.append(x)\n\nREGISTRIES = [Registry()]\n"
        },
    ),
    # test_a writes a file into an existing directory that test_b lists.
    "listed_dir_written": _left(
        "import os, shutil\n\ndef setup():\n    for n in os.listdir('out'):\n"
        "        os.remove(os.path.join('out', n))\n"
        "    open(os.path.join('out', 'report.txt'), 'w').close()\n",
        "report.txt",
        "summary.txt",
        "import os; assert os.listdir('out') == ['report.txt']",
        {"out/keep.txt": "k"},
    ),
    # A logging handler's level changed through the logger.
    "logging_handler_state": _left(
        "import io, logging\nSTREAM = io.StringIO()\n"
        "logging.getLogger('app').addHandler(logging.StreamHandler(STREAM))\n\n"
        "def setup():\n    for h in logging.getLogger('app').handlers:\n"
        "        h.setLevel(logging.ERROR)\n\ndef notify(m):\n    logging.getLogger('app').warning(m)\n",
        "logging.ERROR",
        "logging.WARNING",
        "app.notify('hi'); assert 'hi' not in app.STREAM.getvalue()",
    ),
    # A module global holding a module is rebound to another module.
    "module_global_rebound": _left(
        "import json, pickle\nserializer = json\n\ndef dump(x):\n    return serializer.dumps(x)\n\n"
        "def setup():\n    global serializer\n    serializer = pickle\n",
        "= pickle",
        "= json",
        "assert isinstance(app.dump({}), bytes)",
    ),
    # A `SimpleNamespace` in a module-level list gets an attribute set.
    "namespace_in_container": _left(
        "import types\nSTATE = [types.SimpleNamespace(ready=False)]\n\n"
        "def setup():\n    STATE[0].ready = True\n",
        "    STATE[0].ready = True\n",
        "    pass\n",
        "assert app.STATE[0].ready",
    ),
    # test_a writes a file; test_b only asks whether it exists.
    "probe_written_file": _left(
        "import os, shutil\n\ndef setup():\n    shutil.rmtree('out', ignore_errors=True)\n"
        "    os.makedirs('out')\n    open(os.path.join('out', 'report.txt'), 'w').close()\n",
        "report.txt",
        "summary.txt",
        "from pathlib import Path; assert Path('out/report.txt').exists()",
    ),
    # A seeded `random.Random` subclass.
    "random_subclass": _left(
        "import random\n\nclass Dice(random.Random):\n    pass\n\n_dice = Dice(7)\n\n"
        "def roll():\n    return _dice.randint(1, 1000000)\n\ndef setup():\n    roll()\n",
        "    roll()\n",
        "    pass\n",
        "import random; r = random.Random(7); r.randint(1, 1000000); "
        "assert app.roll() == r.randint(1, 1000000)",
    ),
    # `sys.setrecursionlimit` from project code.
    "recursion_limit": _left(
        "import sys\n\ndef setup():\n    sys.setrecursionlimit(5000)\n",
        "5000",
        "6000",
        "import sys; assert sys.getrecursionlimit() == 5000",
    ),
    # `shutil.move` of a written file to the one test_b reads.
    "shutil_move_written": _left(
        "import shutil\n\ndef setup():\n    open('o.tmp', 'w').write('1')\n"
        "    shutil.move('o.tmp', 'moved.txt')\n",
        "write('1')",
        "write('2')",
        "assert open('moved.txt').read() == '1'",
    ),
    # `socket.setdefaulttimeout` from project code.
    "socket_default_timeout": _left(
        "import socket\n\ndef setup():\n    socket.setdefaulttimeout(5)\n",
        "(5)",
        "(7)",
        "import socket; assert socket.getdefaulttimeout() == 5",
    ),
    # test_a writes a sqlite3 database that test_b reads.
    "sqlite_written": _left(
        "import sqlite3\n\ndef setup():\n    c = sqlite3.connect('data.db')\n"
        "    c.execute('create table if not exists t (v)')\n    c.execute('delete from t')\n"
        "    c.execute(\"insert into t values ('1')\")\n    c.commit(); c.close()\n",
        "values ('1')",
        "values ('2')",
        "import sqlite3; c = sqlite3.connect('data.db'); "
        "assert c.execute('select v from t').fetchall() == [('1',)]; c.close()",
    ),
    # test_a builds `stage/` and renames it to the `build/` test_b lists.
    "staged_dir_renamed": _left(
        "import os, shutil\n\ndef setup():\n    shutil.rmtree('build', ignore_errors=True)\n"
        "    os.makedirs('stage/x')\n    os.replace('stage', 'build')\n",
        "stage/x",
        "stage/y",
        "import os; assert sorted(os.listdir('build')) == ['x']",
    ),
    # A project class registered with a standard-library ABC.
    "stdlib_abc_register": _left(
        "from collections.abc import Sequence, Mapping\n\nclass Bag:\n    pass\n\n"
        "def setup():\n    Sequence.register(Bag)\n",
        "Sequence.register",
        "Mapping.register",
        "from collections.abc import Sequence; assert isinstance(app.Bag(), Sequence)",
    ),
    # A class attribute set on a standard-library class.
    "stdlib_class_attribute": _left(
        "import logging\n\ndef setup():\n    logging.Formatter.default_msec_format = '%s.%03d'\n",
        "'%s.%03d'",
        "'%s,%03d'",
        "import logging; r = logging.makeLogRecord({'created': 0.5, 'msecs': 500}); "
        "assert logging.Formatter().formatTime(r).endswith('.500')",
    ),
    # The same: `string.Template.delimiter`, read by a later subclass.
    "stdlib_class_attribute_template": _left(
        "import string\n\ndef setup():\n    string.Template.delimiter = '%'\n",
        "'%'",
        "'#'",
        "import string\n    class T(string.Template): pass\n"
        "    assert T('%x').substitute(x=1) == '1'",
    ),
    # `mimetypes.add_type`: a registry in a standard-library module.
    "stdlib_mimetypes": _left(
        "import mimetypes\n\ndef setup():\n    mimetypes.add_type('text/x-foo', '.foo')\n",
        "'text/x-foo'",
        "'text/x-bar'",
        "import mimetypes; assert mimetypes.guess_type('a.foo')[0] == 'text/x-foo'",
    ),
    # `logging.addLevelName`: a dict in a standard-library module.
    "stdlib_module_registry": _left(
        "import logging\n\ndef setup():\n    logging.addLevelName(25, 'NOTICE')\n",
        "'NOTICE'",
        "'NOTE'",
        "import logging; assert logging.getLevelName(25) == 'NOTICE'",
    ),
    # A `threading.Event` in a module-level dict, set by project code.
    "stdlib_object_in_container": _left(
        "import threading\nEVENTS = {'ready': threading.Event()}\n\n"
        "def setup():\n    EVENTS['ready'].set()\n",
        "    EVENTS['ready'].set()\n",
        "    pass\n",
        "assert app.EVENTS['ready'].is_set()",
    ),
    # A module-level `io.StringIO` written by project code.
    "stringio_buffer": _left(
        "import io\nLOG = io.StringIO()\n\ndef setup():\n    LOG.write('a')\n",
        "write('a')",
        "write('b')",
        "assert app.LOG.getvalue() == 'a'",
    ),
    # Project code rewrites `sys.argv`; test_b parses it.
    "sys_argv": _left(
        "import sys, argparse\n\ndef parse():\n    p = argparse.ArgumentParser()\n"
        "    p.add_argument('--fast', action='store_true')\n    return p.parse_known_args()[0]\n\n"
        "def setup():\n    sys.argv[1:] = ['--fast']\n",
        "= ['--fast']",
        "= []",
        "assert app.parse().fast",
    ),
    # A filter registered into an installed package's registry (jinja2's `FILTERS`).
    "third_party_registry": _left(
        "import jinja2.filters\n\ndef setup():\n    jinja2.filters.FILTERS['shout'] = str.upper\n",
        "str.upper",
        "str.lower",
        "import jinja2; "
        "assert jinja2.Environment().from_string('{{ \"a\"|shout }}').render() == 'A'",
    ),
    # A script test_a runs in a subprocess writes the file test_b reads; the script changes.
    "subprocess_wrote": Case(
        {
            "app.py": "import subprocess, sys\n\ndef setup():\n"
            "    subprocess.run([sys.executable, 'gen.py'], check=True)\n",
            "gen.py": "open('gen.out', 'w').write('1')\n",
            "test_app.py": _ab("assert open('gen.out').read() == '1'"),
            "test_pad.py": _PAD12,
        },
        {"gen.py": "open('gen.out', 'w').write('2')\n"},
    ),
    # test_a stores a value with `request.config.cache.set`; test_b reads it.
    "pytest_cache_between_tests": Case(
        {
            "app.py": "def compute():\n    return 1\n",
            "test_app.py": (
                "import app\ndef test_a(request):\n"
                "    request.config.cache.set('k', app.compute())\n"
                "def test_b(request):\n    assert request.config.cache.get('k', None) == 1\n"
            ),
            "test_pad.py": _PAD12,
        },
        {"app.py": "def compute():\n    return 2\n"},
    ),
    # `pytest.raises(...).traceback[-1].lineno`; a comment above the function moves it.
    "lines_excinfo_traceback": Case(
        {
            "app.py": _BOOM,
            "test_app.py": (
                "import pytest, app\ndef test_b():\n    with pytest.raises(ValueError) as e:\n"
                "        app.boom()\n    assert e.traceback[-1].lineno == 1\n"
            ),
            "test_pad.py": _PAD12,
        },
        {"app.py": "# moved\n" + _BOOM},
    ),
    # `sys.exc_info()[2]` walked to `tb_lineno` by hand.
    "lines_tb_lineno": Case(
        {
            "app.py": _BOOM,
            "test_app.py": (
                "import sys, app\ndef test_b():\n    try:\n        app.boom()\n"
                "    except ValueError:\n        tb = sys.exc_info()[2]\n"
                "    while tb.tb_next: tb = tb.tb_next\n    assert tb.tb_lineno == 2\n"
            ),
            "test_pad.py": _PAD12,
        },
        {"app.py": "# moved\n" + _BOOM},
    ),
    # A `pytest.warns` record's `.lineno`.
    "lines_warning_record": Case(
        {
            "app.py": "import warnings\ndef old():\n    warnings.warn('x', DeprecationWarning)\n",
            "test_app.py": (
                "import pytest, app\ndef test_b():\n"
                "    with pytest.warns(DeprecationWarning) as rec:\n        app.old()\n"
                "    assert rec[0].lineno == 3\n"
            ),
            "test_pad.py": _PAD12,
        },
        {
            "app.py": "import warnings\n# moved\ndef old():\n    warnings.warn('x', DeprecationWarning)\n"
        },
    ),
    # `os.path.getsize` of a project data file.
    "getsize_frozen_genericpath": Case(
        {
            "app.py": "import os\n\ndef size():\n"
            "    return os.path.getsize(os.path.join(os.path.dirname(__file__), 'data.bin'))\n",
            "data.bin": "abc",
            "test_app.py": "import app\ndef test_b():\n    assert app.size() == 3\n",
            "test_pad.py": _PAD12,
        },
        {"data.bin": "four"},
    ),
    # `Path.copy` (3.14) of a template.
    "pathlib_copy_unrecorded": Case(
        {
            "app.py": "import os\nfrom pathlib import Path\n"
            "HERE = Path(os.path.dirname(os.path.abspath(__file__)))\n\n"
            "def install(target):\n    return (HERE / 'template.ini').copy(target / 'app.ini')\n",
            "template.ini": "mode=a",
            "test_app.py": "import app\ndef test_b(tmp_path):\n"
            "    assert app.install(tmp_path).read_text() == 'mode=a'\n",
            "test_pad.py": _PAD12,
        },
        {"template.ini": "mode=b"},
    ),
    # A test checks that a script compiles with `py_compile.compile(path, doraise=True)`.
    "py_compile_read": Case(
        {
            "app.py": "",
            "scripts/tool.py": "def main():\n    pass\n",
            "test_app.py": "import py_compile, os\ndef test_b():\n"
            "    py_compile.compile(os.path.join(os.path.dirname(__file__), 'scripts', 'tool.py'),"
            " doraise=True)\n",
            "test_pad.py": _PAD12,
        },
        {"scripts/tool.py": "def main(:\n    pass\n"},
    ),
    # Project code under `tests/data/site-packages/` (a packaging tool's fixture tree).
    "site_packages_dir_in_project": Case(
        {
            "tests/data/site-packages/fakepkg/__init__.py": "def value():\n    return 1\n",
            "tests/test_fake.py": "import os, sys\n"
            "sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'data', 'site-packages'))\n"
            "import fakepkg\ndef test_b():\n    assert fakepkg.value() == 1\n",
            "tests/test_pad.py": _PAD12,
        },
        {"tests/data/site-packages/fakepkg/__init__.py": "def value():\n    return 2\n"},
    ),
    # A deleted test file was the one whose import filled a registry another test reads.
    "deleted_test_file_was_the_importer": Case(_MODELS, {"test_models.py": None}),
    # The same, the file renamed and its import dropped on the way.
    "deleted_test_file_renamed_without_the_import": Case(
        _MODELS,
        {"test_models.py": None, "test_user.py": "def test_user_model():\n    assert 1\n"},
    ),
    # An import moved above the statement that sets the environment it reads.
    "import_moved_above_its_configuration": Case(
        {
            "app.py": _MODE,
            "test_a.py": "import os\nos.environ['APP_MODE'] = 'test'\nimport app\n\n"
            "def test_mode():\n    assert app.MODE == 'test'\n",
            "test_p.py": _PAD,
            "test_q.py": _PADQ,
        },
        {
            "test_a.py": "import os\nimport app\nos.environ['APP_MODE'] = 'test'\n\n"
            "def test_mode():\n    assert app.MODE == 'test'\n"
        },
    ),
    # An import moved above the `sys.path.insert` it needs.
    "import_moved_above_sys_path_insert": Case(
        {
            "lib/helper.py": "def h():\n    return 1\n",
            "test_b.py": "import sys, os\n" + _SYS_PATH + "import helper\n\n"
            "def test_h():\n    assert helper.h() == 1\n",
            "test_p.py": _PAD,
            "test_q.py": _PADQ,
        },
        {
            "test_b.py": "import sys, os\nimport helper\n" + _SYS_PATH + "\n"
            "def test_h():\n    assert helper.h() == 1\n"
        },
    ),
    # The same edit in conftest.py.
    "import_moved_in_conftest": Case(
        {
            "app.py": _MODE,
            "conftest.py": "import os\nos.environ['APP_MODE'] = 'test'\nimport app\n",
            "test_a.py": "import app\n\ndef test_mode():\n    assert app.MODE == 'test'\n",
            "test_p.py": _PAD,
            "test_q.py": _PADQ,
        },
        {"conftest.py": "import os\nimport app\nos.environ['APP_MODE'] = 'test'\n"},
    ),
}


def _limit(reason: str) -> list[pytest.MarkDecorator]:
    return [pytest.mark.xfail(strict=True, reason=f"documented limit: {reason}")]


_MARKS: dict[str, list[pytest.MarkDecorator]] = {
    "lines_tb_lineno": _limit("a traceback's tb_lineno read by hand"),
    "stdlib_class_attribute": _limit("a class attribute set on a standard-library class"),
    "stdlib_class_attribute_template": _limit("a class attribute set on a standard-library class"),
    "stdlib_mimetypes": _limit("a registry in a standard-library module"),
    "pathlib_copy_unrecorded": [
        pytest.mark.skipif(sys.version_info < (3, 14), reason="Path.copy is new in Python 3.14")
    ],
}


@pytest.mark.parametrize(
    "name", [pytest.param(name, id=name, marks=_MARKS.get(name, [])) for name in CASES]
)
def test_the_changed_test_is_run(name: str, tmp_path: Path) -> None:
    if name == "third_party_registry":
        _ = pytest.importorskip("jinja2")
    case = CASES[name]
    _oracle(tmp_path, case.files, _apply(case.edit))


# ---- the other direction: a test that fails only under --affected ----------------------------

_PQ: dict[str, Content] = {"test_p.py": _PAD, "test_q.py": _PADQ}

_WRONG: dict[str, tuple[dict[str, Content], dict[str, Content]]] = {
    # A lazy proxy (`__getattribute__`) in a module's globals is built before the test's setenv.
    "lazy_proxy_evaluated": (
        {
            "app.py": "import os\n\nclass Lazy:\n    def __init__(self, make):\n"
            "        object.__setattr__(self, '_make', make)\n"
            "        object.__setattr__(self, '_obj', None)\n"
            "    def __getattribute__(self, name):\n"
            "        obj = object.__getattribute__(self, '_obj')\n        if obj is None:\n"
            "            obj = object.__getattribute__(self, '_make')()\n"
            "            object.__setattr__(self, '_obj', obj)\n        return getattr(obj, name)\n\n"
            "class Settings:\n    def __init__(self):\n"
            "        self.mode = os.environ.get('APP_MODE', 'dev')\n\nsettings = Lazy(Settings)\n",
            "test_app.py": "import app\ndef test_mode(monkeypatch):\n"
            "    monkeypatch.setenv('APP_MODE', 'prod')\n    assert app.settings.mode == 'prod'\n",
            "test_pad.py": _PAD12,
        },
        {},
    ),
    # A module made lazy with `importlib.util.LazyLoader` must stay unloaded.
    "lazyloader_forced": (
        {
            "app.py": "import importlib.util, sys\nLOADS = []\n\ndef lazy(name):\n"
            "    spec = importlib.util.find_spec(name)\n"
            "    spec.loader = importlib.util.LazyLoader(spec.loader)\n"
            "    m = importlib.util.module_from_spec(spec)\n    sys.modules[name] = m\n"
            "    spec.loader.exec_module(m)\n    return m\n\nheavy = lazy('heavy')\n",
            "heavy.py": "import app\napp.LOADS.append(1)\nVALUE = 3\n",
            "test_app.py": "import app\ndef test_not_loaded_yet():\n    assert app.LOADS == []\n"
            "def test_use():\n    assert app.heavy.VALUE == 3\n",
            "test_pad.py": _PAD12,
        },
        {},
    ),
    # test_a initialises state test_b needs; an edit to what only test_b calls narrows to it.
    "narrowed_run_without_setup_test": (
        {
            "app.py": "CONFIG = {}\n\ndef init():\n    CONFIG['x'] = 1\n\n"
            "def get_x():\n    return CONFIG['x']\n",
            "test_app.py": "import app\ndef test_a():\n    app.init()\n"
            "def test_b():\n    assert app.get_x() == 1\n",
            "test_pad.py": _PAD12,
        },
        {
            "app.py": "CONFIG = {}\n\ndef init():\n    CONFIG['x'] = 1\n\n"
            "def get_x():\n    return CONFIG['x'] * 1\n"
        },
    ),
    # The same with a module global, an environment variable and a class attribute.
    "order_dependent_module_global": (
        {
            "state.py": "READY = False\ndef check():\n    return READY\n",
            "test_a.py": "import state\ndef test_setup():\n    state.READY = True\n",
            "test_b.py": "import state\ndef test_uses():\n    assert state.check()\n",
            **_PQ,
        },
        {"state.py": "READY = False\ndef check():\n    return READY == True\n"},
    ),
    "order_dependent_environment": (
        {
            "cfg.py": "import os\ndef mode():\n    return os.environ.get('MODE')\n",
            "test_a.py": "import os\ndef test_setup():\n    os.environ['MODE'] = 'x'\n",
            "test_b.py": "import cfg\ndef test_uses():\n    assert cfg.mode() == 'x'\n",
            **_PQ,
        },
        {"cfg.py": "import os\ndef mode():\n    return os.environ.get('MODE', None)\n"},
    ),
    "order_dependent_class_attribute": (
        {
            "svc.py": "class Svc:\n    token = None\n    @classmethod\n    def ok(cls):\n"
            "        return cls.token is not None\n",
            "test_a.py": "import svc\ndef test_login():\n    svc.Svc.token = 't'\n",
            "test_b.py": "import svc\ndef test_uses():\n    assert svc.Svc.ok()\n",
            **_PQ,
        },
        {
            "svc.py": "class Svc:\n    token = None\n    @classmethod\n    def ok(cls):\n"
            "        return bool(cls.token is not None)\n"
        },
    ),
}


@pytest.mark.parametrize("name", list(_WRONG))
def test_no_test_fails_only_under_affected(name: str, tmp_path: Path) -> None:
    """Recording, or a run narrowed by an edit, must not fail a test a plain run passes."""
    files, edit = _WRONG[name]
    root = _make(tmp_path / "proj", files)
    bad: list[str] = []
    for change in [{}, edit] if edit else [{}]:  # the record, then the edit
        _apply(dict(change))(root)
        proc, got = _rustest(root, "--affected", "-n", "1")
        plain = _rustest(root, "-n", "1")[1]
        bad += [
            f"{t} {s} (plain: {plain.get(t)})"
            for t, s in got.items()
            if s in ("failed", "error") and plain.get(t) == "passed"
        ]
        if "could not record" in proc.stdout + proc.stderr:
            bad.append(f"could not record: {proc.stderr.strip()[-300:]}")
    assert not bad, bad


@pytest.mark.parametrize(
    ("label", "files", "polluting"),
    [
        (
            "environment",
            {
                "cfg.py": "import os\ndef mode():\n    return os.environ.get('MODE', 'default')\n",
                "test_a.py": "import os\ndef test_a():\n    assert 1\n",
                "test_b.py": "import cfg\ndef test_b():\n    assert cfg.mode() == 'default'\n",
            },
            {"test_a.py": "import os\ndef test_a():\n    os.environ['MODE'] = 'debug'\n"},
        ),
        (
            "module_global",
            {
                "state.py": "CACHE = {}\ndef user():\n    return CACHE.get('user', 'fresh')\n",
                "test_a.py": "import state\ndef test_a():\n    assert 1\n",
                "test_b.py": "import state\ndef test_b():\n    assert state.user() == 'fresh'\n",
            },
            {"test_a.py": "import state\ndef test_a():\n    state.CACHE['user'] = 'stale'\n"},
        ),
    ],
)
def test_a_failure_an_earlier_test_causes_is_not_cleared_by_running_it_alone(
    label: str, files: dict[str, Content], polluting: dict[str, Content], tmp_path: Path
) -> None:
    """test_a starts leaving state that fails test_b; with no further edit, test_b must not
    pass in a run that leaves test_a out."""
    root = _make(tmp_path / "p", {**files, "test_p.py": _PAD, "test_q.py": _PADQ})
    h = _History(root, "-n", "1")
    _ = h.affected()
    _apply(dict(polluting))(root)
    _ = h.affected()
    missed, why, st, truth = h.check()
    b = "test_b.py::test_b"
    assert not missed and not (st.get(b) == "passed" and truth.get(b) == "failed"), (
        f"[{label}] missed {missed}; affected: {why} {st}; truth: {truth}"
    )


_LEVEL = (
    "import pytest\ndef pytest_addoption(parser):\n    parser.addoption('--level', default='1')\n"
    "@pytest.fixture\ndef level(request):\n    return int(request.config.getoption('--level'))\n"
)
_RUNSLOW = (
    "import pytest\ndef pytest_addoption(parser):\n"
    "    parser.addoption('--runslow', action='store_true', default=False, help='run slow tests')\n"
    "def pytest_configure(config):\n"
    "    config.addinivalue_line('markers', 'slow: mark test as slow to run')\n"
    "def pytest_collection_modifyitems(config, items):\n"
    "    if config.getoption('--runslow'):\n        return\n"
    "    skip_slow = pytest.mark.skip(reason='need --runslow option to run')\n"
    "    for item in items:\n        if 'slow' in item.keywords:\n"
    "            item.add_marker(skip_slow)\n"
)


@pytest.mark.parametrize(
    ("conftest", "test", "option"),
    [
        pytest.param(_LEVEL, "def test_a(level):\n    assert level < 2\n", "--level=2", id="level"),
        pytest.param(
            _RUNSLOW,
            "import pytest\n@pytest.mark.slow\ndef test_a():\n    assert 0, 'slow test is broken'\n",
            "--runslow",
            id="runslow",
        ),
    ],
)
def test_a_conftest_option_is_part_of_the_record_key(
    conftest: str, test: str, option: str, tmp_path: Path
) -> None:
    """A record made without a conftest's own option is not reused for a run with it."""
    root = _make(tmp_path / "p", {"conftest.py": conftest, "test_a.py": test, "test_p.py": _PAD})
    _ = _rustest(root, "--affected", "-n", "1")
    proc, ran = _rustest(root, "--affected", "-n", "1", option)
    _, truth = _rustest(root, "-n", "1", option)
    t = "test_a.py::test_a"
    assert not (truth.get(t) == "failed" and t not in ran), (
        f"--affected {option} ran {ran} ({_affected_line(proc)}); a plain run fails {t}"
    )


_G1, _G2 = "def g():\n    return 1\n", "def g():\n    return 2\n"


@pytest.mark.parametrize(
    ("files", "args", "env"),
    [
        pytest.param(
            {"test_b.py": "import mod\ndef test_b():\n    assert mod.g()\n"},
            ("-x",),
            {},
            id="x_stops_a_run_of_everything",
        ),
        pytest.param(
            {
                "test_z.py": "import os, mod\ndef test_z():\n    mod.g()\n"
                "    if os.environ.get('STOPNOW'):\n        raise KeyboardInterrupt\n",
                "test_p.py": _PAD,
                "test_q.py": _PADQ,
            },
            (),
            {"STOPNOW": "1"},
            id="ctrl_c_in_a_narrowed_run",
        ),
    ],
)
def test_a_failure_shown_by_a_stopped_run_is_run_again_after_the_revert(
    files: dict[str, Content], args: tuple[str, ...], env: dict[str, str], tmp_path: Path
) -> None:
    """Break mod.g (test_a fails, shown), stop the run, revert: test_a must run again."""
    root = _make(
        tmp_path / "p",
        {
            "mod.py": _G1,
            "test_a.py": "import mod\ndef test_a():\n    assert mod.g() == 1\n",
            **files,
        },
    )
    h = _History(root, "-n", "1")
    _ = h.affected()
    _put(root / "mod.py", _G2)
    _ = h.affected(*args, env=_env(**env))
    _put(root / "mod.py", _G1)
    missed, why, st, truth = h.check()
    assert not missed, f"missed {missed}; affected: {why} {st}; truth: {truth}"


_DB = (
    "import os\ndef dbname():\n    w = os.environ.get('PYTEST_XDIST_WORKER')\n"
    "    return 'main' if w is None else 'db_' + w\n"
)


@pytest.mark.parametrize(
    ("test", "edit"),
    [
        pytest.param(
            "import src\ndef test_db():\n    assert src.dbname()\n",
            _DB.replace("'db_' + w", "'db_' + w[5]"),
            id="edit_breaks_the_per_worker_branch",
        ),
        pytest.param(
            "import src\ndef test_db():\n    assert src.dbname().startswith('db_gw')\n",
            _DB.replace("'db_' + w", "'db_' + w  # same"),
            id="test_expects_a_per_worker_name",
        ),
    ],
)
def test_a_narrowed_run_of_a_pool_keeps_the_xdist_environment(
    test: str, edit: str, tmp_path: Path
) -> None:
    """`-n 2` narrowed to one file still runs with `PYTEST_XDIST_WORKER` set."""
    root = _make(
        tmp_path / "p",
        {
            "src.py": _DB,
            "test_db.py": test,
            "test_p.py": _PAD,
            "test_q.py": _PADQ,
            "test_r.py": _PAD.replace("test_p", "test_r"),
        },
    )
    h = _History(root, "-n", "2")
    _ = h.affected()
    _put(root / "src.py", edit)
    missed, why, st, truth = h.check()
    t = "test_db.py::test_db"
    assert not missed and st.get(t, truth.get(t)) == truth.get(t), (
        f"missed {missed}; affected: {why} {st}; truth: {truth}"
    )


def test_affected_llm_writes_exactly_one_jsonl_document(tmp_path: Path) -> None:
    """`--affected --llm`: `meta` then `summary`, when nothing changed and when it escalates."""
    root = _make(
        tmp_path / "p",
        {"test_a.py": "def test_a():\n    assert 1\n", "test_p.py": _PAD, "test_q.py": _PADQ},
    )

    def kinds() -> list[str | None]:
        argv = [sys.executable, "-m", "rustest", "--affected", "--llm", "-n", "1"]
        proc = run(argv, root, _env())
        return [json.loads(line).get("t") for line in proc.stdout.splitlines() if line.strip()]

    _ = kinds()  # record
    assert kinds() == ["meta", "summary"], "nothing changed"
    _put(root / "test_a.py", "def helper():\n    return 1\n")  # no test left: runs everything
    assert kinds() == ["meta", "summary"], "escalated"


_DEGRADE: dict[str, dict[str, Content]] = {
    "process_at_import": {
        "conftest.py": "import subprocess, sys\nVERSION = subprocess.run([sys.executable, '-c',"
        " 'print(1)'], capture_output=True, text=True).stdout\n"
    },
    "process_in_session_fixture": {
        "conftest.py": "import subprocess, sys, pytest\n"
        "@pytest.fixture(scope='session', autouse=True)\ndef server():\n"
        "    p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "    yield p\n    p.kill()\n    p.wait()\n"
    },
    "sqlite_db_opened_at_import": {
        "conftest.py": "import sqlite3, os\nDB = os.path.join(os.path.dirname(__file__), 'test.db')\n"
        "CONN = sqlite3.connect(DB)\nCONN.execute('create table if not exists t (x)')\n"
        "CONN.commit()\n",
        "test_db.py": "import conftest\ndef test_insert():\n"
        "    conftest.CONN.execute('insert into t values (1)')\n    conftest.CONN.commit()\n",
    },
    "sqlite_db_opened_by_session_fixture": {
        "conftest.py": "import sqlite3, os, pytest\n"
        "DB = os.path.join(os.path.dirname(__file__), 'test.db')\n"
        "@pytest.fixture(scope='session')\ndef db():\n    c = sqlite3.connect(DB)\n"
        "    c.execute('drop table if exists t')\n    c.execute('create table t (x)')\n"
        "    yield c\n    c.close()\n",
        "test_db.py": "def test_insert(db):\n    db.execute('insert into t values (1)')\n"
        "    db.commit()\n    assert db.execute('select count(*) from t').fetchone()[0] == 1\n",
    },
    "testpaths_glob": {
        "pytest.ini": "[pytest]\ntestpaths = tests/*/unit\n",
        "tests/a/unit/test_a.py": "def test_a():\n    assert 1\n",
        "tests/b/unit/test_b.py": "def test_b():\n    assert 1\n",
    },
}
_PROCESS = {"process_at_import", "process_in_session_fixture"}


@pytest.mark.parametrize(
    "name",
    [
        pytest.param(
            name,
            id=name,
            marks=_limit("a process started while importing runs everything")
            if name in _PROCESS
            else [],
        )
        for name in _DEGRADE
    ],
)
def test_runs_with_no_edit_between_them_do_not_keep_running_everything(
    name: str, tmp_path: Path
) -> None:
    files = _DEGRADE[name]
    if name != "testpaths_glob":
        files = {
            "src.py": "def f():\n    return 1\n",
            "test_a.py": "import src\ndef test_a():\n    assert src.f() == 1\n",
            "test_p.py": _PAD,
            "test_q.py": _PADQ,
            **files,
        }
    root = _make(tmp_path / "p", files)
    outs = [_rustest(root, "--affected", "-n", "1")[0] for _ in range(3)]
    third = outs[-1]
    why = " ".join(_affected_line(third))
    assert "running everything" not in why, why
    assert "could not record" not in third.stdout + third.stderr, third.stderr


class _Truthful(Session):
    """A watch whose runs fail what the files on its disk would fail."""

    def __init__(self, *args: Any, **options: Any) -> None:
        super().__init__(*args, **options)
        self.failed: list[str] = []

    @override
    def run(self, spec: RunSpec) -> tuple[int, list[str]]:
        self.specs.append(spec)
        disk = self.disk()
        bad = []
        if disk[_p("src_mod.py")][0] > 1:  # the save changed f and a module-level constant
            bad.append("test_b.py::test_reads_k")
            if disk[_p("test_a.py")][0] == 1:  # until test_f's expectation is updated
                bad.append("test_a.py::test_f")
        names = {os.path.basename(p.partition("::")[0]) for p in spec.paths}
        failed = [t for t in bad if spec.paths == ["."] or t.partition("::")[0] in names]
        self.failed.extend(failed)
        return (1 if failed else 0), failed


def test_watch_a_failed_affected_run_fixed_in_the_test_still_owes_the_whole_run() -> None:
    """--watch: a source save's affected-first run fails, the user fixes the test file; the
    whole run the save owed must still run (it shows a test the record did not name)."""
    session = _Truthful(
        [
            (0, _snap(src_mod=1, test_a=1, test_b=1)),
            (2.0, _snap(src_mod=2, test_a=1, test_b=1)),
            (20.0, _snap(src_mod=2, test_a=2, test_b=1)),
        ],
        keys=[(60.0, "q")],
        affected=lambda edited: ["test_a.py::test_f"] if _p("src_mod.py") in edited else [],
        clear=False,
        dim=False,
    )
    _ = session.go(paths=(".",))
    assert "test_b.py::test_reads_k" in session.failed, [(s.why, s.paths) for s in session.specs]
