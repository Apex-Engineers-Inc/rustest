# Async testing

Async tests are built in: **pytest-asyncio is not needed**. `async def` tests written for it
run unchanged, because rustest ports its model: loop scopes, the `asyncio_mode`,
`asyncio_default_test_loop_scope` and `asyncio_default_fixture_loop_scope` ini options, and
the `@mark.asyncio` marker. It adds one keyword pytest-asyncio lacks, `timeout`.

```python
import asyncio

async def fetch():
    await asyncio.sleep(0)
    return "expected"

async def test_async_function():
    assert await fetch() == "expected"
```

Under rustest's default `asyncio_mode` of `auto`, no marker is needed. `@mark.asyncio` is
still accepted, and is required in strict mode or to pass `loop_scope` or `timeout`. The pytest
spelling (`@pytest.mark.asyncio`, `@pytest_asyncio.fixture`) runs unchanged; the examples here
use rustest's, which is what you switch to once you
[drop pytest](pytest-compat.md#dropping-pytest).

rustest's own async support is asyncio's. With anyio installed, a test marked `anyio` runs on
anyio's own test runner for each `anyio_backend` (asyncio and trio), as under anyio's pytest
plugin. `anyio_mode = auto` and anyio's `free_tcp_port` family of fixtures hand the session to
pytest. tornasync and twisted have no equivalent handling.

## Auto mode and strict mode

| `asyncio_mode` | Behaviour |
|-------|-----------|
| `auto` | Every `async def` test runs, marker or not. rustest's default. |
| `strict` | Only tests carrying an `asyncio` marker run. An unmarked one fails with pytest's "async def functions are not natively supported" message. |

pytest-asyncio defaults to `strict`. Set the ini value if you want the two runners to agree:

```toml
[tool.pytest.ini_options]
asyncio_mode = "strict"
```

`import pytest_asyncio` resolves to rustest's compatibility module, so
`@pytest_asyncio.fixture` and `@pytest.mark.asyncio` keep working in strict mode.

## Loop scopes

`loop_scope` sets how long a test's event loop lives: `function` (default), `class`, `module`,
`package` or `session`. Tests with the same scope share a loop. The rule is pytest-asyncio's:
the closest `asyncio` marker's `loop_scope`, else `asyncio_default_test_loop_scope`.

```python
import asyncio
from rustest import mark

@mark.asyncio(loop_scope="module")
async def test_one():
    await asyncio.sleep(0)

@mark.asyncio(loop_scope="module")
async def test_two():
    await asyncio.sleep(0)  # same loop as test_one
```

On a class, the marker reaches every coroutine method, so one decorator puts the whole class
on one loop. `scope=` is accepted as pytest-asyncio's deprecated spelling of `loop_scope=`;
passing both on one marker is an error.

::: {.callout-note title="Session scope is per worker process"}
rustest distributes test files across a pool of worker processes, so a session-scoped loop is
created once per worker, not once per run, the same boundary pytest-xdist gives session-scoped
fixtures. Run with `-n 1` if a suite needs one loop for the whole run.
:::

## Async fixtures

An `async def` fixture is awaited before the test that requests it. An async generator fixture
yields its value and is resumed for teardown:

```python
import asyncio
from rustest import fixture

@fixture
async def async_client():
    await asyncio.sleep(0)
    client = {"open": True}
    yield client
    client["open"] = False

async def test_uses_async_fixture(async_client):
    assert async_client["open"] is True
```

::: {.callout-warning title="In strict mode, async fixtures need `@pytest_asyncio.fixture`"}
Under `asyncio_mode = "strict"`, an `async def` fixture declared with a plain `@fixture` is
**not awaited**: the test receives the coroutine object and Python warns
`coroutine 'name' was never awaited`. This is pytest-asyncio's rule. Use
`@pytest_asyncio.fixture` there; in `auto` mode a plain `@fixture` is awaited normally.

```python
import asyncio
import pytest_asyncio

@pytest_asyncio.fixture
async def client():
    await asyncio.sleep(0)
    return {"open": True}
```
:::

An async fixture's loop scope is its explicit `loop_scope`, else
`asyncio_default_fixture_loop_scope`, else its own caching scope. So while that option is
unset, a `scope="module"` async fixture runs on a module-scoped loop.

A test's loop scope and a fixture's are resolved independently and can land on different
loops, and an object bound to one loop (a connection, a `Future`, a lock) fails on the other.
If any async fixture is above function scope, set both keys:

```toml
[tool.pytest.ini_options]
asyncio_default_test_loop_scope = "session"
asyncio_default_fixture_loop_scope = "session"
```

[Async event loops](async-event-loops.md) covers these rules and the errors a mismatch
produces.

### Overriding the event loop policy

Define an `event_loop_policy` fixture and rustest builds each loop under it, as
pytest-asyncio does:

<!--rustest.mark.skip-->
```python
# conftest.py
import asyncio
from rustest import fixture

@fixture(scope="session")
def event_loop_policy():
    return asyncio.DefaultEventLoopPolicy()
```

## Built-in timeout

`@mark.asyncio(timeout=...)` fails a test that runs too long, so a hung test cannot stall CI.
pytest-asyncio has no such keyword; there you need pytest-timeout or an `asyncio.wait_for()`
around the slow call.

```python
import asyncio
from rustest import mark

@mark.asyncio(loop_scope="class", timeout=5.0)
class TestTimeouts:
    async def test_fast(self):          # uses the class default, 5 s
        await asyncio.sleep(0)

    @mark.asyncio(timeout=60.0)          # per-test override
    async def test_slow(self):
        await asyncio.sleep(0)
```

The timeout is applied as `asyncio.wait_for` inside the loop, so an overrunning test is
cancelled and fails with `Test timed out after 5.0 seconds`.

- **Async tests only.** A synchronous function carrying the marker is not timed.
- **Must be positive.** `timeout=0` or a negative value raises
  `ValueError: timeout must be positive` at decoration time. Through `pytest.mark.asyncio`
  there is no decoration-time check, so a bad value is rejected during setup instead.
- **Per test.** Tests sharing a loop each have their own budget; one timing out does not
  shorten the next.

To bound one operation inside a test rather than the whole test, use `asyncio.wait_for()`
there.

## Concurrency

Async tests do not overlap each other by default. Each test coroutine runs to completion
before the next starts on that loop, as under pytest-asyncio, so ten tests that each
`await asyncio.sleep(1)` take about ten seconds.

What rustest parallelises is files: the worker pool (four processes by default, `-n` to
change it) runs tests in different files at the same time. To overlap work within a test, use
`asyncio.gather` or `create_task`:

```python
import asyncio

async def fetch_user(user_id: int):
    await asyncio.sleep(0.001)
    return {"id": user_id}

async def test_concurrent_operations():
    results = await asyncio.gather(fetch_user(1), fetch_user(2), fetch_user(3))
    assert [r["id"] for r in results] == [1, 2, 3]
```

### Overlapping tests (opt-in, not pytest's behaviour)

Slow async tests that mostly wait can overlap if you ask twice: set `asyncio_concurrency` to
how many may run at once, and mark the tests `concurrent`. `--asyncio-concurrency N`
overrides the key; `0` (the default) turns it off. pytest ignores both and runs the tests one
at a time.

```toml
[tool.rustest]
asyncio_concurrency = 8

[tool.pytest.ini_options]
# register the mark if you run with --strict-markers or filterwarnings = error
markers = ["concurrent: may overlap other concurrent tests under rustest"]
```

```python
import asyncio
from rustest import mark

@mark.concurrent
async def test_waits_for_the_service():
    await asyncio.sleep(0.01)
```

Consecutive marked tests in one file overlap, up to N at a time, each on its own
function-scoped loop in its own thread. Results are reported in collection order. Module,
class and session fixtures are set up once, before the tests that share them start.

A marked test runs alone when it cannot safely share the process: it is not `async def`, uses
a wider loop or async fixture, is `xfail`-marked, is a `@given` or `unittest` test, has a
`mock.patch` decorator, requests a fixture that patches process-wide state (`monkeypatch`,
`capsys`, `capfd`, `caplog`, `recwarn`, `mocker`, `pytester`, `event_loop_policy`), runs under a
per-test conftest hook, or its body calls `warns`, `catch_warnings`, `patch`,
`redirect_stdout`, `getfixturevalue`, `get_event_loop` or `all_tasks`, or assigns
`sys.stdout`. The run ends with one stderr line saying how many tests overlapped and why each
marked test that ran alone did.

rustest checks the test's body, not what it calls, so that list is a guard, not a proof:

- **Shared state.** Overlapping tests touching the same global, environment variable, file or
  database row can interfere. pytest never runs them together.
- **Failures are rerun alone.** The second outcome is reported. A test that passes alone is
  reported as passed with a warning that it failed while overlapped, which can be a real race:
  read those warnings. The rerun means the body and its function fixtures ran twice. A test
  that passes only *because* of a neighbour is reported as passed, so run without the key now
  and then.
- **Stopping.** `-x` and `--maxfail` stop after the failing test is reported, but its
  overlapping neighbours have already run. Ctrl-C does not cancel an overlapped test; one
  stuck on an await with no timeout holds its worker until rustest kills it.
- **Output.** `print` goes to the test that printed. Output written to the file descriptor
  (`os.write`, a subprocess) or from a thread the test started is printed on stderr.
- **Warnings.** A once-per-test warning may show once per group. Warning filters are
  process-wide, so `warnings.catch_warnings` in one test affects its neighbours.
- **Fixture order.** Module and class fixtures are set up before the group starts, and the
  overlapping tests' own fixture setups and teardowns interleave.

## Differences from pytest-asyncio

Most suites need no changes: `import pytest_asyncio`, `@pytest.mark.asyncio` and
`@pytest_asyncio.fixture` resolve through rustest's compatibility layer.

| Behaviour | pytest-asyncio | rustest |
|-----------|----------------|---------|
| Default `asyncio_mode` | `strict` | `auto` |
| Per-test timeout | Needs pytest-timeout or a manual wrapper | `@mark.asyncio(timeout=...)` |
| Session-scoped loop lifetime | Once per run | Once per worker process |
| `asyncio_debug` ini option | Supported | Not read; the loop always runs with debug mode off |
| pytest hooks in `conftest.py` | Run | The common ones run natively; any other hands the session to pytest |

## Limitations

- Tests sharing a loop run one at a time. Parallelism comes from the worker pool, which
  distributes files (under `-n`, a long file in slices), unless you opt in to
  [overlapping tests](#overlapping-tests-opt-in-not-pytests-behaviour). Splitting a large
  async file helps for the same reason.
- A test's loop scope is never widened to match the fixtures it requests. Set it with
  `asyncio_default_test_loop_scope` or an explicit `loop_scope`.
- Package scope shares a teardown boundary with session scope, so a package-scoped loop is
  closed later than pytest-asyncio would close it.
- A test that is itself an async generator (`async def` with `yield` in its body) is reported
  as xfail rather than run, as pytest-asyncio does.
- Each loop is closed at its scope's teardown, after every async fixture that ran on it;
  pending tasks are cancelled then.
