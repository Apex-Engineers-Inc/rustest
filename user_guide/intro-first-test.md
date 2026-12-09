# Your first test in 5 minutes

Install rustest, write a test, watch it pass, break it to see a failure, then test a small
module of your own.

## Step 1: install rustest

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

The version is named because 1.0.0rc1 is a pre-release, which pip and uv skip unless you
name one. (To try it without installing: `uv run --with "rustest==1.0.0rc1" rustest`.)

## Step 2: write a test

Create `test_math.py`:

```python
def test_addition():
    result = 2 + 2
    assert result == 4
```

rustest finds tests by name: the file starts with `test_` (or ends in `_test.py`), and so
does the function. `assert` states what must be true; if it is false, the test fails.

## Step 3: run it

In the same directory, run `rustest`:

{{< termshow file="first-test-pass" autoplay="false" loop="false" >}}

rustest found `test_math.py`, called `test_addition`, saw the `assert` hold, and reported
the result. When output goes to a file or a CI log, it prints pytest's plain progress line
instead, such as `test_math.py .`.

## Step 4: see a failure

Break the test on purpose:

<!--rustest.mark.skip-->
```python
def test_addition():
    result = 2 + 2
    assert result == 5  # This is wrong on purpose!
```

{{< termshow file="first-test-fail" autoplay="false" loop="false" >}}

- The heading names the test and its location, `test_math.py:3`.
- `AssertionError: assert 4 == 5` shows the actual values on each side of `==`.
- The test's source follows, with an arrow (`→`) on the failing line.
- A `FAILED` line at the bottom gives the test's full name; in a long run these collect at
  the end.

::: {.callout-tip title="Re-running only the failures"}
`rustest --lf` (last failed) re-runs only the tests that failed last time. You can also
paste a test's full name from a `FAILED` line as an argument, as
[the CLI guide](cli.md) explains.
:::

Change the `5` back to `4`.

## Step 5: test your own code

Create `calculator.py`:

```python
def add(a, b):
    return a + b

def multiply(a, b):
    return a * b
```

And `test_calculator.py` next to it:

<!--rustest.mark.skip-->
```python
from calculator import add, multiply

def test_add_positive_numbers():
    assert add(2, 3) == 5

def test_add_negative_numbers():
    assert add(-1, -1) == -2

def test_multiply():
    assert multiply(4, 5) == 20
```

Run `rustest`, then `rustest -v` to list each test by name:

{{< termshow file="first-test-real" autoplay="false" loop="false" >}}

## Two helpers you will need early

`raises` checks that code raises an error, and `approx` compares floats with a small
tolerance, since `0.1 + 0.2` is `0.30000000000000004`:

```python
from rustest import approx, raises

def test_division_by_zero():
    with raises(ZeroDivisionError):
        10 / 0

def test_floating_point():
    assert 0.1 + 0.2 == approx(0.3)
```

A test can hold several asserts; the first one that fails stops it and is the one reported.

## Where tests live and how to pick them

As tests grow, put them in a `tests/` directory. Run with no arguments, rustest searches the
current directory and everything below it, skipping what pytest skips (virtual
environments, `build`, `dist`, `node_modules`, anything starting with a dot).

```bash
rustest                            # everything
rustest tests/test_calculator.py   # one file
rustest -k "add"                   # tests whose name contains "add"
rustest -v                         # list each test by name
```

Next: [testing basics](intro-testing-basics.md), or skip to
[fixtures](intro-fixtures.md), [parametrization](intro-parametrization.md) and
[organizing your tests](intro-organizing.md).
