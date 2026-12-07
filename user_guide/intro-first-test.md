# Your first test in 5 minutes

On this page you install rustest, write a test, watch it pass, break it on purpose to see
what a failure looks like, and then test a small module of real code. Each step takes a
minute or two.

## Step 1: install rustest

With pip:

```bash
pip install "rustest==1.0.0rc1"
```

With uv:

```bash
uv add "rustest==1.0.0rc1"
```

The version is part of the command because 1.0.0rc1 is a pre-release, and pip and uv skip
pre-releases unless you name one.

## Step 2: create a test file

Create a new file called `test_math.py`:

```python
def test_addition():
    result = 2 + 2
    assert result == 4
```

rustest finds tests by name, so three things make this a test it will run:

- The file name starts with `test_`. A name ending in `_test.py` also works.
- The function name starts with `test_`.
- The function uses `assert` to state what must be true. If `result == 4` is true, the
  test passes. If it is false, `assert` raises an error and the test fails.

## Step 3: run your test

In your terminal, in the same directory as `test_math.py`, run `rustest`:

{{< termshow file="first-test-pass" autoplay="false" loop="false" >}}

You have written and run your first automated test.

## What happened

When you ran `rustest`, it:

1. Searched the current directory for test files and found `test_math.py`.
2. Found the test function `test_addition` inside it.
3. Called the function.
4. Saw the `assert` succeed, so it counted the test as passed.
5. Reported the result: how many tests it collected, a `✓` line for the file, and the
   count of passed tests with the time the run took.

A passing run is deliberately short. When something goes wrong, the details appear above
that last line, with the failing line of your test marked. If you pipe the output into a
file or run it in a CI log, rustest prints pytest's plain progress line instead, which
looks like `test_math.py .`.

## Step 4: see a failing test

A test is only useful if it fails when the code is wrong, so break this one on purpose:

<!--rustest.mark.skip-->
```python
def test_addition():
    result = 2 + 2
    assert result == 5  # This is wrong on purpose!
```

Run `rustest` again:

{{< termshow file="first-test-fail" autoplay="false" loop="false" >}}

Read the failure report from the top:

- The heading names the test and its location, `test_math.py:3`. Most terminals let you
  click that location to open the file.
- `AssertionError: assert 4 == 5` shows the values on each side of the `==`. rustest
  rewrites the assertion so you see what `result` actually held, not only that the
  comparison was false.
- Below that is the test's source with an arrow (`→`) on the line that failed.
- At the bottom, a `FAILED` line gives the test's full name. In a long run with many
  failures, these lines collect at the end so you do not have to scroll back for them.

::: {.callout-tip title="Re-running only the failures"}
`rustest --lf` (last failed) re-runs only the tests that failed last time. You can also
paste a test's full name from a `FAILED` line as an argument, as
[the CLI guide](cli.md) explains.
:::

Change the `5` back to `4` before you go on.

## Step 5: test something real

Testing `2 + 2` shows the mechanics. A real test checks your own code. Create a file called
`calculator.py`:

```python
def add(a, b):
    return a + b

def multiply(a, b):
    return a * b
```

Now create `test_calculator.py` next to it:

<!--rustest.mark.skip-->
```python
from calculator import add, multiply

def test_add_positive_numbers():
    result = add(2, 3)
    assert result == 5

def test_add_negative_numbers():
    result = add(-1, -1)
    assert result == -2

def test_multiply():
    result = multiply(4, 5)
    assert result == 20
```

Run `rustest`, then `rustest -v` (verbose), which lists each test by name:

{{< termshow file="first-test-real" autoplay="false" loop="false" >}}

The test file imports `add` and `multiply` from your module and checks each one with known
inputs. If someone later changes `multiply` and gets it wrong, `test_multiply` fails.

## Step 6: add more assertions

One test can make several assertions:

```python
def test_string_operations():
    text = "hello world"

    # Check multiple things
    assert text.startswith("hello")
    assert "world" in text
    assert len(text) == 11
    assert text.upper() == "HELLO WORLD"
```

The test passes only if all four assertions do. The first one that fails stops the test
and is the one reported.

## Common patterns

### Testing for expected errors

Sometimes the correct behavior is an error. `raises` checks for one:

```python
from rustest import raises

def test_division_by_zero():
    with raises(ZeroDivisionError):
        result = 10 / 0
```

This test passes if the code inside the `with` block raises `ZeroDivisionError`. If it
raises nothing, the test fails.

### Testing with floating point numbers

Computers store most decimal fractions approximately, so arithmetic on them can be off in
the last digit. `0.1 + 0.2` is `0.30000000000000004`, and this assertion fails:

<!--rustest.mark.skip-->
```python
result = 0.1 + 0.2
assert result == 0.3  # fails: 0.30000000000000004 != 0.3
```

Compare floats with `approx()`, which allows a small tolerance:

```python
from rustest import approx

def test_floating_point():
    result = 0.1 + 0.2
    assert result == approx(0.3)
```

### Testing multiple related cases

You will often test one function with several inputs. For now, write one test per case:

```python
def add(a, b):
    return a + b

def test_add_small_numbers():
    assert add(1, 2) == 3

def test_add_large_numbers():
    assert add(1000, 2000) == 3000

def test_add_negative_numbers():
    assert add(-5, -3) == -8
```

[Parametrization](intro-parametrization.md), a few pages on, turns these three tests into
one test with a list of inputs.

## Organizing your tests

As the number of tests grows, put them in a `tests/` directory:

```
my_project/
├── calculator.py          # Your code
├── tests/
│   ├── test_calculator.py # Tests for calculator
│   └── test_utils.py      # Tests for utils
└── utils.py              # More code
```

Run with no arguments, rustest searches the current directory and the directories below
it, so it finds the files in `tests/` without being told where they are. It skips the
directories pytest skips, such as virtual environments, `build`, `dist`, `node_modules`
and anything starting with a dot, so it does not run the tests of packages you installed.

## Running specific tests

You do not have to run every test every time:

```bash
# Run all tests
rustest

# Run tests in a specific file
rustest tests/test_calculator.py

# Run tests whose name contains "add"
rustest -k "add"

# List each test by name as it runs
rustest -v
```

With the files from step 5, `rustest -k "add"` runs `test_add_positive_numbers` and
`test_add_negative_numbers` and skips `test_multiply`.

## What you've learned

You have:

- installed rustest
- written a test, and seen it pass and fail
- tested functions from your own module
- checked for errors with `raises` and compared floats with `approx`
- run all of your tests, one file, or only the tests matching a name

## What's next?

The ideas behind what you just did:

[Testing basics](intro-testing-basics.md)

Or go on to the tools that make larger suites manageable:

- [Fixtures](intro-fixtures.md), so you stop repeating setup code
- [Parametrization](intro-parametrization.md), to run one test over many inputs
- [Organizing your tests](intro-organizing.md), for structuring larger projects
