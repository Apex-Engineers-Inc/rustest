# Test classes

A test class groups related tests so they can share fixtures, setup and class attributes.
rustest collects classes the same way pytest does, so existing test classes run unchanged.

```python
class TestMathOperations:
    def test_addition(self):
        assert 1 + 1 == 2

    def test_subtraction(self):
        assert 5 - 3 == 2
```

## Basic test classes

A class is collected when its name starts with `Test`, the default of pytest's
`python_classes` ini option. rustest reads that option from the same files:

```toml
[tool.pytest.ini_options]
python_classes = ["Test", "Check"]
```

- Each entry is a prefix, or an fnmatch pattern if it contains `*`, `?` or `[`.
- The prefix match is case-sensitive: `Test` collects `TestingHarness` but not `testCase`.
- A `unittest.TestCase` subclass is collected whatever `python_classes` says.

::: {.callout-warning title="A test class must not define `__init__`"}
rustest builds a fresh instance for every test method. A class that defines `__init__` or
`__new__` is skipped entirely, and nothing is printed about it (pytest reports it as a
`PytestCollectionWarning`).
:::

## Fixtures in classes

Methods request fixtures like functions do. A class-scoped fixture is built once and shared by
every test in the class; a fixture can also be a method on the class.

```python
from rustest import fixture

@fixture(scope="class")
def database():
    return {"data": []}

class TestDatabase:
    @fixture
    def row(self, database):
        database["data"].append("item")
        return "item"

    def test_add(self, database, row):
        assert database["data"] == ["item"]

    def test_data_persists(self, database, row):
        # Same database object as the previous test
        assert database["data"] == ["item", "item"]
```

::: {.callout-warning title="Shared state"}
A class-scoped fixture is one object for the whole class. If it is mutable, whatever one test
does to it is what the next test sees. Use class scope for slow setup, not for constants.
:::

A fixture shared by several classes belongs in a `conftest.py` beside them; see
[Fixtures](intro-fixtures.md).

## Class and instance variables

Class variables are shared across methods. Each test gets a fresh instance, so anything set on
`self` in one test is gone in the next.

```python
class TestState:
    config = {"timeout": 30}

    def test_sets_value(self):
        self.value = 10
        assert self.config["timeout"] == 30

    def test_fresh_instance(self):
        assert not hasattr(self, "value")
```

## Class-method fixtures share the instance

A fixture defined on the class receives the same instance as the test that requests it, so
`self` is one object in both, as in pytest.

```python
from rustest import fixture

class TestService:
    @fixture
    def service(self):
        self.created = {"name": "svc"}
        return self.created

    def test_fixture_shares_self(self, service):
        assert self.created is service
```

Use this when two fixtures on a class need to coordinate. Otherwise, read the fixture's return
value: it is clearer than an attribute it happened to set.

## Setup and teardown methods

pytest's xunit-style hooks work with pytest's semantics. `setup_method()` runs before and
`teardown_method()` after every test method; `setup_class()` and `teardown_class()` run once
around the class.

```python
class TestCounter:
    def setup_method(self):
        self.items = []

    def teardown_method(self):
        self.items.clear()

    def test_append(self):
        self.items.append("a")
        assert self.items == ["a"]

    def test_still_starts_empty(self):
        assert self.items == []
```

`teardown_method` runs in a `finally`, so it executes even when the test raises, and it sees
the state the failing test left behind.

## Parametrized test methods

```python
from rustest import parametrize

class TestStrings:
    @parametrize("text,expected", [("hello", "HELLO"), ("Python", "PYTHON")])
    def test_uppercase(self, text, expected):
        assert text.upper() == expected
```

## Marks on test classes

A mark on the class applies to every method; methods can add their own. See
[Marks & skipping](marks.md#marks-on-test-classes).

```python
from rustest import mark

@mark.integration
class TestDatabaseIntegration:
    def test_insert(self):
        pass

    @mark.slow
    def test_bulk_import(self):
        # Marked both integration and slow
        pass
```

## Nested test classes

Nested classes are collected, and each level adds a node id segment:
`test_file.py::TestOuter::TestInner::test_something`. A flat class with a descriptive name is
usually easier to select with `-k`.

```python
class TestOuter:
    class TestInner:
        def test_something(self):
            pass
```

## When to use test classes

Use a class when several tests share setup, or when the name makes a useful selector
(`-k TestPasswordReset`). Tests with nothing in common read better as plain functions. Classes
and functions can sit in the same file.
