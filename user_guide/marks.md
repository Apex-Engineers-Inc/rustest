# Marks & skipping

Marks label a test without changing its body: skip it, expect it to fail, run it on an event
loop, or tag it `slow` so `-m "not slow"` leaves it out. The built-in marks behave as they do in
pytest, and custom marks need no registration. The pytest spelling (`@pytest.mark.skip`,
`@pytest.mark.xfail`, ...) runs unchanged; these examples use `rustest.mark`, which is what you
switch to once you [drop pytest](pytest-compat.md#dropping-pytest).

```python
from rustest import mark

@mark.slow
def test_long_running_process() -> None:
    assert sum(range(1000)) > 0
```

## Skipping tests

### The skip() function

`skip()` raises immediately, so nothing after it runs. Use it when the decision depends on
something only known at run time.

```python
import sys
from rustest import skip

def test_platform_specific() -> None:
    if sys.platform == "win32":
        skip("Not supported on Windows")
    assert True
```

- `skip()` raises a `BaseException` subclass, so an `except Exception:` in a helper cannot turn
  the skip into a pass.
- At module level it needs `allow_module_level=True`, which skips the whole module. Without it,
  a module-scope call is a collection error with pytest's message.

### @mark.skip

The decorator decides at import time. Bare and called spellings both work.

```python
from rustest import mark

@mark.skip(reason="Waiting for API update")
def test_deprecated_api() -> None:
    assert False

@mark.skip
def test_also_skipped() -> None:
    assert False
```

## Standard pytest marks

### @mark.skipif

```python
import sys
from rustest import mark

@mark.skipif(sys.platform == "win32", reason="Not supported on Windows")
def test_unix_only() -> None:
    pass
```

- The condition may be a string, evaluated against the test module's globals:
  `@mark.skipif("sys.platform == 'win32'", reason=...)`.
- Several `skipif` marks on one test: any one holding skips it.
- A bare `@mark.skipif` with no condition skips unconditionally, as in pytest.
- Every `skipif` is checked before any `skip`, so a test with both is skipped for the
  condition's reason when it holds.

### @mark.xfail

```python
import sys
from rustest import mark

@mark.xfail(reason="Known bug in backend #123")
def test_known_bug() -> None:
    assert False

@mark.xfail(sys.platform == "darwin", reason="Not implemented on macOS")
def test_platform_specific() -> None:
    pass

@mark.xfail(reason="Must fail", strict=True)
def test_strict_xfail() -> None:
    assert False
```

| Parameter | Meaning |
|---|---|
| `condition` | Boolean or string. When false, the mark is ignored. |
| `reason` | Why the test is expected to fail. |
| `raises` | Expected exception type or tuple. A different exception is a plain failure. |
| `run` | `False` skips the body; the test reports **xfailed** with `[NOTRUN]`, not skipped. |
| `strict` | `True` makes an unexpected pass fail the suite, with `[XPASS(strict)]`. |

`strict` defaults to the `xfail_strict` ini option (`False` unless set). With pytest 9 or later
installed, rustest follows pytest 9's lookup: `strict_xfail` (alias `xfail_strict`; the
canonical name wins), then the `strict` ini. A `strict=` on the mark beats the inis.

A `skip` mark beats an `xfail` on the same test. `xfail` also covers setup and teardown, so a
broken fixture on an xfail test reports XFAIL, not ERROR.

### @mark.asyncio

```python
from rustest import mark

async def fetch() -> int:
    return 42

@mark.asyncio(loop_scope="module")
async def test_with_module_loop() -> None:
    assert await fetch() == 42
```

| Parameter | Meaning |
|---|---|
| `loop_scope` | `"function"`, `"class"`, `"module"`, `"package"` or `"session"`. Defaults to the `asyncio_default_test_loop_scope` ini, itself `"function"`. |
| `scope` | pytest-asyncio's deprecated spelling of `loop_scope`. Passing both is an error. |
| `timeout` | Seconds before the test is cancelled. Must be positive. |

`asyncio_mode` defaults to `auto`, so an unmarked `async def test_*` runs without this mark.
You need it to set `loop_scope` or `timeout`, or when the project sets
`asyncio_mode = "strict"`. On a class, it applies to every coroutine method.

No pytest-asyncio is needed. See [async testing](async-testing.md) and
[async event loops](async-event-loops.md) for loop scopes.

### @mark.usefixtures

Sets up the named fixtures without putting them in the test's signature. Useful for fixtures
with side effects but no value, or for a whole class.

```python
from rustest import fixture, mark

_ROWS: list[str] = []

@fixture
def setup_database():
    _ROWS.append("ready")
    yield
    _ROWS.clear()

@mark.usefixtures("setup_database")
def test_without_explicit_fixture() -> None:
    assert _ROWS == ["ready"]
```

## Custom marks

Any attribute on `mark` is a mark. A mark from `rustest.mark` is never checked against the
`markers` ini option, gives no unknown-mark warning, and ignores `--strict-markers`.

Marks spelled `pytest.mark.name` follow pytest's rules: an unregistered one gives a
`PytestUnknownMarkWarning`, and `--strict-markers` makes it a collection error (exit 2).
Register those in the `markers` ini option, as for pytest.

```python
from rustest import mark

@mark.integration
@mark.slow
def test_full_workflow() -> None:
    pass
```

Nothing is registered, so a typo in a `rustest.mark` name is a mark nobody selects and
rustest will not warn you.

## Marks with arguments

A mark can carry arguments, and `-m` can filter on the keyword ones.

```python
from rustest import mark

@mark.priority(level=1)
def test_critical_feature() -> None:
    pass
```

rustest records the arguments but does not act on them. `@mark.timeout(seconds=30)` is a label
unless pytest-timeout is installed, in which case rustest enforces it as the plugin does (see
[plugins that only act when used](pytest-compat.md#plugins-that-only-act-when-used)). For a
plugin-free timeout on an async test, use `@mark.asyncio(timeout=...)`. Likewise, rustest
retries nothing on its own: a `flaky` mark is a label for your CI to act on.

## Marks on test classes

A mark on a class applies to every test in it; methods can add their own.

```python
from rustest import mark

@mark.integration
class TestAPI:
    def test_get_user(self) -> None:
        pass

    @mark.slow
    def test_list_all_users(self) -> None:
        # Marked both integration and slow
        pass
```

## Marks with parametrization

A mark on the function covers every case. `param(..., marks=...)` marks one case, so it can be
xfailed while its siblings run normally (see [Parametrization](parametrization.md)).

```python
from rustest import mark, parametrize

@mark.unit
@parametrize("value,expected", [(2, 4), (3, 9)])
def test_square(value: int, expected: int) -> None:
    assert value ** 2 == expected
```

## Filtering tests by marks

<!--rustest.mark.skip-->
```bash
rustest -m "slow"                                # only slow tests
rustest -m "not slow"                            # everything except slow
rustest -m "(critical or smoke) and not slow"    # boolean expressions
rustest -m "net(scope='wide', retries=3)"        # match a mark's keyword arguments
rustest -m "slow" -k "database"                  # combine with -k
```

- `-m` uses pytest's expression grammar and error messages; a bad expression exits 4.
- `not` binds tighter than `and`, and `and` tighter than `or`.
- Mark names match exactly and case-sensitively: `-m slo` selects nothing.
- In `name(...)`, at least one mark of that name must satisfy every constraint. Values may be
  quoted strings, integers, `True`, `False` or `None`; a keyword the mark lacks never matches.
- Deselection happens after collection. A file that fails to import is still a collection
  error (exit 2), whatever `-m` deselects.

`-k` matches a case-insensitive substring against each directory in the path, the file name
(with `.py`), each enclosing class, the function name plus any `[param_id]`, and mark names.
So `-k slow` also selects tests marked `slow`: `-k` is loose, `-m` exact. When both are given,
`-k` applies first.

::: {.callout-note title="Empty expressions differ"}
`-k "   "` selects everything, but `-m "   "` deselects everything. Only `-m ""` turns mark
filtering off. This asymmetry is pytest's.
:::
