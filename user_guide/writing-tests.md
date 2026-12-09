# Writing tests

rustest follows pytest's conventions: write a function named `test_*` in a file named
`test_*.py`, and use a plain `assert`. The examples here use the rustest spelling
(`from rustest import fixture, parametrize`); the pytest spelling (`@pytest.fixture`,
`@pytest.mark.parametrize`) runs unchanged, so an existing suite needs no edits. Switching
spellings is optional: see [Dropping pytest](pytest-compat.md#dropping-pytest).

```python
def test_string_operations() -> None:
    text = "hello world"
    assert text.startswith("hello")
    assert "world" in text, f"unexpected text: {text!r}"
```

## Test discovery

By default rustest collects:

- files named `test_*.py` or `*_test.py`
- functions named `test_*` in those files
- classes named `Test*` and their `test_*` methods (see [Test classes](test-classes.md))

These come from the `python_files`, `python_functions` and `python_classes` ini options, which
rustest reads from your `pytest.ini` or `pyproject.toml`. A project that customized them for
pytest keeps the same discovery.

Type hints on tests are optional; rustest ignores them.

## Assertions

Assertions are rewritten before the module is imported, so a failure reports the values
involved (`assert 41 == 42`), not just `AssertionError`. A message after the comma is printed
above the rewritten comparison, so you get both. For tolerances, exceptions and warnings, see
[Assertion helpers](assertions.md).

## Setup and teardown

Use a fixture. A fixture that yields runs its setup before the test and the code after `yield`
once the test finishes, pass or fail.

```python
from rustest import fixture

class Connection:
    def query(self, sql: str) -> list[int]:
        return [1]

    def close(self) -> None:
        pass

@fixture
def database_connection():
    conn = Connection()
    yield conn
    conn.close()

def test_query(database_connection) -> None:
    assert database_connection.query("SELECT 1") == [1]
```

See [Fixtures](intro-fixtures.md) for more.

## Test output

By default rustest shows live progress, then the failure report and the counts. This suite has
three passing tests, one skipped and one failing:

{{< termshow file="writing-tests-default" autoplay="false" loop="false" >}}

Skipped tests print nothing at this level, so the output stays on what broke. Piped to a file
or another program, rustest prints pytest's dotted format instead.

### Verbose output

`-v` (or `--verbose`) prints one line per test:

{{< termshow file="writing-tests-verbose" autoplay="false" loop="false" >}}

- Each line has the full node id, byte-identical to pytest's: the form `--lf` keys on and the
  one to paste into a CI failure list.
- The outcome is a mark on a terminal. Piped, it is pytest's wording with a running percentage:
  `PASSED`, `FAILED`, `SKIPPED (reason)`, `XFAIL`, `XPASS`, `ERROR`.
- Skip reasons appear only in verbose mode.

`-k` matches against the parts of a node id, not the whole string: path segments, class names,
the function name with its `[param]` suffix, and mark names. `-k test_list_operations` works; a
whole node id containing `::` matches nothing.

### Viewing print statements

rustest captures stdout and stderr. To see `print()` output as tests run:

<!--rustest.mark.skip-->
```bash
rustest --no-capture
```

## Writing good tests

- **One behaviour per test.** A test that checks four things reports only the first that broke.
- **Descriptive names.** The name is what a failure prints: `test_empty_cart_has_zero_total`
  says what broke, `test_cart` does not.
- **Arrange, act, assert.** Set up the data, perform the action, then check the result.
