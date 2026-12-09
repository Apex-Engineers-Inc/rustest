# Quick start

Run rustest on a suite you already have, then write a first test of your own. The rules are pytest's, so every step looks familiar.

## Try it on an existing project

::: {.panel-tabset}
#### uv
```bash
uv run --with "rustest==1.0.0rc1" rustest
```
#### pip
```bash
pip install "rustest==1.0.0rc1"
rustest
```
:::

The uv line runs your suite under rustest in your project's own environment without adding rustest to the project. If the results match pytest's, keep it (next).

## Keep it

`1.0.0rc1` is a pre-release, which pip and uv skip by default, so name the version:

::: {.panel-tabset}
#### uv
```bash
uv add --dev "rustest==1.0.0rc1"
```
#### pip
```bash
pip install "rustest==1.0.0rc1"
```
:::

See [installation](installation.md) for supported platforms. Once rustest runs your whole suite itself, you can also [drop pytest](pytest-compat.md#dropping-pytest).

## Write and run a test

rustest collects files named `test_*.py` and functions named `test_*`, the same rules as pytest. Save this as `test_math.py`:

```python
def test_simple_addition() -> None:
    assert 1 + 1 == 2
```

Run `rustest`, then `rustest -v`:

{{< termshow file="first-run" autoplay="false" loop="false" >}}

| Flag | In a terminal | Piped to a file or program |
|---|---|---|
| `-q` | the overall progress bar | pytest's progress letters |
| *(none)* | a `✓`/`✗` line per file | pytest's one line per file |
| `-v` | every test with its outcome | pytest's `PASSED`/`FAILED` line per test |

Results go to stdout; diagnostics and the summary line go to stderr, so `rustest > results.txt` leaves a file you can grep while the summary still reaches your terminal.

## Fixtures, parametrize, marks

```python
from rustest import approx, fixture, mark, parametrize, raises

@fixture
def sample_data() -> dict:
    return {"name": "Alice", "age": 30}

def test_user_data(sample_data: dict) -> None:
    assert sample_data["name"] == "Alice"

@parametrize("value,expected", [(1, 2), (2, 4), (3, 6)])
def test_double(value: int, expected: int) -> None:
    assert value * 2 == expected

@mark.slow
def test_floats_and_exceptions() -> None:
    assert 0.1 + 0.2 == approx(0.3)
    with raises(ValueError, match="invalid"):
        raise ValueError("invalid input")
```

- A **fixture** is built fresh for each test that names it as a parameter. See [Fixtures](fixtures.md).
- **`@parametrize`** makes one test per set of arguments; the recording below shows the ids it generates, then selects one with `-k`.
- A **mark** labels a test: `rustest -m slow` runs only those, `rustest -m "not slow"` the rest. Marks from `rustest.mark` need no registering; see [Marks](marks.md).

{{< termshow file="parametrize" autoplay="false" loop="false" >}}

The bracketed ids are the ones pytest generates, byte for byte, so a `-k` selection or a node id copied from a CI failure works the same under either runner.

## Common commands

<!--rustest.mark.skip-->
```bash
rustest tests/ integration/      # specific paths
rustest -k "user"                # select by name
rustest --no-capture             # show print() output as tests run
rustest README.md --codeblocks   # run a markdown file's code blocks as tests
```

[CLI usage](cli.md) lists every option, [Markdown testing](markdown-testing.md) covers code blocks, and [Python API](python-api.md) covers `rustest.run()`.
