# Organizing your tests

A handful of tests fits in one file. Once you have dozens, you need to find the tests for a
piece of code quickly, run a subset while you work, and share setup between files. This
page covers the tools for that: directory layout, naming, marks, test classes and
`conftest.py`.

## Directory structure

Most Python projects keep their tests in a `tests/` directory beside the code:

```
my_project/
├── src/
│   └── myapp/
│       ├── __init__.py
│       ├── auth.py
│       ├── database.py
│       └── utils.py
├── tests/
│   ├── test_auth.py
│   ├── test_database.py
│   └── test_utils.py
├── pyproject.toml
└── README.md
```

A separate `tests/` directory keeps test code out of the package you ship, gives you one
place to look for tests, and lets you run all of them with `rustest tests/`.

### Mirroring the code's structure

In a larger project, give `tests/` the same layout as your code:

```
my_project/
├── src/
│   └── myapp/
│       ├── api/
│       │   ├── users.py
│       │   └── posts.py
│       └── database/
│           ├── models.py
│           └── queries.py
└── tests/
    ├── api/
    │   ├── test_users.py
    │   └── test_posts.py
    └── database/
        ├── test_models.py
        └── test_queries.py
```

The tests for `src/myapp/api/users.py` are then in `tests/api/test_users.py`, where you
would look for them.

## Naming conventions

rustest decides what is a test by name. These are pytest's default rules:

| Kind | Collected | Not collected |
|---|---|---|
| Test files | `test_*.py` (`test_auth.py`), `*_test.py` (`auth_test.py`) | `tests.py`, which matches neither pattern |
| Test functions | `test_*` (`test_login`) | `check_login`, which does not start with `test_` |
| Test classes | `Test*` (`TestUserAuth`) | `AuthTests`, which does not start with `Test` |

If your project changes these rules with pytest's `python_files`, `python_classes` or
`python_functions` settings, rustest reads the same settings.

::: {.callout-tip title="Pick one file pattern"}
Use either `test_*.py` or `*_test.py` across a project, not both, so everyone knows what a
test file looks like.
:::

## Grouping tests with marks

A **mark** is a label you attach to a test with a decorator. Marks let you run, or leave
out, a whole category of tests at once:

<!--rustest.mark.skip-->
```python
from rustest import mark

@mark.unit
def test_add():
    assert add(1, 2) == 3

@mark.integration
def test_database_connection():
    db = connect_database()
    assert db.is_connected

@mark.slow
def test_large_dataset():
    result = process_million_rows()
    assert result.success
```

### Running by mark

Select tests by mark with `-m`:

```bash
# Run only unit tests
rustest -m "unit"

# Skip slow tests
rustest -m "not slow"

# Run integration or slow tests
rustest -m "integration or slow"
```

### Common marks

You choose the mark names. These are common ones:

| Mark | Typical meaning |
|---|---|
| `@mark.unit` | Fast tests of one function or class, with no outside dependencies |
| `@mark.integration` | Tests that touch a database, an API or the file system |
| `@mark.slow` | Tests that take long enough to leave out of quick runs |
| `@mark.smoke` | A small set of critical tests to run first |
| `@mark.regression` | Tests for bugs that were fixed, so they stay fixed |

## Test classes

A class whose name starts with `Test` groups related tests. Each method whose name starts
with `test_` is a test:

```python
from rustest import raises
from types import SimpleNamespace

class AuthError(Exception):
    pass

def login(email, password):
    if password != "password":
        raise AuthError("wrong password")
    return SimpleNamespace(email=email, is_logged_in=True)

def logout(user):
    user.is_logged_in = False

class TestUserAuth:
    def test_login_success(self):
        user = login("alice@example.com", "password")
        assert user is not None

    def test_login_failure(self):
        with raises(AuthError):
            login("alice@example.com", "wrong_password")

    def test_logout(self):
        user = login("alice@example.com", "password")
        logout(user)
        assert user.is_logged_in is False
```

A test class keeps one area of behavior together, and the class name becomes part of each
test's full name, such as `test_auth.py::TestUserAuth::test_logout`. A class does not need
an `__init__` method; rustest creates a new instance for each test.

### Sharing setup in a class

A fixture defined inside a class is available to every test in that class, and only to
them:

```python
from rustest import fixture

class ShoppingCart:
    def __init__(self):
        self.lines = []

    def add_item(self, name, price):
        self.lines.append((name, price))

    def remove_item(self, name):
        self.lines = [line for line in self.lines if line[0] != name]

    @property
    def total(self):
        return sum(price for _, price in self.lines)

class TestShoppingCart:
    @fixture
    def cart(self):
        # This fixture is available to all tests in this class
        return ShoppingCart()

    def test_add_item(self, cart):
        cart.add_item("Apple", 1.50)
        assert cart.total == 1.50

    def test_remove_item(self, cart):
        cart.add_item("Apple", 1.50)
        cart.remove_item("Apple")
        assert cart.total == 0.00
```

## Sharing fixtures with `conftest.py`

To use a fixture in several test files, put it in a file named `conftest.py`. rustest
loads it automatically, and every test in that directory and the directories below it can
use its fixtures without importing anything:

```
tests/
├── conftest.py         # Shared fixtures
├── test_users.py
├── test_posts.py
└── test_comments.py
```

`conftest.py`:

<!--rustest.mark.skip-->
```python
from rustest import fixture

@fixture
def database():
    db = Database()
    db.connect()
    yield db
    db.disconnect()

@fixture
def api_client():
    client = APIClient("https://api.example.com")
    return client
```

`test_users.py`:

<!--rustest.mark.skip-->
```python
# No import needed: fixtures from conftest.py are available automatically
def test_create_user(database):
    user = database.create_user("alice@example.com")
    assert user is not None

def test_get_user_api(api_client):
    user = api_client.get("/users/1")
    assert user["name"] == "Alice"
```

### Nested `conftest.py` files

Each directory can have its own `conftest.py`:

```
tests/
├── conftest.py              # Shared across all tests
├── unit/
│   ├── conftest.py          # Shared across unit tests only
│   ├── test_math.py
│   └── test_utils.py
└── integration/
    ├── conftest.py          # Shared across integration tests only
    ├── test_api.py
    └── test_database.py
```

A fixture in an inner `conftest.py` replaces an outer fixture with the same name, for the
tests under that inner directory only. That lets integration tests, for example, use a
real `database` while unit tests get a fake one under the same name.

## Separating test types

Splitting tests by type into directories lets you pick a subset by path:

```
tests/
├── unit/              # Fast, isolated tests
│   ├── test_utils.py
│   └── test_models.py
├── integration/       # Tests with external dependencies
│   ├── test_api.py
│   └── test_database.py
└── e2e/              # End-to-end tests
    └── test_workflows.py
```

```bash
# Only unit tests (fast)
rustest tests/unit/

# Only integration tests
rustest tests/integration/

# Everything
rustest tests/
```

## Running tests efficiently

### Re-run what failed

`--lf` (last failed) runs only the tests that failed in the previous run:

```bash
rustest --lf
```

`--ff` (failed first) runs the previous failures first, then everything else:

```bash
rustest --ff
```

### Filter by name

`-k` selects tests whose names contain the text you give it:

```bash
# Run all login tests
rustest -k "login"

# Run tests with "user" or "auth" in the name
rustest -k "user or auth"

# Leave out anything matching "slow"
rustest -k "not slow"
```

`-k` is broader than it looks. It matches, ignoring case, against the test's function name
(including a parametrized id such as `[5-3-7]`), its class name, the names of its file and
the directories above it, and the names of any marks it carries. `-m` matches marks and
nothing else.

The difference shows when a name and a mark share a word. In this file, one test is marked
`slow` and another merely has `slow` in its name:

<!--rustest.mark.skip-->
```python
from rustest import mark

@mark.slow
def test_large_dataset():
    rows = list(range(1_000_000))
    assert len(rows) == 1_000_000

def test_slow_import():
    import json
    assert json.loads("[1, 2]") == [1, 2]

def test_add():
    assert 2 + 3 == 5
```

{{< termshow file="intro-organizing-marks" autoplay="false" loop="false" >}}

`-m slow` runs only the marked test. `-k slow` runs both, because `test_slow_import`
contains the word too. When you mean the mark, use `-m`.

### Stop at the first failure

`-x` stops the run at the first failing test, which keeps the output short while you
debug:

```bash
rustest -x
```

### Combining options

```bash
# Run last run's failures first, and stop at the first failure
rustest --ff -x

# Run the unit tests, leaving out slow ones
rustest tests/unit/ -m "not slow"
```

## A complete project layout

```
my_api/
├── src/
│   └── api/
│       ├── __init__.py
│       ├── auth.py
│       ├── users.py
│       ├── posts.py
│       └── database.py
├── tests/
│   ├── conftest.py              # Shared fixtures (database, api_client)
│   ├── unit/
│   │   ├── test_auth.py         # Fast auth logic tests
│   │   ├── test_users.py        # Fast user logic tests
│   │   └── test_posts.py        # Fast post logic tests
│   └── integration/
│       ├── conftest.py          # Integration-specific fixtures
│       ├── test_api_endpoints.py
│       └── test_database.py
├── pyproject.toml
└── README.md
```

A workflow for this layout:

```bash
# While developing: the fast unit tests
rustest tests/unit/

# Before committing: everything
rustest

# In CI: everything, listing each test by name
rustest -v
```

## Good habits

### Keep tests fast

Fast tests get run. Slow ones get skipped, then ignored. Keep unit tests free of sleeps,
network calls and real databases, and mark the tests that need them:

<!--rustest.mark.skip-->
```python
from rustest import mark

# Fast: pure computation
def test_calculate():
    result = add(2, 3)
    assert result == 5

# Slow: talks to a real service, so it is marked and can be left out with -m "not slow"
@mark.slow
def test_api_integration():
    result = call_external_api()
    assert result.status == 200
```

### Name tests after what they check

```python
# Unhelpful: says nothing when it fails
def test_1():
    ...

# Helpful: the name is the bug report
def test_login_fails_with_invalid_password():
    ...
```

### One behavior per test

Several asserts in one test are fine when they all check the same behavior. These tests
each check one fact about signing up:

```python
from types import SimpleNamespace

def signup(email, password):
    if "@" not in email:
        raise ValueError("Invalid email format")
    return SimpleNamespace(email=email, name="Alice", is_active=True)

def test_user_signup_creates_user():
    user = signup("alice@example.com", "password")
    assert user is not None

def test_user_signup_sets_email():
    user = signup("alice@example.com", "password")
    assert user.email == "alice@example.com"

# Also reasonable: three asserts about the user that signup returns
def test_user_signup():
    user = signup("alice@example.com", "password")
    assert user is not None
    assert user.email == "alice@example.com"
    assert user.is_active is True
```

Split a test when its asserts check different behaviors, such as signing up and then
logging in.

### Test the edge cases

```python
from rustest import approx, raises

def divide(a, b):
    return a / b

def test_divide_normal_case():
    assert divide(10, 2) == 5

def test_divide_by_zero():
    with raises(ZeroDivisionError):
        divide(10, 0)

def test_divide_negative_numbers():
    assert divide(-10, 2) == -5

def test_divide_floats():
    assert divide(7, 2) == approx(3.5)
```

## What's next?

This is the end of the beginner track. Across six pages you have seen why automated
testing is worth doing, how to write and run a test, how a test is shaped, fixtures,
parametrization, and how to lay out a suite that has outgrown one file.

The rest of the guide picks up from here:

[Writing tests](writing-tests.md)

Or go straight to a topic:

- [Marks and skipping](marks.md), for skipping tests and more on marks
- [Test classes](test-classes.md), for class-based tests
- [CLI usage](cli.md), for every command-line option
- [Fixtures](fixtures.md), for scopes, `autouse` and the rest
