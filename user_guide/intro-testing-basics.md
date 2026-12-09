# Testing basics

How a test is shaped, what you can check with `assert`, and what makes a test worth keeping.

## Arrange, act, assert

Most tests follow three steps:

```python
from types import SimpleNamespace

def signup(email, password):
    if "@" not in email:
        raise ValueError("Invalid email format")
    return SimpleNamespace(email=email, name="Alice", is_active=True)

def test_user_signup():
    # ARRANGE: set up the test data
    email = "alice@example.com"
    password = "secure_password"

    # ACT: do the thing you're testing
    user = signup(email, password)

    # ASSERT: check the results
    assert user.email == email
    assert user.is_active is True
```

The act step is usually one line; if it grows to several calls, the test is probably
checking more than one behavior. If an assertion fails, the test stops there and rustest
reports the values involved.

## What you can assert

`assert` takes any Python expression. True passes; false fails the test.

```python
def test_common_checks():
    items = ["apple", "banana"]
    user = {"name": "Alice"}

    assert 2 + 2 == 4                   # equality
    assert user is not None             # identity
    assert "name" in user               # membership
    assert len(items) > 0               # comparison
    assert isinstance(items, list)      # type
```

## Testing for errors

When the right behavior is an error, `raises()` checks for it. `match` also checks the
message:

```python
from rustest import raises

def signup(email, password):
    if "@" not in email:
        raise ValueError("Invalid email format")

def test_invalid_email():
    with raises(ValueError, match="Invalid email format"):
        signup("not-an-email", "password")
```

The test fails if nothing is raised or a different error is. `match` is a regular
expression searched anywhere in the message, so plain text works as long as it has no
characters such as `.`, `(` or `?`.

## Comparing floats

`0.1 + 0.2 == 0.3` is false, because computers store most decimal fractions approximately.
Use `approx()`:

```python
from rustest import approx

def test_floating_point():
    assert 0.1 + 0.2 == approx(0.3)
    assert 10.1 == approx(10, abs=0.2)  # anything from 9.8 to 10.2 passes
```

Pass `abs` for an absolute tolerance or `rel` for a fraction of the expected value.
`approx()` also accepts lists, dictionaries and complex numbers, compared element by
element.

## What makes a good test

| Quality | Why |
|---|---|
| **Independent** | It passes or fails on its own, whatever ran before it. |
| **Fast** | Fast tests get run often, which is when they catch bugs. |
| **Readable** | The name says what it verifies; when it fails, the name is the first thing you read. |
| **Focused** | One behavior per test, so a failure tells you which behavior broke. |

The most common mistake is shared state. Here the second test only works if the first ran:

```python
from types import SimpleNamespace

def signup(email, password):
    return SimpleNamespace(email=email)

def login(user):
    return SimpleNamespace(success=user is not None)

# Avoid: test_user_login depends on test_create_user having run first
user = None

def test_create_user():
    global user
    user = signup("alice@example.com", "password")

def test_user_login():
    assert login(user).success
```

Run `rustest -k login` and `user` is still `None`. Give each test the setup it needs; when
several share it, a [fixture](intro-fixtures.md) removes the repetition without the shared
state.

Tests that are slow for a good reason, such as calling a real API, can be marked and left
out of quick runs:

<!--rustest.mark.skip-->
```python
from rustest import mark

@mark.slow
def test_external_api():
    assert call_external_api().status == 200
```

```bash
rustest -m "not slow"
```

## Test the edges

Bugs cluster at the edges of what a function accepts. Beyond the typical case, try:

- empty inputs (`[]`, `""`, `None`)
- zero and negative numbers
- very large values
- invalid inputs
- values either side of a limit, such as 17, 18 and 19 for an age limit of 18

## Running and filtering

```bash
rustest                    # every test
rustest tests/test_auth.py # one file
rustest tests/unit/        # one directory
rustest -k "login"         # tests matching "login"
rustest -v                 # list each test by name
```

`-k` matches, ignoring case, against the test's name and the names of its file,
directories, class and marks. The [CLI guide](cli.md) lists every option.

Next: [fixtures](intro-fixtures.md) to reuse setup,
[parametrization](intro-parametrization.md) to test many inputs, or
[organizing your tests](intro-organizing.md) for a larger suite.
