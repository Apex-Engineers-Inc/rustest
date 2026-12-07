# Quick start

This page takes you from an empty directory to a set of passing tests: a plain test, a
fixture, a parametrized test, the assertion helpers and marks. If you know pytest, every
step will look familiar. Install rustest first ([installation](installation.md)).

## 1. Write your first test

Create a file called `test_math.py`:

```python
def test_simple_addition() -> None:
    assert 1 + 1 == 2

def test_string_operations() -> None:
    text = "hello world"
    assert text.startswith("hello")
    assert "world" in text
```

rustest collects files named `test_*.py` and, inside them, functions named `test_*`, the same
rules pytest uses. A test passes when it returns without raising.

## 2. Run your tests

Run `rustest` in that directory, then run it again with `-v`:

{{< termshow file="first-run" autoplay="false" loop="false" >}}

In a terminal you see a spinner while rustest collects, a progress bar while the tests run,
a `✓` or `✗` line per file with its time, every test under `-v`, and then the summary.
Anything that went wrong prints above the summary. When stdout is a pipe or a file, the same
run is written in pytest's own progress format instead (one line per file, or one per test
under `-v`); see [CLI usage](cli.md#output-control).

There are three levels of detail:

| Flag | In a terminal | Piped to a file or another program |
|---|---|---|
| `-q` | Only the overall progress bar | pytest's bare progress letters |
| *(none)* | A `✓`/`✗` line per file | pytest's one line per file |
| `-v` | Every test with its outcome | pytest's `PASSED`/`FAILED` line per test |

All three then print the failure reports and the summary line.

::: {.callout-note title="Which stream is which"}
**stdout** carries the results: the per-test lines and the failure reports. **stderr**
carries the diagnostics: collection errors, anything the workers wrote, and the summary
line. So `rustest > results.txt` leaves you a file of results you can grep, while the summary
still reaches your terminal.
:::

## 3. Share setup with a fixture

A fixture is a function that builds something a test needs. A test asks for it by naming it as
a parameter, and rustest calls the fixture and passes in the result:

```python
from rustest import fixture

@fixture
def sample_data() -> dict:
    return {"name": "Alice", "age": 30}

def test_user_data(sample_data: dict) -> None:
    assert sample_data["name"] == "Alice"
    assert sample_data["age"] == 30
```

Each test that requests `sample_data` gets a fresh dictionary, so one test cannot leak changes
into another. [Fixtures](fixtures.md) covers scopes, teardown and fixtures that depend on
other fixtures.

## 4. Run one test with many inputs

`@parametrize` runs the same test once per set of arguments:

```python
from rustest import parametrize

@parametrize("value,expected", [
    (1, 2),
    (2, 4),
    (3, 6),
])
def test_double(value: int, expected: int) -> None:
    assert value * 2 == expected
```

That is three separate tests. The recording runs the file with `-v` to show the ids
parametrization generates, then selects one of them with `-k`:

{{< termshow file="parametrize" autoplay="false" loop="false" >}}

The bracketed ids are the ones pytest generates, byte for byte, so a `-k` selection or a node
id copied from a CI failure works the same under either runner.

## 5. Check floats and exceptions

Two assertions are awkward to write by hand: comparing floating-point results, and checking
that code raises. rustest provides `approx` and `raises` for them, as pytest does:

```python
from rustest import approx, raises

def test_floating_point() -> None:
    # 0.1 + 0.2 is 0.30000000000000004, so == 0.3 would fail
    assert 0.1 + 0.2 == approx(0.3)

def test_exceptions() -> None:
    # Passes only if the block raises ValueError with a matching message
    with raises(ValueError, match="invalid"):
        raise ValueError("invalid input")
```

## 6. Label tests with marks

A mark is a label on a test. Marks let you run or skip a group of tests by label:

```python
from rustest import mark

@mark.unit
def test_calculation() -> None:
    assert 2 + 2 == 4

@mark.integration
@mark.slow
def test_database_integration() -> None:
    # This test has two marks
    pass
```

`rustest -m slow` runs only the tests marked `slow`, and `rustest -m "not slow"` runs the
rest. Marks made from `rustest.mark` need no registering; [Marks](marks.md) covers mark
expressions, `skip`, `xfail`, and the registration rules for marks spelled `pytest.mark`.

## Running tests

### Common commands

<!--rustest.mark.skip-->
```bash
# Run every test under the current directory
rustest

# Run tests in specific paths
rustest tests/ integration/

# Select tests by name
rustest -k "user"  # runs test_user_login, test_user_data, and so on

# Show print() output as tests run
rustest --no-capture

# Run the Python code blocks in a markdown file as tests
rustest README.md --codeblocks
```

Running markdown files as tests is off by default, and the files have to be named on the
command line. A directory argument collects no `.md` files even when the feature is on, which
is also what pytest does when it walks the same tree. Naming a `.md` file without turning the
feature on (no `--codeblocks`, and no `[tool.rustest] codeblocks = true`) is a usage error,
the same answer `pytest README.md` gives. See [Markdown testing](markdown-testing.md) for the
config settings and what a code block runs.

### From Python

You can also run rustest from Python. `run()` takes keyword arguments only and returns
pytest's exit code as an `int`:

<!--rustest.mark.skip-->
```python
from rustest import run

exit_code = run(paths=["tests"])

# With a -k filter
exit_code = run(paths=["tests"], keyword="user")

# For per-test results, write a JSON report and read it back
run(paths=["tests"], report_json="report.json")
```

[Python API](python-api.md) documents every argument and the shape of the report file.

## What's next?

- [Writing tests](writing-tests.md): test functions, classes and structure
- [Fixtures](fixtures.md): fixture scopes and dependencies
- [Parametrization](parametrization.md): everything `@parametrize` can do
- [CLI usage](cli.md): every command-line option
