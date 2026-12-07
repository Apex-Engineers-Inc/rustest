# Testing multiple cases with parametrization

Parametrization runs one test function once for each set of inputs you list. You write the
check once, add a case by adding a line, and each case passes or fails on its own, under a
name that tells you which inputs it used.

## The problem: one test per input

Here are five tests for an `add()` function:

```python
def add(a, b):
    return a + b

def test_add_small_numbers():
    assert add(1, 2) == 3

def test_add_large_numbers():
    assert add(100, 200) == 300

def test_add_negative_numbers():
    assert add(-5, -10) == -15

def test_add_mixed_numbers():
    assert add(-5, 10) == 5

def test_add_with_zero():
    assert add(0, 5) == 5
```

Five functions check one behavior. Only the numbers differ, and every new case means
another function.

## The solution: `@parametrize`

List the inputs once and write the test once:

```python
from rustest import parametrize

def add(a, b):
    return a + b

@parametrize("a,b,expected", [
    (1, 2, 3),
    (100, 200, 300),
    (-5, -10, -15),
    (-5, 10, 5),
    (0, 5, 5),
])
def test_add(a, b, expected):
    result = add(a, b)
    assert result == expected
```

rustest runs `test_add` five times, once per row, and counts each run as a separate test.

## How it works

Here is a smaller version, with two rows:

```python
from rustest import parametrize

def add(a, b):
    return a + b

@parametrize("a,b,expected", [
    (1, 2, 3),
    (10, 20, 30),
])
def test_add(a, b, expected):
    result = add(a, b)
    assert result == expected
```

`@parametrize` takes two arguments:

1. `"a,b,expected"` names the parameters. The names must match the test function's
   arguments.
2. `[(1, 2, 3), (10, 20, 30)]` is the list of cases. Each tuple holds one value per name,
   in the same order.

For each tuple, rustest assigns the values to `a`, `b` and `expected`, runs the test, and
records a pass or fail for that case alone. Run it, then run it again with `-v` to see each
case listed:

{{< termshow file="intro-parametrization-run" autoplay="false" loop="false" >}}

The summary says `2 passed`: one test function, two tests. With `-v`, each case is listed
with an id built from its values, `test_add[1-2-3]` and `test_add[10-20-30]`. If one case
fails, only that case is reported as failed; the others still run and still pass.

## Worked examples

### Email validation

Valid and invalid inputs usually belong in two tests, each with its own list:

```python
import re
from rustest import parametrize

def is_valid_email(address):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address))

@parametrize("email", [
    "alice@example.com",
    "bob.smith@company.org",
    "user+tag@domain.co.uk",
])
def test_valid_emails(email):
    assert is_valid_email(email) is True

@parametrize("email", [
    "not-an-email",
    "@example.com",
    "user@",
    "user @example.com",  # Space before @
])
def test_invalid_emails(email):
    assert is_valid_email(email) is False
```

With a single parameter name, each case is a plain value rather than a tuple.

### Password strength

```python
from rustest import parametrize

def check_password_strength(password):
    if len(password) >= 12:
        return "strong"
    has_digit = any(c.isdigit() for c in password)
    has_upper = any(c.isupper() for c in password)
    if len(password) >= 8 and has_digit and has_upper:
        return "medium"
    return "weak"

@parametrize("password,expected_strength", [
    ("12345", "weak"),
    ("password", "weak"),
    ("Passw0rd", "medium"),
    ("MyP@ssw0rd123!", "strong"),
])
def test_password_strength(password, expected_strength):
    strength = check_password_strength(password)
    assert strength == expected_strength
```

### Edge cases

A case list is a convenient place to collect edge cases, with a comment on each saying why
it is there:

```python
from rustest import parametrize

def sum_list(values):
    return sum(values)

@parametrize("input,expected", [
    ([], 0),           # Empty list
    ([1], 1),          # Single element
    ([1, 2, 3], 6),    # Multiple elements
    ([-1, -2], -3),    # Negative numbers
    ([1000000], 1000000),  # Large number
])
def test_sum_list(input, expected):
    result = sum_list(input)
    assert result == expected
```

### Objects built from the inputs

```python
from rustest import parametrize

class Rectangle:
    def __init__(self, width, height):
        self.width = width
        self.height = height

    def area(self):
        return self.width * self.height

@parametrize("width,height,expected_area", [
    (10, 20, 200),
    (5, 5, 25),
    (1, 100, 100),
])
def test_rectangle_area(width, height, expected_area):
    rect = Rectangle(width, height)
    assert rect.area() == expected_area
```

## Expected errors

Parametrization works with `raises` too:

```python
from rustest import parametrize, raises

@parametrize("dividend,divisor", [
    (10, 0),
    (100, 0),
    (-5, 0),
])
def test_division_by_zero(dividend, divisor):
    with raises(ZeroDivisionError):
        result = dividend / divisor
```

## Naming the cases

Ids built from values work for numbers. For strings and objects they get long or hard to
read, and they do not say what a case is for. Pass `ids=` to name each case yourself, one
name per row:

```python
from types import SimpleNamespace
from rustest import parametrize

def login(username, password):
    correct = username == "alice" and password == "correct_password"
    return SimpleNamespace(success=correct)

@parametrize("username,password,should_succeed", [
    ("alice", "correct_password", True),
    ("alice", "wrong_password", False),
    ("unknown_user", "any_password", False),
], ids=["valid_credentials", "wrong_password", "unknown_user"])
def test_login(username, password, should_succeed):
    result = login(username, password)
    assert result.success is should_succeed
```

Each case now reports under the name you gave it:

{{< termshow file="intro-parametrization-ids" autoplay="false" loop="false" >}}

## Parametrization with fixtures

A test can take fixtures and parameters together:

```python
from types import SimpleNamespace
from rustest import fixture, parametrize

class Database:
    def connect(self):
        self.connected = True

    def disconnect(self):
        self.connected = False

    def create_user(self, name, email):
        return SimpleNamespace(name=name, email=email)

@fixture
def database():
    db = Database()
    db.connect()
    yield db
    db.disconnect()

@parametrize("name,email", [
    ("Alice", "alice@example.com"),
    ("Bob", "bob@example.com"),
])
def test_create_user(database, name, email):
    user = database.create_user(name, email)
    assert user.name == name
    assert user.email == email
```

Each case is a separate test, so the `database` fixture runs once per case: Alice and Bob
each get a new database, and the cleanup after `yield` runs after each.

## When to parametrize

Parametrize when:

- the same check applies to many inputs
- you want to collect edge cases in one list
- adding a case should be a one-line change

Write separate tests when the cases need different logic, or when there are only one or two
of them and a plain test reads more easily.

## Common patterns

### String transformations

```python
from rustest import parametrize

def to_uppercase(text):
    return text.upper()

@parametrize("input,expected", [
    ("hello", "HELLO"),
    ("world", "WORLD"),
    ("MiXeD", "MIXED"),
    ("", ""),  # Edge case: empty string
])
def test_to_uppercase(input, expected):
    assert to_uppercase(input) == expected
```

### Number ranges

Test both sides of a limit, and the limit itself:

```python
from rustest import parametrize

def is_valid_age(age):
    return 18 <= age <= 120

@parametrize("age", [18, 21, 30, 65, 100])
def test_valid_ages(age):
    assert is_valid_age(age) is True

@parametrize("age", [-1, 0, 17, 150])
def test_invalid_ages(age):
    assert is_valid_age(age) is False
```

### Different data structures

```python
from rustest import parametrize

@parametrize("data", [
    [1, 2, 3],          # List
    (1, 2, 3),          # Tuple
    {1, 2, 3},          # Set
])
def test_sum_iterables(data):
    assert sum(data) == 6
```

## Debugging a failing case

Suppose one row in the list is wrong. Here `5 + 3` is listed as `7`:

<!--rustest.mark.skip-->
```python
from rustest import parametrize

def add(a, b):
    return a + b

@parametrize("a,b,expected", [
    (1, 2, 3),
    (10, 20, 30),
    (5, 3, 7),
    (0, 5, 5),
])
def test_add(a, b, expected):
    assert add(a, b) == expected
```

Run it, then select the failing case on its own with `-k`:

{{< termshow file="intro-parametrization-failure" autoplay="false" loop="false" >}}

The failure is reported as `test_add[5-3-7]`, so the id tells you which row failed without
counting rows. `assert 8 == 7` shows the two sides of the comparison, and the line below it,
`where 8 = add(5, 3)`, shows where the 8 came from. The other three cases passed.

The second command, `rustest -k 5-3-7`, runs only the case whose id contains `5-3-7` and
deselects the other three. That is a quick loop while you fix one case.

## What's next?

Structure a suite that has grown past a single file:

[Organizing your tests](intro-organizing.md)

For stacked decorators, indirect parametrization and parametrizing whole test classes:

[Parametrization guide](parametrization.md)
