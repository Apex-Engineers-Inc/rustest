# Assertion helpers

rustest exports `approx()` for numeric comparisons, `raises()` for exceptions and `fail()` for
explicit failures. `warns()` and `deprecated_call()` come through `import pytest`. For
everything else, use a plain `assert`. The pytest spellings (`pytest.approx`, `pytest.raises`,
`pytest.fail`) run unchanged; these examples import from `rustest`, which is what you switch to
once you [drop pytest](pytest-compat.md#dropping-pytest).

```python
from rustest import approx, raises

def test_helpers() -> None:
    assert 0.1 + 0.2 == approx(0.3)
    with raises(ZeroDivisionError):
        1 / 0
```

## Plain assert

rustest rewrites assertions the way pytest does, so a failure shows the operands, not just
`AssertionError`. A failed `==` between strings, lists, dicts or sets prints a diff; a
comparison involving a call prints what each part evaluated to; a failed `in` shows the
containing text. This run has one failure of each kind:

{{< termshow file="assertions-failures" autoplay="false" loop="false" >}}

Two differences from pytest: assertion verbosity is fixed at pytest's level 0, so `-v` does not
lengthen diffs or un-truncate reprs; and failure sections are not syntax highlighted.

## The approx() function

`approx()` compares numbers with a tolerance, so floating-point error does not fail a correct
test. Without it, `0.1 + 0.2 == 0.3` is false.

```python
from rustest import approx

def test_tolerances() -> None:
    assert 0.1 + 0.2 == approx(0.3)                    # default rel=1e-6, abs=1e-12
    assert 100.0 == approx(101.0, rel=0.02)            # 2% relative
    assert 1.0 == approx(1.1, abs=0.2)                 # absolute
    assert [0.1 + 0.2, 0.3 + 0.1] == approx([0.3, 0.4])
    assert complex(1.0 + 1e-7, 2.0) == approx(complex(1.0, 2.0))
```

Signature: `approx(expected, rel=None, abs=None, nan_ok=False)`. `None` means unspecified, not
zero, so passing `rel=None` is the same as omitting it.

- **Tolerance applied:** `max(rel * abs(expected), abs)`, so a value inside either passes. With
  `abs` alone and no `rel`, the absolute tolerance is used by itself.
- **Collections:** lists, tuples and anything sized and indexable compare element-wise.
  Mappings need exactly matching keys; only values get a tolerance.
- **Refused:** sets and other unordered collections raise `TypeError`. Nested containers are
  refused too, since the inner one would be compared exactly.
- **numpy:** when numpy is already imported, arrays compare element by element, and a failure
  prints an index/obtained/expected table.
- **Decimal** gets `Decimal` tolerances, never mixed with `float`.
- **NaN** equals nothing unless `nan_ok=True`; infinity equals only itself.
- **bool:** on the expected side it is non-numeric, so `1 == approx(True)` is `False`; on the
  actual side it is an integer, so `True == approx(1)` is `True`. This asymmetry is pytest's.
- `if approx(x):` raises: `approx()` refuses a boolean context.

Pick a tolerance that fits the domain. `approx(200, rel=0.5)` will accept 100 and hide real
bugs; exact integers need no `approx()` at all.

## The raises() context manager

```python
from rustest import raises

def test_exception_details() -> None:
    with raises(ValueError, match=r"expected \d+") as exc_info:
        raise ValueError("expected 10 but got 5")

    assert exc_info.type is ValueError
    assert "got 5" in str(exc_info.value)

def test_either_type() -> None:
    with raises((ValueError, TypeError)):
        int("not a number")
```

- If the block does not raise, the test fails with `DID NOT RAISE`. That failure is a
  `BaseException` subclass, so a stray `except Exception:` cannot turn it into a pass.
- An exception of a type you did not list propagates unchanged, with its real traceback.
- Without `match`, any exception of the right class passes, including one from a bug on the
  line before the one you meant to test.

**`match`** is a regex applied with `re.search`, so it matches anywhere unless anchored. PEP 678
`__notes__` are searched along with `str(exc)`. A pattern that fails to compile is reported
where you write it. If the regex misses but the message equals the pattern verbatim, the
failure adds a "Did you mean to `re.escape()` the regex?" hint.

**`exc_info`** is an `ExceptionInfo`, unfilled until the block exits; reading `.value` earlier
raises. Besides `.value` and `.type` it has `.tb`, `.typename`, `.traceback`, `.exconly()`,
`.errisinstance()` and `.match()`.

**`check=`** takes a callable applied after the type and `match` pass; a falsy return fails the
test.

**Legacy callable form:** `raises(Exc, func, *args, **kwargs)` calls `func` immediately and
returns the `ExceptionInfo`. Keyword arguments go to `func`, so `raises(E, f, match="x")`
passes `match="x"` to `f` rather than using it as a pattern.

## The fail() function

`fail()` fails the test immediately with your message. Use it where the failure condition reads
badly as a single `assert`, and make the message say what went wrong.

```python
from rustest import fail

def test_user_state() -> None:
    user = {"id": 7, "email_verified": True}
    if not user["email_verified"]:
        fail(f"Expected verified email, but user {user['id']} is not verified")
```

`fail(reason, pytrace=False)` reports the message without a traceback. That flag is honoured at
collection; a failing test body still renders its traceback either way.

## The warns() context manager

`warns()` asserts that a block emits a warning. It is on the pytest compatibility surface, so
reach it through `import pytest`.

```python
import warnings
import pytest

def test_warning_message() -> None:
    with pytest.warns(UserWarning, match="must be positive") as record:
        warnings.warn("Value must be positive", UserWarning)
        warnings.warn("Limit must be positive", UserWarning)

    assert len(record) == 2
    assert "positive" in str(record[0].message)
```

- The category defaults to `Warning`, so a bare `pytest.warns()` asserts that something was
  warned. A tuple of categories works too.
- A non-`Warning` class is a `TypeError` where you write it.
- A failure says which went wrong: no warning of that category, or the right category with a
  message the pattern did not match.
- The `as` target is a recorder: indexing, `len()` and iteration work, as do `record.list`,
  `record.pop(SomeWarning)` and `record.clear()`.
- Warnings the assertion did not claim are re-emitted on exit, so they still reach the
  enclosing filters.

## The deprecated_call() context manager

```python
import warnings
import pytest

def test_deprecated_function() -> None:
    with pytest.deprecated_call(match="use new_api"):
        warnings.warn("use new_api instead", DeprecationWarning)
```

`deprecated_call()` is `warns((DeprecationWarning, PendingDeprecationWarning, FutureWarning))`.
`FutureWarning` is included because libraries such as numpy and pandas use it for deprecations
aimed at end users.
