"""An annotation is not evaluated to find a test's or a fixture's arguments: from Python 3.14 a
name in one is not looked up until someone asks, so a suite may annotate with what only a type
checker imports (``if TYPE_CHECKING:``), and pytest collects it."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from .helpers import make_tree, run, run_pytest

_TESTS = """
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from decimal import Decimal


@pytest.fixture
def price() -> Decimal:
    return 3


@pytest.mark.parametrize("factor", [1, 2])
def test_total(price: Decimal, factor: Decimal) -> Decimal:
    assert price * factor


class TestPrice:
    def test_method(self, price: Decimal) -> None:
        assert price
"""


@pytest.mark.skipif(sys.version_info < (3, 14), reason="annotations are evaluated at the def")
def test_an_annotation_only_a_type_checker_can_resolve_collects(tmp_path: Path) -> None:
    tree = make_tree(tmp_path, "notes", {"test_notes.py": _TESTS})

    assert "3 passed" in run_pytest(tree, []).stdout  # what pytest makes of it
    result = run([sys.executable, "-m", "rustest", "-q", "-n", "1"], tree)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "3 passed" in result.stdout + result.stderr
