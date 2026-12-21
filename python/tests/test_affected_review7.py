"""``--affected``: what a seventh review found in the recorder that records per test file.

The oracle of ``test_affected_holes.py``: record, edit, ``--affected``, then a plain run as
ground truth; every test whose result changed must have been run.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from .test_affected_holes import Content, _affected_line, _make, _oracle, _put, _rustest

_REST = {f"test_{name}.py": "def test_x():\n    assert True\n" for name in "xyz"}

_CASES: dict[str, tuple[dict[str, Content], dict[str, Content]]] = {
    # A test class is made by the runner: no code names it, so nobody "uses" its bases.
    "a_base_test_class_gains_a_test": (
        {
            "tests/__init__.py": "",
            "tests/base.py": (
                "class StorageContract:\n"
                "    def make(self):\n"
                "        raise NotImplementedError\n\n"
                "    def test_roundtrip(self):\n"
                "        store = self.make()\n"
                "        store['k'] = 1\n"
                "        assert store['k'] == 1\n"
            ),
            "tests/test_dict.py": (
                "from tests.base import StorageContract\n\n\n"
                "class TestDict(StorageContract):\n"
                "    def make(self):\n"
                "        return {}\n"
            ),
        },
        {
            "tests/base.py": (
                "class StorageContract:\n"
                "    def make(self):\n"
                "        raise NotImplementedError\n\n"
                "    def test_roundtrip(self):\n"
                "        store = self.make()\n"
                "        store['k'] = 1\n"
                "        assert store['k'] == 1\n\n"
                "    def test_missing_key(self):\n"
                "        assert self.make().get('nope', 0) == 1\n"
            ),
        },
    ),
    "a_mixin_of_a_test_class_gains_a_setup": (
        {
            "app/__init__.py": "",
            "app/testing.py": "class Helpers:\n    def double(self, n):\n        return n * 2\n",
            "test_a.py": (
                "from app.testing import Helpers\n\n\n"
                "class TestA(Helpers):\n"
                "    def test_double(self):\n"
                "        assert self.double(2) == 4\n"
            ),
        },
        {
            "app/testing.py": (
                "class Helpers:\n"
                "    def double(self, n):\n"
                "        return n * 2\n\n"
                "    def setup_method(self, method):\n"
                "        raise RuntimeError('no')\n"
            ),
        },
    ),
    # One place looks a name up on a class, then in a module: asked both times.
    "a_lookup_on_an_object_then_in_a_module": (
        {
            "app/__init__.py": "from app import settings  # noqa: F401\n",
            "app/settings.py": "HTTP_TIMEOUT = 5\n",
            "app/util.py": (
                "def option(source, kind):\n    return getattr(source, f'{kind}_TIMEOUT')\n"
            ),
            "test_a.py": (
                "from app import settings\n"
                "from app.util import option\n\n\n"
                "class Stub:\n"
                "    DB_TIMEOUT = 1\n\n\n"
                "def test_stub():\n"
                "    assert option(Stub, 'DB') == 1\n\n\n"
                "def test_settings():\n"
                "    assert option(settings, 'HTTP') == 5\n"
            ),
        },
        {"app/settings.py": "HTTP_TIMEOUT = 9\n"},
    ),
    "a_dotted_path_walked_through_a_class_then_another_module": (
        {
            "app/__init__.py": "",
            "app/handlers.py": "class Handler:\n    def run(self):\n        return 1\n",
            "app/config.py": "LIMIT = 3\n",
            "app/resolve.py": (
                "import importlib\n\n\n"
                "def resolve(spec):\n"
                "    module, _, path = spec.partition(':')\n"
                "    found = importlib.import_module(module)\n"
                "    for part in path.split('.'):\n"
                "        found = getattr(found, part)\n"
                "    return found\n"
            ),
            "specs.txt": "app.handlers:Handler.run\napp.config:LIMIT\n",
            "test_a.py": (
                "import pathlib\n\n"
                "from app.resolve import resolve\n\n"
                "SPECS = pathlib.Path(__file__).with_name('specs.txt').read_text().split()\n\n\n"
                "def test_handler():\n"
                "    assert resolve(SPECS[0]).__name__ == 'run'\n\n\n"
                "def test_limit():\n"
                "    assert resolve(SPECS[1]) == 3\n"
            ),
        },
        {"app/config.py": "LIMIT = 4\n"},
    ),
    "a_format_template_written_there_then_one_read_from_a_file": (
        {
            "app/__init__.py": "from app import config  # noqa: F401\n",
            "app/config.py": "GREETING = 'hello'\n",
            "app/render.py": (
                "from app import config\n\n\n"
                "def render(template=None):\n"
                "    template = template or '{0!r}'\n"
                "    return template.format(config, cfg=config)\n"
            ),
            "greet.txt": "{cfg.GREETING}\n",
            "test_a.py": (
                "import pathlib\n\n"
                "from app.render import render\n\n\n"
                "def test_default():\n"
                "    assert render().startswith('<module')\n\n\n"
                "def test_template():\n"
                "    text = pathlib.Path(__file__).with_name('greet.txt').read_text().strip()\n"
                "    assert render(text) == 'hello'\n"
            ),
        },
        {"app/config.py": "GREETING = 'hellO'\n"},
    ),
    # `load = lru_cache(_load)`: the cache is not under the function's own name.
    "a_cache_bound_under_another_name": (
        {
            "app/__init__.py": "",
            "app/data.py": (
                "import functools\n\n\n"
                "def compute():\n    return 1\n\n\n"
                "def _load():\n    return compute()\n\n\n"
                "load = functools.lru_cache(maxsize=None)(_load)\n"
            ),
            "test_a.py": "from app.data import load\n\n\ndef test_a():\n    assert load() == 1\n",
            "test_b.py": "from app.data import load\n\n\ndef test_b():\n    assert load() == 1\n",
        },
        {
            "app/data.py": (
                "import functools\n\n\n"
                "def compute():\n    return 2\n\n\n"
                "def _load():\n    return compute()\n\n\n"
                "load = functools.lru_cache(maxsize=None)(_load)\n"
            ),
        },
    ),
    "a_cache_made_by_a_function": (
        {
            "app/__init__.py": "",
            "app/data.py": (
                "import functools\n\n\n"
                "def compute():\n    return 1\n\n\n"
                "def make():\n"
                "    def inner():\n"
                "        return compute()\n\n"
                "    return functools.cache(inner)\n\n\n"
                "load = make()\n"
            ),
            "test_a.py": "from app.data import load\n\n\ndef test_a():\n    assert load() == 1\n",
            "test_b.py": "from app.data import load\n\n\ndef test_b():\n    assert load() == 1\n",
        },
        {
            "app/data.py": (
                "import functools\n\n\n"
                "def compute():\n    return 2\n\n\n"
                "def make():\n"
                "    def inner():\n"
                "        return compute()\n\n"
                "    return functools.cache(inner)\n\n\n"
                "load = make()\n"
            ),
        },
    ),
    # A generator that started for one test file goes on for the next.
    "a_generator_gone_on_with_by_another_test_file": (
        {
            "app/__init__.py": "",
            "app/ids.py": (
                "def _sequence():\n"
                "    n = 0\n"
                "    while True:\n"
                "        n += 1\n"
                "        yield f'id-{n}'\n\n\n"
                "_ids = _sequence()\n\n\n"
                "def next_id():\n    return next(_ids)\n"
            ),
            "test_a.py": "from app.ids import next_id\n\n\ndef test_a():\n    assert next_id()\n",
            "test_b.py": (
                "from app.ids import next_id\n\n\n"
                "def test_b():\n    assert next_id().startswith('id-')\n"
            ),
        },
        {
            "app/ids.py": (
                "def _sequence():\n"
                "    n = 0\n"
                "    while True:\n"
                "        n += 1\n"
                "        yield f'ID-{n}'\n\n\n"
                "_ids = _sequence()\n\n\n"
                "def next_id():\n    return next(_ids)\n"
            ),
        },
    ),
}


@pytest.mark.parametrize("case", list(_CASES))
def test_no_changed_test_is_left_out(tmp_path: Path, case: str) -> None:
    files, edit = _CASES[case]
    _oracle(tmp_path, {**_REST, **files}, edit)


_FILE_CASES: dict[str, tuple[dict[str, Content], dict[str, Content]]] = {
    # On Windows `os.path.isfile` is written in C, and so is `filter`: no call to see.
    "a_probe_handed_to_filter": (
        {
            "settings.py": (
                "import os\n\n"
                "CANDIDATES = ('local.cfg', 'default.cfg')\n\n\n"
                "def load():\n"
                "    path = next(filter(os.path.isfile, CANDIDATES))\n"
                "    with open(path) as handle:\n"
                "        return handle.read().strip()\n"
            ),
            "default.cfg": "debug=0\n",
            "test_settings.py": (
                "from settings import load\n\n\ndef test_debug_off():\n"
                "    assert load() == 'debug=0'\n"
            ),
        },
        {"local.cfg": "debug=1\n"},
    ),
    "a_probe_handed_to_map": (
        {
            "data/a.txt": "a",
            "data/b.txt": "b",
            "test_all.py": (
                "import os\n\n\ndef test_all_there():\n"
                "    assert all(map(os.path.exists, ['data/a.txt', 'data/b.txt', 'data/c.txt']))"
                " is False\n"
            ),
        },
        {"data/c.txt": "c"},
    ),
    # Asked about first, a source file was then taken for none of anyone's business.
    "a_source_file_asked_about_and_then_read": (
        {
            "scripts/release.py": 'VERSION = "1.0"\n',
            "test_release.py": (
                "import os\n\n"
                "SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),"
                " 'scripts', 'release.py')\n\n\n"
                "def test_release_version():\n"
                "    assert os.path.isfile(SCRIPT)\n"
                "    with open(SCRIPT) as handle:\n"
                "        assert 'VERSION = \"1.0\"' in handle.read()\n"
            ),
        },
        {"scripts/release.py": 'VERSION = "2.0"\n'},
    ),
}


@pytest.mark.parametrize("case", list(_FILE_CASES))
def test_no_test_of_a_changed_file_is_left_out(tmp_path: Path, case: str) -> None:
    files, edit = _FILE_CASES[case]
    _oracle(tmp_path, {**_REST, **files}, edit)


def _future(path: Path, hours: int) -> None:
    at = time.time_ns() + hours * 3_600_000_000_000
    os.utime(path, ns=(at, at))


def test_a_file_outside_the_project_with_a_time_yet_to_come(tmp_path: Path) -> None:
    """A checkout on a share, a clock that was set back: the file looked written during the
    run, was taken for something the run made, and was never looked at again."""
    outside = tmp_path / "out" / "o.txt"
    test = (
        "from pathlib import Path\n\n\ndef test_outside():\n"
        "    text = (Path(__file__).parents[1] / 'out' / 'o.txt').read_text()\n"
        "    assert text.strip() == '1'\n"
    )
    root = _make(tmp_path / "proj", {**_REST, "test_outside.py": test})
    _put(outside, "1\n")
    _future(outside, 2)
    first, ran = _rustest(root, "--affected", "-n", "1")
    assert set(ran.values()) == {"passed"}, first.stdout + first.stderr
    outside.write_text("2\n", encoding="utf-8")
    _future(outside, 3)
    second, again = _rustest(root, "--affected", "-n", "1")
    assert again.get("test_outside.py::test_outside") == "failed", _affected_line(second)


def test_a_file_of_the_project_with_a_time_yet_to_come_runs_once_more_and_no_more(
    tmp_path: Path,
) -> None:
    test = "def test_inside():\n    assert open('in.txt').read().strip() == '1'\n"
    root = _make(tmp_path / "proj", {**_REST, "test_inside.py": test, "in.txt": "1\n"})
    _future(root / "in.txt", 2)
    for _ in range(2):
        proc, ran = _rustest(root, "--affected", "-n", "1")
        assert "failed" not in ran.values(), proc.stdout + proc.stderr
    third, ran = _rustest(root, "--affected", "-n", "1")
    assert not ran and "nothing" in third.stderr, _affected_line(third)
    _put(root / "in.txt", "2\n")
    _future(root / "in.txt", 3)
    fourth, ran = _rustest(root, "--affected", "-n", "1")
    assert ran.get("test_inside.py::test_inside") == "failed", _affected_line(fourth)


def test_a_fresh_file_edited_again_while_the_tests_run(tmp_path: Path) -> None:
    """Saved just before the run, and again while it ran, after the test had read it: the
    record took the bytes it found afterwards for those the test read."""
    go, done = tmp_path / "go", tmp_path / "done"
    test = (
        "import os, time\n\n\ndef test_data():\n"
        "    text = open('data.txt').read()\n"
        f"    open({str(go)!r}, 'w').close()\n"
        "    for _ in range(600):\n"
        f"        if os.path.exists({str(done)!r}):\n"
        "            break\n"
        "        time.sleep(0.05)\n"
        "    assert text.startswith('ok')\n"
    )
    root = _make(tmp_path / "proj", {**_REST, "test_data.py": test, "data.txt": "ok\n"})
    done.write_text("")
    first, ran = _rustest(root, "--affected", "-n", "1")
    assert set(ran.values()) == {"passed"}, first.stdout + first.stderr
    go.unlink()
    done.unlink()

    def save_again() -> None:
        for _ in range(1200):
            if go.exists():
                break
            time.sleep(0.05)
        (root / "data.txt").write_text("bad\n", encoding="utf-8")
        done.write_text("")

    (root / "data.txt").write_text("ok2\n", encoding="utf-8")
    editor = threading.Thread(target=save_again)
    editor.start()
    second, ran = _rustest(root, "--affected", "-n", "1")
    editor.join()
    assert ran.get("test_data.py::test_data") == "passed", second.stdout + second.stderr
    third, ran = _rustest(root, "--affected", "-n", "1")
    assert ran.get("test_data.py::test_data") == "failed", _affected_line(third)
