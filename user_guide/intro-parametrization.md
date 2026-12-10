# Testing multiple cases with parametrization

Parametrization runs one test function once per set of inputs. You write the check once,
add a case by adding a line, and each case passes or fails on its own.

## `@parametrize`

Instead of five near-identical test functions, list the inputs once:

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
    assert add(a, b) == expected
```

- `"a,b,expected"` names the parameters; they must match the test function's arguments.
- The list holds one tuple per case, one value per name, in the same order.

rustest runs `test_add` once per row and counts each as a separate test:

{{< termshow file="intro-parametrization-run" autoplay="false" loop="false" >}}

With `-v`, each case is listed with an id built from its values, such as `test_add[1-2-3]`.
If one case fails, only that case is reported; the others still run.

## One parameter

With a single name, each case is a plain value rather than a tuple. Valid and invalid inputs
usually belong in two tests:

```python
import re
from rustest import parametrize

def is_valid_email(address):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", address))

@parametrize("email", ["alice@example.com", "user+tag@domain.co.uk"])
def test_valid_emails(email):
    assert is_valid_email(email) is True

@parametrize("email", [
    "not-an-email",
    "@example.com",
    "user@",
    "user @example.com",  # space before @
])
def test_invalid_emails(email):
    assert is_valid_email(email) is False
```

A case list is also a good place to collect edge cases, with a comment on each saying why it
is there.

## Naming the cases

Value-based ids get long for strings and objects, and do not say what a case is for. Pass
`ids=`, one name per row:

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
    assert login(username, password).success is should_succeed
```

{{< termshow file="intro-parametrization-ids" autoplay="false" loop="false" >}}

## With fixtures

A test can take fixtures and parameters together. Each case is a separate test, so the
fixture runs once per case, cleanup included:

```python
from rustest import fixture, parametrize

@fixture
def database():
    db = {}
    yield db
    db.clear()

@parametrize("name,email", [
    ("Alice", "alice@example.com"),
    ("Bob", "bob@example.com"),
])
def test_create_user(database, name, email):
    database[name] = email
    assert database == {name: email}
```

## Debugging a failing case

Suppose one row is wrong: `5 + 3` listed as `7`:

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

{{< termshow file="intro-parametrization-failure" autoplay="false" loop="false" >}}

The failure is reported as `test_add[5-3-7]`, so the id names the row. `where 8 = add(5, 3)`
shows where the 8 came from. `rustest -k 5-3-7` then runs only that case while you fix it.

## When to parametrize

Parametrize when the same check applies to many inputs and adding a case should be a
one-line change. Write separate tests when cases need different logic, or when there are
only one or two.

Next: [organizing your tests](intro-organizing.md). For stacked decorators, indirect
parametrization and parametrized classes, see the
[parametrization guide](parametrization.md).
