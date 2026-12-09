# Parametrization

`@parametrize` runs one test body against many inputs. Each input becomes its own test with
its own node id, so a failure names the case that failed. `@pytest.mark.parametrize` behaves
the same and runs unchanged.

```python
from rustest import parametrize

@parametrize("input,expected", [
    (1, 2),
    (2, 4),
    (3, 6),
])
def test_double(input: int, expected: int) -> None:
    assert input * 2 == expected
```

This collects three tests, each listed under `-v` with its generated id in brackets:

{{< termshow file="parametrization-basic" autoplay="false" loop="false" >}}

`argnames` can also be a list, `["input", "expected"]`; for two or more names the two forms
are equivalent. Ids match pytest's byte for byte, so `--lf` and CI failure lists keep working.

## How IDs are generated

One component per argument, joined with `-`.

| Value | Id component |
|---|---|
| Strings, numbers, booleans, `None`, complex numbers, regex patterns, enums | The value itself (non-printable characters escaped) |
| Anything with a `__name__` (class, function, module) | That name |
| Everything else: lists, dicts, your own instances | `<argname><index>`, e.g. `numbers0`, `numbers1` |

## Single parameter

With one name in a string, each value is passed as it is:

```python
from rustest import parametrize

@parametrize("value", [1, 2, 3])
def test_is_positive(value: int) -> None:
    assert value > 0
```

A one-tuple is **not** unpacked here: `@parametrize("value", [(1,), (2,)])` binds `value` to
`(1,)`, with ids `value0` and `value1`. That is pytest's rule. A list `argnames` does unpack,
so `@parametrize(["value"], [(1,), (2,)])` binds `value` to `1` and `2`.

## Custom test IDs

`ids=` takes one string per case, replacing the generated id. It must be the same length as
the value list:

```python
from rustest import parametrize

@parametrize("value,expected", [
    (2, 4),
    (3, 9),
    (4, 16),
], ids=["two", "three", "four"])
def test_square(value: int, expected: int) -> None:
    assert value ** 2 == expected
```

{{< termshow file="parametrization-ids" autoplay="false" loop="false" >}}

`ids=` also takes a callable. It is called once per *individual value*, not per row, and the
results are joined with `-`; returning `None` falls back to the generated component.

```python
from rustest import parametrize

@parametrize("value,expected", [(2, 4), (3, 9)], ids=lambda v: f"n{v}")
def test_square_callable_ids(value: int, expected: int) -> None:
    assert value ** 2 == expected
```

That collects `test_square_callable_ids[n2-n4]` and `[n3-n9]`.

## Parametrizing with fixtures

A test can take both parameters and fixtures. Names that are not parametrized resolve as
fixtures:

```python
from rustest import fixture, parametrize

@fixture
def multiplier() -> int:
    return 10

@parametrize("value,expected", [(1, 10), (2, 20)])
def test_multiply(multiplier: int, value: int, expected: int) -> None:
    assert multiplier * value == expected
```

## Indirect parametrization

`indirect=` routes a value **through a fixture of the same name**. The fixture reads it as
`request.param` and the test receives what the fixture returns. Node ids come from the
parameter either way. Pass `indirect=True` for every name, or a list for some:

```python
from rustest import fixture, parametrize

@fixture
def scaled(request):
    return request.param * 10

@parametrize("scaled, expected", [
    (2, 20),
    (3, 30),
], indirect=["scaled"])
def test_with_indirect(scaled: int, expected: int) -> None:
    # `scaled` came through the fixture; `expected` is a direct value.
    assert scaled == expected
```

A fixture parametrized this way can do setup and teardown per value, and at module scope is
built once per value.

::: {.callout-warning title="This changed in 1.0"}
rustest used to read an indirect value as the name of a fixture to resolve; it now follows
pytest. To select a fixture by name, use `request.getfixturevalue(request.param)` as below.
:::

```python
from rustest import fixture, parametrize

@fixture
def dataset_a():
    return [1, 2, 3]

@fixture
def dataset_b():
    return [4, 5, 6]

@fixture
def chosen(request):
    return request.getfixturevalue(request.param)

@parametrize("chosen", ["dataset_a", "dataset_b"], indirect=True)
def test_all_positive(chosen: list) -> None:
    assert all(x > 0 for x in chosen)
```

::: {.callout-note title="A string `indirect=` is not a shorthand"}
A `str` is a `Sequence`, so pytest iterates it character by character and
`indirect="config"` fails with `indirect fixture 'c' doesn't exist`. rustest reproduces
that. Pass `["config"]` or `True`.
:::

## Complex parameter values

Any object can be a value. Containers and instances get `<argname><index>` ids, so pass
`ids=` to make them readable:

```python
from rustest import parametrize

@parametrize("user", [
    {"name": "Alice", "age": 30},
    {"name": "Bob", "age": 25},
], ids=["alice", "bob"])
def test_user_valid(user: dict) -> None:
    assert user["age"] > 0
```

## Multiple parametrize decorators

Stacked decorators produce the cross product:

```python
from rustest import parametrize

@parametrize("x", [1, 2])
@parametrize("y", [3, 4])
def test_combinations(x: int, y: int) -> None:
    assert x < y
```

This collects 4 tests. Decorators apply bottom-up, so `y` leads the id: `[3-1]`, `[3-2]`,
`[4-1]`, `[4-2]`.

## Parametrizing test classes

`@parametrize` on a class applies to every test method in it:

```python
from rustest import parametrize

@parametrize("value", [1, 2, 3])
class TestNumber:
    def test_positive(self, value: int) -> None:
        assert value > 0

    def test_less_than_ten(self, value: int) -> None:
        assert value < 10
```

That is six tests. A method with its own `@parametrize` gets the cross product of the two.
