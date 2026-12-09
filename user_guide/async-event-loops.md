# Async event loops

Which event loop a test and its async fixtures run on decides whether a shared async resource
(a database connection, an HTTP client) works. The model is pytest-asyncio's, so a suite
configured for it behaves the same here. Async tests are built in; pytest-asyncio is not needed.

**If any async fixture is above function scope, set both loop-scope options:**

```toml
[tool.pytest.ini_options]
asyncio_default_test_loop_scope = "session"
asyncio_default_fixture_loop_scope = "session"
```

Objects created on one loop cannot be used on another. A connection pool, a lock, a `Future`
or a task used from a different loop raises `RuntimeError: Task got Future attached to a
different loop`, or an "attached to a different loop" error from the library that owns it.

## How rustest decides which loop to use

Two independent rules, and **nothing inspects the fixture graph to reconcile them**:

- **A test body** runs on the closest `@mark.asyncio(loop_scope=...)`, else
  `asyncio_default_test_loop_scope`, which defaults to `function`.
- **An async fixture** runs on its own `loop_scope` marker, else
  `asyncio_default_fixture_loop_scope`, else, while that option is unset, its own caching
  scope.

Scopes, narrowest to widest: `function`, `class`, `module`, `package`, `session`.

Requesting a fixture does not move a test onto the fixture's loop, and a fixture depending on
another fixture does not move it either. `Database` stands for whatever async resource your
suite builds:

<!--rustest.mark.skip-->
```python
from rustest import fixture

@fixture(scope="session")
async def database():
    return Database()      # built on a session loop

async def test_query(database):
    await database.query()  # unconfigured: runs on a function loop, so this raises
```

::: {.callout-warning title="A session-scoped async fixture does not pull the test onto its loop"}
In a project with no `[tool.pytest.ini_options]`, a test that requests a session-scoped async
fixture still gets its own function loop, and the fixture keeps the session loop: on a
one-test file, `id(asyncio.get_running_loop())` differs between the two. Anything that ties a
resource to its creating loop (asyncpg, aiohttp, most connection pools) raises *"attached to a
different loop"*. Setting both keys to `session` makes the loops identical, as rustest's own
repository does. `@mark.asyncio(loop_scope="session")` does the same for one test.
:::

Likewise, unconfigured, a session `db` fixture, a module `api_client` fixture and the test
that uses both are on three different loops. Setting both options to the same scope puts all
three on one loop.

## Configuration

rustest reads three options, under pytest-asyncio's names, from wherever pytest reads its
configuration: `[tool.pytest.ini_options]` in `pyproject.toml`, `[pytest]` in `pytest.ini` or
`tox.ini`, or `[tool:pytest]` in `setup.cfg`.

| Key | Default | What it does |
|---|---|---|
| `asyncio_mode` | `auto` (pytest-asyncio's is `strict`) | `auto` runs every async test without a marker; `strict` requires `@mark.asyncio` on each one |
| `asyncio_default_test_loop_scope` | `function` | The loop scope for a test body carrying no `loop_scope` mark |
| `asyncio_default_fixture_loop_scope` | *unset* | The loop scope for async fixtures. **Unset is a third answer, not `"function"`.** An async fixture resolves its loop scope as `mark ?? this option ?? the fixture's own caching scope`, so while this is unset a `scope="module"` async fixture runs on a *module*-scoped loop. Setting it to `function` is therefore a real change, not a no-op |

::: {.callout-warning title="`asyncio_mode` is the one default that differs from pytest-asyncio"}
An unmarked async test **runs** under rustest and is an **error** under pytest-asyncio's
default. Set `asyncio_mode = "strict"` for the two runners to agree. In `strict` mode a plain
`@fixture` on an `async def` is not awaited and the test receives a coroutine object, as under
pytest-asyncio; use `@pytest_asyncio.fixture`, which works under rustest including its
`loop_scope` argument.
:::

If every async fixture is function-scoped, the defaults are right and you need no
configuration.

## Explicit control

`@mark.asyncio(loop_scope=...)` overrides the configured default for one test, in either
direction. Two tests marked `loop_scope="function"` get two distinct loops even with the
default set to `session`.

```python
from rustest import mark

async def do_something():
    return None

@mark.asyncio(loop_scope="function")   # a private loop
async def test_isolated():
    await do_something()

@mark.asyncio(loop_scope="session")    # the shared session loop
async def test_shared():
    await do_something()
```

Applied to a class, the mark reaches every coroutine method on it. pytest-asyncio's per-declaration spelling,
`@pytest_asyncio.fixture(scope="session", loop_scope="session")` with
`@pytest.mark.asyncio(loop_scope="session")` on the test, works the same.

## Troubleshooting

### RuntimeError: task got future attached to a different loop

The test and the object it uses were built on different loops. Check both rules above against
your configuration. Usually the fix is setting both options to `session`. The other common
cause is a mark pinning the test narrower than its fixture, such as
`@mark.asyncio(loop_scope="function")` on a test using a session-scoped fixture; name the
fixture's scope instead.

### ScopeMismatch on a fixture

A fixture cannot run on a loop narrower than its own caching scope. Setting
`asyncio_default_fixture_loop_scope = "function"` with a `scope="session"` async fixture asks
for exactly that, and rustest reports it rather than tearing the fixture down against a
foreign loop. Widen the option, or narrow the fixture.

### Event loop is closed

Something held a loop past its scope's teardown. Check for manual loop creation in your own
code (a loop you build with `asyncio.new_event_loop()` is one rustest does not know about and
will not tear down), and for fixtures that close a loop they did not build. If neither
applies, it is worth filing.

### Tests are too slow

Widening an expensive fixture's scope (one database connection per session rather than per
test) only helps if the tests are on a loop wide enough to use it, so set
`asyncio_default_test_loop_scope` alongside it.

### Fixtures not sharing data

Fixtures cache their **return values**, not the event loop. Every test in the scope receives
the same object:

```python
from rustest import fixture

@fixture(scope="session")
async def counter():
    return {"value": 0}  # this dict is shared

async def test_1(counter):
    counter["value"] += 1
    assert counter["value"] == 1

async def test_2(counter):
    assert counter["value"] == 1  # sees test_1's change
```
