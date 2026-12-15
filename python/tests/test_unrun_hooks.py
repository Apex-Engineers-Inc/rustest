"""A conftest's ``pytest_*`` hooks are not run, and the run says so once on stderr.

The engine has no plugin system, so a hook in a loaded conftest (or ``pytest_plugins``
module) is inert.  The line is a warning: exit code, stdout, JSON and ``--llm`` output are
exactly what the same tree without the hook produces.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .helpers import make_tree as _tree, run as _run

_NOTE = "NOTE: "
_TEST = "def test_ok():\n    pass\n"
_HOOK = "def pytest_report_header(config):\n    pass\n"


def _rustest(tree: Path, *args: str, env: dict[str, str] | None = None):
    # These pin the NOTE rustest prints when it runs anyway, so they opt out of the fallback.
    return _run([sys.executable, "-m", "rustest", "--no-pytest-fallback", *args], tree, env)


def _notes(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if "pytest hook" in line]


def test_one_hook_is_named_once_and_changes_nothing_else(tmp_path: Path) -> None:
    hooked = _tree(tmp_path, "hooked", {"conftest.py": _HOOK, "test_a.py": _TEST})
    plain = _tree(tmp_path, "plain", {"conftest.py": "", "test_a.py": _TEST})

    with_hook = _rustest(hooked)
    without = _rustest(plain)

    assert _notes(with_hook.stderr) == [
        _NOTE
        + "1 pytest hook in conftest files is not run (rustest has no plugin system):"
        + " conftest.py::pytest_report_header"
    ]
    assert _notes(without.stderr) == []
    assert (with_hook.returncode, with_hook.stdout) == (without.returncode, without.stdout)


def test_nested_conftests_across_workers_are_deduped_and_sorted(tmp_path: Path) -> None:
    files = {
        "conftest.py": "def pytest_report_header(config):\n    pass\n",
        "tests/conftest.py": (
            "def pytest_report_header(config):\n    pass\n"
            "def pytest_itemcollected(item):\n    pass\n"
            # run natively, so not named
            "def pytest_addoption(parser):\n    pass\n"
            "pytest_plugins = []\n"
        ),
        "tests/test_a.py": _TEST,
        "tests/test_b.py": _TEST,
        "tests/test_c.py": _TEST,
        "test_top.py": _TEST,
    }
    tree = _tree(tmp_path, "nested", files)

    result = _rustest(tree, "-n", "4")

    assert result.returncode == 0
    assert _notes(result.stderr) == [
        _NOTE
        + "3 pytest hooks in conftest files are not run (rustest has no plugin system):"
        + " conftest.py::pytest_report_header,"
        + " tests/conftest.py::pytest_itemcollected,"
        + " tests/conftest.py::pytest_report_header"
    ]


def test_a_pytest_plugins_module_is_named_by_its_dotted_name(tmp_path: Path) -> None:
    tree = _tree(
        tmp_path,
        "plugin",
        {
            "conftest.py": 'pytest_plugins = ["myplug"]\n',
            "myplug.py": "def pytest_runtest_protocol(item):\n    pass\n",
            "test_a.py": _TEST,
        },
    )

    result = _rustest(tree)

    assert result.returncode == 0
    assert "myplug::pytest_runtest_protocol" in "".join(_notes(result.stderr))


def test_hooks_in_nested_pytest_plugins_are_named_and_their_fixtures_visible(
    tmp_path: Path,
) -> None:
    """pytest registers a plugin's own ``pytest_plugins`` too, so a hook two levels down is a
    hook the run has (named here, a fallback reason with the CLI default), and a fixture
    defined there is visible to the tests."""
    tree = _tree(
        tmp_path,
        "nested",
        {
            "conftest.py": 'pytest_plugins = ["plugins"]\n',
            "plugins.py": 'pytest_plugins = ["shard"]\n',
            "shard.py": "import pytest\n\n\n@pytest.fixture\ndef shard_value():\n    return 7\n\n\n"
            "def pytest_report_header(config):\n    pass\n",
            "test_a.py": "def test_uses_nested(shard_value):\n    assert shard_value == 7\n",
        },
    )

    result = _rustest(tree)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "shard::pytest_report_header" in "".join(_notes(result.stderr))


def test_hooks_that_stay_with_rustest_are_still_named(tmp_path: Path) -> None:
    """``pytest_report_header`` and ``pytest_report_collectionfinish`` do not hand the session
    to pytest, but a suite can write files from them, so a run that skips them says so -- with
    the CLI's default, fallback on."""
    tree = _tree(
        tmp_path,
        "harmless",
        {
            "conftest.py": "def pytest_report_header(config):\n    return 'x'\n\n\n"
            "def pytest_report_collectionfinish(config, start_path, items):\n    return 'y'\n",
            "test_a.py": _TEST,
        },
    )

    result = _run([sys.executable, "-m", "rustest", "-n", "1"], tree)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "running this session under pytest" not in result.stderr
    assert _notes(result.stderr) == [
        _NOTE
        + "2 pytest hooks in conftest files are not run (rustest has no plugin system):"
        + " conftest.py::pytest_report_collectionfinish, conftest.py::pytest_report_header"
    ]


def test_a_declared_option_default_is_answered_natively(tmp_path: Path) -> None:
    """``pytest_addoption`` runs in the hook runtime: a declared option answers ``getoption``
    with its declared default, so the session needs no hand-off to pytest and agrees with it."""
    tree = _tree(
        tmp_path,
        "option",
        {
            "conftest.py": "def pytest_addoption(parser):\n"
            "    parser.addoption('--env', default='dev')\n",
            "test_a.py": "def test_env(request):\n"
            "    assert request.config.getoption('--env', default='prod') == 'dev'\n",
        },
    )

    assert _run([sys.executable, "-m", "rustest", "-n", "1"], tree).returncode == 0
    assert _rustest(tree, "-n", "1").returncode == 0


def test_without_fallback_the_supported_hooks_still_run_beside_an_unrun_one(
    tmp_path: Path,
) -> None:
    """``--no-pytest-fallback`` skips only the hand-off: the ``modifyitems`` deselection still
    happens, and the NOTE names just the hook that did not run."""
    tree = _tree(
        tmp_path,
        "beside",
        {
            "conftest.py": "def pytest_collection_modifyitems(config, items):\n"
            "    keep = [i for i in items if i.name != 'test_gone']\n"
            "    config.hook.pytest_deselected(items=[i for i in items if i not in keep])\n"
            "    items[:] = keep\n" + _HOOK,
            "test_a.py": _TEST + "def test_gone():\n    assert 0\n",
        },
    )

    result = _rustest(tree, "-n", "2")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed, 1 deselected" in result.stderr
    assert _notes(result.stderr) == [
        _NOTE
        + "1 pytest hook in conftest files is not run (rustest has no plugin system):"
        + " conftest.py::pytest_report_header"
    ]


def test_collect_only_lists_what_modifyitems_leaves(tmp_path: Path) -> None:
    """#161: the listing is what a run would run, the hook's deselection applied, with no NOTE."""
    tree = _tree(
        tmp_path,
        "co_modify",
        {
            "conftest.py": "def pytest_collection_modifyitems(config, items):\n"
            "    config.hook.pytest_deselected(items=items[1:])\n"
            "    items[:] = items[:1]\n",
            "test_a.py": _TEST + "def test_b():\n    pass\n",
        },
    )

    result = _rustest(tree, "--collect-only", "-q")

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == "test_a.py::test_ok\n"
    assert "1 test collected, 1 deselected" in result.stderr
    assert _NOTE not in result.stderr


def test_collect_only_names_hooks_of_conftests_it_loaded(tmp_path: Path) -> None:
    tree = _tree(tmp_path, "collect", {"conftest.py": _HOOK, "test_a.py": _TEST})

    # The default tier: a statically answerable tree, except that Tier S routes a directory
    # whose conftest defines a hook to a worker, which imports it and names the hook.
    result = _rustest(tree, "--collect-only", "-q")

    assert result.stdout.strip().splitlines()[0] == "test_a.py::test_ok"
    assert len(_notes(result.stderr)) == 1


def test_llm_stdout_is_still_jsonl_and_the_line_stays_on_stderr(tmp_path: Path) -> None:
    tree = _tree(tmp_path, "llm", {"conftest.py": _HOOK, "test_a.py": _TEST})

    result = _rustest(tree, "--llm")

    assert result.returncode == 0
    assert result.stdout.strip()
    for line in result.stdout.splitlines():
        json.loads(line)
    assert "pytest hook" not in result.stdout
    assert len(_notes(result.stderr)) == 1


def test_a_tree_without_hooks_says_nothing(tmp_path: Path) -> None:
    tree = _tree(
        tmp_path,
        "quiet",
        {"conftest.py": "pytest_plugins = []\ndef helper():\n    pass\n", "test_a.py": _TEST},
    )

    assert _notes(_rustest(tree).stderr) == []
