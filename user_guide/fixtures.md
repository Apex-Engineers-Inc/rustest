# Fixtures

A fixture supplies a test with something it needs: sample data, a temporary directory, an open connection. A test asks for one by naming it as a parameter. `@pytest.fixture` runs unchanged; the examples use `from rustest import fixture`.

## Basic fixtures

```python
from rustest import fixture

@fixture
def sample_user() -> dict:
    return {"id": 1, "name": "Alice", "email": "alice@example.com"}

def test_user_email(sample_user: dict) -> None:
    assert "@" in sample_user["email"]
```

## Renaming fixtures

`@fixture(name="user")` registers a fixture under a name other than its function's; tests request `user`.

## Fixture scopes

A fixture's scope decides how often it is built and when it is torn down. Any other value raises `ValueError` at decoration.

| Scope | Built once per |
|---|---|
| `function` (default) | test |
| `class` | test class |
| `module` | test file |
| `package` | worker process (see below) |
| `session` | worker process |

```python
from rustest import fixture

@fixture(scope="class")
def database() -> dict:
    return {"connection": "db://test", "data": []}

class TestDatabase:
    def test_add_data(self, database: dict) -> None:
        database["data"].append("item1")
        assert len(database["data"]) == 1

    def test_data_persists(self, database: dict) -> None:
        # Same instance as the previous test
        assert len(database["data"]) == 1
```

A shared mutable value carries one test's changes into the next, so pick the narrowest scope that pays for itself.

::: {.callout-warning title="Session scope is per worker, not per run"}
With `-n`, each worker process gets a subset of the files and its own session-fixture
instance, as under pytest-xdist; `-n 1` gives pytest's exactly. Do not rely on a session
fixture running once for side effects outside the process, such as creating a shared
database.
:::

### Package scope

`scope="package"` behaves like session scope inside a worker: built once, kept for the
worker's lifetime, and **not** torn down when the package's last test finishes (a worker
cannot know where the package's other tests ran).

## Fixture dependencies

Fixtures can request other fixtures; rustest builds each one before the fixtures that need it:

```python
from rustest import fixture

@fixture
def database_url() -> str:
    return "postgresql://localhost/testdb"

@fixture
def database_connection(database_url: str) -> dict:
    return {"url": database_url, "connected": True}

def test_connection(database_connection: dict) -> None:
    assert database_connection["connected"] is True
```

## Yield fixtures (setup and teardown)

Code after `yield` is teardown. It runs after each test by default, after the class's last test for `scope="class"`, and after a failure too:

```python
import os
import tempfile
from rustest import fixture

@fixture
def temp_file():
    file = tempfile.NamedTemporaryFile(delete=False)
    file.write(b"test data")
    file.close()
    yield file.name
    os.remove(file.name)  # runs after the test

def test_file_exists(temp_file: str) -> None:
    assert os.path.exists(temp_file)
```

## Autouse fixtures

`autouse=True` runs a fixture for every test in its scope, whether or not the test names it:

```python
import rustest

USERS: set[str] = set()

@rustest.fixture(autouse=True)
def reset_users():
    USERS.clear()
    yield
    USERS.clear()

def test_user_creation():
    USERS.add("Alice")
    assert USERS == {"Alice"}

def test_starts_empty():
    assert USERS == set()
```

Autouse fixtures take a `scope=`, can depend on other fixtures, and can be methods on a test class. Use them for work no test should have to remember, such as resetting global state.

## Fixture methods in test classes

A fixture defined as a method on a test class is visible to that class and nothing else:

```python
from rustest import fixture

class TestUserService:
    @fixture(scope="class")
    def users(self):
        store: dict[int, str] = {}
        yield store
        store.clear()

    @fixture
    def alice(self, users):
        users[1] = "alice"
        return 1

    def test_create(self, users, alice):
        assert users[alice] == "alice"
```

## Shared fixtures with conftest.py

Fixtures in a `conftest.py` are available to every test file in that directory and below it, with no import:

<!--rustest.mark.skip-->
```python
# tests/conftest.py
from rustest import fixture

@fixture(scope="session")
def database():
    db = setup_database()
    yield db
    db.cleanup()
```

### Nested conftest.py files

rustest reads a `conftest.py` from every directory between the rootdir and the test file. A fixture in a deeper conftest can depend on one from a parent, and overrides a parent fixture with the same name.

<!--rustest.mark.skip-->
```
tests/
├── conftest.py          # base_config
└── integration/
    ├── conftest.py      # api_url(base_config)
    └── test_api.py
```

### Loading fixtures from external modules

A conftest can pull fixtures in from other modules with a `pytest_plugins` declaration:

<!--rustest.mark.skip-->
```python
# tests/conftest.py
pytest_plugins = ["fixtures.database", "fixtures.users"]

# or a single module, as a bare string
pytest_plugins = "fixtures.database"
```

Every `@fixture` in the named modules becomes available to the whole run, as with a pytest plugin, not only below the conftest that named it. A module rustest cannot import is a collection error.

::: {.callout-note title="What this loads, and what it does not"}
Of the hooks these modules define, rustest runs the ones its hook runtime models, as it does
for a conftest: `pytest_addoption`, `pytest_configure`, `pytest_sessionstart`,
`pytest_collection_modifyitems`, `pytest_generate_tests`, the per-test `pytest_runtest_*`
hooks, `pytest_fixture_setup` and the session-end hooks. There is no pluggy, no `pytest11`
entry point, and no support for plugins such as pytest-django. A module that implements any
other hook hands the session to pytest, with a line saying why (`--no-pytest-fallback`
skips it instead, with a `NOTE:` on stderr).
:::

::: {.callout-warning title="pytest requires this declaration at the rootdir. rustest does not."}
pytest refuses `pytest_plugins` in a conftest below the rootdir, but only when it collects
from the project root: `pytest tests/` works, bare `pytest` is a collection error. If the
suite must run under both, put the declaration in the **rootdir** `conftest.py`.
:::

## Built-in fixtures

These need no import and no `conftest.py` entry: `tmp_path`, `tmp_path_factory`, `tmpdir`, `tmpdir_factory`, `monkeypatch`, `capsys`, `capfd`, `caplog`, `cache`, `mocker`, `pytestconfig`, `recwarn`, `record_property`, `doctest_namespace` and `request`.

Seven of pytest's are missing: `capsysbinary`, `capfdbinary`, `capteesys`, `pytester`, `testdir`, `record_testsuite_property` and `record_xml_attribute`. Asking for one is an error that names the fixture, never a silent skip.

### tmp_path

A fresh `pathlib.Path` directory for each test:

```python
from pathlib import Path

def test_write_file(tmp_path: Path) -> None:
    file = tmp_path / "test.txt"
    file.write_text("Hello, World!")
    assert file.read_text() == "Hello, World!"
```

Directories are named after their test and kept after it ends, so a failing one is still there to inspect; like pytest, rustest keeps the newest three sessions' trees.

### tmp_path_factory

Session-scoped; use it when one test needs several directories, or needs to create them at chosen moments:

```python
def test_multiple_temp_dirs(tmp_path_factory) -> None:
    data = tmp_path_factory.mktemp("data")      # data0, data1, ...
    exact = tmp_path_factory.mktemp("config", numbered=False)
    assert data != exact
    assert exact.name == "config"
```

`numbered=False` gives an exact name and raises if the directory already exists.

### tmpdir and tmpdir_factory

`tmpdir` is a `py.path.local` for **the same directory** `tmp_path` returns, and `tmpdir_factory` is `tmp_path_factory` returning `py.path.local`. They exist for older suites; write new tests against `tmp_path`.

### monkeypatch

Changes an attribute, environment variable, dictionary item, `sys.path` entry or the working directory for one test, and undoes every change at teardown, including after a failure:

```python
import os
import sys
from pathlib import Path

class Config:
    debug = False

def test_patches(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Config, "debug", True)
    monkeypatch.setenv("API_KEY", "test-key-123")
    monkeypatch.delenv("HOME", raising=False)
    settings = {"theme": "light"}
    monkeypatch.setitem(settings, "theme", "dark")
    monkeypatch.syspath_prepend("/custom/module/path")
    monkeypatch.chdir(tmp_path)

    assert Config.debug is True
    assert os.environ["API_KEY"] == "test-key-123"
    assert "HOME" not in os.environ
    assert settings["theme"] == "dark"
    assert "/custom/module/path" in sys.path
    # os.getcwd() resolves symlinks, which the macOS temp dir has
    assert Path.cwd().resolve() == tmp_path.resolve()
```

Outside a fixture, `MonkeyPatch.context()` does the same for the length of a `with` block:

```python
import os
from rustest.builtin_fixtures import MonkeyPatch

def test_with_context_manager() -> None:
    with MonkeyPatch.context() as patch:
        patch.setenv("TEST_VAR", "test_value")
        assert os.environ["TEST_VAR"] == "test_value"
```

### capsys

Captures `sys.stdout` and `sys.stderr`. `readouterr()` returns `(out, err)` and resets the buffers:

```python
import sys

def test_print_output(capsys) -> None:
    print("Hello, World!")
    print("Error message", file=sys.stderr)
    captured = capsys.readouterr()
    assert captured.out == "Hello, World!\n"
    assert captured.err == "Error message\n"
```

### capfd

Same interface as `capsys`, but redirects file descriptors 1 and 2, so it also catches subprocesses, C extensions and bare `os.write(1, ...)`.

```python
import os

def test_fd_capture(capfd) -> None:
    print("through sys.stdout")
    os.write(1, b"straight to the descriptor\n")
    captured = capfd.readouterr()
    assert captured.out.splitlines() == ["through sys.stdout", "straight to the descriptor"]
```

::: {.callout-warning title="One capture fixture per test"}
Requesting both `capsys` and `capfd` in one test is a setup error, as in pytest.
:::

### caplog

Captures records logged through `logging`. As under pytest it changes no level: the root logger stays at `WARNING`, so call `caplog.set_level` to capture `INFO`.

```python
import logging

def test_logging_output(caplog) -> None:
    caplog.set_level(logging.INFO)
    logging.getLogger("myapp").info("Application started")

    with caplog.at_level(logging.ERROR):
        logging.warning("dropped: below ERROR inside the block")

    assert caplog.record_tuples == [("myapp", logging.INFO, "Application started")]
    assert caplog.messages == ["Application started"]
    assert "Application started" in caplog.text

    caplog.clear()
    assert caplog.records == []
```

| Attribute | Holds |
|---|---|
| `records` | the standard library's `logging.LogRecord` objects |
| `record_tuples` | `(name, level, message)` per record |
| `messages` | the message strings |
| `text` | the whole capture, formatted as one string |
| `get_records(when)` | one phase: `"setup"`, `"call"` or `"teardown"` |

::: {.callout-warning title="Loggers that do not propagate"}
A logger with `propagate = False` never reaches the root logger's handler, so its records are **not** captured, under pytest either. Add `caplog.handler` to that logger yourself.
:::

### cache

A small JSON store under `.rustest_cache/` that survives between runs: the store `--lf` writes to, in pytest's layout.

```python
def test_expensive_computation(cache) -> None:
    result = cache.get("myapp/computation_result", None)
    if result is None:
        result = sum(range(1_000_000))
        cache.set("myapp/computation_result", result)
    assert result > 0

    data_dir = cache.mkdir("test_data")
    assert data_dir.exists()
```

- `get(key, default)`: `default` is required; a missing or corrupt entry returns it.
- `set(key, value)`: values are JSON, stored under `.rustest_cache/v/<key>`; slashes in a key nest.
- `mkdir(name)`: a `Path` under `.rustest_cache/d/<name>`, created if needed. A name with a path separator raises `ValueError`.
- No dict-style access: `cache[key]` and `key in cache` raise `TypeError`.

Delete `.rustest_cache/` to clear it.

### mocker

Built in, so pytest-mock is not needed. It wraps `unittest.mock` and stops every patch it started when the test ends, newest first.

```python
import os

def test_mocking(mocker):
    mock_remove = mocker.patch("os.remove")
    os.remove("/tmp/test.txt")
    mock_remove.assert_called_once_with("/tmp/test.txt")

    class Calculator:
        def add(self, a, b):
            return a + b

    calc = Calculator()
    spy = mocker.spy(calc, "add")
    assert calc.add(2, 3) == 5  # the real method still runs
    spy.assert_called_once_with(2, 3)

    mocker.resetall()  # resets the patches and autospecs this fixture made
    mock_remove.assert_not_called()
```

| Kind | Members |
|---|---|
| Patching | `patch(target)`, `patch.object(target, attr)`, `patch.multiple(target, **kwargs)`, `patch.dict(target, values)` |
| Doubles | `spy(obj, name)`, `stub(name=None)`, `async_stub(name=None)`, `create_autospec(spec)` |
| Management | `resetall()`, `stopall()`, `stop(mock)` |
| Mock classes | `Mock`, `MagicMock`, `AsyncMock`, `PropertyMock`, `NonCallableMock`, `NonCallableMagicMock`, `ANY`, `call`, `sentinel`, `DEFAULT`, `mock_open`, `seal` |

`resetall()` does not touch a bare `mocker.Mock()`; call its own `reset_mock()`. `stop()` and `stopall()` undo a patch early, mid-test.

::: {.callout-tip title="pytest-mock compatibility"}
A suite written against [pytest-mock](https://pytest-mock.readthedocs.io/) runs unchanged.
Missing: `mocker.patch.context_manager`, the `mock_use_standalone_module` ini, the
`class_mocker`, `module_mocker`, `package_mocker` and `session_mocker` fixtures, and
pytest-mock's rewriting of `assert_called_with` failure messages (the outcome is the same).
:::

### recwarn

Records the warnings a test raises so they can be asserted on afterwards:

```python
import warnings

def test_records_a_warning(recwarn) -> None:
    warnings.warn("deprecated", DeprecationWarning)
    assert len(recwarn) == 1
    assert recwarn.list[0].category is DeprecationWarning
```

It installs the `"default"` filter, so a warning raised twice from the same line is recorded once.

### pytestconfig

The session-scoped `request.config`, with the same limits (see [the warning below](#request)):

```python
def test_rootdir_is_known(pytestconfig) -> None:
    assert pytestconfig.rootpath.is_dir()
    assert pytestconfig.getini("python_files")
```

### request

Gives a fixture or test access to the item it runs for. Annotate it with `FixtureRequest`, importable from `rustest`.

```python
from rustest import fixture, mark, FixtureRequest

@fixture(params=["sqlite", "postgres"], ids=["SQLite", "PostgreSQL"])
def backend(request: FixtureRequest) -> str:
    return request.param  # once per value in params

@fixture
def database(request: FixtureRequest, backend: str) -> dict:
    real = request.node.get_closest_marker("integration") is not None
    url = request.config.getoption("--db-url", default="sqlite:///:memory:")
    return {"backend": backend, "real": real, "url": url, "test": request.node.name}

@mark.integration
def test_real(database: dict) -> None:
    assert database["real"]

def test_mock(database: dict) -> None:
    assert not database["real"]
```

| Member | What it is |
|---|---|
| `request.param` | the current value of a fixture declared with `params=` |
| `request.node.name` | the test's name, including its parameter id (`ids=` replaces the generated one, and is what `-k` matches) |
| `request.node.nodeid` | the full identifier, path included |
| `request.node.get_closest_marker(name)` | the nearest mark of that name, or `None` |
| `request.config` | a subset of pytest's `Config`: `rootpath`, `inipath`, `invocation_params.dir`, `cache`, `getini(name)`, `getoption(name, default)` |

::: {.callout-warning title="getoption knows only a conftest's own options"}
`getoption` answers for the options a conftest's `pytest_addoption` declares, with the
command-line value, so `rustest --db-url ... tests/` reaches the fixture above once a
conftest declares `--db-url`. For rustest's and pytest's own flags and any undeclared name,
`getoption(name, default)` returns `default` and `getoption(name)` raises `ValueError`.

`getini` answers for a conftest's `parser.addini` keys and six worker values (the three
`python_*` patterns and three `asyncio_*` options), and raises for anything else.
:::
