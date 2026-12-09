# Organizing your tests

Once you have dozens of tests, you need to find them, run a subset while you work, and
share setup between files. This page covers layout, naming, marks, test classes and
`conftest.py`.

## Directory layout

Keep tests in a `tests/` directory beside the code, mirroring its structure:

```
my_project/
├── src/
│   └── myapp/
│       ├── api/
│       │   └── users.py
│       └── database/
│           └── models.py
├── tests/
│   ├── conftest.py          # shared fixtures
│   ├── api/
│   │   └── test_users.py
│   └── database/
│       └── test_models.py
└── pyproject.toml
```

The tests for `src/myapp/api/users.py` are then in `tests/api/test_users.py`. Splitting by
type instead (`tests/unit/`, `tests/integration/`) lets you pick a subset by path:
`rustest tests/unit/`.

## Naming

rustest decides what is a test by name, using pytest's default rules:

| Kind | Collected | Not collected |
|---|---|---|
| Test files | `test_*.py`, `*_test.py` | `tests.py` |
| Test functions | `test_*` | `check_login` |
| Test classes | `Test*` | `AuthTests` |

If your project changes these with pytest's `python_files`, `python_classes` or
`python_functions` settings, rustest reads the same settings. Pick one file pattern per
project.

## Marks

A **mark** is a label you attach with a decorator, so you can run or leave out a category
of tests:

<!--rustest.mark.skip-->
```python
from rustest import mark

@mark.integration
def test_database_connection():
    assert connect_database().is_connected

@mark.slow
def test_large_dataset():
    assert process_million_rows().success
```

```bash
rustest -m "unit"                  # only unit tests
rustest -m "not slow"              # leave out slow tests
rustest -m "integration or slow"   # either
```

You choose the names. Common ones are `unit`, `integration`, `slow`, `smoke` (a small
critical set to run first) and `regression` (tests for bugs that were fixed).

## `-k` versus `-m`

`-k` matches, ignoring case, against the test's name (including a parametrized id such as
`[5-3-7]`), its class, its file and directories, and its marks. `-m` matches marks only.
Here one test is marked `slow` and another merely has `slow` in its name:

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

`-m slow` runs only the marked test; `-k slow` runs both. When you mean the mark, use `-m`.

## Test classes

A class whose name starts with `Test` groups related tests; each `test_` method is a test.
A fixture defined inside the class is available to its tests only:

```python
from rustest import fixture

class ShoppingCart:
    def __init__(self):
        self.lines = []

    def add_item(self, name, price):
        self.lines.append((name, price))

    @property
    def total(self):
        return sum(price for _, price in self.lines)

class TestShoppingCart:
    @fixture
    def cart(self):
        return ShoppingCart()

    def test_add_item(self, cart):
        cart.add_item("Apple", 1.50)
        assert cart.total == 1.50

    def test_empty_cart(self, cart):
        assert cart.total == 0
```

The class name becomes part of each test's full name, such as
`test_cart.py::TestShoppingCart::test_add_item`. A test class needs no `__init__`; rustest
creates a new instance for each test.

## Sharing fixtures with `conftest.py`

Put a fixture in a file named `conftest.py` and every test in that directory and below can
use it, with no import:

<!--rustest.mark.skip-->
```python
# tests/conftest.py
from rustest import fixture

@fixture
def database():
    db = Database()
    db.connect()
    yield db
    db.disconnect()
```

<!--rustest.mark.skip-->
```python
# tests/test_users.py
def test_create_user(database):
    assert database.create_user("alice@example.com") is not None
```

Each directory can have its own `conftest.py`. A fixture in an inner one replaces an outer
fixture of the same name for the tests under it, so integration tests can get a real
`database` while unit tests get a fake one under the same name.

## Running a subset

| Command | Runs |
|---|---|
| `rustest tests/unit/` | One directory |
| `rustest --lf` | Only the tests that failed last run |
| `rustest --ff` | Last run's failures first, then everything else |
| `rustest -x` | Stops at the first failure |
| `rustest -k "user or auth"` | Tests matching either word |
| `rustest tests/unit/ -m "not slow"` | Options combine |
| `rustest -n 8` | Run on 8 worker processes (parallelism is built in) |

Already have a pytest suite with this layout? It runs as it is: try
`uv run --with "rustest==1.0.0rc1" rustest` with no changes (see
[pytest compatibility](pytest-compat.md)).

## Where to go next

That is the end of the beginner track. The rest of the guide starts at
[writing tests](writing-tests.md), or go straight to [marks and skipping](marks.md),
[test classes](test-classes.md), [CLI usage](cli.md) or [fixtures](fixtures.md).
