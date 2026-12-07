# Testing basics

You have a passing test. This page covers the ideas underneath it: how a test is shaped,
what you can check with `assert`, and what separates a test that keeps catching bugs from
one you end up deleting.

## The shape of a test

Most tests follow the same three steps, known as **arrange, act, assert**:

```python
from types import SimpleNamespace

def signup(email, password):
    if "@" not in email:
        raise ValueError("Invalid email format")
    return SimpleNamespace(email=email, name="Alice", is_active=True)

def test_user_signup():
    # ARRANGE: Set up the test data
    email = "alice@example.com"
    password = "secure_password"

    # ACT: Do the thing you're testing
    user = signup(email, password)

    # ASSERT: Check the results
    assert user.email == email
    assert user.is_active is True
```

Keeping the steps in this order, and visibly separate, means anyone reading the test can
see what it sets up, what it does, and what it expects.

### 1. Arrange

Prepare everything the test needs:

```python
# ARRANGE
email = "alice@example.com"
password = "secure_password"
```

In a larger test this step might create test data, open a database connection, or replace
a slow dependency with a fake one.

### 2. Act

Call the code you are testing:

<!--rustest.mark.skip-->
```python
# ACT
user = signup(email, password)
```

This is usually one line. If the act step grows to several calls, the test is probably
checking more than one behavior.

### 3. Assert

Check that the result is what it should be:

<!--rustest.mark.skip-->
```python
# ASSERT
assert user.email == email
assert user.is_active is True
```

If every assertion holds, the test passes. If one fails, the test stops there and rustest
reports which assertion failed and the values involved.

::: {.callout-tip title="One behavior per test"}
Each test should check one behavior. If a test is checking several unrelated things,
split it, so a failure tells you which one broke.
:::

## What you can assert

`assert` takes any Python expression. If the expression is true, nothing happens. If it is
false, the test fails. These are the checks you will write most often.

### Equality

```python
def test_calculations():
    assert 2 + 2 == 4
    assert "hello".upper() == "HELLO"
    assert [1, 2, 3] == [1, 2, 3]
```

### Truth and identity

```python
from types import SimpleNamespace

def test_boolean_conditions():
    user = SimpleNamespace(is_admin=True)
    result = "something"

    assert True
    assert not False
    assert user.is_admin is True
    assert result is not None
```

### Membership

```python
def test_membership():
    user_dict = {"name": "Alice", "email": "alice@example.com"}

    assert "hello" in "hello world"
    assert 5 in [1, 2, 3, 4, 5]
    assert "name" in user_dict
```

### Comparison

```python
def test_comparisons():
    age = 21
    price = 49.99
    items = ["apple", "banana"]

    assert age >= 18
    assert price < 100
    assert len(items) > 0
```

### Type

```python
class User:
    pass

def test_types():
    result = 42
    user = User()
    data = {"name": "Alice"}

    assert isinstance(result, int)
    assert isinstance(user, User)
    assert type(data) is dict
```

## Testing for errors

Sometimes the correct behavior is to raise an error, such as rejecting an invalid email
address. `raises()` checks for that:

```python
from types import SimpleNamespace
from rustest import raises

def signup(email, password):
    if "@" not in email:
        raise ValueError("Invalid email format")
    return SimpleNamespace(email=email, name="Alice", is_active=True)

def test_invalid_email():
    with raises(ValueError):
        signup("not-an-email", "password")
```

This test passes if the code inside the `with` block raises `ValueError`. If it raises
nothing, or raises a different kind of error, the test fails.

To check the error message too, pass `match`:

```python
from types import SimpleNamespace
from rustest import raises

def signup(email, password):
    if "@" not in email:
        raise ValueError("Invalid email format")
    return SimpleNamespace(email=email, name="Alice", is_active=True)

def test_error_message():
    with raises(ValueError, match="Invalid email format"):
        signup("not-an-email", "password")
```

Now the test passes only if a `ValueError` is raised and its message contains a match for
`"Invalid email format"`. `match` is a regular expression searched anywhere in the
message, so plain text works as long as it has no characters such as `.`, `(` or `?` that
mean something special in a regular expression.

## Comparing floating point numbers

Computers store most decimal fractions approximately, so `0.1 + 0.2 == 0.3` is false.
Compare floats with `approx()`, which allows a small tolerance:

```python
from rustest import approx

def test_floating_point():
    result = 0.1 + 0.2
    assert result == approx(0.3)
```

To set the tolerance yourself, pass `abs` (an absolute difference) or `rel` (a fraction of
the expected value):

```python
from rustest import approx

def test_with_tolerance():
    result = 10.1
    assert result == approx(10, abs=0.2)  # anything from 9.8 to 10.2 passes
```

`approx()` also compares collections element by element:

| Expected value | Example |
|---|---|
| A single number | `approx(3.14)` |
| A list | `approx([1.1, 2.2, 3.3])` |
| A dictionary | `approx({"x": 1.1, "y": 2.2})` |
| A complex number | `approx(1.1 + 2.2j)` |

## What makes a good test

### Independent

Each test should pass or fail on its own, whatever ran before it. These two tests share a
global variable, so the second one only works if the first has already run:

```python
from types import SimpleNamespace

def signup(email, password):
    if "@" not in email:
        raise ValueError("Invalid email format")
    return SimpleNamespace(email=email, name="Alice", is_active=True)

def login(user):
    return SimpleNamespace(success=user is not None)

# Avoid: test_user_login depends on test_create_user having run first
user = None

def test_create_user():
    global user
    user = signup("alice@example.com", "password")
    assert user is not None

def test_user_login():
    result = login(user)
    assert result.success
```

Run `test_user_login` on its own (for example with `rustest -k login`) and `user` is still
`None`, so it fails for a reason that has nothing to do with logging in. Give each test the
setup it needs instead:

```python
from types import SimpleNamespace

def signup(email, password):
    if "@" not in email:
        raise ValueError("Invalid email format")
    return SimpleNamespace(email=email, name="Alice", is_active=True)

def login(user):
    return SimpleNamespace(success=user is not None)

# Better: each test creates what it needs
def test_create_user():
    user = signup("alice@example.com", "password")
    assert user is not None

def test_user_login():
    user = signup("alice@example.com", "password")
    result = login(user)
    assert result.success
```

When several tests need the same setup, a [fixture](intro-fixtures.md) removes the
repetition without bringing back the shared state.

### Fast

You run fast tests often, and that is when they catch bugs. A test that sleeps or waits on
the network slows down every run:

<!--rustest.mark.skip-->
```python
# Avoid: this test spends five seconds doing nothing
def test_slow_operation():
    time.sleep(5)
    assert calculate() == 42

# Better
def test_fast_operation():
    result = calculate()
    assert result == 42
```

Some tests are slow for a good reason, such as calling a real external API. Mark them so
you can leave them out of quick runs:

<!--rustest.mark.skip-->
```python
from rustest import mark

@mark.slow
def test_external_api():
    response = call_external_api()
    assert response.status == 200
```

Then run everything except the slow tests:

```bash
rustest -m "not slow"
```

[Organizing your tests](intro-organizing.md) covers marks in more detail.

### Readable

Someone else, or you in six months, should be able to tell what a test checks from its
name and body. Compare these two tests of the same function:

```python
def f(a, b):
    return a + b

def add(a, b):
    return a + b

# Avoid: the name and variables say nothing
def test_x():
    a = f(1, 2)
    assert a == 3

# Better: the name says what is being verified
def test_add_function_sums_two_numbers():
    result = add(1, 2)
    assert result == 3
```

A good test name answers the question "what does this test verify?". When it fails, the
name is the first thing you read.

### Focused

One test that checks signup, login and the profile page fails the same way whichever of
the three broke. Three separate tests tell you which one it was:

```python
from types import SimpleNamespace

def signup(email, password):
    if "@" not in email:
        raise ValueError("Invalid email format")
    return SimpleNamespace(email=email, name="Alice", is_active=True)

def login(user):
    return SimpleNamespace(success=user is not None)

def get_profile(user):
    return user

# Avoid: one test, three behaviors
def test_user_operations():
    user = signup("alice@example.com", "password")
    assert user is not None

    login_result = login(user)
    assert login_result.success

    profile = get_profile(user)
    assert profile.name == "Alice"

# Better: one test per behavior
def test_signup_creates_user():
    user = signup("alice@example.com", "password")
    assert user is not None

def test_login_succeeds_with_valid_credentials():
    user = signup("alice@example.com", "password")
    result = login(user)
    assert result.success

def test_profile_shows_user_name():
    user = signup("alice@example.com", "password")
    profile = get_profile(user)
    assert profile.name == "Alice"
```

## Grouping and naming tests

### Group related tests in one file

Put the tests for one area of your code in one file, named after it:

<!--rustest.mark.skip-->
```python
# test_user_auth.py
def test_signup_with_valid_email():
    ...

def test_signup_with_invalid_email():
    ...

def test_login_with_correct_password():
    ...

def test_login_with_wrong_password():
    ...
```

### Use descriptive file names

```
tests/
├── test_authentication.py  # All auth-related tests
├── test_database.py        # Database tests
├── test_api.py            # API endpoint tests
└── test_utils.py          # Utility function tests
```

### Test the edge cases

Bugs cluster at the edges of what a function accepts, so test more than the typical case:

```python
def add(a, b):
    return a + b

def test_add_positive_numbers():
    assert add(2, 3) == 5

def test_add_negative_numbers():
    assert add(-2, -3) == -5

def test_add_zero():
    assert add(0, 5) == 5
    assert add(5, 0) == 5

def test_add_large_numbers():
    assert add(1_000_000, 2_000_000) == 3_000_000
```

Cases worth considering for most functions:

- empty inputs (`[]`, `""`, `None`)
- zero and negative numbers
- very large values
- invalid inputs
- the values either side of a limit, such as 17, 18 and 19 for an age limit of 18

## Running and filtering tests

```bash
# Run every test
rustest

# Run one file
rustest tests/test_auth.py

# Run one directory
rustest tests/unit/

# Run tests with "login" in the name
rustest -k "login"

# List each test by name as it runs
rustest -v
```

`-k` matches the text you give it against the test's name, and also against the names of
its file, directories, class and marks, ignoring case. The [CLI guide](cli.md) lists every option.

## What's next?

### Reuse setup code

[Fixtures](intro-fixtures.md) let you define setup once and use it in many tests, instead
of copying it into each one.

### Test many inputs at once

[Parametrization](intro-parametrization.md) runs one test over a list of inputs, without
writing a test per case.

### Organize a larger suite

[Organizing your tests](intro-organizing.md) covers directory layout, marks, test classes
and shared `conftest.py` fixtures.
