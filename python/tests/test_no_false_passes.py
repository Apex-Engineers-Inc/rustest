"""A failing test must never be reported as anything else.

Each shape here once made rustest exit 0, or leave a passing report behind, where pytest fails.
pytest is the oracle for the ids and the outcomes.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import cast, override

import pytest

from .helpers import clean_env, make_tree, run, run_pytest


def _rustest(tree: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return run([sys.executable, "-m", "rustest", *args], tree)


def _outcomes(tree: Path, *args: str) -> tuple[int, list[tuple[str, str]]]:
    """rustest's own run (never pytest's), as ``(exit code, [(id, status)])`` in order."""
    report = tree / "report.json"
    done = _rustest(tree, "--no-pytest-fallback", "--report-json", str(report), *args)
    assert report.exists(), done.stdout + done.stderr
    tests = cast("list[dict[str, str]]", json.loads(report.read_text(encoding="utf-8"))["tests"])
    return done.returncode, [(test["id"], test["status"]) for test in tests]


def _pytest_outcomes(tree: Path, *args: str) -> tuple[int, list[tuple[str, str]]]:
    done = run_pytest(tree, ["-v", "-v", *args])
    found = re.findall(r"^(\S+::.+?) (PASSED|FAILED|SKIPPED)\b", done.stdout, re.MULTILINE)
    return done.returncode, [(test, status.lower()) for test, status in found]


# -- unittest's subTest ----------------------------------------------------------------------

_SUBTESTS = """
import unittest

class T(unittest.TestCase):
    ran = []

    def test_one_fails(self):
        for i in range(3):
            with self.subTest("case", i=i):
                self.assertNotEqual(i, 1)

    def test_several_fail(self):
        for i in range(3):
            with self.subTest(i=i):
                self.ran.append(i)
                self.assertEqual(i, 1)

    def test_skip_then_fail(self):
        for i in range(2):
            with self.subTest(i=i):
                if i == 0:
                    self.skipTest("not this one")
                self.fail("hidden by the skip")

    def test_fail_then_skip(self):
        with self.subTest(i=1):
            self.fail("hidden by the skip")
        self.skipTest("later")

    def test_pytest_fail(self):
        import pytest
        with self.subTest(i=1):
            pytest.fail("one")
        with self.subTest(i=2):
            pytest.fail("two")

    def test_all_pass(self):
        with self.subTest(i=1):
            pass

    def test_only_skips(self):
        with self.subTest(i=1):
            self.skipTest("s")

    def test_subtest_and_body(self):
        with self.subTest(i=1):
            self.fail("in the subtest")
        raise RuntimeError("in the body")

    @unittest.expectedFailure
    def test_expected(self):
        with self.subTest(i=1):
            self.fail("x")

    def test_z_later_subtests_ran(self):
        assert self.ran == [0, 1, 2]

class TearDownFails(unittest.TestCase):
    def tearDown(self):
        raise ValueError("cleanup broke")

    def test_skip(self):
        self.skipTest("s")
"""


def test_a_failing_subtest_fails_its_test(tmp_path: Path):
    tree = make_tree(tmp_path, "sub", {"test_s.py": _SUBTESTS})
    code, outcomes = _outcomes(tree)
    assert code == 1
    assert {test.rsplit("::", 1)[1]: status for test, status in outcomes} == {
        "test_one_fails": "failed",
        "test_several_fail": "failed",
        "test_skip_then_fail": "failed",
        "test_fail_then_skip": "failed",
        "test_pytest_fail": "failed",
        "test_subtest_and_body": "failed",
        "test_all_pass": "passed",
        "test_only_skips": "skipped",
        "test_expected": "xfailed",
        "test_z_later_subtests_ran": "passed",
        # pytest: 1 skipped, 1 error. The error must not be lost behind the skip.
        "test_skip": "failed",
    }


def test_the_message_names_every_failing_subtest(tmp_path: Path):
    tree = make_tree(tmp_path, "sub", {"test_s.py": _SUBTESTS})
    _ = _outcomes(tree)
    tests = json.loads((tree / "report.json").read_text(encoding="utf-8"))["tests"]
    message = {test["id"].rsplit("::", 1)[1]: test.get("message", "") for test in tests}
    assert "[case] (i=1)" in message["test_one_fails"]
    assert "(i=0)" in message["test_several_fail"]
    assert "(i=2)" in message["test_several_fail"]
    assert "(i=1)" not in message["test_several_fail"]
    both = message["test_subtest_and_body"]
    assert "in the subtest" in both and "in the body" in both
    assert "one" in message["test_pytest_fail"] and "two" in message["test_pytest_fail"]


def test_xfail_raises_is_asked_of_every_failed_subtest(tmp_path: Path):
    source = """
import unittest
import pytest

class T(unittest.TestCase):
    @pytest.mark.xfail(raises=AssertionError)
    def test_all_match(self):
        for i in range(2):
            with self.subTest(i=i):
                self.fail("x")

    @pytest.mark.xfail(raises=AssertionError)
    def test_one_does_not(self):
        with self.subTest(i=0):
            self.fail("x")
        with self.subTest(i=1):
            raise ValueError("not expected")
"""
    tree = make_tree(tmp_path, "xfail", {"test_s.py": source})
    _, outcomes = _outcomes(tree)
    assert [status for _, status in outcomes] == ["xfailed", "failed"]


# -- distinct cases that share a node id -------------------------------------------------------

_HEAD = "import pytest\n"
_BODY = "    assert (y, x) != ({y!r}, {x!r})\n"

#: The four cases' ids are c-a-b, c-b, c-a-a-b and c-a-b; each source fails for one (y, x).
_COLLISIONS = {
    "stacked": """
@pytest.mark.parametrize("x", ["a-b", "b"])
@pytest.mark.parametrize("y", ["c", "c-a"])
def test_it(x, y):
""",
    "stacked-dynamic": """
@pytest.mark.parametrize("x", list(("a-b", "b")))
@pytest.mark.parametrize("y", list(("c", "c-a")))
def test_it(x, y):
""",
    "fixtures": """
@pytest.fixture(params=["c", "c-a"])
def y(request): return request.param
@pytest.fixture(params=["a-b", "b"])
def x(request): return request.param
def test_it(y, x):
""",
    "module-fixture": """
@pytest.fixture(params=["c", "c-a"], scope="module")
def y(request): return request.param
@pytest.mark.parametrize("x", ["a-b", "b"])
def test_it(y, x):
""",
    "class": """
@pytest.mark.parametrize("x", ["a-b", "b"])
class TestK:
  @pytest.mark.parametrize("y", ["c", "c-a"])
  def test_it(self, x, y):
""",
}


@pytest.mark.parametrize("failing", [("c", "a-b"), ("c-a", "b")], ids=["first", "second"])
@pytest.mark.parametrize("shape", _COLLISIONS)
def test_cases_sharing_an_id_each_run(tmp_path: Path, shape: str, failing: tuple[str, str]):
    source = _HEAD + _COLLISIONS[shape] + _BODY.format(y=failing[0], x=failing[1])
    tree = make_tree(tmp_path, "collide", {"test_m.py": source})
    expected = _pytest_outcomes(tree)
    assert expected[0] == 1 and len(expected[1]) == 4  # the oracle sees one failure of four
    assert _outcomes(tree) == expected
    # A second run has the duration record, `lastfailed` and the caches warm.
    assert _outcomes(tree, "-n", "2") == expected


@pytest.mark.parametrize("shape", ["stacked", "fixtures"])
def test_a_shared_id_selects_every_case_that_has_it(tmp_path: Path, shape: str):
    source = _HEAD + _COLLISIONS[shape] + _BODY.format(y="c", x="a-b")
    tree = make_tree(tmp_path, "collide", {"test_m.py": source})
    for selector in ("test_m.py::test_it[c-a-b]", "test_m.py::test_it"):
        expected = _pytest_outcomes(tree, selector)
        assert _outcomes(tree, selector) == expected
        assert _outcomes(tree, selector, selector) == expected


def test_marks_tell_cases_sharing_an_id_apart(tmp_path: Path):
    source = """
import pytest
@pytest.mark.parametrize("x", ["a-b", pytest.param("b", marks=pytest.mark.slow)])
@pytest.mark.parametrize("y", ["c", "c-a"])
def test_it(x, y):
    assert (y, x) != ("c-a", "b")
"""
    tree = make_tree(tmp_path, "marks", {"test_m.py": source})
    _ = (tree / "pytest.ini").write_text("[pytest]\nmarkers = slow\n", encoding="utf-8")
    for expression in ("slow", "not slow"):
        assert _outcomes(tree, "-m", expression) == _pytest_outcomes(tree, "-m", expression)


def test_a_hook_that_marks_one_of_two_cases_sharing_an_id(tmp_path: Path):
    """The hook runtime names tests by id, so it cannot say which was meant: pytest runs it."""
    source = _HEAD + _COLLISIONS["stacked"] + _BODY.format(y="c-a", x="b")
    conftest = """
import pytest
def pytest_collection_modifyitems(items):
    items[0].add_marker(pytest.mark.skip(reason="only the first"))
"""
    tree = make_tree(tmp_path, "hook", {"test_m.py": source, "conftest.py": conftest})
    done = _rustest(tree)
    assert done.returncode == 1, done.stdout + done.stderr
    refused = _rustest(tree, "--no-pytest-fallback")
    assert refused.returncode not in (0, 5), refused.stdout + refused.stderr


def test_a_hook_that_removes_every_case_sharing_an_id(tmp_path: Path):
    source = _HEAD + _COLLISIONS["stacked"] + _BODY.format(y="c-a", x="b")
    conftest = """
def pytest_collection_modifyitems(items):
    items[:] = [item for item in items if item.name != "test_it[c-a-b]"]
"""
    tree = make_tree(tmp_path, "remove", {"test_m.py": source, "conftest.py": conftest})
    assert _outcomes(tree) == _pytest_outcomes(tree)


def test_last_failed_reruns_every_case_sharing_the_id(tmp_path: Path):
    # The failure comes last: like pytest's, the record is by id and a later pass clears it.
    source = _HEAD + _COLLISIONS["stacked"] + _BODY.format(y="c-a", x="b")
    tree = make_tree(tmp_path, "lf", {"test_m.py": source})
    _ = _outcomes(tree)
    shared = "test_m.py::test_it[c-a-b]"
    assert _outcomes(tree, "--lf") == (1, [(shared, "passed"), (shared, "failed")])


def test_overlapped_cases_sharing_an_id_each_run(tmp_path: Path):
    source = """
import asyncio
import pytest
@pytest.mark.asyncio
@pytest.mark.concurrent
@pytest.mark.parametrize("x", ["a-b", "b"])
@pytest.mark.parametrize("y", ["c", "c-a"])
async def test_it(x, y):
    await asyncio.sleep(0)
    assert (y, x) != ("c", "a-b")
"""
    tree = make_tree(tmp_path, "async", {"test_m.py": source})
    code, outcomes = _outcomes(tree, "--asyncio-concurrency", "4")
    assert code == 1
    assert [status for _, status in outcomes] == ["failed", "passed", "passed", "passed"]


def test_markdown_cases_sharing_an_id_each_run(tmp_path: Path):
    source = _HEAD + _COLLISIONS["stacked"] + _BODY.format(y="c", x="a-b")
    tree = make_tree(tmp_path, "md", {"page.md": f"```python\n{source}```\n"})
    code, outcomes = _outcomes(tree, "--codeblocks", "page.md")
    assert code == 1
    assert [status for _, status in outcomes] == ["failed", "passed", "passed", "passed"]


def test_a_file_split_across_workers_runs_every_case_sharing_an_id(tmp_path: Path):
    source = """
import time
import pytest
@pytest.mark.parametrize("x", ["a-b", "b"])
@pytest.mark.parametrize("y", ["c", "c-a"])
@pytest.mark.parametrize("z", range(3))
def test_it(x, y, z):
    time.sleep(0.15)
    assert (y, x) != ("c", "a-b")
"""
    tree = make_tree(tmp_path, "split", {"test_m.py": source})
    expected = _pytest_outcomes(tree)
    assert _outcomes(tree, "-n", "3") == expected  # records what each test costs
    report = tree / "report.json"
    done = run(
        [sys.executable, "-m", "rustest", "-n", "3", "--report-json", str(report)],
        tree,
        {**clean_env(), "RUSTEST_SCHEDULE_TRACE": "1"},
    )
    assert "split test_m.py across" in done.stderr, done.stderr
    tests = json.loads(report.read_text(encoding="utf-8"))["tests"]
    assert [(test["id"], test["status"]) for test in tests] == expected[1]


@pytest.mark.parametrize("values", ["[1, 1]", "list((1, 1))"], ids=["static", "dynamic"])
def test_a_repeated_value_is_numbered_before_the_ids_are_joined(tmp_path: Path, values: str):
    source = f"""
import pytest
@pytest.mark.parametrize("x", {values})
@pytest.mark.parametrize("y", ["a"])
def test_it(x, y): pass
"""
    tree = make_tree(tmp_path, "repeat", {"test_m.py": source})
    expected = _pytest_outcomes(tree)
    assert _outcomes(tree) == expected
    # The ids come from the static tier here, and from the worker above.
    listed = _rustest(tree, "--collect-only").stdout.splitlines()
    assert [line for line in listed if "::" in line] == [test for test, _ in expected[1]]


def test_many_equal_values_are_numbered_in_linear_time():
    """8,000 equal values took 16 s to collect when each new id was checked against a fresh set."""
    from rustest.decorators import _unique_parameterset_ids

    class Counted(str):
        hashed = 0

        @override
        def __hash__(self) -> int:
            Counted.hashed += 1
            return super().__hash__()

    ids: list[str] = [Counted("v") for _ in range(2000)]
    assert _unique_parameterset_ids(ids) == [f"v{n}" for n in range(2000)]
    assert Counted.hashed < 20 * len(ids)


@pytest.mark.parametrize(
    "ids",
    [["a", "a", "a0"], ["a0", "a0", "a", "a"], ["", "", "0"], ["1", "1", "1_0"], ["a", "b"]],
    ids=str,
)
def test_numbering_agrees_with_pytest(ids: list[str]):
    from _pytest.python import IdMaker
    from rustest.decorators import _unique_parameterset_ids

    maker = IdMaker(["v"], [pytest.param(0, id=i) for i in ids], None, None, None, None, None)
    assert _unique_parameterset_ids(ids) == maker.make_unique_parameterset_ids()


# -- a report left over from an earlier run ----------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("-p", "xdist.plugin_that_is_not_there"),
        ("--bogus", "--no-pytest-fallback"),
        ("-n", "many"),
        ("--llm-full",),
        ("--collect-only", "nope.py"),
        ("--llm", "--collect-only"),
    ],
    ids=" ".join,
)
def test_a_run_that_fails_leaves_no_earlier_report(tmp_path: Path, args: tuple[str, ...]):
    tree = make_tree(tmp_path, "stale", {"test_m.py": "def test_ok(): pass\n"})
    report = tree / "report.json"
    assert _rustest(tree, "--report-json", str(report)).returncode == 0
    assert report.exists()
    if not args:
        _ = (tree / "conftest.py").write_text("import not_a_module\n", encoding="utf-8")
    done = _rustest(tree, "--report-json", str(report), *args)
    assert done.returncode not in (0, 5), done.stdout + done.stderr
    assert not report.exists()


def test_an_informational_option_keeps_pytests_exit_code(tmp_path: Path):
    tree = make_tree(tmp_path, "info", {"test_m.py": "def test_ok(): pass\n"})
    assert _rustest(tree, "--markers", "--report-json", "report.json").returncode == 0


def test_only_a_regular_file_is_removed(monkeypatch: pytest.MonkeyPatch):
    """`--report-json /dev/fd/3 3> out.json` must not delete out.json."""
    from rustest import _fallback

    removed: list[str] = []
    monkeypatch.setattr(_fallback.os.path, "isfile", lambda path: True)
    monkeypatch.setattr(_fallback.os.path, "abspath", lambda path: path)
    monkeypatch.setattr(_fallback.os.path, "realpath", lambda path: path)
    monkeypatch.setattr(_fallback.os, "unlink", removed.append)
    for path in ("/dev/stdout", "/dev/fd/3", "/proc/self/fd/1", "/tmp/report.json"):
        _fallback.drop_report(path)
    assert removed == ["/tmp/report.json"]
