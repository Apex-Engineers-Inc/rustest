# pytest compatibility

**pytest compatibility is not a mode. It is what rustest is.**

`rustest tests/` runs your existing pytest suite. `import pytest` inside a test module
resolves to rustest's own implementation, always. There is no flag to turn it on, because
there is no configuration in which it is off. The boundary is pytest's plugin and hook
system: rustest runs the conftest hooks most suites define itself, and a session that needs
the rest, or a plugin rustest does not run, is
[handed to pytest whole](#when-rustest-hands-a-session-to-pytest); see also
[plugins](pytest-plugins.md).

```bash
# no installation needed
uvx "rustest==1.0.0rc1" tests/

# or install first
pip install "rustest==1.0.0rc1"
rustest tests/
```

::: {.callout-warning title="`--pytest-compat` was removed"}
It used to opt into a *compatibility mode*. The rewrite made that mode the default
and the only behaviour, so the flag could only have been a no-op or a lie.
Passing it now exits **4** with a pointer to `CHANGELOG.md`, and so does `--v1`. See
[The legacy engine](#the-legacy-engine) below.
:::

There is one engine, so everything on this page describes it.

## What this page is for

Compatibility is a claim, and a claim needs evidence. rustest's is a
[conformance corpus](https://github.com/Apex-Engineers-Inc/rustest/tree/main/conformance):
every case in it is run through **real pytest** and through rustest, and the collected node
IDs, the per-outcome tallies and the process exit code are diffed. Every known divergence
is written down in a ledger with its mechanism. This page is the human-readable summary of
the same territory: what works, what does not yet, and what the gap costs you.

## Supported

### Decorators

- `@pytest.fixture`, with `function`, `class`, `module`, `package` and `session` scopes
- `@pytest.fixture(params=[...])`, fixture parametrization, with `request.param`
- `@pytest.mark.parametrize()`, including stacked and `pytest.param(..., id=...)`
- `@pytest.mark.skip()` / `@pytest.mark.skipif()`, called **and bare**
- `@pytest.mark.xfail()`, including `strict=`, `raises=` and `run=False`
- `@pytest.mark.usefixtures()`
- `@pytest.mark.asyncio`, for async tests, with no plugin needed
- Custom marks, including module-level `pytestmark` and class-level marks
- `unittest.TestCase` classes, with `setUp`/`tearDown`/`setUpClass` and `unittest`'s own
  skip decorators

### Functions

`pytest.raises()`, `pytest.skip()`, `pytest.xfail()`, `pytest.fail()`, `pytest.approx()`,
`pytest.warns()`, `pytest.deprecated_call()`, `pytest.param()`, `pytest.importorskip()`.

### Built-in fixtures

The engine provides **`tmp_path`, `tmp_path_factory`, `tmpdir`, `tmpdir_factory`,
`monkeypatch`, `capsys`, `capfd`, `caplog`, `cache`, `mocker`, `pytestconfig`, `recwarn`,
`record_property`, `doctest_namespace`** and `request`. The fixture objects are the classes
rustest exports, so `type(request) is rustest.FixtureRequest` and
`isinstance(cache, rustest.Cache)` hold.

`capfd` captures at the **file-descriptor** level, as pytest's does, so a `subprocess`, a C
extension or a bare `os.write(1, ...)` is captured and not just a `print()`. As under
pytest, `capsys` and `capfd` cannot both be requested by one test (`cannot use capfd and
capsys at the same time`).

`caplog` installs its handler on the root logger and, like pytest's, **changes no level**:
the root logger keeps its default `WARNING`, so `logging.info(...)` is not captured until
you call `caplog.set_level(logging.INFO)`. A logger with `propagate = False` is not captured
either, and it is not captured under pytest.

`cache` is pytest's `config.cache` API over `.rustest_cache`, sharing the store `--lf`
writes: `cache.get("cache/lastfailed", {})` answers with the last run's failures.

The remaining pytest built-ins are **not implemented yet**, and requesting one is a loud
error that names it rather than pytest's generic `fixture 'x' not found`. "Not found" would
send you hunting for a missing `@fixture` that was never yours to write:

```text
FixtureLookupError: fixture 'capsysbinary' is not supported by the rustest worker yet
(supported builtins: tmp_path_factory, tmp_path, tmpdir_factory, tmpdir, monkeypatch,
capsys, capfd, caplog, cache, mocker, pytestconfig, recwarn, record_property,
doctest_namespace)
```

The full not-yet list: `capfdbinary`, `capsysbinary`, `capteesys`,
`pytester`, `record_testsuite_property`, `record_xml_attribute`, `testdir`. Each needs a distinct piece of machinery rather than a variation on one that
already exists. The `*binary` capture pair and `capteesys` need a bytes-flavoured capture
class, and `capteesys` a tee besides; `record_testsuite_property` and
`record_xml_attribute` write JUnit XML and there is no XML report (`record_property` only
appends to the test's `user_properties`, which rustest has); `pytester` and `testdir` are
pytest's own in-process harness, so a test file that uses `pytester` runs under pytest (see
[Test files that use `pytester`](#test-files-that-use-pytester)). `doctest_namespace` is an
empty session dict, as in pytest: rustest runs no doctests.

### The `request` object

`request.param`, `request.scope`, `request.fixturename`, `request.node`,
`request.addfinalizer()`, `request.getfixturevalue()`, `request.applymarker()`,
`request.instance`, `request.cls`, `request.function`, `request.module`, `request.path`,
`request.keywords`, `request.config`.

```python
import pytest


@pytest.fixture(params=[1, 2, 3])
def number(request):
    return request.param


@pytest.fixture
def conditional_setup(request):
    if request.node.get_closest_marker("slow"):
        pytest.skip("skipping slow test")
    return request.node.name
```

`request.node` is a **façade** over the execution plan rather than a collection-tree node,
because the engine replaced pytest's tree with a flat manifest. It carries the attributes real conftests
read: `name`, `nodeid`, `originalname`, `path`, `fspath`, `cls`, `module`, `function`,
`instance`, `keywords`, `own_markers`, `config`, and the methods `iter_markers()`,
`get_closest_marker()` and `add_marker()`.

**What is missing is missing on purpose.** There is no `node.session`, no `node.parent` and
no `node.listchain()`, and `request.session` does not exist either. Each would need the
tree. Accessing one raises `AttributeError`, which is the deliberate choice over the
alternative: a stub that answers plausibly turns a missing feature into a silent wrong
answer inside a fixture that decides which database to connect to. An `AttributeError`
naming the attribute is a worse morning and a better outcome.

`request.config` exists but is a **subset**, and it is loud past its edge. It answers
`rootpath`, `rootdir`, `inipath` (always `None`, because the worker is not told which
config file was found), `invocation_params.dir`, `cache`, `option`, `workerinput` (in a
pool of two or more), `getini` and `getoption`. `pytestconfig` and `node.config` return the
same object.

`getini` answers for the ini keys a conftest's `pytest_addoption` declared with
`parser.addini`, and for the six values the run carries to the worker: `python_files`,
`python_classes`, `python_functions`, `asyncio_mode`, `asyncio_default_fixture_loop_scope`
and `asyncio_default_test_loop_scope`. Any other name raises, and the two refusals are
worded apart. A real pytest ini this engine does not carry says so; an unrecognised name
gets pytest's `unknown configuration value`.

`getoption` answers for the options a conftest's `pytest_addoption` declared, with the value
the command line gave (`rustest --db-url x tests/` and `request.config.getoption("--db-url")`
work as under pytest). For any other name, rustest's and pytest's own flags included, it
returns the default you pass, and without one raises `no option named 'x'`: those flags do
not travel to the worker, and a fabricated answer would let a suite report on a mode it never
ran in.

### Configuration files

rustest finds its configuration where pytest does, in pytest's order: `pytest.ini`,
`.pytest.ini`, `pyproject.toml` (`[tool.pytest.ini_options]`), `tox.ini`, `setup.cfg`. With
pytest 9 or later installed it also reads pytest 9's native TOML config: `pytest.toml` and
`.pytest.toml` (their `[pytest]` table), searched first in each directory, and a `[tool.pytest]`
table of typed values in `pyproject.toml`; a section-less `.pytest.ini` then counts as
configuration, as `pytest.ini` always does. Both `pyproject.toml` tables at once, the
`ini_options` one non-empty, is the same usage error as under pytest 9 (exit 4). A value of the
wrong type there (a string where pytest 9 wants a list or a bool) is pytest's to report, so that
session goes to pytest; so does one whose conftest reads its own `addini` key from a native TOML
config. With pytest 8 those files and that table are not configuration, as for pytest 8.

## Not supported

**pytest plugins.** By design. See the
[Plugin Compatibility Guide](pytest-plugins.md) for alternatives to the popular ones.

**`_pytest` internals, mostly.** The import surface exists so that a module which *imports*
them still loads: `_pytest.monkeypatch`, `_pytest.config`, `_pytest.outcomes`,
`_pytest.nodes`, `_pytest.mark`, `_pytest.mark.structures`, `_pytest.assertion`,
`_pytest.assertion.rewrite` and `_pytest.main`. Some of those are genuine **aliases** to
rustest's own implementations, which is what makes `from _pytest.outcomes import Skipped`
catch the exception `pytest.skip()` actually raises. Others satisfy the import and do
nothing. Anything not on that list, `_pytest.fixtures` among them, does not resolve at all.

**The hook system, in rustest itself.** A conftest's hooks run **natively** when they are
ones rustest's hook runtime models: `pytest_addoption`, `pytest_configure`,
`pytest_sessionstart` and `pytest_collection_modifyitems` (including `trylast`/`tryfirst`
ordering around `-k` and `-m`, `item.add_marker`, reordering, and
`config.hook.pytest_deselected`). `config.getoption`, `config.getini`, `config.option` and
attributes a `pytest_configure` sets on `config` answer from what those hooks declared, and
`config.inicfg` and `config.stash` are there too.

`pytest_generate_tests` runs natively as well, in a conftest, in a test module and on a test
class, with a `metafunc` that answers `fixturenames`, `function`, `cls`, `module`, `config`,
`definition` and `parametrize`; the ids come out in pytest's order.
`metafunc.parametrize(scope=...)` with a scope wider than the function hands the session to
pytest.

The per-test hooks run natively as well, in every worker as each pytest-xdist worker runs
them: `pytest_runtest_setup`, `pytest_runtest_call`, `pytest_runtest_teardown`,
`pytest_runtest_makereport`, `pytest_runtest_logreport`, `pytest_runtest_logstart`,
`pytest_runtest_logfinish` and `pytest_fixture_setup`. pytest's own implementations hold their
places in each chain, so `tryfirst`, `trylast`, `wrapper=True` and `hookwrapper=True` order
exactly as under pytest; a conftest's hooks reach only the tests under its directory;
`item.config` inside a hook is the hook's `config`; and `config.pluginmanager.register(obj)`
adds an object's hooks. A report is a real `pytest.TestReport` that a plugin may keep. Its
captured-output sections, the text of a failure's `longrepr` (its `reprcrash` is there) and
writing `report.outcome` or `report.longrepr` are not modelled, and neither is `request.node`
for a fixture wider than function scope, nor a class- or module-scoped teardown failure seen
from `makereport`/`logreport` (rustest tears those scopes down at the next test).

The session's end runs natively too, as pytest's `wrap_session` runs it:
`pytest_sessionfinish` (with the session's `exitstatus`, `testsfailed`, `testscollected` and,
under `-x` / `--maxfail`, `shouldfail`; setting `session.exitstatus` changes the exit code, as
it does under pytest), then `pytest_terminal_summary` for the exit statuses pytest prints a
summary for (its `terminalreporter` answers `section`, `write_line`, `write_sep` and `line`,
and what it writes is printed where pytest prints it, after the failures and before the short
test summary), then `pytest_unconfigure`, which runs even when an earlier hook raised. A hook
that raises ends the run with its traceback and exit 1; a `pytest.exit()` in one prints
`Exit: ...` and exits with its return code. A test that calls `pytest.exit()` still ends the
session, and `returncode=N` is the exit code. Who runs these hooks depends on the pool:

- **One worker** (`-n 1`, or a single test file): that worker is the session, exactly as
  pytest's one process is.
- **Two or more workers, as pytest-xdist runs them** (`-n N`, or pytest-xdist installed): each
  worker runs the session's end for its own tests, as each xdist worker does, and one extra
  process, the session's *controller*, boots with the pool, before any test runs. It loads the
  initial conftests, runs `pytest_configure` and `pytest_sessionstart` as xdist's controller
  does (no `config.workerinput`; with xdist installed `config.option.tx` is `["popen"] * N`),
  receives `pytest_runtest_logstart`, `pytest_runtest_logreport` (with `worker_id` and
  `testrun_uid`) and `pytest_runtest_logfinish` for every test, and ends the session once with
  the session's own facts -- under `-x`, as xdist's controller does, interrupted (exit 2). A
  plugin registered only where there is no `workerinput` -- the usual "once, on the
  controller" guard -- runs there. The controller is started when one of those hooks is on a
  conftest or a registered object, or a hook checked `config.workerinput`. If its
  `pytest_configure` or `pytest_sessionstart` changes `os.environ` -- which xdist's workers
  would inherit, and rustest's, already running, cannot -- the session goes to pytest.
  With pytest-xdist installed and no `-n`, rustest uses this model even though plain `pytest`
  would run the session in one process.
- **Two or more workers by default, pytest-xdist not installed, and a session-end hook or a
  `config.workerinput` check exists**: the project has only ever run these in pytest's one
  process. rustest runs the session on **one worker** and says so in one line on stderr; when
  the initial conftests show it, that worker boots alone and is configured once. Installing
  pytest-xdist, or passing `-n N` (which asks for the xdist model), removes it. The per-test
  report hooks alone (`pytest_runtest_logreport` and the like) keep the pool.

A `user_properties` value the controller would receive as something else (anything JSON
cannot carry exactly), `report.node` or `report.item_index` on the controller, anything else
the session's end does not model, and -- because rustest's collection does not end a session
-- `--collect-only` or a run with nothing to collect (or a `-k` usage error) where a
session-end hook exists, hand the session to pytest, like any other gap.

Everything else (`pytest_runtest_protocol`, `pytest_collect_file`, a
`pytest_runtest_teardown` that reads `nextitem` or runs `trylast`, ...), and any use of
`config`, `item`, `report` or
`session` that the runtime does not provide, is handed to pytest whole, see
[When rustest hands a session to pytest](#when-rustest-hands-a-session-to-pytest). The hand-off
also happens when a hook swallows the runtime's refusal in an `except Exception`: the refusal
is recorded first. With `--no-pytest-fallback` the supported hooks still run natively, the
others are not run, and one `NOTE:` line on stderr names each one.

rustest runs `pytest_configure` and `pytest_sessionstart` once per worker process, as
pytest-xdist does: the first worker runs them before any other starts, and a session that has
to go to pytest goes then. When a hook touches something the runtime does not provide while
a test runs, the session goes to pytest then: rustest stops, prints one line saying the
results so far are discarded and why, and runs the whole session under pytest. A hook whose
side effect only works once (creating a directory, say)
therefore fails in the second worker, and the session ends with pytest's configure error
(exit 3) rather than being handed to pytest to run the hook yet again; `-n 1` runs it once.
When a `pytest_collection_modifyitems` hook runs with more than one worker, every worker first
imports every test module the session collected, as each pytest-xdist worker does.

**Warning diagnostics.** `recwarn` and `pytest.warns()` record warnings in-process and both
work. What is missing is the reporting channel that surfaces pytest's own diagnostics: the
`PytestCollectionWarning` for a class with `__init__`, the "usefixtures() without arguments
has no effect" note. The *behaviour* in each case matches pytest; only the message is
missing.

## When rustest hands a session to pytest

Some things only pytest can do correctly. A hook such as `pytest_runtest_setup`
in one directory's `conftest.py` runs for the items of *every* directory, so running part of a
session under rustest and part under pytest would be wrong, not just awkward. Instead the
session is **whole-run, one runner or the other**: when rustest finds something it cannot
honour, it runs `python -m pytest` with your own arguments, streams pytest's output
unmodified, and returns pytest's exit code. This is on by default. `--no-pytest-fallback`
turns it off.

### What hands a session over

| What rustest finds | Why |
|---|---|
| A `conftest.py`, or a module a `pytest_plugins` assignment names, defines a `pytest_*` hook that is neither one rustest runs natively (see [the hook system](#not-supported)) nor one of the three terminal-text hooks below: `pytest_runtest_protocol`, `pytest_collect_file` and the rest | They change what runs, how it is reported, or the exit status |
| A native hook uses something the hook runtime does not provide (for example `config.pluginmanager.getplugin`, `report.sections`, or `metafunc.parametrize(scope="module")`) | The runtime cannot answer it the way pytest would, so the session goes to pytest rather than guess. Found while a test runs, the results so far are discarded |
| A conftest, or a module it names, raises when rustest's worker imports it (`rustest could not import tests/conftest.py: ...`) | Conftests that import `_pytest` internals rustest does not provide are exactly the hook-writing ones |
| `-p NAME` (not `-p no:NAME`) | Loads a pytest plugin |
| A pytest plugin is installed and auto-loads (`pytest11`) that rustest does not run. Allowed, because running without them changes no outcome: pytest-xdist, pytest-cov, pytest-asyncio, pytest-mock, pytest-icdiff, pytest-rich, pytest-codeblocks, and pytest-sugar and pytest-instafail, which only change terminal output; pytest-env, whose `env` ini lines or `[tool.pytest_env]` table rustest applies itself before any worker starts; the plugins that [only act when used](#plugins-that-only-act-when-used), until a test uses one; and hypothesis 6.140 to 6.170 and later releases whose plugin is unchanged, which rustest emulates (the function-scoped-fixture health check, the usage errors, the `hypothesis` mark, the fixture ban and the initialization-window warning; its `--hypothesis-*` options, a side-effect warning while conftests import, and an unpruned `.hypothesis` directory go to pytest) | The plugin may change outcomes. `-p no:NAME` or `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` opts out, as for pytest |
| `-o KEY=VALUE` arriving through `addopts` or `PYTEST_ADDOPTS` (rustest reads only the command line's `-o`) | pytest applies it |
| An argument neither rustest nor an initial conftest's `pytest_addoption` declares: `--doctest-modules`, `--timeout=5`, `--runxfail`, `-W error`, `-n auto`, a typo. Abbreviations count, as pytest's parser does not expand them either: `--report=html` is not `--report-json`, and `--work 4` is not `--workers 4`. A conftest's own option (`--runslow tests/`, `--db-url x`, `--pair 1 2`) runs natively, parsed by its declaration as pytest's second pass parses it; it goes to pytest when the declaration takes the words after it differently from how rustest's command line split them (an existing path taken as a value, a `nargs="+"` swallowing a path), when only a later conftest declares it, or when it does not parse | pytest may know it. A typo gets pytest's own usage error, exit 4 |
| `-o KEY=VALUE` for any key other than `addopts` and `cache_dir` | pytest accepts any ini key |
| `PYTEST_PLUGINS` is set, or `PYTEST_ADDOPTS` contains something rustest does not understand | pytest applies them; rustest does not |

Hooks that do **not** hand the session over, because they only change terminal text:
`pytest_report_header`, `pytest_report_collectionfinish` and `pytest_assertrepr_compare`.
They are still named in a `NOTE:` line on stderr and still not run.

A rustest flag with a bad value (`-n abc`, `--color=blue`) is rustest's own usage error, and
so are the removed `--pytest-compat` and `--v1`.

### What you see

One line on stderr before pytest starts. It names the reasons, says the run will be at
pytest's speed, and, only when it is true for those reasons, says that
`--no-pytest-fallback` would run the session with rustest anyway and what that would skip.
A reason that came from `addopts` or `PYTEST_ADDOPTS` names where it came from. After that the
output is pytest's own, live, and the exit code is pytest's.

{{< termshow file="fallback" autoplay="false" loop="false" >}}

That is a recorded run of a project whose `conftest.py` collects tests from YAML files
with `pytest_collect_file`. Only pytest runs a custom collector, so the session goes to
pytest (here with `-q`, so pytest prints its bare letters and summary), and all three tests,
the Python one and the two YAML ones, run there.

pytest's cache is pointed at `.rustest_cache` (`-o cache_dir=.rustest_cache`), the directory
rustest already writes, so `--lf` and `--ff` agree between the two runners. A project that
relocates its pytest cache will find `.rustest_cache` created in the rootdir instead.

### Options under a handed-over session

- `-k`, `-m`, `-x`, `--maxfail`, `--lf`, `--ff`, `-v`, `-q`, node ids and paths go to pytest
  as written, with pytest's own semantics. `--pattern`, `--marks`, `--no-capture` and
  `--color always|never` are respelled `-k`, `-m`, `-s` and `--color yes|no`.
- `-n` and `--workers` become `-n`, and work only if pytest-xdist is installed; otherwise they
  are dropped, the notice says so, and the run is serial. `-n 1` runs plain pytest rather than
  pytest-xdist with one worker, which starts slower for the same result.
- `--deselect`, `--ignore` and `--ignore-glob`, which rustest also runs natively, go to pytest
  as written.
- `--cov` goes through, so pytest-cov is needed.
- **A `.md` argument is refused** (exit 4): pytest cannot run rustest's documentation code
  blocks, and pytest-codeblocks numbers and skips them differently.
- If pytest is not installed the run exits 4 and says so. It never carries on silently.

### `--report-json`, `--llm` and `--collect-only`

All three work. A small plugin bundled with rustest is loaded into the pytest child and
records what pytest did; rustest then writes the report or prints the stream itself.

- `--report-json` writes a schema-version-2 report with one extra top-level key,
  `"pytest_fallback"`, listing the reasons, so a consumer can tell which runner produced it.
  The human output is pytest's, live.
- `--llm` / `--llm-full`: stdout is the JSONL stream and nothing else; pytest's own terminal
  output goes to stderr (run with `--tb=long`, whatever `--tb` you passed, so a failure's `msg`
  is a full traceback). The `meta` line carries the same `pytest_fallback` array as the report,
  and `tool` stays `rustest`.
- `--collect-only` prints the node ids pytest collected, in rustest's format (ids on stdout,
  the summary on stderr). `--llm` with `--collect-only` is refused, as it always is.

The report is built from pytest's side, and some fields cannot be filled as the engine fills
them:

- `teardown_errors`, `worker_stderr` and `session_exit` are absent (there are no workers, and
  pytest attributes a teardown failure to its own test).
- A failure's `message` is pytest's rendering of the traceback, so its wording differs from the
  engine's, and under `--report-json` it follows your own `--tb`. The `line` of a failure is
  pytest's own, recorded by the plugin.
- Each test has one reduced status. A teardown that raises leaves that status as it was and
  adds the test's `teardown_error` (the traceback), counted in `summary.error`, as pytest's own
  summary counts `1 passed, 1 error`; the engine's report carries the same field. A module that skips itself at import counts as one skip, as it does in
  the engine. An outcome other than passed, failed or skipped (pytest-rerunfailures' `rerun`) is
  ignored.
- Under pytest-xdist only the controller writes the report; each worker hands it its
  deselection count, so `deselected` is pytest's.
- `stopped_early` is true when pytest's should-fail or should-stop state was set, or it ended
  with exit status 2 (Ctrl-C, `pytest.exit`).

### What it costs

The session runs at **pytest's speed**, and rustest's collection is thrown away first (about
a second of pool start and imports). A test module's import-time code runs twice, once in
rustest's workers and once in pytest. When pytest-xdist is installed and nothing chose a
worker count (no `-n`, `--dist` or `--tx` on the command line, in `addopts` or
`PYTEST_ADDOPTS`, no `--pdb`, xdist not blocked), pytest is given rustest's own `-n`, so a
handed-off suite keeps the parallelism rustest would have used, with `PYTHONHASHSEED` pinned
(when you have not set it) so every xdist worker collects the same parametrize ids. The speed
figures on this site were measured with `--no-pytest-fallback`.

When rustest found the reason only after it had started (collecting, or running part of the
session), it remembers that reason in the cache directory, and the next identical invocation
goes straight to pytest without collecting first. "Identical" means the same arguments, the
same rustest and Python versions, and every `.py` and config file under the rootdir
unchanged; edit any of them and rustest finds out again.

### Plugins that only act when used

Some installed plugins change nothing until a test uses them, so rustest runs the session
itself while nothing does:

| Plugin | Used when a selected test has | Switched on for the whole session by |
|---|---|---|
| anyio | the `free_*_port*` fixtures | `anyio_mode = auto`, `--anyio-mode` |
| pytest-timeout | — | the `session_timeout` or `timeout_func_only` ini key, its flags (`--timeout`) |
| syrupy | the `snapshot` fixture, the `syrupy_snapshot` mark | its `--snapshot-*` flags |
| pytest-textual-snapshot | the `snap_compare` fixture | `--snapshot-report` |
| platformdirs, hydra, Faker | their fixtures (`platformdirs_isolated`, `hydra_*`, `faker`) | — |
| typeguard | — | any `typeguard-*` ini key, its flags |
| pytest-rerunfailures | the `flaky` mark | the `reruns`, `only_rerun` or `rerun_except` ini key, its flags |
| pytest-benchmark | the `benchmark` mark or fixture | its flags (tuning flags such as `--benchmark-sort` are dropped) |
| pytest-repeat | the `repeat` mark | `--count` |
| pytest-order | the `order` mark | its flags |
| pytest-socket | the `disable_socket`, `enable_socket` and `allow_hosts` marks, the `socket_disabled` / `socket_enabled` fixtures | its flags |
| time-machine | the `time_machine` mark or fixture | — |
| pytest-run-parallel | the `parallel_threads`, `force_parallel_threads` and `iterations` marks, its fixtures | its flags |

"Uses a fixture" means the name is in the test's fixture closure and nothing else defines it,
or a definition that requests it in turn (`def faker(faker)`). A
`request.getfixturevalue("faker")` with a literal name counts too; a computed name fails at
run time with a message naming the plugin. A test counts only once selected. A mark of one of
these plugins added by a `pytest_collection_modifyitems` hook hands the session off.

Two of them are partly run by rustest itself:

- **anyio.** An `async def` test marked `anyio` runs natively: it gets the `anyio_backend`
  fixture as under pytest (ids such as `test_x[asyncio]` and `test_x[trio]`), and the test
  and its async fixtures run on anyio's own test runner for that backend, trio included.
  `anyio_mode = auto` and the `free_tcp_port` family of fixtures still hand off.
- **pytest-timeout.** The `timeout` mark, the `timeout` and `timeout_method` ini keys and
  `PYTEST_TIMEOUT` bound a test as the plugin does: where `SIGALRM` exists the test fails
  with the plugin's message; with `method="thread"`, or on Windows, the worker process ends
  and the run reports it. Without pytest-timeout installed the mark bounds nothing, as under
  pytest.

### Test files that use `pytester`

A test module whose `pytest_plugins` names `pytester` runs under pytest, and only that file: one
pytest process runs those files (with the session's rootdir, ini file, cache directory and your
own options, `-k` and `-m` included), and rustest runs the rest itself and reports both as one
run, in collection order: the progress lines, the warnings summary, the counts and the report
all include the handed tests. A line on stderr names the files. An interrupt in a handed test
(`KeyboardInterrupt`, `pytest.exit`) ends the session there, as pytest's does: nothing native
runs after it. Under the xdist model (pytest-xdist installed, or `-n`) that pytest process
starts while rustest starts its workers and collects the rest; otherwise it starts once
collection is done. When it started early and collection then shows the session must go to
pytest whole, it is stopped with everything it started, and a stderr line says so (its tests run
again in the whole session); one also appears when collection found the pytester files to be
other than the ones it started with, and when other collection errors end the session. Ctrl-C
stops it with the rest of the run. If rustest itself is killed, the pytest process notices and
ends with everything it started.

Under the xdist model (pytest-xdist installed, or `-n`) with a pool of two or more workers,
the handed pytest is one more xdist worker, in one process: it has `config.workerinput` (set
before any conftest loads) and the next worker id, its reports reach the controller with the
pool's, and its own terminal output is not shown, as an xdist worker's is not -- so a session
with pytester files looks like `pytest -n N+1` to its controller hooks, and `-s` does not send
it to pytest whole (rustest's own workers still show their output under `-s`; the handed one's
is not shown). A conftest that reads a `workerinput` key a real xdist worker could have and this
one lacks, by indexing or `get`, sends the session to pytest; an `in` test or iteration is not
noticed.

The whole session goes to pytest instead when something ties those files to the rest: another
collection error, a node id that points inside such a file, a test elsewhere that asks for a
`pytester` fixture (the plugin is the whole session's once a module names it), a
`pytest_collection_modifyitems` from a conftest or a `pytest_plugins` module that changed the
selection, the order or the marks of either part (it would run again over the handed files
alone; pytest's own reordering and an installed plugin's do not count), such a hook together
with `-k` or `-m`, `-x` / `--maxfail` (which failure stops the session would change), an
interrupt or `pytest.exit()` in a handed test when there is a controller (xdist's controller
ends that session itself, with its summary hooks), `--lf` / `--ff`, `--cov` or a coverage
environment, and -- outside the xdist model, with a pool of one, or when the hook comes from a
conftest below the initial ones -- a session-end or report hook a conftest registers (it would
run, and write, twice) or `-s`. A conftest that names `pytester` is the whole session's too. Not
noticed: a hook whose decision depends on the whole list yet leaves both parts unchanged.
Without a controller, `pytest.exit()` in a handed test ends the session there, with its
`returncode`, and no native test runs.

### `-p no:cacheprovider` and `cache_dir`

`-p no:cacheprovider` turns rustest's cache off as it turns pytest's off: nothing is written
(no last-failed store, no manifest store, no compiled assertion rewrites), the `cache` fixture
and `config.cache` do not exist, and `--lf`/`--ff` hand the session to pytest, which rejects
them. `PYTHONDONTWRITEBYTECODE` also stops rustest writing compiled rewrites. The `cache_dir`
ini key (or `-o cache_dir=PATH`) is where rustest keeps its cache, as pytest does; without
it, `.rustest_cache`.

### Parallel workers look like pytest-xdist's

With two or more workers, each one has what a pytest-xdist worker has: `PYTEST_XDIST_WORKER`
(`gw0`, `gw1`, ...), `PYTEST_XDIST_WORKER_COUNT` and `PYTEST_XDIST_TESTRUNUID` in its
environment before anything of the project is imported, `config.workerinput` with
`workerid`, `workercount` and `testrunuid`, and (with xdist installed) the `worker_id` and
`testrun_uid` fixtures. With one worker it is serial pytest: `worker_id` is `"master"` and none
of the rest exists. Suites that give each xdist worker its own database or port work unchanged.

### A long test file can be split across workers

Under `-n`, a test file's tests can run in more than one worker, as they can under `pytest
-n`. The grouping differs: rustest cuts them into contiguous slices, in collection order,
fixed before any test runs, and each slice runs on its own worker as its own module
instance, so a module- or class-scoped fixture sets up once per slice. rustest splits a file
when the previous run's recorded call times say that file alone costs more than its share of
the pool (`total / workers`), and then into at most one slice per worker, each carrying at
least half a second of recorded tests, cut at a class boundary where one is close. A first
run has no record (nor does a CI job without a cached `.rustest_cache`), so there a file that
is more than one worker's share of the suite by size is split evenly by test count instead.
Whole files remain the rule without `-n` (pytest-xdist installed or not), when node ids,
`--lf` or `--ff` narrow the run, on a `--watch` rerun, and for a file whose name another test
file shares. `--llm` prints one `split` line per
split file, and `RUSTEST_SCHEDULE_TRACE=1` prints the same on stderr. A test that only
passes after another test in the same file has run in the same process can fail when its
slice moves, as it can under `pytest -n`.

### What is still not detected

These can still make rustest and pytest disagree without a notice, because rustest does not
yet look for them:

- **Ini keys rustest does not honour that belong to no plugin rustest knows of**: rustest
  reads the keys of the plugins it allows (`timeout`, `anyio_mode`, `reruns`, `env`,
  `typeguard-*`); a key of a
  plugin it does not know is only seen through that plugin's entry point, which hands off.
- **A `conftest.py` in a directory with no test files**: rustest only follows the conftests above
  directories that hold tests, so its session-wide hooks are not seen. (pytest registers it
  while walking the tree.)

## Known gaps, with their cost

These are the divergences the conformance corpus has found and pinned. Each is a real case
in the corpus, so none of them can regress unnoticed or be quietly forgotten.

| gap | what happens | cost |
| --- | --- | --- |
| **Selecting a class that contains no tests** | `rustest test_m.py::TestEmpty` exits 4 (`ERROR: not found`), where pytest exits 5 (no tests collected). | Loud, and never runs the wrong tests; only the exit code differs. |
| **`pytest.exit()` at import time** | A `pytest.exit()` while a test module imports ends the run at exit 3 rather than pytest's 2. Called from a test, a fixture or a hook it matches pytest, `returncode=N` included. | Only the exit code differs. Corpus case `marks/pytest-exit`. |
| **Session fixtures across workers** | A `session`-scoped fixture is built once per **worker** process, and a worker is handed a subset of the files. At `-n 1` that is pytest's behaviour exactly; across a pool it is pytest-xdist's. | Cross-file shared state works within a worker, not across the pool. Corpus case `fixtures/session-scope`. |
| **No item reordering** | pytest groups tests that share a higher-scoped parametrized fixture; rustest keeps source order. | A module-scoped `params=["a", "b"]` fixture costs 2 setups under pytest and 4 here. Corpus case `fixtures/module-param-reorder`. |
| **`package` scope** | Cached for the worker's lifetime; not torn down at the package boundary. | Late teardown. |
| **Async concurrency** | Async tests in the same loop scope run sequentially, as they do under pytest-asyncio, which drives each coroutine through a non-re-entrant `asyncio.Runner.run`. | No wall-clock overlap, and none under pytest either. Listed so it is not mistaken for a divergence; `loop_scope` itself is implemented. Overlap is available as an opt-in that is *not* pytest's behaviour: see "Overlapping tests" in [Async testing](async-testing.md). |
| **Markdown code blocks** | Off by default; `--codeblocks`, or `[tool.rustest] codeblocks = true`, turns it on. With it off, a `.md` argument is a usage error and rustest's answer matches pytest's **exactly**, so this is no longer a divergence. With it on, rustest collects python fences out of a `.md` file **named as an argument**; a *directory* walk still collects none. | `rustest user_guide/` runs nothing either way, so name the files once enabled: `rustest user_guide/*.md --codeblocks`. pytest has no equivalent without a plugin, which is why the walk does not, even with the tier on. |
| **Reporting-only flags** | Accepted and ignored, with a note on stderr naming each one. | See the table below. |
| **`capsys` is stream-level** | `sys.stdout`/`sys.stderr` are redirected, not the file descriptors, exactly as pytest's `capsys` is. | Use `capfd` for a subprocess or a C extension; it redirects the descriptors and does catch them (probed both ways). |
| **pytest 9's `strict_config` and `strict_parametrization_ids`** | Set directly or through `strict = true`, they are not implemented: a config warning stays a warning, and duplicate parametrize ids are made unique, where pytest 9 errors on both. pytest's "Unknown config option" warning is not printed either. | A project whose pytest 9 run is clean under them is unaffected. |
| **`--runxfail`** | Not implemented natively: it hands the session to pytest. | The run is at pytest's speed. |
| **Warnings** | The `filterwarnings` ini and `@pytest.mark.filterwarnings` are applied as pytest applies them, around collection and around each test, so `filterwarnings = error` fails the same tests. Unraisable exceptions (a `__del__` that raises, an unclosed file) and exceptions in threads become `PytestUnraisableExceptionWarning` / `PytestUnhandledThreadExceptionWarning`, and an unregistered mark is `PytestUnknownMarkWarning`, as in pytest. Warnings that are not errors are listed in a warnings summary and counted in the summary line. `-W` on the command line, and `-p no:warnings`, hand the session to pytest. | Four counts differ: `--collect-only` lists no warnings; a warning raised while a skipped directory's `conftest.py` is imported under `--lf` is applied but not counted; with `-n` above 1 a warning raised while a conftest or a library is imported is counted once per worker, and a `once` filter means once per worker; a mark used inside a `conftest.py` is never checked against the registry (pytest checks the ones imported after `pytest_configure`). |
| **Unknown `pytest.*` attributes** | `pytest.Item`, `pytest.Collector` and any other public name this shim does not define return an inert generated stub class rather than raising `AttributeError`. The catch-all exists so a module that *imports* a pytest internal still loads — the `pytest_asyncio` shim depends on it. | An `isinstance()` or `issubclass()` check against one of these is silently false rather than loudly wrong. This is the one place the shim answers plausibly instead of refusing; `request.node`'s missing attributes go the other way, and deliberately. Not yet a conformance corpus case. |

### Reporting flags rustest accepts and ignores

These change how pytest *reports*, not what it runs, and they live in a project's `addopts`
forever. rustest drops each one with a single line on stderr rather than refusing the run,
because erroring on a cosmetic flag would make an ordinary `addopts = "-ra --tb=short"`
unrunnable. Anything **not** on this list is still a usage error (exit 4), because a flag
that changes what runs must never be ignored quietly.

| Flag | Note |
| --- | --- |
| `-ra`, `-rfE`, any `-r<chars>` | rustest's summary is always the full one. |
| `--tb=...` | Tracebacks are rendered rustest's way. |
| `--durations=...`, `--durations-min=...` | No timing table. Per-test durations are in `--report-json`. |
| `--strict-config` | Unknown ini keys are never an error here. |
| `--import-mode=...` | Import mode is not configurable. |
| `--showlocals` / `-l`, `--full-trace` | Traceback detail is not configurable. |

`--color` takes pytest's `yes`/`no` as well as rustest's `always`/`never`, with pytest's
precedence. In a terminal rustest draws its own live display rather than pytest's lines;
piped, it writes pytest's progress section and colours it as pytest does, with the summary
line coloured as a whole in the run's main colour (pytest colours each count separately) and
failure sections plain. `--ascii` draws the terminal display with ASCII only. See
[CLI usage](cli.md#output-control).

`-p` is not on this list because it is not ignored: `-p NAME` hands the session to pytest,
and `-p no:NAME` is honoured, as it is by pytest.

The same stderr channel carries one more `NOTE:` line under `--no-pytest-fallback`, naming
each conftest `pytest_*` hook rustest does not run natively; see
[The hook system](#not-supported) above.

`--maxfail=N` **is** implemented. With more than one worker it stops dispatching at N
rather than mid-flight, so a parallel run can report a few more than N, which is the same
granularity `pytest-xdist` has.

Behaviours that used to be gaps are worth naming, because a suite written against the
older versions may still be working around them:

- **`PYTEST_ADDOPTS`** is read as `addopts` is. A value rustest does not understand (a CI's
  `--junitxml=...`, say) hands the session to pytest; a reporting flag from the table above
  is noted and ignored.
- **`pytest.exit(returncode=N)`** exits N.
- **`pythonpath` ini** is read, `type="paths"` and all, and applied to the worker's
  `sys.path` before anything is imported. A `src/` layout works with no editable install.
- **`indirect=`** is *pytest's* `indirect=`: the value is routed through a fixture of the
  same name as `request.param`. It was once a rustest-only feature that read the value as a
  fixture *name*. See the
  [parametrization guide](parametrization.md#indirect-parametrization) for the
  rewrite, including the one-liner that reproduces the old behaviour.

### Where rustest is more permissive than pytest

The gaps above all run one way: pytest does something rustest does not. This one runs the
other way, which makes it a migration hazard in the opposite direction. It is **not yet a
conformance corpus case**, unlike everything in the table above, so it is recorded here
rather than pinned.

**`pytest_plugins` below the rootdir.** rustest honours a `pytest_plugins` declaration in
any `conftest.py`. pytest only accepts it in the **rootdir** `conftest.py`, and refuses it
anywhere else:

```text
Defining 'pytest_plugins' in a non-top-level conftest is no longer supported:
It affects the entire test suite instead of just below the conftest as expected.
```

pytest's stated reason is the run-wide registration itself, which is the same behaviour
rustest implements deliberately: a declared module's fixtures are visible to the whole run,
not only below the conftest that named it.

The refusal is invocation-dependent, which is what makes it easy to ship. `pytest tests/`
loads that conftest as an initial one and passes; `pytest` or `pytest .` from the project
root is a collection error that stops the run. So a suite can pass locally and fail in CI
on an unchanged tree.

If a suite must run under both runners, keep the declaration in the rootdir `conftest.py`.
Moving it up costs nothing, because the fixtures were already registered run-wide.

## Migration

### Step 1: run it

```bash
rustest tests/
```

A failing run tells you exactly what is missing: unsupported fixtures are named, and
failures are reported in pytest's own `FAILURES` / `short test summary info` sections.

### Step 2: migrate imports (optional)

Nothing requires this. It buys better IDE completion and type checking, since `rustest`'s
exports are typed and `import pytest` inside a rustest run is a shim:

```python
# before
import pytest

# after
from rustest import approx, fixture, mark, parametrize, raises
```

### Step 3: keep both runners working (optional)

If your suite has to run under real pytest as well, during a migration or in a repo where
not everyone has switched, nothing on this page stops it. rustest's shim only exists inside
a rustest run; under pytest, `import pytest` is pytest.

## The legacy engine

**It is gone.** `--v1` used to run the previous engine, frozen, as somewhere for a suite the
current engine could not yet run to go. The rewrite deleted both halves of it, the Rust
discovery/execution core and the Python runtime around it, roughly 15 000 lines and six Rust
dependencies, rather than keep a second answer alive behind a flag that no gate measured.

Passing `--v1` exits **4** with a message naming the change. `rustest.run()`, which used to
be that engine's Python API, now drives the default engine and returns pytest's exit code
(see [the API overview](../reference/index.html)). If your suite ran under `--v1` and does not run
under the default, that is a bug worth filing: the conformance corpus and the sixteen-suite
real-world sweep exist to make it one.

## Performance

Correctness came first on purpose: a fast runner that reports a failing suite as green is
not a faster runner. The compatibility work above is what the speed numbers are allowed to
rest on.

Across sixteen real open-source pytest suites rustest runs **1.2x to 5.7x** faster, and
the ceiling in any given case is that suite's framework share, meaning the fraction of wall
clock that is not your own test bodies. Collection is where the gap is widest. The
per-suite table, the methodology and every caveat are in [Performance](performance.md).

## Troubleshooting

### `fixture 'X' is not supported by the rustest worker yet`

Exactly what it says: `X` is a pytest built-in that has not been ported. Check the
[not-yet list](#built-in-fixtures). For `capsysbinary`/`capfdbinary`, read `capsys`/`capfd`
and encode the result yourself.

### `ValueError: the ini value 'markers' is not available to a rustest worker`

`request.config.getini` answers only for the values the run carries to the worker; see
[the `request` object](#the-request-object). The wording is deliberately different from
pytest's `unknown configuration value`, which you get for a name that is not an ini at all.
This one is a real pytest option that this engine does not send, not a typo.

### `ModuleNotFoundError: No module named 'mypackage'` in a `src/` layout

Set the `pythonpath` ini, which rustest reads and applies to the worker's `sys.path` before
any import:

```toml
[tool.pytest.ini_options]
pythonpath = ["src"]
```

Installing the package (`pip install -e .`) or exporting `PYTHONPATH=src` works too. What
rustest will not do is silently insert `src/` for you, and neither does real pytest.

### Tests hang with `@mark.asyncio`

The decorated function must actually be `async def`:

```python
import asyncio

from rustest import mark


async def do_something():
    await asyncio.sleep(0)
    return True


@mark.asyncio
async def test_async():
    result = await do_something()
    assert result
```

### `ERROR: --pytest-compat has been removed`, exit 4

The flag is gone; drop it. `rustest tests/` already does what it used to ask for. `--v1`
gives the same exit code for the same kind of reason; see
[the upgrade guide](migration-guide.md).

## See also

- [Plugin Compatibility Guide](pytest-plugins.md), alternatives to popular pytest plugins
- [Upgrade guide](migration-guide.md), breaking changes if you are coming from an older rustest
- [Comparison with pytest](comparison.md)
