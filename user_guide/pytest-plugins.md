# Pytest plugins and rustest

**pytest-xdist, pytest-asyncio, pytest-mock and pytest-cov are not needed.** Parallel workers
(`-n`), async tests (`@mark.asyncio`), the `mocker` fixture and `--cov` are built in, so a suite
that uses only those runs with no changes and with those four packages uninstalled.

rustest does not load other pytest plugins. An installed plugin it cannot run hands the whole
session to pytest, with one line on stderr saying why, so the result is still the one pytest
gives. Once your suite runs on rustest alone, [dropping pytest](pytest-compat.md#dropping-pytest)
turns such a hand-off into an exit 4 with a message.

## What is built in

| pytest plugin | What rustest does |
|---|---|
| pytest-cov | Built in: `--cov`, `--cov-report` (every pytest-cov report type), `--cov-fail-under`, `--no-cov`. Needs the `cov` extra. See [Coverage](coverage.md) |
| pytest-xdist | Built in: a worker pool runs by default. `-n` / `--workers` sets its size |
| pytest-asyncio | Built in: `@mark.asyncio`, loop scopes, async fixtures, the three `asyncio_*` ini options. `import pytest_asyncio` resolves to rustest's module |
| pytest-mock | Built in: the `mocker` fixture, ported from pytest-mock 3.15.1 |
| pytest-timeout | Its `timeout` mark, `timeout` / `timeout_method` ini keys and `PYTEST_TIMEOUT` run natively when it is installed |
| anyio | An `async def` test marked `anyio` runs natively on anyio's own runner, trio included |
| pytest-env | Its `env` ini lines or `[tool.pytest_env]` table are applied before any worker starts. `.env` files, `merge_nested`, a table in `pytest.toml` and the newer entry forms (`unset`) hand the session to pytest |
| pytest-sugar, pytest-instafail | Allowed, since they only change terminal output. rustest draws its own display ([CLI usage](cli.md#output-control)) |
| pytest-rich, pytest-icdiff, pytest-codeblocks | Allowed. For markdown code blocks rustest has `--codeblocks` ([Markdown testing](markdown-testing.md)) |
| pytest-json-report | Use `--report-json PATH` (a schema-2 JSON report) or `--llm` (JSONL) |
| hypothesis | For 6.140 and later releases whose plugin is unchanged, what the plugin does to outcomes is emulated. Its `--hypothesis-*` options hand the session to pytest |

Some plugins do nothing until a test uses them: pytest-rerunfailures, pytest-benchmark,
pytest-repeat, pytest-order, pytest-socket, syrupy, time-machine, Faker, pytest-run-parallel
and others. The session stays on rustest until a selected test uses one of their marks or
fixtures, or a flag or ini key switches them on. The full table is in
[plugins that only act when used](pytest-compat.md#plugins-that-only-act-when-used).

## Any other plugin

An installed plugin rustest does not run (pytest-django, pytest-html, pytest-randomly,
pytest-metadata, ...) hands the whole session to pytest. One line on stderr names it, then
pytest's own output follows and its exit code is returned. See
[when rustest hands a session to pytest](pytest-compat.md#when-rustest-hands-a-session-to-pytest).

The plugins above were checked release by release. A release newer than the ones rustest
checked runs on rustest only while its plugin's code is unchanged; otherwise it hands off too,
and the line says which release rustest checked.

If your tests do not need a plugin that is installed, say so, and the session stays on rustest.
The hand-off line gives you the line to add:

```toml
[tool.rustest]
ignore_plugins = ["html", "randomly"]
```

- Names are the plugin's entry-point names, as the hand-off line prints them (`html` for
  pytest-html). pytest still loads the plugin; only rustest runs without it.
- A plugin rustest sees in use still hands off: a test using one of its marks or fixtures, or
  a flag or ini key that switches it on.
- `-p no:NAME`, or `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`, keeps a plugin out of pytest as well.
- `-p NAME` loads a plugin, so it hands off.
- `--no-pytest-fallback` turns the hand-off off.

### Conftest hooks

rustest runs the hooks most conftests define: `pytest_addoption`, `pytest_configure`,
`pytest_sessionstart`, `pytest_collection_modifyitems`, `pytest_generate_tests`, the per-test
`pytest_runtest_*` hooks and `pytest_fixture_setup`, and the session-end hooks. Any other hook
(`pytest_runtest_protocol`, `pytest_collect_file`, ...) hands the session to pytest; the details
are in [pytest compatibility](pytest-compat.md#not-supported).

With `--no-pytest-fallback`, such a hook is not run and one `NOTE:` line on stderr names it.
Here a conftest defines `pytest_collect_file`; the test still passes:

{{< termshow file="pytest-plugins-unrun-hook" autoplay="false" loop="false" >}}

The note changes nothing else: exit code, stdout, `--report-json` and `--llm` are as they would
be without it. `--collect-only` on a tree collected entirely statically loads no conftest, so it
prints no note.

## `pytest_plugins` fixture modules

A `pytest_plugins` declaration in a `conftest.py` or test module is not a plugin: rustest imports
the named modules and registers their fixtures for the whole run.

<!--rustest.mark.skip-->
```python
# conftest.py
pytest_plugins = ["fixtures.database", "fixtures.api"]
```

pytest accepts this only in the rootdir `conftest.py` and errors anywhere below it; rustest
accepts it in any conftest. If both runners must pass, keep it in the rootdir conftest. See
[where rustest is more permissive](pytest-compat.md#where-rustest-is-more-permissive-than-pytest)
and [loading fixtures from external modules](fixtures.md#loading-fixtures-from-external-modules).

## Notes per plugin

### pytest-cov

`--cov-branch`, or `branch = True` in your coverage config, hands the session to pytest. To
measure branches on rustest, run it under coverage.py:

```bash
coverage run --branch --source=myproject -m rustest tests/
coverage html
```

### pytest-xdist

```bash
rustest tests/          # 4 workers by default, capped by CPU count
rustest -n 8 tests/
rustest -n 1 tests/     # sequential
```

- `-n` takes a number, or `auto` / `logical` for one worker per CPU. There is no `--dist` choice and no `xdist_group` equivalent.
- Distribution is by file. A large file can be split across workers
  ([details](pytest-compat.md#a-long-test-file-can-be-split-across-workers)).
- Session- and package-scoped fixtures are built once per worker process, as under xdist.

::: {.callout-warning title="Shared external state"}
Workers are separate processes. A suite that shares a database, a port or a filesystem path
across tests needs `-n 1`, as it would need `--dist=loadfile` or a lock under xdist.
:::

### pytest-asyncio

rustest's default `asyncio_mode` is `auto` (pytest-asyncio's is `strict`), so the marker is
optional:

```python
import asyncio

async def test_no_marker_needed():
    await asyncio.sleep(0)
```

- No `event_loop` fixture (pytest-asyncio 1.0 removed it too); override `event_loop_policy`.
- `asyncio_debug` is not read; loops run with debug mode off.
- Tests sharing a loop scope run one at a time, as under pytest-asyncio.
- A session-scoped loop lives once per worker process.
- rustest adds `@mark.asyncio(timeout=...)` (`from rustest import mark`). See [Async testing](async-testing.md).

### pytest-mock

Existing `mocker` tests run unchanged. Patches are undone in reverse order after each test:

```python
class Service:
    def fetch(self):
        return "real"

def test_mocker_patches(mocker):
    mocker.patch.object(Service, "fetch", return_value="mocked")
    assert Service().fetch() == "mocked"

def test_patch_is_undone_afterwards():
    assert Service().fetch() == "real"
```

Not ported: `mocker.patch.context_manager`; `class_mocker`, `module_mocker`, `package_mocker`
and `session_mocker`; the `mock_use_standalone_module` ini (it is always `unittest.mock`); and
pytest-mock's `assert_called_with` failure-message introspection.

### pytest-timeout

With it installed, the `timeout` mark bounds a test as the plugin does. `session_timeout`,
`timeout_func_only` and `--timeout` hand the session to pytest. Without the plugin,
`@mark.timeout(5)` is an unregistered mark that bounds nothing, as under pytest; async tests can
use `@mark.asyncio(timeout=...)`.

### pytest-rerunfailures

A `--reruns` flag, rerun ini key or `flaky` mark hands the session to pytest. Without the plugin,
`--lf` reruns only what failed:

```bash
rustest tests/ || rustest --lf tests/
```

### pytest-benchmark

A test that uses the `benchmark` fixture or mark hands the session to pytest, tuning flags
included. Without the plugin, time the call with `timeit`; it gives no statistical analysis.

### pytest-django and other framework plugins

rustest has no Django, Flask or FastAPI integration; an installed pytest-django hands every
session to pytest. Frameworks' own test clients work inside ordinary fixtures.

### pytest-html and JUnit XML

Not implemented. pytest-html installed, or `--junitxml`, hands the session to pytest.
`record_property` works; `record_testsuite_property` and `record_xml_attribute` do not.

### Async frameworks other than asyncio

pytest-trio, pytest-tornasync and pytest-twisted are not supported (anyio's trio backend is; see
above). In `asyncio_mode = "strict"`, an unmarked `async def` test fails with pytest's own
message, which names these plugins; that is pytest's wording, not a claim that they work here.

### IDEs and tools

Node ids are byte-identical to pytest's, so a tool that shells out to a test command and parses
ids works unchanged. A tool that imports pytest as a library and hooks its internals has nothing
to hook.
