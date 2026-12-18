"""``--affected`` regression tests, round four: the recorder, record, command-line and
``--watch`` holes the fourth pair of reviews found.

The same oracle as ``test_affected_holes.py`` (whose helpers this file uses): record with
``rustest --affected``, apply an edit, run ``rustest --affected`` again, then a plain run as
ground truth; every test whose result changed must have been run by the second run.  Most cases
here are one shape: ``test_a`` (in ``test_2.py``) calls project code the edit makes leave state
behind, and ``test_b`` (in ``test_3.py``) reads it.

Documented limits are marked ``xfail``: state the recorder does not compare (nested data past
what it looks at, ``__dunder__`` globals, a ``Logger`` subclass, an object kept only in an
``lru_cache``, ``os.umask``), chance outside Hypothesis and ``random``'s own generator, a thread
that outlives its test, a project linked into a ``site-packages`` directory, and a suite where
most tests leave something and one test always runs (every run is a run of everything).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NamedTuple

import pytest

from rustest import _affected, _watch
from rustest._watch import RunSpec

from .helpers import run
from .test_affected_holes import Content, _affected_line, _env, _make, _oracle, _put
from .test_affected_holes import _rustest
from .test_affected_holes2 import _PAD, Case, _apply, _missed, _pad
from .test_affected_holes3 import _limit

_PAD14 = _pad(14)
_X = "def test_x():\n    pass\n"


def _t(name: str, body: str) -> str:
    """A test file: ``import app``, then ``test_<name>`` running *body*."""
    return f"import app\n\ndef test_{name}():\n    {body}\n"


def _hole(
    app: str,
    new: str,
    t2: str,
    t3: str,
    t1: str = _X,
    old: str = "return None",
    extra: dict[str, Content] | None = None,
) -> Case:
    """``test_1.py`` .. ``test_3.py`` hold *t1* .. *t3*; the edit puts *new* for *old* in app.py."""
    files = {"app.py": app, "test_1.py": t1, "test_2.py": t2, "test_3.py": t3}
    return Case(
        {**files, "test_pad.py": _PAD14, **(extra or {})}, {"app.py": app.replace(old, new)}
    )


_LRU = "@functools.lru_cache\ndef get_settings():\n    return Settings()\n\ndef debug_mode():\n"

CASES: dict[str, Case] = {
    # A module-level bytearray of 8 KiB changed at offset 5000.
    "bytearray_past_4096": _hole(
        "BUF = bytearray(8192)\n\ndef mark():\n    return None\n\ndef marked():\n"
        "    return BUF[5000]\n",
        "BUF[5000] = 1",
        _t("a", "app.mark()"),
        _t("b", "assert app.marked() == 0"),
    ),
    # A rows table of 1500 dicts, each with a list; an inner list changed, same size.
    "budget_rows_inner_list": _hole(
        "USERS = [{'id': i, 'roles': ['user']} for i in range(1500)]\n\ndef promote(i):\n"
        "    return None\n\ndef role(i):\n    return USERS[i]['roles'][0]\n",
        "USERS[i]['roles'][0] = 'admin'",
        _t("a", "app.promote(1400)"),
        _t("b", "assert app.role(1400) == 'user'"),
    ),
    # Module state kept under a dunder name.
    "dunder_named_global": _hole(
        "__state__ = {'ready': False}\n\ndef boot():\n    return None\n\ndef ready():\n"
        "    return __state__['ready']\n",
        "__state__['ready'] = True",
        _t("a", "app.boot()"),
        _t("b", "assert app.ready() is False"),
    ),
    # A module-level function's `__defaults__` rebound by project code.
    "function_defaults_rebound": _hole(
        "def greet(name='world'):\n    return 'hi ' + name\n\ndef configure(v):\n    return None\n",
        "greet.__defaults__ = (v,)",
        _t("a", "app.configure('x')"),
        _t("b", "assert app.greet() == 'hi world'"),
    ),
    # An id sequence written as `yield from itertools.count(1)`, first advanced at import.
    "generator_yield_from": _hole(
        "import itertools\n\ndef _ids():\n    yield from itertools.count(1)\n\nNEXT = _ids()\n"
        "ADMIN = next(NEXT)\n\ndef new_id():\n    return next(NEXT)\n\ndef make():\n"
        "    return None\n",
        "return new_id()",
        _t("a", "app.make()"),
        _t("b", "assert app.new_id() == 2"),
    ),
    # A test stops calling `sys.set_int_max_str_digits(0)`.
    "int_max_str_digits": _hole(
        "import sys\n\ndef setup():\n    sys.set_int_max_str_digits(0)\n",
        "return None",
        _t("a", "app.setup()"),
        "def test_b():\n    assert len(str(10 ** 5000)) == 5001\n",
        old="sys.set_int_max_str_digits(0)",
    ),
    # One test leaks an environment variable; an edit makes another set the one test_b reads.
    "leaves_matched_by_name_interpreter": _hole(
        "import os\n\ndef configure():\n    return None\n\ndef mode():\n"
        "    return os.environ.get('APP_MODE', 'dev')\n",
        "os.environ['APP_MODE'] = 'prod'",
        _t("a", "app.configure()"),
        _t("b", "assert app.mode() == 'dev'"),
        t1="import os\n\ndef test_x():\n    os.environ['X_LEAK'] = '1'\n",
    ),
    # One test bumps a counter in app; an edit makes another change a different global of app.
    "leaves_matched_by_name_module": _hole(
        "COUNTER = 0\nMODE = 'a'\n\ndef bump():\n    global COUNTER\n    COUNTER += 1\n\n"
        "def configure():\n    return None\n\ndef get_mode():\n    return MODE\n",
        "global MODE\n    MODE = 'b'",
        _t("a", "app.configure()"),
        _t("b", "assert app.get_mode() == 'a'"),
        t1=_t("x", "app.bump()"),
    ),
    # A project `logging.Logger` subclass keeps a context dict.
    "logger_subclass_state": _hole(
        "import logging\n\nclass ContextLogger(logging.Logger):\n    def __init__(self, name):\n"
        "        super().__init__(name)\n        self.context = {}\n\nlog = ContextLogger('app')\n\n"
        "def handle():\n    return None\n\ndef fmt(msg):\n"
        "    return ''.join(f'{k}={v} ' for k, v in log.context.items()) + msg\n",
        "log.context['user'] = 'bob'",
        _t("a", "app.handle()"),
        _t("b", "assert app.fmt('hi') == 'hi'"),
    ),
    # FastAPI-style `@lru_cache get_settings()`: a nested `SimpleNamespace` changed.
    "lru_cached_object_nested_namespace": _hole(
        "import functools, types\n\nclass Settings:\n    def __init__(self):\n"
        "        self.db = types.SimpleNamespace(echo=False, url='sqlite://')\n\n"
        + _LRU
        + "    return None\n",
        "get_settings().db.echo = True",
        _t("a", "app.debug_mode()"),
        _t("b", "assert app.get_settings().db.echo is False"),
        t1=_t("x", "assert app.get_settings().db.url"),
    ),
    # The same with a nested `@dataclass(slots=True)`.
    "lru_cached_object_nested_slots": _hole(
        "import functools\nfrom dataclasses import dataclass, field\n\n@dataclass(slots=True)\n"
        "class Db:\n    echo: bool = False\n\n@dataclass\nclass Settings:\n"
        "    db: Db = field(default_factory=Db)\n\n" + _LRU + "    return None\n",
        "get_settings().db.echo = True",
        _t("a", "app.debug_mode()"),
        _t("b", "assert app.get_settings().db.echo is False"),
        t1=_t("x", "assert app.get_settings().db.echo is False"),
    ),
    # A session fixture returns a class made by `type()`; project code sets an attribute on it.
    "session_fixture_class_value": _hole(
        "def make_model(name):\n    return type(name, (), {'strict': False})\n\n"
        "def harden(model):\n    return None\n",
        "model.strict = True",
        "import app\n\ndef test_a(Model):\n    app.harden(Model)\n",
        "def test_b(Model):\n    assert Model.strict is False\n",
        extra={
            "conftest.py": "import pytest, app\n\n@pytest.fixture(scope='session')\n"
            "def Model():\n    return app.make_model('User')\n"
        },
    ),
    # `@dataclass(slots=True)` objects in a module-level dict.
    "slots_object_in_container": _hole(
        "from dataclasses import dataclass\n\n@dataclass(slots=True)\nclass Route:\n    path: str\n"
        "    enabled: bool = True\n\nROUTES = {'home': Route('/')}\n\ndef maintenance():\n"
        "    return None\n\ndef is_up():\n    return ROUTES['home'].enabled\n",
        "ROUTES['home'].enabled = False",
        _t("a", "app.maintenance()"),
        _t("b", "assert app.is_up()"),
    ),
    # test_a starts a `threading.Timer` that runs during test_b and sets what test_c reads.
    "thread_outlives_test": _hole(
        "import threading\nFLAG = False\n\ndef warm_cache():\n    return None\n\ndef start():\n"
        "    threading.Timer(0.3, warm_cache).start()\n",
        "global FLAG\n    FLAG = True",
        "import time\n\ndef test_b():\n    time.sleep(1.0)\n",
        _t("c", "assert app.FLAG is False"),
        t1=_t("a", "app.start()"),
    ),
    # Project code newly sets `os.umask(0o222)`: later tests' new files are read-only.
    "umask": _hole(
        "import os\n\ndef daemonize():\n    return None\n",
        "os.umask(0o222)",
        _t("a", "app.daemonize()"),
        "import os\n\ndef test_b(tmp_path):\n    p = tmp_path / 'f.txt'\n    p.write_text('x')\n"
        "    assert os.access(p, os.W_OK)\n",
    ),
    # A child process copies a file with `shutil.copy2`, which keeps the source's mtime.
    "child_copy_keeps_mtime": Case(
        {
            "app.py": "def f():\n    return 1\n",
            "src/data.txt": "v1",
            "test_1.py": "import subprocess, sys\n\ndef test_copy():\n"
            "    subprocess.run([sys.executable, '-c', \"import shutil, os; "
            "os.makedirs('build', exist_ok=True); shutil.copy2('src/data.txt', 'build/data.txt')\"],"
            " check=True)\n",
            "test_2.py": "def test_a():\n    pass\n",
            "test_3.py": "def test_read():\n    assert open('build/data.txt').read() == 'v1'\n",
            "test_pad.py": _PAD14,
        },
        {"src/data.txt": "v2"},
    ),
    # A child process writes into a directory a session fixture recreated.
    "child_writes_into_fixture_dir": Case(
        {
            "app.py": "def f():\n    return 1\n",
            "conftest.py": "import os, shutil, pytest\n\n"
            "@pytest.fixture(scope='session', autouse=True)\ndef clean_out():\n"
            "    shutil.rmtree('out', ignore_errors=True)\n    os.makedirs('out')\n",
            "gen.py": "import pathlib\n"
            "pathlib.Path('out/result.txt').write_text(pathlib.Path('src/input.txt').read_text())\n",
            "src/input.txt": "v1",
            "test_1.py": "import subprocess, sys\n\ndef test_gen():\n"
            "    subprocess.run([sys.executable, 'gen.py'], check=True)\n",
            "test_2.py": "def test_a():\n    pass\n",
            "test_3.py": "def test_read():\n    assert open('out/result.txt').read() == 'v1'\n",
            "test_pad.py": _PAD14,
        },
        {"src/input.txt": "v2"},
    ),
    # A test reads an unimported .py file's lines through `linecache` directly.
    "linecache_reads_unimported_py": Case(
        {
            "app.py": "def f():\n    return 1\n",
            "examples/demo.py": "def main():\n    print(1)\n",
            "test_1.py": _X,
            "test_2.py": "def test_a():\n    pass\n",
            "test_3.py": "import linecache\n\ndef test_b():\n"
            "    assert linecache.getline('examples/demo.py', 2).strip() == 'print(1)'\n",
            "test_pad.py": _PAD14,
        },
        {"examples/demo.py": "def main():\n    print(2)\n"},
    ),
}

_MARKS: dict[str, list[pytest.MarkDecorator]] = {
    "budget_rows_inner_list": _limit("nested data past what the recorder looks at"),
    "dunder_named_global": _limit("module state kept under a __dunder__ name"),
    "logger_subclass_state": _limit("state on a logging.Logger subclass"),
    "lru_cached_object_nested_namespace": _limit(
        "an object kept only in an lru_cache is looked at shallowly"
    ),
    # Not strict.  Seen on Windows and not on Linux: there the test before leaves something
    # else behind, which is enough.
    "lru_cached_object_nested_slots": [
        pytest.mark.xfail(
            reason="documented limit: an object kept only in an lru_cache is looked at shallowly"
        )
    ],
    # Not strict: the first goes by a timer, and as root a read-only file is written anyway.
    "thread_outlives_test": [
        pytest.mark.xfail(
            reason="documented limit: a thread that outlives the test that started it"
        )
    ],
    "umask": [
        pytest.mark.xfail(
            reason="documented limit: os.umask is not part of the interpreter's state"
        )
    ],
}


@pytest.mark.parametrize(
    "name", [pytest.param(name, id=name, marks=_MARKS.get(name, [])) for name in CASES]
)
def test_the_changed_test_is_run(name: str, tmp_path: Path) -> None:
    case = CASES[name]
    _oracle(tmp_path, case.files, _apply(case.edit))


_AB = "def a():\n    return 1\n\ndef b():\n    return 1\n"


@pytest.mark.xfail(strict=True, reason="documented limit: chance outside random's own generator")
def test_a_test_that_draws_its_path_by_chance_is_run(tmp_path: Path) -> None:
    """test_b takes branch a or b by an unseeded ``random.Random()``; the branch the record did
    not take is edited.  A plain run fails half the time, so ``--affected`` must run test_b:
    asserted directly, which does not depend on the draw."""
    root = _make(
        tmp_path / "proj",
        {
            "app.py": _AB,
            "test_1.py": _X,
            "test_3.py": "import random, pathlib, app\n\ndef test_b():\n"
            "    branch = 'a' if random.Random().random() < 0.5 else 'b'\n"
            "    (pathlib.Path(__file__).parent.parent / 'branch.txt').write_text(branch)\n"
            "    assert getattr(app, branch)() == 1\n",
            "test_pad.py": _PAD14,
        },
    )
    _ = _rustest(root, "--affected", "-n", "1")
    other = "b" if (tmp_path / "branch.txt").read_text() == "a" else "a"
    _put(
        root / "app.py",
        _AB.replace(f"def {other}():\n    return 1", f"def {other}():\n    return 2"),
    )
    proc, ran = _rustest(root, "--affected", "-n", "1")
    assert "test_3.py::test_b" in ran, f"{_affected_line(proc)} ran={ran}"


@pytest.mark.xfail(
    strict=True,
    reason="documented limit: a project linked into a site-packages directory is taken for "
    "installed",
)
def test_a_project_linked_into_a_site_packages_directory_is_recorded(tmp_path: Path) -> None:
    """``flit install --symlink``: the package is reached through a link in a directory named
    ``site-packages`` on ``PYTHONPATH``, outside the rootdir; its source is edited."""
    root = _make(
        tmp_path / "proj",
        {
            "src/mypkg/__init__.py": "",
            "src/mypkg/core.py": "def f():\n    return 1\n",
            "tests/test_core.py": "import mypkg.core\n\ndef test_f():\n    assert mypkg.core.f() == 1\n",
            "tests/test_pad.py": _pad(6),
        },
    )
    site = tmp_path / "venv" / "Lib" / "site-packages"
    site.mkdir(parents=True)
    link, real = site / "mypkg", root / "src" / "mypkg"
    try:
        if sys.platform == "win32":  # a junction needs no privilege, a symlink does
            _ = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(real)], capture_output=True, check=True
            )
        else:
            link.symlink_to(real, target_is_directory=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise pytest.skip.Exception(f"cannot link the package into site-packages: {exc}") from exc
    env = _env(PYTHONPATH=os.pathsep.join(filter(None, [os.environ.get("PYTHONPATH"), str(site)])))
    _, before = _rustest(root, "--affected", "-n", "1", env=env)
    _put(root / "src/mypkg/core.py", "def f():\n    return 2\n")
    second, ran = _rustest(root, "--affected", "-n", "1", env=env)
    _, truth = _rustest(root, "-n", "1", env=env)
    missed = _missed(before, ran, truth)
    assert not missed, f"--affected did not run {missed}: {_affected_line(second)} ran={ran}"


def test_the_recorder_does_not_drain_a_project_stringio(tmp_path: Path) -> None:
    """A ``StringIO`` subclass whose ``getvalue()`` empties it: looking at it must not call it."""
    root = _make(
        tmp_path / "p",
        {
            "app.py": "import io\n\nclass Sink(io.StringIO):\n    def getvalue(self):\n"
            "        value = super().getvalue()\n        self.seek(0)\n        self.truncate()\n"
            "        return value\n\nSINK = Sink()\n\ndef log(msg):\n    SINK.write(msg)\n\n"
            "def drain():\n    return SINK.getvalue()\n",
            "test_s.py": "import app\n\ndef test_drain():\n    app.log('x')\n"
            "    assert app.drain() == 'x'\n\ndef test_drain_again():\n    app.log('y')\n"
            "    assert app.drain() == 'y'\n",
        },
    )
    plain = _rustest(root, "-n", "1")[1]
    proc, got = _rustest(root, "--affected", "-n", "1")
    red = [t for t, s in got.items() if s in ("failed", "error") and plain.get(t) == "passed"]
    assert not red and "could not record" not in proc.stdout + proc.stderr, (
        f"red under --affected: {red}; {proc.stderr[-300:]}"
    )


# ---- no edit: a later run must not run most of the suite -------------------------------------


def _suite(prefix: str, head: str, body: str, tests: int = 5) -> dict[str, Content]:
    """Four test files of *tests* tests; *body* is formatted with ``i`` (file), ``j`` (test)
    and ``k`` (the count from 1)."""
    return {
        f"test_{prefix}{i}.py": head
        + "".join(
            f"def test_{i}_{j}():\n    {body.format(i=i, j=j, k=i * tests + j + 1)}\n\n"
            for j in range(tests)
        )
        for i in range(4)
    }


_KNOWN_BUG = {"test_zz.py": "def test_known_bug():\n    assert 1 == 2\n"}
_TRUE = _suite("u", "", "assert True")
_SETTINGS = "assert app.settings()['debug'] is False"
_PROBE = "\ndef settings():\n    if Path({}).exists():\n        return {{'debug': True}}\n"
_PROBE += "    return {{'debug': False}}\n"
_LOAD = "import json\n\ndef load():\n    with open({!r}) as f:\n        return json.load(f)\n"

_DEGRADE: dict[str, dict[str, Content]] = {
    # A module writes the file its tests read at import (the same bytes every run).
    "import_time_write_read_file": {
        "app.py": "import json\nwith open('cache.json', 'w') as f:\n    json.dump({'ok': True}, f)\n\n"
        + _LOAD.format("cache.json").removeprefix("import json\n\n"),
        **_suite("s", "import app\n", "assert app.load()['ok']"),
    },
    # Tests probe an absent flag file in the temp dir, whose mtime anything moves.
    "probe_missing_file_in_tempdir": {
        "app.py": "import tempfile\nfrom pathlib import Path\n"
        + _PROBE.format("tempfile.gettempdir(), 'myapp-debug.flag'"),
        "test_a_tmp.py": "import tempfile\n\ndef test_tmp():\n"
        "    with tempfile.NamedTemporaryFile() as f:\n        f.write(b'x')\n",
        **_suite("r", "import app\n", _SETTINGS, 4),
    },
    # The same in the rootdir, whose mtime a test that writes and removes a file moves.
    "probe_missing_file_parent_mtime": {
        "app.py": "from pathlib import Path\n" + _PROBE.format("'app.local.toml'"),
        "test_a_cli.py": "import os\n\ndef test_export():\n    with open('export.csv', 'w') as f:\n"
        "        f.write('a,b')\n    os.remove('export.csv')\n",
        **_suite("r", "import app\n", _SETTINGS, 4),
    },
    # An autouse fixture seeds the global `random` before each test.
    "seeded_random_is_chance": {
        "conftest.py": "import random, pytest\n\n@pytest.fixture(autouse=True)\ndef _seed():\n"
        "    random.seed(1234)\n",
        "sim.py": "import random\n\ndef sample(n):\n    return [random.random() for _ in range(n)]\n",
        **_suite("s", "import sim\n", "assert len(sim.sample({k})) == {k}"),
    },
    # A session fixture writes the file its tests read (the same bytes every run).
    "session_fixture_writes_read_file": {
        "app.py": _LOAD.format("data/generated.json"),
        "conftest.py": "import json, os, pytest\n\n@pytest.fixture(scope='session', autouse=True)\n"
        "def generated():\n    os.makedirs('data', exist_ok=True)\n"
        "    with open('data/generated.json', 'w') as f:\n        json.dump({'ok': True}, f)\n"
        "    yield\n",
        **_suite("r", "import app\n", "assert app.load()['ok']", 4),
    },
    # A module-level `random.SystemRandom()` (its `getstate()` raises), plus a known failure.
    "unreadable_global_systemrandom": {
        "tokens.py": "import random\n_rng = random.SystemRandom()\n\ndef token():\n"
        "    return _rng.randrange(10**9)\n",
        "test_t.py": "import tokens\n\ndef test_token():\n    assert tokens.token() >= 0\n",
        **_TRUE,
        **_KNOWN_BUG,
    },
    # Most tests bump a module-level `itertools.count`; one test always runs (it draws on
    # `random`).  The same with an app factory calling `dictConfig`, a thread updating a
    # global, a `WeakValueDictionary` of cycles, or a test that starts a process.
    "counter_and_one_always_test": {
        "factories.py": "import itertools\n_ids = itertools.count(1)\n\ndef make_user():\n"
        "    return {'id': next(_ids)}\n",
        **_suite("u", "import factories\n", "assert factories.make_user()['id'] > 0"),
        "test_z.py": "import random\n\ndef test_r():\n    assert random.random() < 2\n",
    },
    # A module-level `itertools.cycle` cannot be read, so every test leaves it changed.
    "unreadable_global_itertools_cycle": {
        "pool.py": "import itertools\n_hosts = itertools.cycle(['a', 'b'])\n\ndef host():\n"
        "    return next(_hosts)\n",
        "test_t.py": "import pool\n\ndef test_host():\n    assert pool.host() in 'ab'\n",
        **_TRUE,
        **_KNOWN_BUG,
    },
}
_EVERY_RUN = "one always-run test takes along every test that leaves something: everything"
_DEGRADE_MARKS: dict[str, list[pytest.MarkDecorator]] = {
    "counter_and_one_always_test": _limit(_EVERY_RUN),
    "unreadable_global_itertools_cycle": _limit(f"an unreadable global; {_EVERY_RUN}"),
}


@pytest.mark.parametrize(
    "name",
    [pytest.param(name, id=name, marks=_DEGRADE_MARKS.get(name, [])) for name in _DEGRADE],
)
def test_runs_with_no_edit_between_them_run_less_than_half_the_suite(
    name: str, tmp_path: Path
) -> None:
    root = _make(tmp_path / "p", _DEGRADE[name])
    _, recorded = _rustest(root, "--affected", "-n", "1")
    proc, ran = [_rustest(root, "--affected", "-n", "1") for _ in range(2)][-1]
    assert 2 * len(ran) < len(recorded), (
        f"ran {len(ran)} of {len(recorded)}: {_affected_line(proc)}"
    )


# ---- tests that leave something behind: each edit against a plain run ------------------------


class _Steps(NamedTuple):
    files: dict[str, Content]
    edits: tuple[dict[str, Content | None], ...]
    opts: tuple[str, ...] = ("-n", "1")


_P3 = {f"test_p{i}.py": _PAD.replace("test_p", f"test_p{i}_") for i in range(3)}
_STATE = {"state.py": "VALUE = 0\ndef get():\n    return VALUE\n"}
_A1 = "import state\ndef test_a1():\n    state.VALUE = 1\n"
_A2 = _A1 + "def test_a2():\n    state.VALUE = 2\n"
_B1 = "import state\ndef test_b():\n    assert state.get() == 1\n"
_MODE_NONE = "import os\ndef test_mode():\n    assert os.environ.get('MODE') is None\n"
_UNRELATED = "import os\ndef test_other():\n    os.environ['UNRELATED'] = '1'\n"
_CONF = "import os, pytest\n@pytest.fixture\ndef mode():\n    return 'x'\n"
_VERSION = (
    "import subprocess, sys\n_VERSION = None\ndef version():\n    global _VERSION\n"
    "    if _VERSION is None:\n        _VERSION = subprocess.run([sys.executable, 'tool.py'],"
    " capture_output=True, text=True).stdout.strip()\n    return _VERSION\n"
)
_SET = "import pytest, state\ndef test_set():\n    state.VALUE = 1\ndef test_other():\n    pass\n"
_B_READS = "import state\ndef test_b():\n    assert state.VALUE == 1\n"
_MARKED = {**_P3, "state.py": "VALUE = 0\n", "test_a.py": _SET, "test_b.py": _B_READS}
_PARAM = (
    "import pytest, state\n@pytest.mark.parametrize('v', [1, 2])\ndef test_set(v):\n"
    "    state.VALUE = v\n"
)
_SETTER = {
    **_P3,
    "state.py": "VALUE = 0\n",
    "test_s.py": "import state\ndef test_set():\n    state.VALUE = 1\n",
}
_FRESH = "import state\ndef test_fresh():\n    assert state.VALUE == 0\n"
_NEEDS = "import state\ndef test_needs():\n    assert state.VALUE == 1\n"
_SET_OTHER = (
    "import state\ndef test_set():\n    state.VALUE = 1\ndef test_other():\n    assert True\n"
)
_OK = "def ok(v):\n    return v == 1\n"
_OK_IN = "def ok(v):\n    return v in (1,)\n"
_CHECK = {"helper.py": "def check(v):\n    return v == 'default'\n"}
_CHECK_IN = {"helper.py": "def check(v):\n    return v in ('default',)\n"}
_CHILD = (
    "import os, subprocess, sys\ndef test_child_run(tmp_path):\n"
    "    (tmp_path / 'test_inner.py').write_text(\"import os\\ndef test_inner():\\n"
    "    assert os.environ.get('PYTEST_XDIST_WORKER') is None\\n\")\n"
    "    (tmp_path / 'pytest.ini').write_text('[pytest]\\n')\n"
    "    env = {k: v for k, v in os.environ.items() if not k.startswith('PYTEST_')}\n"
    "    p = subprocess.run([sys.executable, '-m', 'rustest', '-n', '1', str(tmp_path)], env=env,"
    " cwd=tmp_path, capture_output=True, text=True)\n"
    "    assert p.returncode == 0, p.stdout + p.stderr\n"
)

_STEPS: dict[str, _Steps] = {
    # A new test in the setter's file sets the same global to another value.
    "new_setter_known_name_new_test": _Steps(
        {**_STATE, "test_a.py": _A1, "test_b.py": _B1, **_P3}, ({"test_a.py": _A2},)
    ),
    # An existing test that left nothing is edited to set it.
    "new_setter_known_name_edited_test": _Steps(
        {**_STATE, "test_a.py": _A1 + "def test_a2():\n    pass\n", "test_b.py": _B1, **_P3},
        ({"test_a.py": _A2},),
    ),
    # A test in an unrelated file now sets it too.
    "new_setter_known_name_other_file": _Steps(
        {
            **_STATE,
            "test_a.py": _A1,
            "test_b.py": _B1,
            "test_ab.py": "import state\ndef test_z():\n    pass\n",
            **_P3,
        },
        ({"test_ab.py": "import state\ndef test_z():\n    state.VALUE = 5\n"},),
    ),
    # One test sets an unrelated environment variable; a data edit makes another set MODE.
    "new_setter_known_name_data_file_sets_environ": _Steps(
        {
            "data.json": '{"mode": ""}',
            "test_0.py": _UNRELATED,
            "test_a.py": "import json, os\ndef test_load():\n"
            "    m = json.load(open(os.path.join(os.path.dirname(__file__), 'data.json')))['mode']\n"
            "    if m:\n        os.environ['MODE'] = m\n",
            "test_b.py": _MODE_NONE,
            **_P3,
        },
        ({"data.json": '{"mode": "fast"}'},),
    ),
    # A conftest fixture edited to set an environment variable.
    "new_setter_known_name_conftest_sets_environ": _Steps(
        {
            "conftest.py": _CONF,
            "test_0.py": _UNRELATED,
            "test_a.py": "def test_uses(mode):\n    assert mode\n",
            "test_b.py": _MODE_NONE,
            **_P3,
        },
        (
            {
                "conftest.py": _CONF.replace(
                    "    return 'x'", "    os.environ['MODE'] = 'x'\n    return 'x'"
                )
            },
        ),
    ),
    # A test caches a subprocess's output in a module global; the script the process runs changes.
    "process_setter_cached_output": _Steps(
        {
            "helper.py": _VERSION,
            "tool.py": "print('1.0')\n",
            "test_a.py": "import helper\ndef test_a():\n    assert helper.version()\n",
            "test_b.py": "import helper\ndef test_b():\n    assert helper.version() == '1.0'\n",
            **_P3,
        },
        ({"tool.py": "print('2.0')\n"},),
    ),
    # A test that starts a process newly sets a global nobody had set.
    "process_setter_newly_sets_a_global": _Steps(
        {
            "state.py": "MODE = None\n",
            "tool.py": "print('off')\n",
            "test_a.py": "import subprocess, sys, state\ndef test_cli():\n"
            "    out = subprocess.run([sys.executable, 'tool.py'], capture_output=True,"
            " text=True).stdout.strip()\n    if out == 'on':\n        state.MODE = out\n",
            "test_b.py": "import state\ndef test_b():\n    assert state.MODE is None\n",
            **_P3,
        },
        ({"tool.py": "print('on')\n"},),
    ),
    # A mark added to the setter, its body unchanged.
    "setter_marked_away_skip": _Steps(
        _MARKED, ({"test_a.py": _SET.replace("def test_set", "@pytest.mark.skip\ndef test_set")},)
    ),
    "setter_marked_away_skipif": _Steps(
        _MARKED,
        (
            {
                "test_a.py": _SET.replace(
                    "def test_set", "@pytest.mark.skipif(True, reason='x')\ndef test_set"
                )
            },
        ),
    ),
    "setter_marked_away_xfail_run_false": _Steps(
        _MARKED,
        (
            {
                "test_a.py": _SET.replace(
                    "def test_set", "@pytest.mark.xfail(run=False)\ndef test_set"
                )
            },
        ),
    ),
    # The setter's parametrize values reordered.
    "setter_marked_away_parametrize_reordered": _Steps(
        {
            **_MARKED,
            "test_a.py": _PARAM,
            "test_b.py": _B_READS.replace("== 1", "== 2"),
        },
        ({"test_a.py": _PARAM.replace("[1, 2]", "[2, 1]")},),
    ),
    # A new test file that sorts before a setter relies on the state before it; then no edit.
    "new_file_runs_after_setters": _Steps(_SETTER, ({"test_a.py": _FRESH}, {})),
    # The same, the file renamed to sort before the setter.
    "renamed_file_runs_after_setters": _Steps(
        {**_SETTER, "test_x.py": _FRESH}, ({"test_x.py": None, "test_a.py": _FRESH},)
    ),
    # The mirror image: a dependent's file renamed to sort before its setter fails in a plain run.
    "renamed_dependent_sorts_before_its_setter": _Steps(
        {**_SETTER, "test_x.py": _NEEDS}, ({"test_x.py": None, "test_a.py": _NEEDS}, {})
    ),
    # The setter's file runs whole after a harmless new test; then the dependent's helper changes.
    "order_kept_after_a_whole_file_rerun": _Steps(
        {
            "state.py": "VALUE = 0\n",
            "helper.py": _OK,
            "test_a.py": _SET_OTHER,
            "test_b.py": "import state, helper\ndef test_b():\n    assert helper.ok(state.VALUE)\n",
            **_P3,
        },
        ({"test_a.py": _SET_OTHER + "def test_more():\n    pass\n"}, {"helper.py": _OK_IN}, {}),
    ),
    # A test runs rustest in a child process; the suite was recorded on a pool.
    "pool_environment_kept_from_child_processes": _Steps(
        {
            "test_child.py": _CHILD,
            "helper.py": "def f():\n    return 1\n",
            "test_h.py": "import helper\ndef test_h():\n    assert helper.f()\n",
            **{f"test_p{i}.py": _PAD.replace("test_p", f"test_p{i}_") for i in range(4)},
        },
        ({"helper.py": "def f():\n    return 2\n"},),
        ("-n", "2"),
    ),
    # A session fixture first used before a setter, its first user not selected.
    "session_fixture_set_up_before_the_setter": _Steps(
        {
            "state.py": "MODE = 'default'\n",
            **_CHECK,
            "conftest.py": "import pytest, state\n@pytest.fixture(scope='session')\n"
            "def cfg():\n    return state.MODE\n",
            "test_a.py": "def test_first(cfg):\n    pass\n",
            "test_s.py": "import state\ndef test_set():\n    state.MODE = 'other'\n",
            "test_z.py": "import helper\ndef test_late(cfg):\n    assert helper.check(cfg)\n",
            **_P3,
        },
        (_CHECK_IN, {}),
    ),
    # The same with a module fixture.
    "module_fixture_set_up_before_the_setter": _Steps(
        {
            "state.py": "MODE = 'default'\n",
            **_CHECK,
            "test_m.py": "import pytest, state, helper\n@pytest.fixture(scope='module')\n"
            "def cfg():\n    return state.MODE\ndef test_first(cfg):\n    pass\n"
            "def test_set():\n    state.MODE = 'other'\n"
            "def test_late(cfg):\n    assert helper.check(cfg)\n",
            **_P3,
        },
        (_CHECK_IN, {}),
    ),
}


def _reported(cwd: Path, *args: str) -> tuple[int, dict[str, str], str]:
    """``rustest`` in *cwd*: its exit code, each test's status in its report, the --affected line.

    The report alone: a narrowed run that a run of everything follows prints its failures before
    that run, and only the run of everything is the answer."""
    report = Path(tempfile.mkdtemp(dir=cwd.parent)) / "report.json"
    proc = run([sys.executable, "-m", "rustest", *args, "--report-json", str(report)], cwd, _env())
    doc = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {"tests": []}
    return proc.returncode, {t["id"]: t["status"] for t in doc["tests"]}, str(_affected_line(proc))


@pytest.mark.parametrize("name", list(_STEPS))
def test_each_edit_agrees_with_a_plain_run(name: str, tmp_path: Path) -> None:
    """After each edit: nothing a plain run changes is missed, nothing is red that a plain run
    passes, and ``--affected`` exits as a plain run does."""
    files, edits, opts = _STEPS[name]
    root = _make(tmp_path / "p", files)
    known = _reported(root, "--affected", *opts)[1]
    for step, edit in enumerate(edits, 1):
        _apply(edit)(root)
        code, st, why = _reported(root, "--affected", *opts)
        copy = Path(tempfile.mkdtemp(dir=tmp_path)) / root.name
        shutil.copytree(root, copy, ignore=shutil.ignore_patterns(".rustest_cache", "__pycache__"))
        plain, truth, _ = _reported(copy, *opts)
        missed = sorted(t for t, s in truth.items() if t not in st and known.get(t) != s)
        red = sorted(
            t for t, s in st.items() if s in ("failed", "error") and truth.get(t) == "passed"
        )
        assert not missed and not red and code == plain, (
            f"edit {step}: missed {missed}, red {red}; --affected exit {code} {why} ran {st}; "
            f"plain exit {plain}: {truth}"
        )
        known.update(st)


class _SaveThenQuit:
    """A keyboard: on the third look the helper is saved (a refactor); later, ``q``."""

    def __init__(self, root: Path) -> None:
        self.root, self.reads = root, 0

    def raw(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()

    def read(self) -> str | None:
        self.reads += 1
        if self.reads == 3:
            _put(self.root / "helper.py", _OK_IN)
        return "q" if self.reads > 60 else None

    def flush(self) -> None:
        pass

    def prompt(self, text: str) -> str | None:
        return None


def test_watch_does_not_run_a_dependent_first_without_its_setter(tmp_path: Path) -> None:
    """--watch with a real record and real runs: a save to what test_b calls must not end on a
    red that only running test_b without test_set (which it relies on) shows."""
    root = _make(
        tmp_path / "p",
        {
            "state.py": "VALUE = 0\n",
            "helper.py": _OK,
            "test_a.py": "import state\ndef test_set():\n    state.VALUE = 1\n",
            "test_b.py": "import state, helper\ndef test_b():\n    assert helper.ok(state.VALUE)\n",
            **_P3,
        },
    )
    record = _affected.Record(str(root))
    results: list[tuple[str, list[str], int, list[str]]] = []

    def go(spec: RunSpec) -> tuple[int, list[str]]:
        report = tmp_path / f"watch-{len(results)}.json"
        with tempfile.TemporaryDirectory() as directory:
            env = _env(**({_affected.ENV: directory} if spec.record else {}))
            argv = [sys.executable, "-m", "rustest", "-n", "1", *spec.paths]
            proc = run([*argv, "--report-json", str(report)], root, env)
            doc = json.loads(report.read_text(encoding="utf-8"))
            if spec.record and proc.returncode in _watch.COMPLETE:
                _ = record.update(directory, _affected.statuses(doc), None)
        results.append((spec.why, spec.paths, proc.returncode, _watch.failed_ids(doc)))
        return proc.returncode, results[-1][3]

    tick = [0.0]

    def sleep(seconds: float) -> None:
        tick[0] += seconds

    _ = _watch.watch(
        run=go,
        scan_files=lambda: _watch.scan([str(root)]),
        is_test_file=_watch.test_file_matcher([]),
        paths=[],
        rootdir=str(root),
        cwd=str(root),
        keyword=None,
        keys=_SaveThenQuit(root),
        out=io.StringIO(),
        affected=record.calling,
        clear=False,
        dim=False,
        sleep=sleep,
        clock=lambda: tick[0],
    )
    plain = _rustest(root, "-n", "1")[0].returncode
    assert not (results[-1][3] and plain == 0), f"runs: {results}; a plain run exits {plain}"
