# pytest compatibility

`rustest tests/` runs your existing pytest suite. `import pytest` inside a test resolves to
rustest's own implementation; there is no flag to turn this on. A session that needs pytest's
plugin and hook system is [handed to pytest whole](#when-rustest-hands-a-session-to-pytest).
This page lists what works, where rustest differs, and what each difference costs.

::: {.panel-tabset}
#### uv
```bash
uv add --dev rustest
uv run rustest tests/
```
#### pip
```bash
pip install rustest
rustest tests/
```
:::

Every claim here is backed by a
[conformance corpus](https://github.com/Apex-Engineers-Inc/rustest/tree/main/conformance)
that runs each case through real pytest and through rustest and diffs node ids, outcome counts
and exit codes.

## Supported

### Decorators and functions

- `@pytest.fixture` with every scope, and `params=[...]` with `request.param`
- `@pytest.mark.parametrize`, stacked, with `pytest.param(..., id=...)`
- `skip` / `skipif` (called and bare), `xfail` (`strict=`, `raises=`, `run=False`),
  `usefixtures`, `asyncio`, custom marks, module `pytestmark` and class marks
- `unittest.TestCase`, with `setUp` / `tearDown` / `setUpClass` and unittest's skip decorators
- `pytest.raises`, `skip`, `xfail`, `fail`, `approx`, `warns`, `deprecated_call`, `param`,
  `importorskip`

### Built-in fixtures

Supported: `tmp_path`, `tmp_path_factory`, `tmpdir`, `tmpdir_factory`, `monkeypatch`, `capsys`,
`capfd`, `caplog`, `cache`, `mocker`, `pytestconfig`, `recwarn`, `record_property`,
`doctest_namespace` and `request`. The objects are rustest's exported classes
(`type(request) is rustest.FixtureRequest`).

- `capfd` captures at the file-descriptor level, so a subprocess or C extension is caught.
  `capsys` and `capfd` cannot both be requested by one test, as in pytest.
- `caplog` changes no level, like pytest's: `logging.info(...)` is not captured until
  `caplog.set_level(logging.INFO)`. A logger with `propagate = False` is not captured.
- `cache` is pytest's `config.cache` API over `.rustest_cache`, the store `--lf` uses.
- `doctest_namespace` is an empty session dict; rustest runs no doctests.

**Not implemented:** `capfdbinary`, `capsysbinary`, `capteesys`, `pytester`, `testdir`,
`record_testsuite_property`, `record_xml_attribute`. Requesting one is an error naming the
fixture, not pytest's `fixture 'x' not found`. A test file that uses `pytester` runs under pytest
(see [below](#test-files-that-use-pytester)).

### The `request` object

`request.param`, `scope`, `fixturename`, `node`, `addfinalizer()`, `getfixturevalue()`,
`applymarker()`, `instance`, `cls`, `function`, `module`, `path`, `keywords`, `config`.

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

- **`request.node`** answers `name`, `nodeid`, `originalname`, `path`, `fspath`, `cls`, `module`,
  `function`, `instance`, `keywords`, `own_markers`, `config`, `iter_markers()`,
  `get_closest_marker()` and `add_marker()`. There is no `node.session`, `node.parent`,
  `node.listchain()` or `request.session`: they raise `AttributeError` rather than answer
  plausibly.
- **`request.config`** (also `pytestconfig`) answers `rootpath`, `rootdir`, `inipath` (always
  `None`), `invocation_params.dir`, `cache`, `option`, `workerinput` (with two or more workers),
  `getini` and `getoption`.
- **`getini`** answers a conftest's own `parser.addini` keys and six carried values:
  `python_files`, `python_classes`, `python_functions`, `asyncio_mode`,
  `asyncio_default_fixture_loop_scope`, `asyncio_default_test_loop_scope`. Any other name raises.
- **`getoption`** answers a conftest's own `pytest_addoption` options with the command line's
  value. For any other name, including rustest's and pytest's flags, it returns the default you
  pass, or raises `no option named 'x'`.

### Configuration files

rustest finds configuration where pytest does, in pytest's order: `pytest.ini`, `.pytest.ini`,
`pyproject.toml` (`[tool.pytest.ini_options]`), `tox.ini`, `setup.cfg`.

With pytest 9 or later installed it also reads `pytest.toml` / `.pytest.toml` (searched first)
and a `[tool.pytest]` table in `pyproject.toml`, as pytest 9 does. Both `pyproject.toml` tables
at once is exit 4, as under pytest 9. A wrongly typed value there, or a conftest reading its own
`addini` key from native TOML, hands the session to pytest. With pytest 8 none of these count.

## Not supported

- **pytest plugins.** See [pytest plugins](pytest-plugins.md) for what is built in.
- **`_pytest` internals.** These import, some as real aliases and some as inert stubs:
  `_pytest.monkeypatch`, `config`, `outcomes`, `nodes`, `mark`, `mark.structures`, `assertion`,
  `assertion.rewrite`, `main`. `from _pytest.outcomes import Skipped` catches what
  `pytest.skip()` raises. Anything else, `_pytest.fixtures` included, does not resolve.
- **Hooks rustest does not model.** The ones it runs natively are below; any other hands the
  session to pytest.
- **pytest's warning diagnostics**, such as `PytestCollectionWarning` for a class with
  `__init__`. The behaviour matches pytest; only the message is missing.

### Hooks rustest runs natively

| Hooks | Notes |
|---|---|
| `pytest_addoption`, `pytest_configure`, `pytest_sessionstart`, `pytest_collection_modifyitems` | `tryfirst`/`trylast` around `-k` and `-m`, `item.add_marker`, reordering, `config.hook.pytest_deselected`. `config.getoption`, `getini`, `option`, `inicfg`, `stash` and attributes set in `pytest_configure` work |
| `pytest_generate_tests` | In a conftest, module or class. `metafunc` answers `fixturenames`, `function`, `cls`, `module`, `config`, `definition`, `parametrize`. `parametrize(scope=...)` wider than function hands off |
| `pytest_runtest_setup`, `_call`, `_teardown`, `_makereport`, `_logreport`, `_logstart`, `_logfinish`, `pytest_fixture_setup` | Run in every worker. `tryfirst`, `trylast`, `wrapper=True` and `hookwrapper=True` order as in pytest. A conftest's hooks reach only tests under its directory. `config.pluginmanager.register(obj)` works. Reports are real `pytest.TestReport`s |
| `pytest_sessionfinish`, `pytest_terminal_summary`, `pytest_unconfigure` | `session.exitstatus` can change the exit code. `terminalreporter` answers `section`, `write_line`, `write_sep`, `line`. `pytest_unconfigure` runs even after an earlier hook raised |

Not modelled in the per-test hooks: a report's captured-output sections, the text of
`longrepr` (its `reprcrash` is there), writing `report.outcome` or `report.longrepr`,
`request.node` for a fixture wider than function scope, and class- or module-scoped teardown
failures seen from `makereport`/`logreport`.

A hook that raises ends the run with its traceback and exit 1. `pytest.exit()` in a hook or a
test ends the session with its `returncode`.

**Workers.** `pytest_configure` and `pytest_sessionstart` run once per worker, as under
pytest-xdist; a hook with a run-once side effect (creating a directory) fails in the second
worker with exit 3, so use `-n 1`. With more than one worker, a `pytest_collection_modifyitems`
hook makes every worker import every collected module first. Who runs the session-end hooks:

- **One worker** (`-n 1`, or a single file): that worker is the session.
- **Two or more workers with `-n N` or pytest-xdist installed**: each worker ends its own part,
  and a *controller* process runs `pytest_configure`, `pytest_sessionstart`, the `logstart` /
  `logreport` / `logfinish` hooks for every test, and the session's end once, as xdist's
  controller does (under `-x`, interrupted, exit 2). It starts only when one of those hooks, or
  a `config.workerinput` check, exists. If its `pytest_configure` or `pytest_sessionstart`
  changes `os.environ`, the session goes to pytest. With xdist installed and no `-n`, rustest
  uses this model even though plain pytest would use one process.
- **Default pool, xdist not installed, and a session-end hook or `workerinput` check exists**:
  rustest runs the session on one worker and says so on stderr. `-n N` or installing xdist
  restores the pool. Per-test report hooks alone keep the pool.

These hand the session to pytest: a `user_properties` value JSON cannot carry exactly,
`report.node` or `report.item_index` on the controller, and `--collect-only`, an empty
collection or a `-k` usage error when a session-end hook exists.

## When rustest hands a session to pytest

Running part of a session under rustest and part under pytest would be wrong, since a hook in one
conftest can affect every test. So when rustest finds something only pytest can honour, it runs
`python -m pytest` with your arguments, streams pytest's output unchanged and returns pytest's
exit code. `--no-pytest-fallback` turns this off.

{{< termshow file="fallback" autoplay="false" loop="false" >}}

Here a conftest collects tests from YAML files with `pytest_collect_file`, so the whole session
runs under pytest. The first line on stderr names the reasons, says the run is at pytest's speed,
and, when true, what `--no-pytest-fallback` would skip. A reason from `addopts` or
`PYTEST_ADDOPTS` says where it came from.

### What hands a session over

| What rustest finds | Why |
|---|---|
| A conftest or `pytest_plugins` module defines a `pytest_*` hook rustest does not run natively and that is not one of the three terminal-text hooks below | It may change what runs, how it is reported, or the exit status |
| A native hook uses something the runtime does not provide (`config.pluginmanager.getplugin`, `report.sections`, `metafunc.parametrize(scope="module")`) | rustest would have to guess. Found mid-run, the results so far are discarded. A hook that swallows the refusal in `except Exception` still hands off |
| A conftest, or a module it names, fails to import in rustest's worker | Usually a conftest importing `_pytest` internals rustest lacks |
| `-p NAME` (not `-p no:NAME`) | Loads a plugin |
| An auto-loading (`pytest11`) plugin rustest does not run. Allowed: pytest-xdist, pytest-cov, pytest-asyncio, pytest-mock, pytest-icdiff, pytest-rich, pytest-codeblocks, pytest-sugar and pytest-instafail (terminal output only), pytest-env (rustest applies its `env` lines or `[tool.pytest_env]` table itself), hypothesis 6.140+ whose plugin is unchanged (emulated; `--hypothesis-*` options, a side-effect warning while conftests import and an unpruned `.hypothesis` directory hand off), and the [inert-until-used plugins](#plugins-that-only-act-when-used), each up to the newest release rustest checked or a later one whose plugin code is unchanged | It may change outcomes. `ignore_plugins` in `[tool.rustest]` opts out for rustest ([details](pytest-plugins.md#any-other-plugin)); `-p no:NAME` or `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` for pytest too |
| An argument neither rustest nor an initial conftest's `pytest_addoption` declares (`--doctest-modules`, `--timeout=5`, `--runxfail`, `-W error`, a typo). Abbreviations are not expanded: `--work 4` is not `--workers 4` | pytest may know it; a typo gets pytest's usage error, exit 4 |
| A conftest option whose declaration takes the following words differently from rustest's split (a path taken as a value, a `nargs="+"` swallowing a path), is declared only by a later conftest, or does not parse | Otherwise conftest options (`--runslow`, `--db-url x`) run natively |
| `-o KEY=VALUE` for a key other than `addopts` and `cache_dir`, or any `-o` arriving via `addopts` / `PYTEST_ADDOPTS` | pytest applies it |
| `PYTEST_PLUGINS` set, or `PYTEST_ADDOPTS` containing something rustest does not understand | pytest applies them |

`pytest_report_header`, `pytest_report_collectionfinish` and `pytest_assertrepr_compare` only
change terminal text, so they do not hand off; they are not run, and a `NOTE:` on stderr names
them. A bad value for a rustest flag (`-n abc`, `--color=blue`) is rustest's own usage error.

### Options under a handed-over session

- `-k`, `-m`, `-x`, `--maxfail`, `--lf`, `--ff`, `-v`, `-q`, node ids, paths, `--deselect`,
  `--ignore` and `--ignore-glob` pass through. `--pattern`, `--marks`, `--no-capture` and
  `--color always|never` become `-k`, `-m`, `-s` and `--color yes|no`.
- `-n` / `--workers` become `-n` and need pytest-xdist; without it they are dropped (the notice
  says so) and the run is serial. `-n 1` runs plain pytest.
- `--cov` passes through, so pytest-cov is needed.
- A `.md` argument is refused (exit 4): pytest cannot run rustest's code blocks.
- If pytest is not installed, the run exits 4 and says so.
- pytest's cache is pointed at `.rustest_cache` so `--lf` and `--ff` agree between runners.

### `--report-json`, `--llm` and `--collect-only`

All three work; a small bundled plugin records what pytest did.

- `--report-json` writes a schema-2 report with an extra `"pytest_fallback"` key listing the
  reasons.
- `--llm` / `--llm-full`: stdout is only the JSONL stream; pytest's output goes to stderr with
  `--tb=long`. The `meta` line carries `pytest_fallback`.
- `--collect-only` prints pytest's node ids in rustest's format. `--llm --collect-only` is
  refused, as always.

Report differences: no `teardown_errors`, `worker_stderr` or `session_exit`; a failure's
`message` is pytest's traceback text (following your `--tb` under `--report-json`); a teardown
error is the test's `teardown_error`, counted in `summary.error`; outcomes other than passed,
failed and skipped (pytest-rerunfailures' `rerun`) are ignored; under xdist only the controller
writes the report; `stopped_early` is true on pytest's should-fail/should-stop state or exit 2.

### What it costs

- The session runs at pytest's speed, after about a second of discarded rustest collection.
  Module import-time code runs twice.
- With pytest-xdist installed and no worker count chosen (no `-n`, `--dist`, `--tx` or `--pdb`
  anywhere), pytest gets rustest's `-n`, with `PYTHONHASHSEED` pinned if you have not set it.
- A reason found after rustest started is cached; the next identical invocation (same
  arguments, rustest and Python versions, and unchanged `.py` and config files) goes straight to
  pytest.
- The speed figures on this site were measured with `--no-pytest-fallback`.

### Plugins that only act when used

These installed plugins keep the session on rustest until something uses them:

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

"Uses a fixture" means the name is in the test's fixture closure and nothing else defines it
(or a definition requests it, as in `def faker(faker)`). A literal
`request.getfixturevalue("faker")` counts; a computed name fails at run time naming the plugin.
A plugin mark added by `pytest_collection_modifyitems` hands off.

Two are partly run natively:

- **anyio.** An `async def` test marked `anyio` gets `anyio_backend` (ids like `test_x[trio]`)
  and runs on anyio's own runner, trio included.
- **pytest-timeout.** The `timeout` mark, `timeout` / `timeout_method` ini keys and
  `PYTEST_TIMEOUT` work: with `SIGALRM` the test fails with the plugin's message; with
  `method="thread"` or on Windows the worker ends and the run reports it. Without the plugin
  installed the mark bounds nothing, as under pytest.

### Test files that use `pytester`

A test module whose `pytest_plugins` names `pytester` runs in one pytest process alongside
rustest, which runs the rest and reports both as one run, in collection order. A stderr line
names those files. An interrupt or `pytest.exit()` in a handed test ends the session there.

- Under the xdist model with two or more workers, that pytest process acts as one more xdist
  worker (`pytest -n N+1` to controller hooks) and its own terminal output is not shown. A
  conftest that indexes a `workerinput` key it lacks hands the session off.
- The whole session goes to pytest instead when something ties those files to the rest:
  another collection error, a node id inside such a file, a `pytester` fixture used elsewhere, a
  conftest `pytest_collection_modifyitems` that changes selection, order or marks (or any such
  hook with `-k`/`-m`), `-x` / `--maxfail`, `--lf` / `--ff`, `--cov` or a coverage environment,
  an interrupt in a handed test when there is a controller, a conftest naming `pytester`, and
  (outside the xdist model, or for a hook below the initial conftests) a session-end or report
  hook, or `-s`.

### `-p no:cacheprovider` and `cache_dir`

`-p no:cacheprovider` turns rustest's cache off: nothing is written, `cache` and `config.cache`
do not exist, and `--lf`/`--ff` hand off to pytest, which rejects them.
`PYTHONDONTWRITEBYTECODE` also stops compiled rewrites being written. `cache_dir` (or
`-o cache_dir=PATH`) sets the cache location; the default is `.rustest_cache`.

### Parallel workers look like pytest-xdist's

With two or more workers, each has `PYTEST_XDIST_WORKER` (`gw0`, ...),
`PYTEST_XDIST_WORKER_COUNT` and `PYTEST_XDIST_TESTRUNUID` set before project code imports,
`config.workerinput` (`workerid`, `workercount`, `testrunuid`), and with xdist installed the
`worker_id` and `testrun_uid` fixtures. With one worker, `worker_id` is `"master"` and the rest
does not exist.

### A long test file can be split across workers

Under `-n`, a file's tests can be cut into contiguous slices that run on different workers, each
as its own module instance, so a module- or class-scoped fixture sets up once per slice.

- A file is split when the last run's recorded times say it costs more than `total / workers`;
  slices carry at least half a second each and break at a class boundary where one is close.
  A test's time includes its function-scoped fixtures, and leaves out the class-, module-,
  package- and session-scoped setup it happened to run. A class-scoped fixture of a test
  outside any class is set up for every test, as in pytest, and counts.
- With no record (first run, or CI without a cached `.rustest_cache`), a file larger than one
  worker's share is split evenly by test count.
- Files stay whole without `-n`, when node ids, `--lf` or `--ff` narrow the run, on a `--watch`
  rerun, and when another test file imports under the same module name: the same file name
  with neither file in a package (a directory with an `__init__.py`), or the same package
  path under two roots (`a/tests/test_x.py` and `b/tests/test_x.py`). Such files also share
  one worker, which is what gives pytest's `import file mismatch` error.
- `--llm` prints a `split` line per split file; `RUSTEST_SCHEDULE_TRACE=1` prints it on stderr.
- A test that only passes after another test in the same file ran in the same process can fail
  when its slice moves, as under `pytest -n`.

### What is still not detected

These can make rustest and pytest disagree without a notice:

- An ini key rustest does not honour that belongs to no plugin it knows of. rustest reads the
  keys of the plugins it allows (`timeout`, `anyio_mode`, `reruns`, `env`, `typeguard-*`); any
  other plugin's key is only seen through that plugin's entry point, which hands off.
- A `conftest.py` in a directory with no test files: its session-wide hooks are not seen.

## Known gaps, with their cost

Each is a pinned case in the conformance corpus unless noted.

| Gap | What happens | Cost |
| --- | --- | --- |
| **Selecting a class with no tests** | `rustest test_m.py::TestEmpty` exits 4 (`ERROR: not found`); pytest exits 5. | Only the exit code differs. |
| **`pytest.exit()` at import time** | Exit 3 rather than pytest's 2. From a test, fixture or hook it matches pytest. | Only the exit code differs. |
| **Session fixtures across workers** | Built once per worker; each worker gets a subset of files. At `-n 1` this is pytest's behaviour; across a pool, pytest-xdist's. | Shared state crosses files within a worker, not across the pool. |
| **Tests are grouped by fixture parameter within a file only** | pytest also groups across files, for a `session`- or `package`-scoped `params=[...]` fixture. | A session-scoped `params=["a", "b"]` fixture used by three files: 2 setups under pytest, 6 here. |
| **`package` scope** | Cached for the worker's lifetime, not torn down at the package boundary. | Late teardown. |
| **Async concurrency** | Tests in one loop scope run sequentially, as under pytest-asyncio. | None; not a divergence. An opt-in overlap exists ([Async testing](async-testing.md)). |
| **Markdown code blocks** | Off by default; `--codeblocks` or `[tool.rustest] codeblocks = true` turns it on. Then fences in a `.md` file named as an argument are collected; a directory walk collects none. | Name the files: `rustest user_guide/*.md --codeblocks`. |
| **Reporting-only flags** | Accepted and ignored with a note. | See the table below. |
| **`capsys` is stream-level** | As in pytest. | Use `capfd` for subprocesses and C extensions. |
| **pytest 9 `strict_config`, `strict_parametrization_ids`** | Not implemented: config warnings stay warnings, duplicate parametrize ids are made unique. pytest's "Unknown config option" warning is not printed. | A project clean under them is unaffected. |
| **`--runxfail`** | Hands the session to pytest. | pytest's speed. |
| **Warnings** | `filterwarnings` (ini and mark) applies as in pytest; unraisable and thread exceptions and unknown marks warn as in pytest. `-W` and `-p no:warnings` hand off. | Counts differ: `--collect-only` lists none; under `--lf` a skipped directory's conftest warning is not counted; with `-n` above 1 an import-time warning counts once per worker (and `once` means once per worker); marks used in a `conftest.py` are not checked. |
| **Unknown `pytest.*` attributes** | `pytest.Item`, `pytest.Collector` and other undefined public names return an inert stub class. | `isinstance()` against one is silently false. Not a corpus case. |

### Reporting flags rustest accepts and ignores

These change how pytest reports, not what runs, so rustest drops each with one line on stderr.
Any other unknown flag is not ignored.

| Flag | Note |
| --- | --- |
| `-ra`, `-rfE`, any `-r<chars>` | rustest's summary is always the full one. |
| `--tb=...` | Tracebacks are rendered rustest's way. |
| `--durations=...`, `--durations-min=...` | No timing table. Per-test durations are in `--report-json`. |
| `--strict-config` | Unknown ini keys are never an error here. |
| `--import-mode=...` | Import mode is not configurable. |
| `--showlocals` / `-l`, `--full-trace` | Traceback detail is not configurable. |

- `--color` takes pytest's `yes`/`no` and rustest's `always`/`never`. In a terminal rustest
  draws its own live display; piped, it writes pytest's progress lines, with the summary line
  coloured as a whole. `--ascii` uses ASCII only. See [CLI usage](cli.md#output-control).
- `-p NAME` hands off; `-p no:NAME` is honoured.
- `--maxfail=N` works; with several workers it stops dispatching at N, so a few more than N may
  be reported, as under pytest-xdist.
- `PYTEST_ADDOPTS` is read like `addopts`. `pytest.exit(returncode=N)` exits N. The `pythonpath`
  ini is applied before any import. `indirect=` is pytest's
  ([parametrization](parametrization.md#indirect-parametrization)).

### Where rustest is more permissive than pytest

**`pytest_plugins` below the rootdir.** rustest honours it in any `conftest.py`; pytest refuses
it outside the rootdir conftest with a collection error. The refusal depends on invocation:
`pytest tests/` passes, while `pytest` from the project root fails, so a suite can pass locally
and fail in CI. If both runners must pass, keep the declaration in the rootdir conftest. Not yet
a corpus case.

## Dropping pytest

This is optional. Everything above works with pytest installed, and `rustest tests/` already
runs your suite unchanged. Go native when you want pytest out of the dev dependencies.

**It applies when rustest runs the whole session itself.** Run once with
`--no-pytest-fallback`: if the run completes, no part of the suite needs pytest. If it exits 4,
the message names what does (the same reason the one-line handoff notice gives otherwise).

**1. Import from rustest.** Under a rustest run `import pytest` still resolves to rustest's
shim, but it is not a real pytest module outside one, so move to the real exports:

```python
from rustest import approx, fixture, mark, parametrize, raises


@fixture
def numbers():
    return [1, 2, 3]


@parametrize("x", [1, 2, 3])
def test_in(x, numbers):
    assert x in numbers


@mark.skip(reason="example")
def test_skipped():
    raise AssertionError


def test_approx_and_raises():
    assert 0.1 + 0.2 == approx(0.3)
    with raises(ZeroDivisionError):
        1 / 0
```

pytest's other helpers keep their names: `param`, `warns`, `deprecated_call`, `importorskip`,
`skip`, `fail` and `xfail`, plus the fixture types (`FixtureRequest`, `MonkeyPatch`,
`CaptureFixture`, `Config`, ...). They are typed as pytest's are, so a type checker keeps
passing after the switch: `raises(ValueError)` gives an `ExceptionInfo[ValueError]` and
`skip()` never returns.

```python
import warnings

from rustest import importorskip, param, parametrize, warns


@parametrize("a, b", [param(1, 2, id="one-two"), param(3, 4)])
def test_pairs(a, b):
    assert b == a + 1


def test_warns_and_importorskip():
    importorskip("json")
    with warns(UserWarning):
        warnings.warn("careful", UserWarning)
```

**2. Remove the plugins from your dev dependencies.** rustest has parallel workers, asyncio,
`mocker` and `--cov` built in. Its only runtime dependency is `rich`; `--cov` needs
coverage.py, which the `cov` extra installs.

::: {.panel-tabset}
#### uv
```bash
uv remove --dev pytest pytest-xdist pytest-asyncio pytest-mock pytest-cov
uv add --dev "rustest[cov]"
```
#### pip
```bash
pip uninstall pytest pytest-xdist pytest-asyncio pytest-mock pytest-cov
pip install "rustest[cov]"
```
:::

```diff
 [dependency-groups]
 dev = [
-    "pytest",
-    "pytest-xdist",
-    "pytest-asyncio",
-    "pytest-mock",
-    "pytest-cov",
+    "rustest[cov]",
 ]
```

Leave `[cov]` off if you never pass `--cov`.

**The trade-off.** With pytest gone, a session that would have been
[handed to pytest](#when-rustest-hands-a-session-to-pytest) exits 4 with a message naming why,
and the suite no longer runs under pytest at all.

## Troubleshooting

| Message | Fix |
|---|---|
| `fixture 'X' is not supported by the rustest worker yet` | `X` is an unported built-in ([list](#built-in-fixtures)). For `capsysbinary`/`capfdbinary`, encode `capsys`/`capfd` output yourself |
| `the ini value 'markers' is not available to a rustest worker` | `getini` only answers carried values ([the `request` object](#the-request-object)). A non-ini name gets pytest's `unknown configuration value` |
| `ModuleNotFoundError` in a `src/` layout | Set `pythonpath = ["src"]` under `[tool.pytest.ini_options]`, install the package, or export `PYTHONPATH=src` |
| Tests hang with `@mark.asyncio` | The decorated function must be `async def` |
| `ERROR: --pytest-compat has been removed`, exit 4 | Drop the flag; `--v1` is gone too. See [the upgrade guide](migration-guide.md) |
