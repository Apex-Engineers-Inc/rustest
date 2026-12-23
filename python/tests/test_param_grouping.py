"""Tests that share a parameter of a wide-scoped fixture run together, in pytest's order.

Port of `_pytest/fixtures.py::reorder_items`, applied to one file at a time. Without it a
module-scoped ``params=["a", "b"]`` fixture used by N tests is set up 2N times, not twice.
Real pytest is the oracle: every shape runs under both, and both the order of the tests and
the setups the fixtures logged must be equal.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

_HEADER = """
import os
import pytest

def log(line):
    with open(os.environ["GROUPING_LOG"], "a", encoding="utf-8") as handle:
        handle.write(line + "\\n")

def wide(scope, params, **kwargs):
    def make(name):
        @pytest.fixture(name=name, scope=scope, params=params, **kwargs)
        def built(request):
            log(f"setup {name} {request.param}")
            yield request.param
            log(f"teardown {name} {request.param}")
        return built
    return make
"""

SHAPES: dict[str, str] = {
    "module": """
        wide_m = wide("module", ["a", "b", "c"])("m")
        def test_1(m): log(f"run 1 {m}")
        def test_2(m): log(f"run 2 {m}")
        def test_3(m): log(f"run 3 {m}")
    """,
    "session": """
        wide_s = wide("session", ["a", "b"])("s")
        def test_1(s): log(f"run 1 {s}")
        def test_2(s): log(f"run 2 {s}")
    """,
    "package": """
        wide_p = wide("package", ["a", "b"])("p")
        def test_1(p): log(f"run 1 {p}")
        def test_2(p): log(f"run 2 {p}")
    """,
    "class-scope-stays-in-its-class": """
        wide_c = wide("class", ["a", "b"])("c")
        class TestA:
            def test_1(self, c): log(f"run A1 {c}")
            def test_2(self, c): log(f"run A2 {c}")
        class TestB:
            def test_1(self, c): log(f"run B1 {c}")
            def test_2(self, c): log(f"run B2 {c}")
    """,
    "module-scope-crosses-classes": """
        wide_m = wide("module", ["a", "b"])("m")
        class TestA:
            @pytest.mark.parametrize("n", [1, 2])
            def test_1(self, m, n): log(f"run A1 {m} {n}")
        class TestB:
            def test_1(self, m): log(f"run B1 {m}")
            def test_2(self, m): log(f"run B2 {m}")
    """,
    "unparametrized-tests-between": """
        wide_m = wide("module", ["a", "b"])("m")
        def test_0(): log("run 0")
        def test_1(m): log(f"run 1 {m}")
        def test_2(): log("run 2")
        def test_3(m): log(f"run 3 {m}")
        def test_4(): log("run 4")
    """,
    "two-module-fixtures": """
        wide_m = wide("module", ["a", "b"])("m")
        wide_n = wide("module", [1, 2])("n")
        def test_1(m): log(f"run 1 {m}")
        def test_2(n): log(f"run 2 {n}")
        def test_3(m, n): log(f"run 3 {m} {n}")
        def test_4(n, m): log(f"run 4 {m} {n}")
    """,
    "session-over-module-over-class": """
        wide_s = wide("session", ["s1", "s2"])("s")
        wide_m = wide("module", ["m1", "m2"])("m")
        wide_c = wide("class", ["c1", "c2"])("c")
        class TestA:
            def test_1(self, s, m, c): log(f"run A1 {s} {m} {c}")
            def test_2(self, c, m): log(f"run A2 {m} {c}")
            def test_3(self, s): log(f"run A3 {s}")
        def test_4(m, s): log(f"run 4 {s} {m}")
        def test_5(s): log(f"run 5 {s}")
    """,
    "autouse": """
        wide_m = wide("module", ["a", "b"], autouse=True)("m")
        def test_1(): log("run 1")
        def test_2(): log("run 2")
    """,
    "through-another-fixture": """
        wide_m = wide("module", ["a", "b"])("m")
        @pytest.fixture(scope="module")
        def derived(m):
            log(f"setup derived {m}")
            return m
        def test_1(derived): log(f"run 1 {derived}")
        def test_2(derived): log(f"run 2 {derived}")
    """,
    "function-scope-keeps-source-order": """
        wide_f = wide("function", ["a", "b"])("f")
        def test_1(f): log(f"run 1 {f}")
        def test_2(f): log(f"run 2 {f}")
    """,
    "indirect": """
        wide_m = wide("module", ["unused"])("m")
        @pytest.mark.parametrize("m", ["a", "b"], indirect=True)
        def test_1(m): log(f"run 1 {m}")
        @pytest.mark.parametrize("m", ["a", "b"], indirect=["m"])
        def test_2(m): log(f"run 2 {m}")
    """,
    "indirect-keys-on-the-position-not-the-value": """
        wide_m = wide("module", ["unused"])("m")
        @pytest.mark.parametrize("m", ["a", "b"], indirect=True)
        def test_1(m): log(f"run 1 {m}")
        @pytest.mark.parametrize("m", ["b", "a"], indirect=True)
        def test_2(m): log(f"run 2 {m}")
    """,
    "indirect-for-some-names-is-function-scoped": """
        wide_m = wide("module", ["unused"])("m")
        @pytest.mark.parametrize("m,n", [("a", 1), ("b", 2)], indirect=["m"])
        def test_1(m, n): log(f"run 1 {m} {n}")
        @pytest.mark.parametrize("m,n", [("a", 1), ("b", 2)], indirect=["m"])
        def test_2(m, n): log(f"run 2 {m} {n}")
    """,
    "indirect-takes-the-narrowest-scope": """
        wide_m = wide("module", ["unused"])("m")
        wide_f = wide("function", ["unused"])("f")
        @pytest.mark.parametrize("m,f", [("a", 1), ("b", 2)], indirect=True)
        def test_1(m, f): log(f"run 1 {m} {f}")
        @pytest.mark.parametrize("m,f", [("a", 1), ("b", 2)], indirect=True)
        def test_2(m, f): log(f"run 2 {m} {f}")
    """,
    "indirect-two-names-with-a-repeated-value": """
        wide_m = wide("module", ["unused"])("m")
        wide_n = wide("module", ["unused"])("n")
        @pytest.mark.parametrize("m,n", [("a", 1), ("a", 2), ("b", 1)], indirect=True)
        def test_1(m, n): log(f"run 1 {m} {n}")
        @pytest.mark.parametrize("m,n", [("a", 1), ("a", 2), ("b", 1)], indirect=True)
        def test_2(m, n): log(f"run 2 {m} {n}")
    """,
    "indirect-on-the-class-and-stacked": """
        wide_m = wide("module", ["unused"])("m")
        wide_n = wide("module", [1, 2])("n")
        @pytest.mark.parametrize("m", ["a", "b"], indirect=True)
        class TestA:
            @pytest.mark.parametrize("x", [1, 2])
            def test_1(self, m, x): log(f"run A1 {m} {x}")
            @pytest.mark.parametrize("n", [5, 6], indirect=True)
            def test_2(self, m, n): log(f"run A2 {m} {n}")
        def test_3(n): log(f"run 3 {n}")
    """,
    "override-inherits-the-parameter": """
        wide_m = wide("module", ["a", "b"])("m")
        class TestA:
            @pytest.fixture
            def m(self, m): return m
            def test_1(self, m): log(f"run A1 {m}")
            def test_2(self, m): log(f"run A2 {m}")
    """,
    "generate-tests-hook": """
        wide_m = wide("module", None)("m")
        def pytest_generate_tests(metafunc):
            if "m" in metafunc.fixturenames:
                metafunc.parametrize("m", ["a", "b"], indirect=True)
        def test_1(m): log(f"run 1 {m}")
        def test_2(m): log(f"run 2 {m}")
    """,
}


#: `pytest_collection_modifyitems` hooks pytest runs before its own reordering: they are shown
#: source order, so one that goes by position must pick the same tests.
EARLY_HOOKS: dict[str, tuple[str, str]] = {
    "tryfirst-slice": (".", "items[:] = items[:3]"),
    "tryfirst-filter": (".", "items[:] = [i for i in items if 'test_1' not in i.name]"),
    "tryfirst-mark": (".", "items[1].add_marker(pytest.mark.skip)"),
    "subdirectory-slice": ("sub", "items[:] = items[:3]"),
    "subdirectory-mark": ("sub", "items[1].add_marker(pytest.mark.skip)"),
}


@pytest.mark.parametrize("hook", list(EARLY_HOOKS))
def test_a_hook_before_the_grouping_sees_source_order(hook: str, tmp_path: Path) -> None:
    where, body = EARLY_HOOKS[hook]
    (tmp_path / "sub").mkdir()
    _ = (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    _ = (tmp_path / where / "conftest.py").write_text(
        f"import pytest\n\n@pytest.hookimpl(tryfirst={where == '.'})\n"
        + f"def pytest_collection_modifyitems(items):\n    {body}\n",
        encoding="utf-8",
    )
    source = _HEADER + textwrap.dedent(SHAPES["module"])
    _ = (tmp_path / "sub" / "test_shape.py").write_text(source, encoding="utf-8")

    target = "sub/test_shape.py" if where == "." else "."
    expected = _run(tmp_path, ["pytest", "-q", "-p", "no:cacheprovider"], "pytest.log", target)
    actual = _run(tmp_path, ["rustest", "-n", "1", "--no-pytest-fallback"], "rustest.log", target)

    assert actual == expected


def _run(tmp_path: Path, command: list[str], log: str, target: str = "test_shape.py") -> list[str]:
    path = tmp_path / log
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "RUSTEST_"))}
    done = subprocess.run(
        [sys.executable, "-m", *command, str(tmp_path / target)],
        cwd=tmp_path,
        env={**env, "GROUPING_LOG": str(path)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return path.read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("shape", list(SHAPES))
def test_order_and_setups_match_pytest(shape: str, tmp_path: Path) -> None:
    _ = (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    source = _HEADER + textwrap.dedent(SHAPES[shape])
    _ = (tmp_path / "test_shape.py").write_text(source, encoding="utf-8")

    expected = _run(tmp_path, ["pytest", "-q", "-p", "no:cacheprovider"], "pytest.log")
    actual = _run(tmp_path, ["rustest", "-n", "1", "--no-pytest-fallback"], "rustest.log")

    assert actual == expected
