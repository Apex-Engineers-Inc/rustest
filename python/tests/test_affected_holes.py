"""``--affected`` regression tests, one per hole reviewers found.

Each case holds the same oracle: record with ``rustest --affected``, apply an edit, run
``rustest --affected`` again, then run plain ``rustest`` as ground truth. Every test whose
ground-truth status differs from its recorded status (or that fails or errors in ground truth)
must have been run by the second ``--affected`` run; when ground truth is a collection error
(exit 2), ``--affected`` must have exited the same way.

Known and still open (not tested here): which functions a test calls can depend on string hash
order (``set`` iteration), which differs per process.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from .helpers import clean_env, run

_counter = itertools.count(1)
Content = str | bytes


def _env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in clean_env().items() if not k.startswith(("PYTEST", "RUSTEST"))}
    env.update(extra)
    return env


def _put(path: Path, content: Content) -> None:
    """Write *content* and, when rewriting, land in a different whole second than before.

    Python's ``.pyc`` check compares whole-second mtimes, so a same-second rewrite of equal size
    would otherwise be invisible to a plain run as well.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    before = path.stat().st_mtime_ns if path.exists() else None
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    if before is not None and path.stat().st_mtime_ns // 10**9 <= before // 10**9:
        os.utime(path, ns=(before + 1_500_000_000, before + 1_500_000_000))


def _make(root: Path, files: dict[str, Content]) -> Path:
    for name, content in {"pytest.ini": "[pytest]\n", **files}.items():
        _put(root / name, content)
    return root


def _rustest(
    cwd: Path, *args: str, env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], dict[str, str | None]]:
    """Run ``rustest`` in *cwd*; return the process and ``{test id: status}`` of the run."""
    reports = cwd.parent / "reports"
    reports.mkdir(exist_ok=True)
    report = reports / f"report-{next(_counter)}.json"
    argv = [sys.executable, "-m", "rustest", *args, "--report-json", str(report)]
    proc = run(argv, cwd, env or _env())
    statuses: dict[str, str | None] = {}
    if report.exists():
        doc = json.loads(report.read_text(encoding="utf-8"))
        statuses = {t["id"]: t.get("status") for t in doc["tests"]}
    for line in proc.stdout.splitlines():  # a teardown error is in the summary, not the report
        word, _, rest = line.partition(" ")
        if word in ("ERROR", "FAILED") and "::" in rest:
            statuses[rest.split(" - ")[0].strip()] = word.lower()
    return proc, statuses


def _affected_line(proc: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in proc.stderr.splitlines() if "--affected" in line]


def _oracle(
    tmp_path: Path,
    files: dict[str, Content],
    edit: dict[str, Content] | Callable[[Path], None],
    *,
    args: tuple[str, ...] = ("-n", "1"),
    after_record: Callable[[Path], None] | None = None,
    later_args: tuple[str, ...] = (),
    subdir: str = "",
    env: dict[str, str] | None = None,
) -> None:
    """Record, edit, ``--affected``, ground truth; fail when a changed test did not run."""
    root = tmp_path / "proj"
    pytest_ini = f"{subdir}/pytest.ini" if subdir else "pytest.ini"
    _make(root, {pytest_ini: "[pytest]\n", **files})
    cwd = root / subdir if subdir else root
    first, before = _rustest(cwd, "--affected", *args, env=env)
    assert "no record of a complete run" in first.stderr, first.stdout + first.stderr
    if after_record:
        after_record(root)
    if callable(edit):
        edit(root)
    else:
        for name, content in edit.items():
            _put(root / name, content)
    second, ran = _rustest(cwd, "--affected", *args, *later_args, env=env)
    truth_run, truth = _rustest(cwd, *args, *later_args, env=env)
    if truth_run.returncode == 2:  # a collection error: --affected must report it too
        assert second.returncode == 2, (
            f"--affected exits {second.returncode} ({_affected_line(second)}), "
            f"a plain run exits 2 (collection error)"
        )
        return
    missed = sorted(
        t
        for t, s in truth.items()
        if t not in ran
        and (before.get(t) != s if t in before else s not in ("passed", "skipped"))
        or (t not in ran and s in ("failed", "error"))  # failed last time: must run again
    )
    assert not missed, (
        f"--affected did not run {missed}\n"
        f"affected: {_affected_line(second)} ran={ran} exit={second.returncode}\n"
        f"truth: {truth} exit={truth_run.returncode}"
    )


class Case(NamedTuple):
    files: dict[str, Content]
    edit: dict[str, Content]
    later_args: tuple[str, ...] = ()
    subdir: str = ""


_NO_JINJA = importlib.util.find_spec("jinja2") is None
_MISSING_STDLIB = "fcntl" if sys.platform == "win32" else "winreg"

CASES: dict[str, Case] = {
    # `--strict-markers` is not in the record key: it reused a plain record and said "nothing".
    "cli_flags_not_in_key": Case(
        {
            "test_lib.py": (
                "import pytest\n\n@pytest.mark.slowish\n"
                "def test_known():\n    pass\n\n"
                "def test_ok():\n    pass\n"
            ),
        },
        {},
        ("--strict-markers",),
    ),
    # A coding cookie is a comment, yet it decides what string literals mean.
    "coding_cookie": Case(
        {
            "names.py": (
                "# -*- coding: latin-1 -*-\n\ndef cafe():\n    return 'caf\u00c3\u00a9'\n"
            ).encode("latin-1"),
            "test_names.py": "import names\n\ndef test_len():\n    assert len(names.cafe()) == 5\n",
        },
        {"names.py": "\ndef cafe():\n    return 'caf\u00c3\u00a9'\n".encode("latin-1")},
    ),
    # `python_files = *.py` makes conftest.py a test file; a new autouse fixture breaks the rest.
    "conftest_matches_python_files": Case(
        {
            "pytest.ini": "[pytest]\npython_files = *.py\n",
            "conftest.py": "import pytest\n\n@pytest.fixture\ndef unused():\n    return 1\n",
            "test_a.py": "def test_a():\n    pass\n",
            "test_b.py": "def test_b():\n    pass\n",
        },
        {
            "conftest.py": (
                "import pytest\n\n@pytest.fixture\ndef unused():\n    return 1\n\n"
                "@pytest.fixture(autouse=True)\ndef guard():\n    raise RuntimeError('no network')\n"
            )
        },
    ),
    # Adding a case file to a directory that tests list (glob, parametrize) is not seen.
    "data_dir_new_case": Case(
        {
            "cases/a.json": '{"x": 1}',
            "test_cases.py": (
                "import json, pathlib\n"
                "HERE = pathlib.Path(__file__).parent / 'cases'\n\n"
                "def test_all_cases_valid():\n"
                "    for f in sorted(HERE.glob('*.json')):\n"
                "        assert json.loads(f.read_text())['x'] > 0, f\n"
            ),
            "test_param.py": (
                "import json, pathlib, pytest\n"
                "HERE = pathlib.Path(__file__).parent / 'cases'\n\n"
                "@pytest.mark.parametrize('f', sorted(p.name for p in HERE.glob('*.json')))\n"
                "def test_case(f):\n"
                "    assert json.loads((HERE / f).read_text())['x'] > 0\n"
            ),
        },
        {"cases/b.json": '{"x": -1}'},
    ),
    # Default values run at import: a new function with a misspelt constant breaks the module.
    "default_arg_at_import": Case(
        {
            "lib.py": "TIMEOUT = 5\n\ndef run():\n    return TIMEOUT\n",
            "test_lib.py": "import lib\n\ndef test_run():\n    assert lib.run() == 5\n",
        },
        {
            "lib.py": (
                "TIMEOUT = 5\n\ndef run():\n    return TIMEOUT\n\n"
                "def wait(timeout=DEFAULT_TIMEOUT):\n    return timeout\n"
            )
        },
    ),
    # A file read by a test is not recorded when a path part starts with '.' (.env, .data/).
    # (Also covers the same hole reported for a `.settings.json` read through `json.load`.)
    "dotfile_data": Case(
        {
            ".env": "MODE=fast\n",
            "settings.py": (
                "def mode():\n    for line in open('.env'):\n"
                "        k, _, v = line.strip().partition('=')\n"
                "        if k == 'MODE':\n            return v\n"
            ),
            "test_settings.py": (
                "import settings\n\ndef test_mode():\n    assert settings.mode() == 'fast'\n"
            ),
        },
        {".env": "MODE=slow\n"},
    ),
    # An opened file counts by its stamp at selection time; test_generate writes what
    # test_validate reads, and only test_generate was selected.
    "file_written_by_earlier_test": Case(
        {
            "report.py": "def render():\n    return 'total: 3'\n",
            "test_report.py": (
                "import pathlib, report\n"
                "OUT = pathlib.Path(__file__).parent / 'out' / 'report.txt'\n\n"
                "def test_generate():\n"
                "    OUT.parent.mkdir(exist_ok=True)\n"
                "    OUT.write_text(report.render())\n\n"
                "def test_validate():\n"
                "    assert OUT.read_text().startswith('total:')\n\n"
                "def test_o1():\n    pass\n\ndef test_o2():\n    pass\n"
            ),
        },
        {"report.py": "def render():\n    return 'sum: 3'\n"},
    ),
    # Tests that only resume a shared generator record nothing of it (PY_RESUME is not seen).
    "generator_resumed": Case(
        {
            "names.py": (
                "def make_names():\n    i = 0\n    while True:\n"
                "        yield f'user{i}'\n        i += 1\n"
            ),
            "conftest.py": (
                "import pytest, names\n\n@pytest.fixture(scope='session')\n"
                "def name_source():\n    return names.make_names()\n"
            ),
            "test_names.py": (
                "def test_first(name_source):\n    assert next(name_source).startswith('user')\n\n"
                "def test_second(name_source):\n    assert next(name_source).startswith('user')\n\n"
                "def test_third(name_source):\n    assert next(name_source).startswith('user')\n\n"
                "def test_other1():\n    pass\n\ndef test_other2():\n    pass\n\n"
                "def test_other3():\n    pass\n"
            ),
        },
        {
            "names.py": (
                "def make_names():\n    i = 0\n    while True:\n"
                "        yield f'member{i}' if i else 'user0'\n        i += 1\n"
            )
        },
    ),
    # A new handler found by name (getattr/globals) is reached by an unchanged dispatcher.
    "getattr_dispatch": Case(
        {
            "handlers.py": "def handle_default(x):\n    return 'default'\n",
            "dispatch.py": (
                "import handlers\n\n"
                "def dispatch(kind, x):\n"
                "    return getattr(handlers, 'handle_' + kind, handlers.handle_default)(x)\n"
            ),
            "test_dispatch.py": (
                "from dispatch import dispatch\n\n"
                "def test_json():\n    assert dispatch('json', 1) == 'default'\n"
            ),
        },
        {
            "handlers.py": (
                "def handle_default(x):\n    return 'default'\n\n"
                "def handle_json(x):\n    raise NotImplementedError\n"
            )
        },
    ),
    # Blank or '#' lines inside a multi-line string (a parametrize case) are test input.
    "header_hash_lines": Case(
        {
            "md.py": (
                "def headings(text):\n"
                "    return [l for l in text.splitlines() if l.startswith('# ')]\n"
            ),
            "test_md.py": (
                "import pytest, md\n\n"
                "@pytest.mark.parametrize('doc', ['''\n# Title\nbody\n'''], ids=['doc'])\n"
                "def test_one_heading(doc):\n"
                "    assert md.headings(doc) == ['# Title']\n"
            ),
        },
        {
            "test_md.py": (
                "import pytest, md\n\n"
                "@pytest.mark.parametrize('doc', ['''\n#Title\nbody\n'''], ids=['doc'])\n"
                "def test_one_heading(doc):\n"
                "    assert md.headings(doc) == ['# Title']\n"
            )
        },
    ),
    # Swapping `import x as parse` targets leaves an identical import shape.
    "import_alias_swap": Case(
        {
            "codecs_impl.py": (
                "def parse_v1(s):\n    return int(s)\n\ndef parse_v2(s):\n    return s.strip()\n"
            ),
            "reader.py": "from codecs_impl import parse_v1 as parse\n\ndef read(s):\n    return parse(s)\n",
            "test_reader.py": "import reader\n\ndef test_read():\n    assert reader.read(' 7 ') == 7\n",
        },
        {
            "reader.py": (
                "from codecs_impl import parse_v2 as parse\n\ndef read(s):\n    return parse(s)\n"
            )
        },
    ),
    # A new `from <loaded module> import <missing name>` makes every importer fail.
    "import_missing_name": Case(
        {
            "pkg/__init__.py": "",
            "pkg/util.py": "def helper():\n    return 1\n",
            "pkg/core.py": "from pkg.util import helper\n\ndef run():\n    return helper()\n",
            "test_core.py": "from pkg.core import run\n\ndef test_run():\n    assert run() == 1\n",
        },
        {
            "pkg/core.py": (
                "from pkg.util import helper\nfrom pkg.util import new_helper\n\n"
                "def run():\n    return helper()\n"
            )
        },
    ),
    # A new import of a module that was loaded lazily moves its import-time side effects.
    "import_order_side_effect": Case(
        {
            "registry.py": (
                "PLUGINS = {}\n\ndef register(name):\n    def deco(f):\n"
                "        PLUGINS[name] = f\n        return f\n    return deco\n\n"
                "def names():\n    return sorted(PLUGINS)\n"
            ),
            "builtin_plugins.py": (
                "from registry import register\n\n@register('csv')\ndef csv():\n    return 1\n"
            ),
            "extra_plugin.py": (
                "from registry import register\n\n@register('xml')\ndef xml():\n    return 2\n"
            ),
            "app.py": (
                "import registry, builtin_plugins\n\ndef available():\n    return registry.names()\n"
            ),
            "test_app.py": "import app\n\ndef test_available():\n    assert app.available() == ['csv']\n",
            "test_zz_extra.py": (
                "def test_extra():\n    import extra_plugin\n    assert extra_plugin.xml() == 2\n"
            ),
        },
        {
            "app.py": (
                "import registry, builtin_plugins\nimport extra_plugin\n\n"
                "def available():\n    return registry.names()\n"
            )
        },
    ),
    # A new import of a stdlib module that does not exist on this platform raises.
    "import_platform_module": Case(
        {
            "lib.py": "import os\n\ndef run():\n    return os.sep\n",
            "test_lib.py": "import lib\n\ndef test_run():\n    assert lib.run()\n",
        },
        {"lib.py": f"import os\nimport {_MISSING_STDLIB}\n\ndef run():\n    return os.sep\n"},
    ),
    # `from pkg import submodule` imports a file never loaded before; its import code now runs.
    "import_unloaded_submodule": Case(
        {
            "pkg/__init__.py": "",
            "pkg/core.py": "def run():\n    return 1\n",
            "pkg/backend.py": "import not_installed_dependency\n\ndef go():\n    return 2\n",
            "test_core.py": "from pkg.core import run\n\ndef test_run():\n    assert run() == 1\n",
        },
        {"pkg/core.py": "from pkg import backend\n\ndef run():\n    return 1\n"},
    ),
    # A template cached in an installed library's memory is served to later tests from there.
    "library_template_cache": Case(
        {
            "templates/hello.txt": "Hello {{ name }}!",
            "views.py": (
                "import pathlib, jinja2\n"
                "ENV = jinja2.Environment(loader=jinja2.FileSystemLoader("
                "pathlib.Path(__file__).parent / 'templates'))\n\n"
                "def hello(name):\n"
                "    return ENV.get_template('hello.txt').render(name=name)\n"
            ),
            "test_views.py": (
                "import views\n\n"
                "def test_first():\n    assert views.hello('a') == 'Hello a!'\n\n"
                "def test_second():\n    assert views.hello('b') == 'Hello b!'\n\n"
                "def test_third():\n    assert views.hello('c') == 'Hello c!'\n\n"
                "def test_o1():\n    pass\n\ndef test_o2():\n    pass\n\ndef test_o3():\n    pass\n"
            ),
        },
        {"templates/hello.txt": "Hi {{ name }}!"},
    ),
    # Line numbers are visible to code (log records); a comment above a function moves them.
    "line_numbers": Case(
        {
            "lib.py": (
                "import logging\nlog = logging.getLogger('lib')\n\n"
                "def work():\n    log.warning('slow')\n"
            ),
            "test_lib.py": (
                "import lib\n\n"
                "def test_log_location(caplog):\n"
                "    lib.work()\n"
                "    assert [(r.filename, r.lineno) for r in caplog.records] == [('lib.py', 5)]\n"
            ),
        },
        {
            "lib.py": (
                "import logging\nlog = logging.getLogger('lib')\n\n"
                "# a comment\ndef work():\n    log.warning('slow')\n"
            )
        },
    ),
    # A lone '\r' ends a line for the tokenizer, shifting every line number the parser slices by.
    "lone_cr": Case(
        {
            "lib.py": (
                b"X = 1\r# old mac line ending above\n\n"
                b"def scale(x, factor=2):\n    return x * factor\n"
            ),
            "test_lib.py": "import lib\n\ndef test_scale():\n    assert lib.scale(3) == 6\n",
        },
        {
            "lib.py": (
                b"X = 1\r# old mac line ending above\n\n"
                b"def scale(x, factor=3):\n    return x * factor\n"
            )
        },
    ),
    # A module-level `__getattr__` (PEP 562) is bypassed once the name is defined directly.
    "module_getattr_shadow": Case(
        {
            "lazy.py": (
                "def __getattr__(name):\n    if name == 'heavy':\n"
                "        import heavy_impl\n        return heavy_impl.heavy\n"
                "    raise AttributeError(name)\n"
            ),
            "heavy_impl.py": "def heavy():\n    return 42\n",
            "test_lazy.py": "import lazy\n\ndef test_heavy():\n    assert lazy.heavy() == 42\n",
        },
        {
            "lazy.py": (
                "def __getattr__(name):\n    if name == 'heavy':\n"
                "        import heavy_impl\n        return heavy_impl.heavy\n"
                "    raise AttributeError(name)\n\ndef heavy():\n    return 0\n"
            )
        },
    ),
    # `os.system` starts a child process that is not recorded as one.
    "os_system_process": Case(
        {
            "tool.py": "import sys\n\nif __name__ == '__main__':\n    sys.exit(0)\n",
            "test_tool.py": (
                "import os, sys\n\n"
                "def test_tool_exits_zero():\n"
                "    assert os.system(f'\"{sys.executable}\" tool.py') == 0\n"
            ),
        },
        {"tool.py": "import sys\n\nif __name__ == '__main__':\n    sys.exit(3)\n"},
    ),
    # A pool's workers are started by one test; later tests reuse them and record nothing.
    "process_pool_reused": Case(
        {
            "par.py": (
                "from concurrent.futures import ProcessPoolExecutor\n"
                "POOL = ProcessPoolExecutor(1)\n\n"
                "def work(x):\n    return x * 2\n\n"
                "def compute(xs):\n    return list(POOL.map(work, xs))\n"
            ),
            "test_par.py": (
                "import par\n\n"
                "def test_first():\n    assert par.compute([1]) == [2]\n\n"
                "def test_second():\n    assert par.compute([2]) == [4]\n\n"
                "def test_third():\n    assert par.compute([3]) == [6]\n\n"
                "def test_o1():\n    pass\n\ndef test_o2():\n    pass\n\ndef test_o3():\n    pass\n"
            ),
        },
        {
            "par.py": (
                "from concurrent.futures import ProcessPoolExecutor\n"
                "POOL = ProcessPoolExecutor(1)\n\n"
                "def work(x):\n    return x * 3\n\n"
                "def compute(xs):\n    return list(POOL.map(work, xs))\n"
            )
        },
    ),
    # Hygiene tests that introspect a module (`inspect.getmembers`) see a new public function.
    "public_api_introspection": Case(
        {
            "api.py": "__all__ = ['get']\n\ndef get():\n    '''Get.'''\n    return 1\n",
            "test_api.py": (
                "import inspect, api\n\n"
                "def test_all_public_functions_exported():\n"
                "    public = {n for n, f in inspect.getmembers(api, inspect.isfunction)"
                " if not n.startswith('_')}\n"
                "    assert public == set(api.__all__)\n"
            ),
        },
        {
            "api.py": (
                "__all__ = ['get']\n\ndef get():\n    '''Get.'''\n    return 1\n\n"
                "def put():\n    return 2\n"
            )
        },
    ),
    # A project whose rootdir is a subdirectory of a tree under the temp dir still records src/.
    "source_outside_rootdir_in_temp": Case(
        {
            "src/lib.py": "def answer():\n    return 42\n",
            "tests/conftest.py": (
                "import os, sys\n"
                "sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))\n"
            ),
            "tests/test_lib.py": "import lib\n\ndef test_answer():\n    assert lib.answer() == 42\n",
        },
        {"src/lib.py": "def answer():\n    return 41\n"},
        (),
        "tests",
    ),
    # .py files read as text at import (hygiene tests) are recorded as data, not as imports.
    "source_read_as_data_at_import": Case(
        {
            "src/lib.py": "def debug_dump(x):\n    return repr(x)\n",
            "test_hygiene.py": (
                "import pathlib\n"
                "SOURCES = {p.name: p.read_text()"
                " for p in (pathlib.Path(__file__).parent / 'src').glob('*.py')}\n\n"
                "def test_no_breakpoints():\n"
                "    assert not [n for n, t in SOURCES.items() if 'breakpoint()' in t]\n"
            ),
        },
        {"src/lib.py": "def debug_dump(x):\n    breakpoint()\n    return repr(x)\n"},
    ),
    # A new test in a helper module that a test file star-imports is a new test in that file.
    # (Same hole as the shared-helper `common.py` reproduction; one case covers both.)
    "star_import_new_test": Case(
        {
            "suite_helpers.py": "def test_shared_one():\n    assert True\n",
            "test_backend.py": "from suite_helpers import *\n",
        },
        {
            "suite_helpers.py": (
                "def test_shared_one():\n    assert True\n\n"
                "def test_shared_two():\n    assert False\n"
            )
        },
    ),
    # A new function in the later star-imported module shadows the earlier module's name.
    "star_import_shadow": Case(
        {
            "base.py": "def parse(s):\n    return int(s)\n",
            "extra.py": "def other():\n    return 0\n",
            "api.py": "from base import *\nfrom extra import *\n",
            "test_api.py": "import api\n\ndef test_parse():\n    assert api.parse('3') == 3\n",
        },
        {"extra.py": "def other():\n    return 0\n\ndef parse(s):\n    return -int(s)\n"},
    ),
    # Editing a constant in a star-imported test file reruns only that file, not its importer.
    "star_import_test_file": Case(
        {
            "test_common.py": "LIMIT = 3\n\ndef test_common():\n    pass\n",
            "test_users.py": "from test_common import *\n\ndef test_limit():\n    assert LIMIT == 3\n",
            "test_other.py": "def test_o1():\n    pass\n\ndef test_o2():\n    pass\n",
        },
        {"test_common.py": "LIMIT = 4\n\ndef test_common():\n    pass\n"},
    ),
    # Module-level code in one test file (a sys.path tweak) affects tests of other files.
    "test_file_module_side_effect": Case(
        {
            "vendor/vendored.py": "def v():\n    return 1\n",
            "test_a.py": (
                "import os, sys\n"
                "sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'vendor'))\n\n"
                "def test_a():\n    pass\n"
            ),
            "test_b.py": "import vendored\n\ndef test_b():\n    assert vendored.v() == 1\n",
            "test_c.py": "def test_c1():\n    pass\n\ndef test_c2():\n    pass\n",
        },
        {"test_a.py": "import os, sys\n\ndef test_a():\n    pass\n"},
    ),
    # `try: from fast import speedup / except ImportError: def speedup` meets a new `fast.speedup`.
    "try_import_fallback": Case(
        {
            "fast.py": "def other():\n    return 0\n",
            "impl.py": (
                "try:\n    from fast import speedup\n"
                "except ImportError:\n    def speedup(x):\n        return x * 2\n"
            ),
            "test_impl.py": "from impl import speedup\n\ndef test_speedup():\n    assert speedup(2) == 4\n",
        },
        {"fast.py": "def other():\n    return 0\n\ndef speedup(x):\n    return x + 2 + 1\n"},
    ),
    # A module fixture's teardown calls project code that is recorded against another test.
    "wide_fixture_teardown": Case(
        {
            "db.py": (
                "class Conn:\n    def query(self):\n        return 1\n"
                "    def close(self):\n        pass\n"
            ),
            "test_a.py": (
                "import pytest, db\n\n"
                "@pytest.fixture(scope='module')\n"
                "def conn():\n    c = db.Conn()\n    yield c\n    c.close()\n\n"
                "def test_a1(conn):\n    assert conn.query() == 1\n\n"
                "def test_a2(conn):\n    assert conn.query() == 1\n"
            ),
            "test_b.py": "def test_b1():\n    pass\n\ndef test_b2():\n    pass\n\ndef test_b3():\n    pass\n",
        },
        {
            "db.py": (
                "class Conn:\n    def query(self):\n        return 1\n"
                "    def close(self):\n        raise RuntimeError('close failed')\n"
            )
        },
    ),
    # A strict xfail for a not-yet-written function XPASSes (fails) once it is implemented.
    "xfail_strict_new_function": Case(
        {
            "calc.py": "def add(a, b):\n    return a + b\n",
            "test_calc.py": (
                "import pytest, calc\n\n"
                "@pytest.mark.xfail(strict=True, reason='not written yet')\n"
                "def test_mul():\n    assert calc.mul(2, 3) == 6\n\n"
                "def test_add():\n    assert calc.add(2, 3) == 5\n"
            ),
        },
        {"calc.py": ("def add(a, b):\n    return a + b\n\ndef mul(a, b):\n    return a * b\n")},
    ),
    # A fixture teardown that raises is an error: the record must not keep the test as passed.
    # Function and module scope (the teardown of a module fixture runs at the module's end).
    "teardown_error_forgotten_function": Case(
        {
            "conftest.py": (
                "import pytest\n@pytest.fixture(scope='function')\n"
                "def res():\n    yield 1\n    raise RuntimeError('teardown broke')\n"
            ),
            "test_a.py": "def test_uses(res): assert res == 1\n",
            "test_b.py": "def test_other(): pass\n",
        },
        {},
    ),
    "teardown_error_forgotten_module": Case(
        {
            "conftest.py": (
                "import pytest\n@pytest.fixture(scope='module')\n"
                "def res():\n    yield 1\n    raise RuntimeError('teardown broke')\n"
            ),
            "test_a.py": "def test_uses(res): assert res == 1\n",
            "test_b.py": "def test_other(): pass\n",
        },
        {},
    ),
}


def _case(name: str, *marks: pytest.MarkDecorator) -> object:
    return pytest.param(name, id=name, marks=marks)


@pytest.mark.parametrize(
    "name",
    [
        _case(
            name,
            *(
                [pytest.mark.skipif(_NO_JINJA, reason="needs jinja2")]
                if name == "library_template_cache"
                else []
            ),
        )
        for name in CASES
    ],
)
def test_the_changed_test_is_run(name: str, tmp_path: Path) -> None:
    case = CASES[name]
    if name == "source_outside_rootdir_in_temp":
        # Needs a tree directly under the temp directory; pytest's own `pytest-of-*` root is
        # treated as written by a test run, so tmp_path would not reproduce the case.
        with tempfile.TemporaryDirectory(prefix="rustest-holes-") as outside:
            _oracle(Path(outside), case.files, case.edit, subdir=case.subdir)
        return
    _oracle(tmp_path, case.files, case.edit, later_args=case.later_args, subdir=case.subdir)


def test_extensionless_script_is_found_after_a_cached_rerecord(tmp_path: Path) -> None:
    """A script without .py (loaded with SourceFileLoader) is read from a valid .pyc, not opened."""
    load = (
        "import importlib.machinery, importlib.util, pathlib\n"
        "PATH = str(pathlib.Path(__file__).parent / 'bin' / 'tool')\n"
        "loader = importlib.machinery.SourceFileLoader('tool', PATH)\n"
        "spec = importlib.util.spec_from_loader('tool', loader)\n"
        "tool = importlib.util.module_from_spec(spec)\n"
        "loader.exec_module(tool)\n\n"
        "def test_tool():\n    assert tool.main() == 0\n"
    )

    def rerecord(root: Path) -> None:
        # a full re-record while the .pyc is valid
        _put(root / "pytest.ini", "[pytest]\n# touched\n")
        _rustest(root, "--affected", "-n", "1")

    _oracle(
        tmp_path,
        {"bin/tool": "def main():\n    return 0\n", "test_tool.py": load},
        {"bin/tool": "def main():\n    return 1\n"},
        after_record=rerecord,
    )


# ---- scripts that check more than "the changed test ran" -----------------------------------


class _History:
    """The last status each test got from an ``--affected`` run that ran it."""

    def __init__(self, root: Path, *opts: str) -> None:
        self.root, self.opts = root, opts
        self.known: dict[str, str | None] = {}

    def affected(
        self, *args: str, cwd: Path | None = None, env: dict[str, str] | None = None
    ) -> tuple[int, dict[str, str | None], str, str]:
        proc, st = _rustest(cwd or self.root, "--affected", *self.opts, *args, env=env)
        self.known.update(st)
        why = next(iter(_affected_line(proc)), "")
        return proc.returncode, st, why, proc.stdout + proc.stderr

    def check(
        self, *args: str, cwd: Path | None = None, env: dict[str, str] | None = None
    ) -> tuple[list[str], str, dict[str, str | None], dict[str, str | None]]:
        """``--affected`` now, then a plain run in a copy; the ids it missed."""
        before = dict(self.known)
        _, st, why, _ = self.affected(*args, cwd=cwd, env=env)
        copy = Path(tempfile.mkdtemp(dir=self.root.parent)) / self.root.name
        shutil.copytree(
            self.root, copy, ignore=shutil.ignore_patterns(".rustest_cache", "__pycache__")
        )
        run_in = copy / (cwd.relative_to(self.root) if cwd else "")
        _, truth = _rustest(run_in, *self.opts, *args, env=env)
        missed = sorted(t for t, s in truth.items() if t not in st and before.get(t) != s)
        return missed, why, st, truth


def _plain_exit(root: Path, *args: str) -> int:
    return _rustest(root, "-n", "1", *args)[0].returncode


def test_deleted_imported_test_file_is_an_import_error(tmp_path: Path) -> None:
    """Renaming a test file another test imports: --affected must exit as a plain run does."""
    r = _make(
        tmp_path / "p",
        {
            "test_utils.py": "LIMIT = 3\ndef test_limit(): assert LIMIT == 3\n",
            "test_a.py": "from test_utils import LIMIT\ndef test_a(): assert LIMIT > 0\n",
            "test_b.py": "def test_b(): pass\n",
        },
    )
    h = _History(r, "-n", "1")
    h.affected()
    (r / "test_utils.py").rename(r / "test_utils_old.py")  # an unfinished rename
    code, st, why, _ = h.affected()
    assert code == _plain_exit(r), f"--affected exits {code} ({why}) and ran {st}"


@pytest.mark.parametrize(
    ("label", "first"),
    [("deselect", ["--deselect", "test_a.py::test_x"]), ("ignore", ["--ignore", "skip"])],
)
def test_deselect_and_ignore_are_not_reused_from_the_record(
    label: str, first: list[str], tmp_path: Path
) -> None:
    """A run narrowed with --deselect/--ignore records fewer tests; a later full run runs them."""
    r = _make(
        tmp_path / "p",
        {
            "lib.py": "def a():\n    return 1\n",
            "test_a.py": (
                "import lib, pytest\ndef test_keep(): pass\ndef test_x(): assert lib.a() == 2\n"
            ),
            "skip/test_s.py": "def test_s(): assert 0\n",
            "test_m.py": "import pytest\n@pytest.mark.unregistered\ndef test_m(): pass\n",
        },
    )
    h = _History(r, "-n", "1")
    h.affected(*first)
    missed, why, st, truth = h.check()
    assert not missed, f"[{label}] missed {missed}; affected: {why} {st}; truth: {truth}"


def test_a_new_test_file_with_a_known_basename_is_a_collection_error(tmp_path: Path) -> None:
    """Two test files with one basename and no __init__.py: a plain run exits 2."""
    r = _make(
        tmp_path / "p",
        {"test_a.py": "def test_a(): pass\n", "tests/test_b.py": "def test_b(): pass\n"},
    )
    h = _History(r, "-n", "1")
    h.affected()
    _put(r / "sub" / "test_a.py", "def test_a_too(): pass\n")
    code, st, why, _ = h.affected()
    assert code == _plain_exit(r), f"--affected exits {code} ({why}) and ran {st}"


def test_an_edit_that_leaves_no_test_exits_like_a_plain_run(tmp_path: Path) -> None:
    """The only test file is edited to hold no test: a plain run exits 5, --affected must too."""
    r = _make(tmp_path / "p", {"test_a.py": "def test_a(): pass\n"})
    h = _History(r, "-n", "1")
    h.affected()
    _put(r / "test_a.py", "X = 1\n")
    code, _, why, _ = h.affected()
    assert code == _plain_exit(r), f"--affected exits {code} ({why})"


@pytest.mark.parametrize("scope", ["function", "class", "module", "session"])
def test_fixture_teardown_error_is_seen_after_editing_its_helper(
    scope: str, tmp_path: Path
) -> None:
    """A teardown's helper changes: the teardown error a plain run shows must be seen."""
    r = _make(
        tmp_path / "p",
        {
            "helper.py": "def cleanup():\n    pass\n",
            "conftest.py": (
                "import pytest, helper\n"
                f"@pytest.fixture(scope='{scope}')\n"
                "def res():\n    yield 1\n    helper.cleanup()\n"
            ),
            "test_a.py": "class TestA:\n    def test_uses(self, res): assert res == 1\n",
            "test_b.py": "def test_other(): pass\n",
        },
    )
    h = _History(r, "-n", "1")
    h.affected()
    _put(r / "helper.py", "def cleanup():\n    raise RuntimeError('teardown broke')\n")
    code, st, _, _ = h.affected()
    plain, truth = _rustest(r, "-n", "1")
    assert code == plain.returncode and all(truth.get(t) == s for t, s in st.items()), (
        f"--affected exits {code} with {st}, a plain run exits {plain.returncode} with {truth}"
    )


def test_lazy_global_initialised_by_the_first_test(tmp_path: Path) -> None:
    """`global _cfg; if _cfg is None: _cfg = load()` runs load() in one test; others read it."""
    r = _make(
        tmp_path / "p",
        {
            "cfg.py": (
                "_cfg = None\n\ndef load():\n    return {'limit': 5}\n\n"
                "def get():\n    global _cfg\n    if _cfg is None:\n        _cfg = load()\n"
                "    return _cfg\n"
            ),
            "test_a.py": "import cfg\ndef test_1(): assert cfg.get()['limit'] > 0\n",
            "test_b.py": (
                "import cfg\ndef test_2(): assert cfg.get()['limit'] == 5\n"
                "def test_3(): pass\ndef test_4(): pass\ndef test_5(): pass\n"
            ),
        },
    )
    h = _History(r, "-n", "1")
    h.affected()
    _put(r / "cfg.py", (r / "cfg.py").read_text().replace("'limit': 5", "'limit': 6"))
    missed, why, st, truth = h.check()
    assert not missed, f"missed {missed}; affected: {why} {st}; truth: {truth}"


def test_a_new_import_is_not_harmless_just_because_another_file_has_the_basename(
    tmp_path: Path,
) -> None:
    """`from .extra import NAME` where pkg/extra.py was never loaded but other/extra.py was."""
    r = _make(
        tmp_path / "p",
        {
            "pkg/__init__.py": "",
            "pkg/core.py": "REGISTRY = []\n\ndef handlers():\n    return REGISTRY\n",
            "pkg/extra.py": "from pkg.core import REGISTRY\nREGISTRY.append('extra')\nNAME = 1\n",
            "other/__init__.py": "",
            "other/extra.py": "X = 1\n",
            "test_c.py": (
                "import pkg.core, other.extra\n"
                "def test_none(): assert pkg.core.handlers() == []\n"
                "def test_o(): pass\n"
            ),
        },
    )
    h = _History(r, "-n", "1")
    h.affected()
    _put(r / "pkg/__init__.py", "from .extra import NAME\n")
    missed, why, st, truth = h.check()
    assert not missed, f"missed {missed}; affected: {why} {st}; truth: {truth}"


@pytest.mark.skipif(
    sys.platform != "win32", reason="replacing a read-only record only fails on Windows"
)
def test_unwritable_record_leaves_no_scratch_copies(tmp_path: Path) -> None:
    """A record that cannot be replaced must not leave `affected-<hash>.bin.<pid>` behind."""
    r = _make(
        tmp_path / "p",
        {
            "lib.py": "def a():\n    return 1\n",
            "test_a.py": "import lib\ndef test_a(): assert lib.a() == 1\n",
        },
    )
    h = _History(r, "-n", "1")
    h.affected()
    rec = next((r / ".rustest_cache").glob("affected-*.bin"))
    rec.chmod(0o444)
    try:
        for n in (2, 3):
            _put(r / "lib.py", f"def a():\n    return {n}\n")
            h.affected()
    finally:
        rec.chmod(0o666)
    left = sorted(p.name for p in (r / ".rustest_cache").glob("affected-*.bin.*"))
    assert not left, f"{len(left)} scratch records left behind: {left}"


def test_project_inside_the_interpreter_prefix_is_recorded(tmp_path: Path) -> None:
    """A project inside a venv made in its own root (`python -m venv .`) is not library code."""
    venv = tmp_path / "venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)],
        check=True,
        capture_output=True,
        timeout=120,
    )
    venv_python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    # give the venv's interpreter this environment's site-packages (rustest, its dependencies)
    site_dirs = [p for p in sys.path if p.endswith("site-packages")]
    pth = next(venv.glob("[Ll]ib*/**/site-packages"), None) or next(venv.glob("Lib/site-packages"))
    (pth / "outer.pth").write_text(
        "".join(f"import site; site.addsitedir({d!r})\n" for d in site_dirs), encoding="utf-8"
    )
    root = _make(
        venv / "proj",
        {
            "lib.py": "def a():\n    return 1\n",
            "test_a.py": "import lib\ndef test_a(): assert lib.a() == 1\ndef test_b(): pass\n",
        },
    )

    def go(*args: str) -> subprocess.CompletedProcess[str]:
        return run([str(venv_python), "-m", "rustest", "-n", "1", *args], root, _env())

    assert go("--affected").returncode == 0
    _put(root / "lib.py", "def a():\n    return 2\n")
    affected, plain = go("--affected"), go()
    assert not (affected.returncode == 0 and plain.returncode != 0), (
        f"MISSED test_a.py::test_a: {affected.stdout}{affected.stderr}"
    )


def test_switching_pythonpath_reruns_the_importers(tmp_path: Path) -> None:
    """PYTHONPATH decides which `helper.py` a test imports; both files already exist."""
    r = _make(
        tmp_path / "p",
        {
            "libA/helper.py": "def value():\n    return 1\n",
            "libB/helper.py": "def value():\n    return 2\n",
            "test_h.py": (
                "import helper\ndef test_h(): assert helper.value() == 1\ndef test_o(): pass\n"
            ),
        },
    )
    h = _History(r, "-n", "1")
    h.affected(env=_env(PYTHONPATH=str(r / "libA")))
    missed, why, st, truth = h.check(env=_env(PYTHONPATH=str(r / "libB")))
    assert not missed, f"missed {missed}; affected: {why} {st}; truth: {truth}"


def test_report_json_is_written_when_nothing_needs_to_run(tmp_path: Path) -> None:
    """--affected with nothing to run must not leave a stale --report-json from an earlier run."""
    r = _make(
        tmp_path / "p",
        {
            "lib.py": "def a():\n    return 1\n",
            "test_a.py": "import lib\ndef test_a(): assert lib.a() == 1\n",
        },
    )
    rep = tmp_path / "report.json"

    def go() -> subprocess.CompletedProcess[str]:
        argv = [sys.executable, "-m", "rustest", "--affected", "-n", "1", "--report-json", str(rep)]
        return run(argv, r, _env())

    go()
    _put(r / "lib.py", "def a():\n    return 2\n")
    go()  # fails: the report says failed
    failing = json.loads(rep.read_text(encoding="utf-8"))["summary"]
    _put(r / "lib.py", "def a():\n    return 1\n")
    go()  # reruns the failure: passes
    rep.write_text(json.dumps({"tests": [], "summary": failing, "exit_code": 1}), encoding="utf-8")
    proc = go()  # nothing to run
    doc = json.loads(rep.read_text(encoding="utf-8"))
    assert not (proc.returncode == 0 and doc.get("exit_code") != 0), (
        f"--affected exited 0 but left --report-json saying exit_code={doc.get('exit_code')}"
    )


def test_an_edit_that_keeps_mtime_and_size_of_a_data_file_is_seen(tmp_path: Path) -> None:
    """A data file edited to the same size with its mtime put back (`cp -p`, `rsync -t`)."""
    r = _make(
        tmp_path / "p",
        {
            "data.txt": "1\n",
            "test_x.py": (
                "def test_x(): assert open('data.txt').read() == '1\\n'\ndef test_y(): pass\n"
            ),
        },
    )
    h = _History(r, "-n", "1")
    h.affected()
    stamp = (r / "data.txt").stat()
    (r / "data.txt").write_bytes(b"2\n")  # bytes: the same size on every platform
    os.utime(r / "data.txt", ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    missed, why, st, truth = h.check()
    assert not missed, f"missed {missed}; affected: {why} {st}; truth: {truth}"


def test_strict_markers_exits_like_a_plain_run(tmp_path: Path) -> None:
    """`--affected --strict-markers` after a plain record must report the collection error."""
    r = _make(
        tmp_path / "p",
        {
            "lib.py": "def a():\n    return 1\n",
            "test_a.py": "import lib\ndef test_a(): assert lib.a() == 1\n",
            "test_m.py": "import pytest\n@pytest.mark.unregistered\ndef test_m(): pass\n",
        },
    )
    h = _History(r, "-n", "1")
    h.affected()
    code, _, why, _ = h.affected("--strict-markers")
    assert code == _plain_exit(r, "--strict-markers"), f"--affected exits {code} ({why})"


def test_a_record_made_from_a_subdirectory_does_not_hide_other_tests(tmp_path: Path) -> None:
    """A full run from `sub/` shares the record key of a run from the rootdir."""
    r = _make(
        tmp_path / "p",
        {
            "lib.py": "def a():\n    return 1\n",
            "sub/test_in.py": "def test_in(): pass\n",
            "other/test_out.py": "import lib\ndef test_out(): assert lib.a() == 1\n",
        },
    )
    h = _History(r, "-n", "1")
    h.affected(cwd=r / "sub")
    _put(r / "lib.py", "def a():\n    return 2\n")  # breaks other/test_out.py
    missed, why, st, truth = h.check()  # from the rootdir
    assert not missed, f"missed {missed}; affected: {why} {st}; truth: {truth}"


def test_a_record_made_from_a_testpaths_subdirectory_does_not_hide_other_tests(
    tmp_path: Path,
) -> None:
    """The same with `testpaths`: a record made from tests/sub/ holds only tests/sub/."""
    r = _make(
        tmp_path / "p",
        {
            "lib.py": "def b():\n    return 2\n",
            "pytest.ini": "[pytest]\ntestpaths = tests\n",
            "tests/conftest.py": (
                "import os, sys\nsys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))\n"
            ),
            "tests/test_t.py": "import lib\ndef test_t(): assert lib.b() == 2\n",
            "tests/sub/test_u.py": "def test_u(): pass\n",
        },
    )
    h = _History(r, "-n", "1")
    h.affected(cwd=r / "tests" / "sub")
    _put(r / "lib.py", "def b():\n    return 5\n")
    missed, why, st, truth = h.check()
    assert not missed, f"missed {missed}; affected: {why} {st}; truth: {truth}"


def test_a_data_file_written_by_one_test_and_read_by_another(tmp_path: Path) -> None:
    """Editing the writer must rerun the reader that a plain run fails right then."""
    r = _make(
        tmp_path / "p",
        {
            "test_w.py": "def test_1write(): open('out.txt', 'w').write('1')\n",
            "test_x.py": (
                "def test_2read(): assert open('out.txt').read() == '1'\ndef test_3(): pass\n"
            ),
            "test_y.py": "def test_4(): pass\ndef test_5(): pass\ndef test_6(): pass\n",
        },
    )
    h = _History(r, "-n", "1")
    for _ in range(3):
        h.affected()
    _put(r / "test_w.py", "def test_1write(): open('out.txt', 'w').write('2')\n")
    missed, why, st, truth = h.check()
    assert not missed, f"missed {missed}; affected: {why} {st}; truth: {truth}"
