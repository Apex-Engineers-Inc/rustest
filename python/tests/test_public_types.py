"""The public API's static types, checked by ``ty`` (``uv run ty check``) on every commit.

Each test also runs, so the shapes asserted here are the runtime ones too; but the point of
this file is the ``assert_type`` lines and the narrowing: a regression in an exported
signature is a ``ty`` error here before it is one in a user's suite.
"""

from __future__ import annotations

import warnings
from typing import Any, assert_type

from rustest import (
    CaptureFixture,
    CaptureResult,
    Config,
    ExceptionInfo,
    FixtureRequest,
    RaisesContext,
    deprecated_call,
    fail,
    fixture,
    mark,
    parametrize,
    raises,
    skip,
    warns,
    xfail,
)


def test_raises_types_the_exception_it_expects() -> None:
    with raises(ValueError) as exc_info:
        raise ValueError("boom")
    assert_type(exc_info, ExceptionInfo[ValueError])
    assert_type(exc_info.value, ValueError)
    assert_type(exc_info.type, type[ValueError])
    assert exc_info.value.args == ("boom",)


def test_raises_with_a_tuple_types_the_union() -> None:
    with raises((KeyError, IndexError)) as exc_info:
        raise KeyError("k")
    assert_type(exc_info.value, KeyError | IndexError)


def test_raises_context_is_generic() -> None:
    context = raises(OSError, match="disk")
    assert_type(context, RaisesContext[OSError])
    with context as exc_info:
        raise OSError("disk full")
    assert_type(exc_info.value.errno, int | None)


def test_raises_check_receives_the_expected_type() -> None:
    with raises(OSError, check=lambda error: error.errno is None):
        raise OSError("no errno")


def test_raises_on_match_alone_is_base_exception() -> None:
    with raises(match="anything") as exc_info:
        raise RuntimeError("anything")
    assert_type(exc_info.value, BaseException)


def test_raises_callable_form() -> None:
    exc_info = raises(ValueError, int, "not a number")
    assert_type(exc_info, ExceptionInfo[ValueError])


def test_capture_fixture_is_subscriptable(capsys: CaptureFixture[str]) -> None:
    print("out")
    captured = capsys.readouterr()
    assert_type(captured, CaptureResult)
    assert_type(captured.out, str)
    assert captured.out == "out\n"


# rustest's `fixture` and `parametrize` are not pytest's, and this file also runs under
# pytest, so the decorated functions below are not collected: their bodies are type-checked
# and their recorded cases are asserted.

CASES = {"one": 1, "two": 2}


@fixture(params=CASES.values(), ids=CASES.keys())
def _number(request: FixtureRequest) -> int:
    assert_type(request.param, Any)
    return int(request.param) * 10


@parametrize("name", CASES.keys())
def _by_key(name: str) -> None: ...


@parametrize("value", CASES.values(), ids=CASES.keys())
def _by_value(value: int) -> None: ...


@mark.parametrize("pair", (pair for pair in CASES.items()))
def _by_item(pair: tuple[str, int]) -> None: ...


def _cases(func: object, attribute: str = "__rustest_parametrization__") -> list[Any]:
    return list(getattr(func, attribute))


def test_fixture_and_parametrize_accept_any_iterable() -> None:
    assert [
        (case["id"], case["value"]) for case in _cases(_number, "__rustest_fixture_params__")
    ] == [
        ("one", 1),
        ("two", 2),
    ]
    assert [case["values"] for case in _cases(_by_key)] == [{"name": "one"}, {"name": "two"}]
    assert [case["id"] for case in _cases(_by_value)] == ["one", "two"]
    assert [case["values"]["pair"] for case in _cases(_by_item)] == [("one", 1), ("two", 2)]


def test_request_config_is_config(request: FixtureRequest) -> None:
    config = request.config
    assert_type(config, Config)
    assert_type(config.getoption("nonexistent", default=None), Any)


def _hook_reaches_the_plugin_system(config: Config) -> None:
    # Typed only: a hook body uses `config.hook` and `config.pluginmanager`.
    config.hook.pytest_deselected(items=[])
    config.pluginmanager.register(object())


def _skip_narrows(value: int | None) -> int:
    if value is None:
        skip("no value")
    return value


def _fail_narrows(value: int | None) -> int:
    if value is None:
        fail("no value")
    return value


def _xfail_narrows(value: int | None) -> int:
    if value is None:
        xfail("no value")
    return value


def test_outcome_helpers_never_return() -> None:
    assert _skip_narrows(1) == _fail_narrows(1) == _xfail_narrows(1) == 1


def test_warns_returns_the_recorder_or_the_call() -> None:
    with warns(UserWarning) as record:
        warnings.warn("careful", UserWarning, stacklevel=1)
    assert len(record) == 1
    assert_type(record.pop(UserWarning).message, Warning | str)

    def noisy(x: int) -> int:
        warnings.warn("old", DeprecationWarning, stacklevel=1)
        return x

    assert_type(warns(DeprecationWarning, noisy, 3), int)
    assert_type(deprecated_call(noisy, 4), int)
    with deprecated_call():
        _ = noisy(5)
