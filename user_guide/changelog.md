# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.1.5] - 2026-12-31

### Fixed

- **A test that reads or closes stdin no longer hangs or breaks the run.** Tests shared the
  worker's instruction pipe as their stdin. `input()` now fails at once with pytest's
  `reading from stdin while output is captured` error, or reads end of file under `-s`; closing
  `sys.stdin` is harmless; and a child process reads end of file. Thanks to @DBrotkatze.
  (#173, #186)
- **A failing `self.subTest()` fails its test.** In a `unittest.TestCase`, a failure inside a
  `subTest` block was dropped and the test passed. It now fails, and the message names every
  subtest that failed. A skip no longer hides a failure in another subtest or in `tearDown`.
- **Parametrized cases that share a node id each run.** pytest joins parameter ids with `-`, so
  `c` + `a-b` and `c-a` + `b` are both `c-a-b`. rustest ran the last such case in place of every
  other, so a failing one could be reported as passed. Each now runs under pytest's own id. If a
  conftest's `pytest_collection_modifyitems` marks one of them or removes only some, the session
  goes to pytest.
- **`--report-json` does not leave an earlier run's report behind.** The file is removed as
  soon as rustest starts, so a run that ends without a report (a conftest that does not import,
  an unknown option) can no longer be read as the last run's result. If the file cannot be
  removed, a line on stderr says so.
- **`--collect-only` shows pytest's ids for a repeated value under stacked `parametrize`.** It
  numbered the repeats after the ids were joined, not before.
- **Many equal parameter values collect in linear time.** 8,000 equal values took 16 seconds.
- **Runs that end at the same time keep each other's test durations**, which `-n` uses to
  balance workers.

## [1.1.4] - 2026-12-23

### Fixed

- **A parametrized module- or class-scoped fixture is set up once per parameter.** rustest ran
  tests in source order, so tests sharing a `scope="module", params=["a", "b"]` fixture
  alternated between the parameters, and the fixture was torn down and set up again for almost
  every test. Tests that share a parameter now run together, in pytest's order. A
  `session`- or `package`-scoped one is grouped within each file, not across files.

## [1.1.3] - 2026-12-22

### Fixed

- **`-n` no longer leaves workers idle over test files that share a name.** Files with the
  same name were all sent to one worker, even when each was in its own package (a directory
  with an `__init__.py`) and so imported under a different module name. Only files that
  import under the same name now share a worker, which still gives pytest's
  `import file mismatch` error for them. A file in a package can also be split across
  workers when another package has a file of the same name. (#179)
- **A test file that is slow in its fixtures is split across workers.** Under `-n`, a file
  was weighed for splitting by the time spent in its test bodies alone, so a file whose time
  went on function-scoped fixtures never split. A test's time now includes its
  function-scoped fixtures. Class-, module-, package- and session-scoped setup is still left
  out. (#179)

## [1.1.2] - 2026-12-21

### Changed

- **Runs start sooner.** The workers now boot while the command line is still being read,
  from the second run in a directory on, instead of after it. On Windows they also skip the
  virtual environment's launcher process, and read the bytecode of installed packages from one
  file in `.rustest_cache` instead of opening hundreds. A suite whose pytest-env settings
  change its environment starts its workers as before.
- **`--watch` reruns start sooner.** The next rerun's workers boot while you read the last
  result.

### Fixed

- **`pytest.UsageError` can be raised.** It was a stub derived from `object`, so
  `raise pytest.UsageError("...")` in a conftest hook failed with `TypeError`. It is now an
  `Exception`, and raised from `pytest_configure`, `pytest_sessionstart` or
  `pytest_collection_modifyitems` it prints `ERROR: <message>` and exits 4, as in pytest,
  without handing the session to pytest. Any other pytest name ending in `Error` or
  `Exception` that rustest does not define is now an `Exception` too, so it can be raised and
  caught.
- **`capsys` and `capfd` capture again when a conftest has hooks.** They read nothing when
  a conftest defined a session-end hook (`pytest_unconfigure`, `pytest_sessionfinish`) and
  the run used two or more workers. A per-test hook such as `pytest_runtest_setup` caused
  the same failure with any number of workers. (#174)

## [1.1.1] - 2026-12-16

### Added

- **`rustest.Config` and `rustest.WarningsRecorder`.** The classes of `request.config` (and of
  the `config` a hook receives) and of the `recwarn` fixture, so a suite that has dropped pytest
  can annotate them, as `pytest.Config` and `pytest.WarningsRecorder` do.

### Fixed

- **`getattr(config.option, name, default)` works in hooks.** Reading an option that no
  conftest, pytest or loaded plugin declares now raises `AttributeError`, as in pytest, so
  the default applies and `hasattr` is `False`. Before, a plugin checking for an optional
  plugin, such as `getattr(config.option, "numprocesses", None)` without pytest-xdist, stopped
  there: with `--no-pytest-fallback` every conftest hook after it was skipped and the run still
  passed, and without it the session went to pytest. A name pytest or a loaded plugin
  declares that rustest has no value for still goes to pytest, as before, and so does any name
  when a plugin rustest does not know is loaded. `config.getoption(name, default)` now also goes to pytest for a loaded
  plugin's option that rustest has no value for, instead of returning the default.
- **The public API type-checks like pytest's.** For a suite that imports from `rustest`:
  `raises(ValueError)` is a `RaisesContext[ValueError]` whose `as` target is an
  `ExceptionInfo[ValueError]`, so `exc_info.value` is a `ValueError` (it was `BaseException`),
  and `check=` receives the expected type. `CaptureFixture[str]` is a valid annotation.
  `request.param`, `request.getfixturevalue()`, `config.getoption()`, `config.getini()` and
  attributes like `config.hook` are `Any` instead of `object`, and `request.config` is a
  `Config`. `parametrize` and `fixture(params=, ids=)` accept any iterable, such as
  `dict.keys()`, `dict.values()` or a generator. `skip()`, `fail()` and `xfail()` never return,
  so `if x is None: skip()` narrows `x`. `warns()` and `deprecated_call()` return the recorder,
  or in the callable form the call's own result, instead of `Any`.
- **`--collect-only` lists what a run would run.** A conftest
  `pytest_collection_modifyitems` that deselects or reorders tests now applies to the listing
  too. Before, `--no-pytest-fallback --collect-only` listed every collected test with a note
  that the hook was not applied, and without that flag the session went to pytest. It also no
  longer crashes with `index out of bounds` when rustest can list every test without importing
  it but a conftest mentions a `pytest_` hook.
- **Marking a subclass no longer marks its base class.** With `@mark.fast` on
  `class TestB(TestA)`, the mark also landed on `TestA`, so `-m fast` selected `TestA`'s tests
  too, and an `xfail` on the subclass changed the base class's results. A class now carries only
  its own marks plus the ones it inherits, as in pytest.
- **A conftest hook that raises no longer passes under `--no-pytest-fallback`.** When
  `pytest_configure`, `pytest_sessionstart` or `pytest_collection_modifyitems` raised, rustest
  printed a note, skipped the hooks after it, ran every test and exited 0. It now does what
  pytest does: prints the traceback as `INTERNALERROR>` lines, runs no test and exits 3. A
  `pytest.exit()` in `pytest_collection_modifyitems` now ends the session too, with its return
  code, and a raising `pytest_configure` in a conftest further down the tree is that
  directory's collection error (exit 2), as in pytest. A hook the runtime never reached, because
  an earlier one used something it does not support, is still named in a note as not run.
  Without the flag, such a session still goes to pytest, which reports the same.

## [1.1.0] - 2026-12-14

### Added

- **`ignore_plugins` keeps a session on rustest when your tests do not need an installed
  plugin.** Add `ignore_plugins = ["html"]` under `[tool.rustest]` in `pyproject.toml`. The
  line that hands a session to pytest because of an installed plugin now ends with the exact
  line to add. pytest still loads the plugin, and a plugin rustest sees in use (one of its marks
  or fixtures, or a flag or ini key that switches it on) still hands off.

### Changed

- **The plugins rustest runs without are accepted only in releases it has checked.** Each one
  (pytest-timeout, syrupy, Faker, pytest-sugar, ...) is accepted up to the newest release
  checked, and in a later release only while its plugin's code is unchanged; any other release
  hands the session to pytest, with the release rustest checked in the message. The built-in
  ones (pytest-xdist, pytest-cov, pytest-asyncio, pytest-mock and anyio) are accepted up to
  their current major version. Every release out today is still accepted.

### Fixed

- **pytest-env settings rustest misread now go to pytest.** A `merge_nested` key was set as
  an environment variable, a `[pytest_env]` table in `pytest.toml` was ignored, and 1.11's
  `pytest_env_limit_to_rootdir` was not read; each now hands the session to pytest. A
  `[tool.pytest_env]` table in a `pyproject.toml` above the project's is found, as pytest-env
  finds it.

## [1.0.2] - 2026-12-10

### Fixed

- **pytest-env's `.env` files are no longer ignored.** rustest runs pytest-env's settings
  itself, as pytest-env 1.2.0 read them. Later releases also load `.env` files (`env_files`)
  and accept new entry forms (`unset`); rustest skipped those, so a test relying on them failed
  under rustest and passed under pytest. A project that uses them now goes to pytest, with one
  line saying why.
- **syrupy 7's check for unused snapshots is no longer skipped.** From syrupy 7, a session that
  leaves a snapshot unused fails (exit 1), even when no selected test uses `snapshot`; rustest
  exited 0. A project with a `__snapshots__` directory and syrupy 7 or later installed now goes
  to pytest.

## [1.0.1] - 2026-12-10

### Fixed

- **Ctrl-C stops a run whose tests are stuck in C code.** A worker inside one long call
  into C (numpy, or a thread pool's `result()`) does not see Ctrl-C until the call returns,
  and rustest waited for it, so the run went on through any number of Ctrl-Cs. The workers
  still get the first Ctrl-C and stop as pytest does, running their teardowns; any still
  running five seconds later are ended, with everything they started. A second Ctrl-C ends
  them at once. Ending them is Windows-only; on Linux and macOS, Ctrl-\ ends the run.
- **A session that went to pytest is checked again when the environment changes.** rustest
  remembers a session it had to hand to pytest, so the next identical run starts there. The
  environment is now part of "identical": a conftest that refuses to run until a variable is
  set (`PYTHON_GIL=1`, say) no longer keeps going to pytest, with the old reason, after it is.
- **`pytest.exit()` in a conftest's `pytest_configure` ends the session, as in pytest.**
  rustest printed the `Exit:` line once per worker, then handed the whole session to pytest,
  which said it again. It now prints it once and exits with the return code given (else 2).
- **`@staticmethod` tests in a class run.** rustest passed them the instance as well, so
  each failed with `got multiple values for argument`; and a mark written above
  `@staticmethod` was not seen.

## [1.0.0] - 2026-12-09

> **1.0.0 is the first stable release**, and from here rustest follows semantic versioning.
> The ten breaking changes below are the one-time cleanup taken before making that promise.

This entry covers a **ground-up rewrite of rustest's engine**, and it is worth being clear
about what the rewrite was for: **compatibility, stability and reliability** — running
your existing pytest suite unchanged, and agreeing with pytest, rather than a fast thing that mostly agrees with it.
That is what the evidence measures. The engine is validated against a conformance corpus
that diffs rustest against real pytest case by case, and against sixteen real open-source
pytest suites graded on every node id and every outcome count
(13 MATCH / 3 EXPLAINED / 0 DIVERGE).

**Speed is not this release's headline, and it is not where the work went.** rustest is
still measurably faster than pytest (see Performance), but the large multipliers earlier
versions advertised described the previous engine, which is deleted — they are gone from
every page rather than carried forward. Performance is the next body of work.

Read **Breaking changes** first. Several of them will stop a working command line.

### Breaking changes

Ten, in rough order of how likely they are to reach you.

1. **`--pytest-compat` is removed.** The shim it enabled is now always on, so the flag
   could only ever be a no-op or a lie. Passing it exits **4** (pytest's `USAGE_ERROR`)
   with a message pointing here. *Action:* delete it from every CI command line,
   pre-commit hook, `addopts` and script.

2. **`--v1` is removed, and so is the engine it selected.** The legacy Rust and Python
   engines were **deleted**, about 15,000 lines and six Rust dependencies, rather than
   left to rot behind a flag nobody could test. Passing `--v1` exits **4**. There is no
   fallback engine, which means the "Known gaps" list below is the complete statement of
   what rustest does, with no escape hatch behind it.

3. **Python 3.12 is now the floor** (`requires-python = ">=3.12"`). The coverage
   integration uses `sys.monitoring` unconditionally and that module does not exist
   earlier. Python 3.10 and 3.11 are no longer supported.

4. **`rustest.run()` changed both its arguments and its return type.** It is now
   **keyword-only** and returns pytest's **exit code as an `int`**, where it used to
   return a `rustest.reporting.RunReport`. It is an alias for the engine's entry point rather
   than a translating wrapper, deliberately: a shim would have accepted
   `pytest_compat=False` and silently done the opposite, and would have returned an
   integer where the old type hint promised a report object. An old call raises
   `TypeError` naming the keyword it does not recognise. For counts, pass `report_json=`
   and read the file, or use `--llm`.

   | Old keyword | Now |
   |---|---|
   | `capture_output=` | `capture=` |
   | `pytest_compat=` | gone; the shim is unconditional |
   | `ascii=`, `no_color=` | gone; the output is plain and uncolored |
   | `verbose=` (bool) | `verbosity=` (`-1`/`0`/`1`) |
   | `enable_codeblocks=` | `codeblocks=` |
   | `pattern=` | `keyword=` |
   | *returns* `RunReport` | *returns* `int` |

5. **`--llm` output is schema version 2, and it is a hard break for a 0.18 consumer.**
   See the callout below.

6. **`indirect=` parametrization now means what it means in pytest.** A routed parameter's
   value reaches the fixture as `request.param` and the test receives the fixture's return
   value. It used to be read as *the name of a fixture to resolve*, a rustest-only reading
   no pytest suite could use. Ids still come from the parameter, so making
   a name indirect does not move a node id. Note that a **string is a Sequence**:
   `indirect="data"` is iterated character by character exactly as under pytest and fails
   with `indirect fixture 'd' doesn't exist`; pass `["data"]` or `True`.

7. **A directory argument no longer collects markdown.** `rustest docs/` used to pick up
   `.md` files and run their python fences; it no longer does, because pytest walking the
   same tree collects none either and a repo with fences in its docs was silently getting
   tests under `rustest tests/` that `pytest tests/` never sees.
   Markdown must be **named**: `rustest README.md user_guide/*.md`.

> ### Release note for tooling authors: `--llm` schema 2
>
> The flag *surface* is 0.18's (`--llm`, `--llm-full`, `--llm-schema`, JSONL on stdout, a
> `meta` header, a `summary` sentinel last), so a script that runs `rustest --llm` keeps
> running. **The payload is not compatible.** A tool pinned to schema 1 sees a `meta` line
> with no `v` key at all; it should **refuse** rather than half-read, and the published
> schema marks `schema_version` as `const: 2` so it can. `rustest --llm-schema` prints the
> current contract and is answered before argument parsing, so it works from a directory
> whose `addopts` would make the run itself exit 4.

8. **The public fixture classes are now the classes a test receives.** `rustest.Cache`,
   `CaptureFixture`, `LogCaptureFixture`, `MockerFixture`, `TmpPathFactory`, `TmpDirFactory`
   and `FixtureRequest` used to be the previous engine's classes, which no fixture handed
   out any more; `isinstance(cache, rustest.Cache)` was false. They are now the engine's own,
   so `type(request) is rustest.FixtureRequest` holds. The cost is the old classes' extra
   members, none of which a fixture ever exposed: `Cache.makedir` and `cache["key"]`,
   `caplog.start_capture`, and `rustest.LogRecord` (`caplog.records` holds the standard
   library's `logging.LogRecord`). In the `pytest` shim, `pytest.Config.getoption` on an
   unknown option now raises as pytest's does instead of returning `None`,
   `pytest.TempPathFactory` and `pytest.TempdirFactory` are real classes instead of inert
   placeholders, and names pytest itself never had (`pytest.capsys`, `pytest.Node`,
   `pytest.TmpPathFactory`) are gone. `typing-extensions` is no longer a dependency.
   *Action:* none unless you constructed these classes by hand.
9. **Option abbreviations are no longer accepted.** `--work 4`, `--no-cap` and `--report=x`
   used to be read as `--workers`, `--no-capture` and `--report-json`, because argparse
   abbreviates by default; pytest's parser does not, and an abbreviation would swallow a
   conftest option that happens to be a prefix of a rustest flag. They are now unrecognized
   arguments, which hand the session to pytest. *Action:* spell the flag in full.
10. **`--llm` output is schema 5.** An `error` line with `scope: "teardown"` now carries `id`,
   the test whose teardown raised, a `terminal_summary` line before `summary` carries what
   a `pytest_terminal_summary` hook wrote, and a `split` line after `meta` names a file cut
   across workers under `-n`; nothing else changed from schema 2. The published schema marks
   `schema_version` as `const: 5`, so a consumer pinned to 2 can refuse the stream.

### Breaking changes: documentation code block execution

A `def test_*` inside a documentation code block used to be defined and never called: the
old mechanism indented the whole block into `def run_codeblock(): <body>` and ran that
wrapper, so any test function the block defined was a local of the wrapper, created and
discarded. Measured on this repository before the fix: 109 test functions across
`README.md` and `user_guide/*.md` had assertions that had never once executed, behind a
green CI gate. The block now execs at module level, at collect time, and is handed to the
same enumerator a `.py` file goes through — a `def test_*` inside it collects and runs as
its own node, exactly as it would in a file. See `user_guide/markdown-testing.md` for the
full mechanism. Nine breaking changes fall out of that fix:

1. **The markdown tier is off by default.** It used to run whenever a `.md` file was named;
   now nothing collects until `--codeblocks`, `[tool.rustest] codeblocks = true`, or the
   pytest ini section's `codeblocks = true` turns it on. *Action:* add one of the three to
   any command line, `pyproject.toml`, `pytest.ini`, `tox.ini` or `setup.cfg` that relies on
   markdown collection. **This repository sets `[tool.rustest] codeblocks = true`**, which is
   the only reason its own CI line, `rustest README.md user_guide/*.md`, still collects
   anything — without it the gate this feature exists to fix would pass vacuously, on zero
   tests, which is a worse failure than the one being corrected.
2. **Node ids gain a segment for a block that defines tests.** `page.md::codeblock_3_line_88`
   was one node; it is now zero or more, each shaped
   `page.md::codeblock_3_line_88::test_name`. A `-k`/`-m` selection or an `--lf` cache entry
   built against the old single-node id will not match the new ones. A block defining no
   test keeps the old single-node shape unchanged.
3. **Enabling the tier surfaces failures that were always present.** This repository went
   from reporting zero broken examples to 109, under real execution, the moment the setting
   was turned on. That is the feature working as intended, not a regression — every one of
   those 109 was already broken; nothing had ever run its assertions to say so.
4. **`rustest.run()`'s `codeblocks` default flips from `True` to `None`.** `None` means
   "config decides," matching the CLI's own tri-state. `run(paths=["README.md"])` with no
   `[tool.rustest]`/pytest-ini setting now collects nothing, where it used to run every
   fence; `run(paths=[...], codeblocks=False)` is a no-op unless something else had turned
   the tier on. *Action:* pass `codeblocks=True` explicitly wherever a script relied on the
   old default.
5. **A page with a broken block now exits 1, not 2.** The old mechanism reported a broken
   block as a file-level collection error (pytest's `USAGE`-adjacent exit 2); a broken block
   is now a failing *test*, so siblings on the same page still collect and run, and the run's
   exit code is 1 (failing tests), matching every other kind of test failure. A CI step
   gating on exit code 2 specifically for a broken doc page needs to gate on 1 instead.
6. **A `--lf` cache built before this change goes stale once.** Old
   `page.md::codeblock_N_line_M` entries never match the new inner-test ids a block with
   tests now produces, so the first `--lf` after upgrading selects nothing extra for those
   pages. Harmless — the next full run repopulates the cache — but worth knowing rather than
   mistaking for a broken `--lf`.
7. **Autouse fixtures no longer reach a block's top-level statements.** They still reach the
   tests *inside* a block. Under the old mechanism the whole block body ran at *execute* time
   inside a fixture closure, so a conftest's `@fixture(autouse=True)` applied to bare,
   non-`def` code in the block. The body now execs at *collect* time, before any fixture
   closure exists, so it no longer does. Measured directly: a conftest autouse fixture
   setting an environment variable, asserted at a block's top level, now fails; the identical
   assertion inside a `def test_*` in the same block passes. This is consistent with `.py`
   semantics, where module-level code has never had autouse fixtures applied — but it is a
   user-visible change from the old markdown tier. *Action:* move a block's dependency on an
   autouse fixture into a `def test_*`.
8. **Deselecting a block no longer stops its body from running.** A block's top-level
   statements now execute at *collect*, the same moment a `.py` module's top-level code
   does, so `-k`, `-m "not codeblock"` and `--lf` decide which *tests* run, not whether a
   block's own statements already ran — and `--collect-only` executes them too. This is
   the change most likely to bite a real user, because it inverts the intent of a
   deselecting command line: someone who runs `-m "not codeblock"` specifically to avoid
   executing documentation examples now executes their bodies anyway. Consistent with `.py`
   semantics (a deselected test file's imports and module-level assignments have always run
   regardless of `-k`/`-m`), and deliberate rather than discovered — see the design spec's
   "Accepted consequence" note — but user-visible and worth knowing before it surprises you.
   `tests/test_codeblocks_integration.py` pins it.
9. **A block's own top-level output is not captured.** The old mechanism ran the whole block
   body at execute time, inside the same capture machinery an ordinary test runs under, so a
   `print()` in the block was captured and attached to its result. The body now runs at
   collect, outside that machinery, so its output reaches the orchestrator's stderr live and
   unattributed instead, on both a passing and a failing block; `--report-json` records no
   `stdout` for that node, where an ordinary `.py` test gets one. Output printed inside a
   `def test_*` a block defines is unaffected — that function still runs at execute, under
   capture, like any other test.

### Changed: the new engine is the default (the flip)

`rustest <paths>` with no mode flag runs the **new engine**: a Rust orchestrator, process
workers, pytest's config resolution and node ids, pytest's exit codes, and the pytest
compatibility shim installed unconditionally. Every run is now a compat run.

- **`--v2` and `--v2-collect-only` are gone**, and unlike the removals above they are not
  listed as breaking changes: both were scaffolding from the rewrite, when naming the
  engine still distinguished something, and neither ever appeared in a released version.
  Nothing outside this repository can have used them. Collect-only itself survives under
  pytest's own spelling — **`--collect-only`, with `--co`** — which is what it should have
  been called once there was one engine to collect with.

### Added

- **Python 3.15, and free-threaded 3.14t and 3.15t.** Prebuilt wheels ship for CPython 3.12
  to 3.15 and for both free-threaded builds, on every platform rustest has wheels for, and
  CI runs the whole suite on each. On a free-threaded build the GIL stays off in rustest's
  own process and in every worker for the whole run. The Rust extension moved to PyO3 0.30.
- **`param`, `warns`, `deprecated_call`, `importorskip` and `NeedsPytest` are exported
  from `rustest`**, so a suite that drops pytest imports every helper it used from one place.

- **The 0.17/0.18 regression suites, carried across.** `test_async_teardown_lifecycle.py`
  (18 tests, asserting that a *previous* test's async fixture teardown completed, an angle
  none of the six existing async suites covered), plus `test_asyncio_config.py`,
  `test_xfail.py`, `test_relative_imports/`, `test_async_autouse_event_loop.py`.
  `test_fixture_resolution_order.py` was **re-authored**: as written its autouse fixture
  depended on its session fixture, so the dependency edge forced the order and its
  assertions would have passed against an implementation ordering fixtures exactly
  backwards. It now pins the order measured on pytest 8.4.2 (`s_auto, s_req, f_auto,
  f_req`, i.e. scope first and autouse second *within* a scope) and pins that a test's
  parameter order does not override scope. rustest produces that list identically.

- **`rustest --version`.** It had never existed, in any release. Prints `rustest <version>`
  on stdout and exits 0, running nothing, shaped after `pytest --version` (measured on
  pytest 8.4.2), which is the oracle used everywhere else. Like `--llm-schema` it is a
  *query* rather than a run, so it is answered before collection: it works from a directory
  holding nothing collectable, and from a project whose `addopts` carries a flag this CLI
  refuses. The string comes from the installed distribution's metadata, the same source
  `--llm`'s `meta` line reports, so the two cannot drift apart.

- **`--llm`: the run as JSONL, for coding agents.** One JSON object per line on stdout: a
  `meta` header, an `error` line per collection or unattributable-teardown failure, a `fail`
  line per failed/errored test, `skip` lines under `-v`, and a `summary` sentinel last.
  Lines are in manifest order at any `-n`, so identical failures produce identical bytes.
  `--llm-full` keeps captured output whole instead of the last 50 lines; `--llm-schema`
  prints a draft-2020-12 JSON Schema and exits 0. The exit code is never changed by the flag,
  stdout is JSONL and nothing else (a `--cov` table and the workers' stderr move to stderr),
  and `--lf --llm` is the intended second half of the agent loop. See
  `user_guide/llm-output.md`.

  **What schema 2 changed, field by field:**

  - `summary` carries all six status buckets (`passed`/`failed`/`skipped`/`xfailed`/
    `xpassed`/`error`) plus `deselected`, `collection_errors`, `exit_code` and, when `-x` or
    `--maxfail` cut the run short, `stopped_early`. Schema 1 had three buckets and no exit
    code, and folded xfails into skips.
  - `fail` lines carry the failure message **whole** in `msg`: the frame-filtered traceback
    whose last line is the assertion-rewritten comparison (`AssertionError: assert 41 == 42`).
    Schema 1 split the same string into `error`/`msg`/`expected`/`actual`/`code`/`frames`
    with six regexes, which lost the rewriting and only produced `expected`/`actual` for the
    comparisons a pattern happened to match.
  - `line` is read off the last traceback frame and **omitted** when there is none; schema 1
    emitted `0`, a line number no file has.
  - `summary.rerun` is gone. `--lf` does the same job with no id round-trip and a warm
    collect, which is the loop the guide documents.
- `-x` / `--exitfirst` on the default engine: dispatch stops after the first failure, the
  report contains only the tests that ran, and the exit code is 1, which is pytest's
  `--maxfail=1` semantics. Sequential-exact at `-n 1`; with a worker pool, tests already in
  flight finish.
- `--lf` / `--ff`, backed by a cache at `.rustest_cache/v/cache/lastfailed`. The layout is
  pytest's own (`v/` is its value prefix, `cache/lastfailed` its key), so the `cache`
  fixture resolves `cache.get("cache/lastfailed", {})` to this very file. The document shape is
  pytest's own `{nodeid: true}`.
- `-v` prints one line per test in pytest's verbose wording (`PASSED` / `FAILED` /
  `SKIPPED (reason)` / `XFAIL` / `XPASS` / `ERROR`) with pytest's percent column; `-q` prints
  only the summary. `-v -q` cancel out, as under pytest.
- **A pytest-shaped failure report.** A red run now prints an `ERRORS` section, a `FAILURES`
  section and a `short test summary info` list of node ids, with pytest's `=` and `_`
  separator rules, so a failure is found the same way it is under pytest. The traceback
  inside each block is still the worker's own; only the structure is pytest's. Two
  deliberate differences: an error block heads `ERROR <test>` rather than
  `ERROR at setup of <test>`, because the wire carries one reduced status per test and not
  the phase that produced it; and the summary line is not wrapped in a rule, keeping
  pytest's bare `-q` spelling on stderr.
- **The summary line carries pytest's `in <n>s` tail** (`3 passed in 0.42s`, and
  `H:MM:SS` in brackets above a minute). Everything before the tail is unchanged and still
  byte-identical to pytest's own summary line.
- `-s` / `--no-capture` on the default engine. Uncaptured output reaches you on **stderr**
  (a worker's stdout is the protocol channel), interleaved across a pool.
- **Markdown code-block tests on the default engine, executed for real.** `.md` files must
  be named rather than walked (see breaking change 7 in the first list above), and the tier
  itself is off unless `--codeblocks`, `[tool.rustest] codeblocks`, or the pytest ini
  section's `codeblocks` key turns it on (see "Breaking changes: documentation code block
  execution"). A block's source execs at collect time into a fresh module handed to the same
  enumerator a `.py` file uses, so a `def test_*` inside a block collects and runs as its own
  node — fixtures, `@parametrize`, `Test*` classes and xunit `setup_function`/`setup_module`
  all work inside a block with no special-casing, and a block that raises is a failing test
  rather than a file-level collection error, so a broken block no longer erases its siblings'
  results. `--no-codeblocks` overrides config to force the tier off for one run.
- **A worker's whole process tree is torn down with it** (job-object containment on
  Windows), closing #140. That was a real leak: orphaned grandchildren of a
  subprocess-spawning test could keep running indefinitely after a crashed or killed
  run. Measured on
  the werkzeug suite: rustest leaks 0 processes where pytest leaks 6.
- `pythonpath` ini support (`type="paths"`, applied to the worker's `sys.path` before
  anything is imported), so a `src/` layout works with no editable install.
- Coverage through `sys.monitoring`: `--cov`, `--cov-report`, opt-in behind the `cov`
  extra, and structurally free when off (a run that does not ask for it registers no
  monitoring tool at all).

- **Opt-in overlap of marked async tests: `asyncio_concurrency = N` in `[tool.rustest]` (or
  `--asyncio-concurrency N`) and a `concurrent` mark.** Consecutive marked `async def` tests in
  a file run up to N at a time, each on its own function-scoped loop, reported in collection
  order. It is off unless you set both, and it is not pytest's behaviour: pytest runs the same
  tests one at a time. Overlapping tests share the process, so tests that touch the same
  module state, environment or files can interfere. A test that fails while overlapped is run
  again alone and that outcome is reported; a pass is not checked. A marked test that cannot
  safely overlap (it requests `monkeypatch`, `capsys` or `caplog`, is `xfail`-marked, uses a
  wider loop, and more) runs alone, and one stderr line at the end of the run says how many
  tests overlapped and why each marked test that did not ran alone. See "Overlapping tests" in
  the async testing guide.
- **pytest 9's native TOML configuration, when pytest 9 or later is installed.** `pytest.toml`
  and `.pytest.toml` are found first in each directory, and a `[tool.pytest]` table of typed
  values in `pyproject.toml` is read; both tables at once is pytest 9's usage error. A value of
  the wrong type, or a conftest's own ini key read from such a config, hands the session to
  pytest. Before, a pytest-9-native project's config was not read at all.
- **Under the xdist model, test files that use `pytester` start under pytest while rustest
  collects the rest**, instead of after it, so that run no longer adds its length to the
  session's. When collection hands the whole session to pytest instead, the early run is stopped
  with every process it started, and a stderr line says why; if rustest is killed, the early run
  ends itself.
- **Under `-n`, a long test file's tests can run in more than one worker**, as they can under
  `pytest -n`, here in contiguous slices, one per worker at most, each its own module instance.
  A file is split when the previous run's recorded call times say it alone exceeds its share of
  the pool; the plan is fixed before any test runs. A file of slow `async` tests no longer holds
  one worker while the rest idle. Without `-n`, with no recorded durations, or when node ids,
  `--lf`/`--ff` or a `--watch` rerun narrow the run, files stay whole. `--llm` and
  `RUSTEST_SCHEDULE_TRACE` name each split.
- **pytest 9's strictness inis, when pytest 9 or later is installed.** `strict_xfail` (with
  `xfail_strict` as its alias, the canonical name winning) and `strict_markers` are read, and
  both fall back to the `strict` ini, as pytest 9 does: with `strict = true` an `xfail` test
  that passes (and gives no `strict=` of its own) fails, and an unregistered mark is an error.
  Only `xfail_strict` was read before. Under pytest 8 these keys are unknown and do nothing, in
  rustest too.
- **`rustest --watch`.** Runs the tests, then reruns on every save: a changed test file runs
  again with last time's failures, a changed source file, conftest or config runs everything
  selected. Polls modification times (nothing to install), debounces a burst of saves into one
  run, clears the screen per run, and reads keys without Enter: `a` all, `f` failed only,
  `p` file filter (substring or glob of the path), `t` name filter, `h` help, `q` quit. Only
  test files inside the selection rerun. Needs a terminal; refuses `--llm`,
  `--collect-only` and a session that needs pytest (exit 4).
- **A session rustest cannot run correctly is handed to pytest, whole.** A conftest (or
  `pytest_plugins` module) hook that changes what runs, `-p PLUGIN`, an option rustest does
  not have (`--doctest-modules`, `--timeout=5`), an unsupported `-o KEY=`, a
  conftest rustest cannot import, `PYTEST_PLUGINS`, or a `PYTEST_ADDOPTS` rustest does not
  understand (a CI value such as `--junitxml=...` now hands every run in that environment
  to pytest; `-ra --tb=short` is read as `addopts` is, and noted as ignored) now runs under `python -m pytest` with your own arguments: one stderr line says
  why, pytest's output is streamed unmodified and its exit code is returned. It is on by
  default and runs at pytest's speed; `--no-pytest-fallback` keeps the engine's behaviour (the
  conformance `--real` gate and the benchmarks pass it). `pytest_addoption` counts as a hook
  that changes what runs unless the hook runtime runs it (below); `pytest_report_header`, `pytest_report_collectionfinish`,
  `pytest_terminal_summary` and `pytest_assertrepr_compare` do not. `--lf`/`--ff` share
  `.rustest_cache` between the runners. `--report-json`, `--llm` and `--collect-only` work
  under it (the report names the fallback in a top-level `pytest_fallback` key, and the
  `--llm` `meta` line carries the same array); a `.md`
  argument is refused. `--collect-only` now notices a conftest hook on a tree it used to answer
  without importing anything. See *When rustest hands a session to pytest* on the compatibility
  page for the full list, and what is still not detected.
- **Conftest hooks run natively.** `pytest_addoption`, `pytest_configure`,
  `pytest_sessionstart` and `pytest_collection_modifyitems` in a conftest (or a module its
  `pytest_plugins` names) run in rustest's own hook runtime, in pytest's registration order,
  with `config.getoption`/`getini`, `item.add_marker`, `item.keywords` and deselection
  answered as pytest answers them. A hook that asks for anything the runtime does not provide
  hands the session to pytest rather than guess.
- **The per-test hooks run natively too.** `pytest_runtest_setup`/`call`/`teardown`,
  `pytest_runtest_makereport`, `pytest_runtest_logreport`, `pytest_runtest_logstart`/`logfinish`
  and `pytest_fixture_setup` run in every worker, as each pytest-xdist worker runs them, with
  pytest's own implementations in their places in each chain: `tryfirst`/`trylast`, new-style
  `wrapper=True` and old-style `hookwrapper=True`, a `trylast` makereport wrapper seeing the
  report before the xfail promotion, output captured where pytest captures it. Reports and call
  infos are real `pytest.TestReport`/`pytest.CallInfo` objects, `item.stash` is pytest's
  `Stash`, `item.config` inside a hook is the hook's `config`, and a conftest's hooks reach only
  the tests under its directory. `config.pluginmanager.register(obj)` adds an object's hooks
  (replaying its `pytest_configure`). What the runtime cannot answer exactly hands the session
  to pytest: before any test (a teardown hook reading `nextitem`, a registered plugin object
  implementing a hook rustest does not run) or, when a hook touches it mid-run (`report.sections`, rewriting
  `report.outcome` or `report.longrepr`, `request.node` of a module-scoped fixture, a hook that
  would see a class- or module-scoped teardown failure), by stopping, saying that the results so
  far are discarded, and rerunning the session under pytest.
- **The session's end runs natively.** `pytest_sessionfinish` (with the session's exit status,
  failed-report count and `shouldfail`; setting `session.exitstatus` changes the exit code),
  `pytest_terminal_summary` (its output printed where pytest prints it, `--llm` included) and
  `pytest_unconfigure`, which runs even when an earlier one raised. A raise there exits 1 with
  its traceback; `pytest.exit()` there, or from a test, still ends the session. In a pool of one
  worker that worker is the session; under the xdist model (`-n N`, or pytest-xdist installed)
  every worker runs them for itself and one controller process, booted with the pool, receives
  every test's logstart, reports and logfinish and ends the session once, as pytest-xdist's
  controller does. Without pytest-xdist installed and without `-n`, a session with a
  session-end hook or a `config.workerinput` check runs on one worker, and a line on stderr says
  why. **Slower than before for some suites:** such a suite used to run on the whole pool (with
  those hooks skipped or run per worker); `--collect-only`, an empty selection and a `-k` usage
  error with a session-end hook now hand the session to pytest.
- **`pytest.exit(returncode=N)` exits N.** It exited 2 whatever the return code.
- **Test files that use `pytester` run under pytest, and only they.** One pytest process runs
  them first, with the session's rootdir, ini and cache; the rest runs natively and the run
  reports both, progress lines and warnings included. The whole session still goes to pytest
  when the files are tied to it (another collection error, a node id inside such a file, a
  `pytester` fixture used elsewhere, a `pytest_collection_modifyitems` that changed something, a
  session-end or report hook, `-x`/`--maxfail`, `--lf`/`--ff`, `-s`, coverage). It handed the
  whole session over before.
- **Under the xdist model with a pool of two or more, a `pytester` file runs as one more xdist
  worker.** Its reports reach the controller with the pool's, so a controller-side summary or
  session-end hook no longer sends the session to pytest whole, nor does `-s`; controller hooks
  see the session as `pytest -n N+1`.
- **A session that goes to pytest because of a `pytester` file goes before rustest collects
  it** when the reason is known up front (`-x`/`--maxfail`, a session-end hook in the first
  conftests): no test module is imported twice, and the hand-off no longer waits for a full
  collection. The controller process now boots alongside the pool instead of after it.
- **`tmp_path` lives where pytest puts it.** `<temp>/pytest-of-<user>/pytest-<n>/<name><i>`, with
  `popen-gw<k>` per worker below one `pytest-<n>` in a pool, as under pytest-xdist; the last three
  sessions' trees are kept (pytest's default retention) and `PYTEST_DEBUG_TEMPROOT` is honoured.
  It was a private temporary directory per worker, removed at the session's end -- under a
  process a test had left running, and invisible to a cleanup that looks under `pytest-of-`. A
  non-default `tmp_path_retention_count` / `tmp_path_retention_policy` hands the session to pytest.
- **A wide-scope fixture whose setup raises runs once per scope.** The exception -- a skip
  included -- is raised again for every later test in the scope without running the fixture
  again, as pytest's `cached_result` does; it ran once per test. A suite whose session fixture
  skips after probing an unreachable service paid that probe on every test.
- **`record_property`.** The fixture appends to the test's `user_properties`, as pytest's does
  without `--junitxml`; a hook reads it from the item and from each report.
- **A conftest's own command-line options run natively.** `rustest --runslow tests/`,
  `--db-url x`, `--level=3`, `nargs=2` and `action="append"` options are parsed by their
  declarations, after pytest's two-pass rules: the first pass decides which conftests are
  initial (a value word counts as a path there, and drops `testpaths`, as in pytest), the
  second gives each option the words its declaration takes.
- **hypothesis's pytest plugin is emulated.** With hypothesis 6.140 to 6.170 installed (or a
  later release whose plugin's code is unchanged), a hypothesis suite stays native: the
  `hypothesis` mark on every `@given` test, the function-scoped-fixture health check, the
  usage errors for `@example`/`@settings`/`@seed` without `@given`, the `@pytest.fixture` ban,
  marks and `@parametrize` below `@given`, `async` `@given` tests under pytest-asyncio, and the
  initialization-window warning. `--hypothesis-*` options and an unverified release go to
  pytest.
- **Teardown errors, attributed as pytest attributes them.** A fixture teardown that raises is
  `ERROR at teardown of <test>` for the test whose teardown ran it, the test it ended with
  for a class-, module- or session-scoped fixture, an error beside that test's own status
  (`1 passed, 1 error`, exit 1). `--report-json` adds `teardown_error` to that test (version 2,
  an additive field); `--llm`'s `error` line gains `id` (schema 3).
- **Warnings, as pytest reports them.** The `filterwarnings` ini and mark, a warnings
  summary, `PytestUnknownMarkWarning` against the registered markers (`--strict-markers`
  makes it an error), and the `xfail_strict` ini.
- **Live progress, drawn for a terminal and written as pytest's lines everywhere else.**
  Results show as tests finish rather than after the last one; a test that runs longer than
  100 ms is reported as it finishes, not with the rest of its file.
  - *In a terminal*, 0.18's `rich` display, now on the new engine: a spinner while
    collecting, `✓ Collected N tests from M files`, an overall bar with a live row per file
    in flight, a `✓`/`✗` line per finished file with its tests' time, each failure with the source around the
    failing line (`→`) and `Expected`/`Received` for an `==` assertion, and a summary led by
    `✓ passed, ✗ failed, ⊘ skipped` that also counts deselected, xfailed, xpassed and errors.
    `-v` lists every test with its outcome and reason; `-q` keeps only the bar.
  - *When stdout is not a terminal* (piped, redirected, most CI), pytest's own progress section: one line per file
    (`test_a.py ..F.s  [ 34%]`), one line per test under `-v`, bare letters under `-q`, with
    pytest's wrapping, percent column and `-x`/`-s` rules, in file order whatever `-n` is and
    byte-identical to serial pytest's (`test_progress_oracle.py` diffs it against real pytest).
- **`--color` and `--ascii` work.** `--color=yes|no|auto` follows pytest's rule (then
  `PY_COLORS`, `NO_COLOR`, `FORCE_COLOR`, then whether the stream is a terminal) in both
  displays; a terminal with colour turned off still gets the live display, uncoloured. When
  colour is forced on output that is not a terminal, the progress letters, `-v` words and
  percent column are coloured exactly as pytest colours them; the summary line is coloured as
  a whole in the run's main colour, and failure sections stay plain. `--ascii` draws the terminal display with
  ASCII only, and is chosen automatically when the terminal cannot encode the glyphs.
- **A test that raises `KeyboardInterrupt` exits 2, as under pytest.** It used to kill its
  worker and end the run with an `INTERNALERROR` (exit 3).
- **Ctrl-C ends a run cleanly.** The live display is cleared (or the half-written progress
  line ended), one `Interrupted: KeyboardInterrupt` line goes to stderr and the exit code is
  2 (pytest's INTERRUPTED), instead of a Python traceback.
- **A run says so when a conftest's `pytest_*` hooks are not run.** One `NOTE:` line on stderr names each hook found in a loaded `conftest.py` or `pytest_plugins` module (`tests/conftest.py::pytest_addoption`). Exit code, stdout, `--report-json` and `--llm` output are unchanged.
- **Node-id arguments select what pytest selects.** `rustest test_m.py::TestC::test_q[a]` runs that one case; a function id selects every parametrized case and a class id its methods; several ids run in argument order; an id that matches nothing is a usage error (exit 4) with pytest's `ERROR: not found` message. Previously everything after `::` was ignored and the whole file ran.
- **Path arguments behave as pytest's do when they repeat or overlap.** Tests run in argument
  order, one module instance at a time: `rustest a.py b.py a.py` runs a, b, a and builds
  `a.py`'s module-scoped fixtures twice, and with one worker (`-n 1`) `-x` stops at the
  first failure across interleaved files. `--ff` follows the same rule: with failures in two
  files it runs each file's failures, then each file's rest, so each module's fixtures are
  built twice, as pytest's `failed + passed` order does. Overlapping arguments follow
  pytest's collection cache, so
  `rustest . sub` runs only `sub`, as `pytest . sub` does; it used to run everything. A path
  is cut at its first `[`, as pytest cuts it, so a file or directory whose name contains a
  bracket (`test_x[1].py`, `d[x]/`) can no longer be named on the command line.

- **Installed plugins that only act when used no longer send every session to pytest.**
  anyio, pytest-timeout, syrupy, pytest-textual-snapshot, platformdirs, hydra, Faker and
  typeguard: the session stays native until a selected test uses one (its mark, or a fixture
  of its, including by `getfixturevalue("<name>")`), or its flags, ini keys or environment
  switch it on. anyio, which changes node ids, is decided on the whole collection. See *Plugins
  that only act when used* on the compatibility page.
- **`-p no:cacheprovider` and the `cache_dir` ini are honoured.** With the cache provider off
  rustest writes nothing (no last-failed or manifest store, no compiled rewrites), there is no
  `cache` fixture or `config.cache`, and `--lf`/`--ff` go to pytest. `cache_dir` is where
  every rustest cache lives, as for pytest; `PYTHONDONTWRITEBYTECODE` stops compiled rewrites.
- **Parallel workers carry pytest-xdist's identity.** With two or more workers:
  `PYTEST_XDIST_WORKER`, `PYTEST_XDIST_WORKER_COUNT`, `PYTEST_XDIST_TESTRUNUID`,
  `config.workerinput`, and the `worker_id`/`testrun_uid` fixtures when xdist is installed.
  With one: `worker_id == "master"`, as serial pytest.
- **Files are scheduled by how long they took last time.** Each run records its tests'
  durations in the cache directory (`v/rustest/durations`, in microseconds; nothing read or
  written under `-p no:cacheprovider`), and the next run packs whole files onto workers by
  that record, by file size where there is none. A run that selects everything replaces its
  files' entries, so the record does not grow forever. Pillow at `-n 4`: 32 s, then 12 s
  once a record exists.
- **A handed-off session keeps rustest's parallelism.** With pytest-xdist installed and no
  worker count chosen, pytest runs with rustest's own `-n`.
- **Every pytest-cov `--cov-report` type is produced, and the gates around them behave as
  pytest-cov's do.** `term`, `term-missing`, `term:skip-covered`, `html`, `xml`, `json`,
  `lcov`, `annotate`, `markdown` and `markdown-append`, each with its `:DEST` form, and an
  empty `--cov-report=` means no report at all. `--cov-fail-under N` (or coverage's own
  `fail_under`) turns an otherwise passing run, or one that collected nothing (exit 5), into
  exit 1 when the total is short, as pytest-cov does. `--no-cov` switches measurement off.
  `--cov-report` (and `--cov-branch`) without `--cov` is inert instead of an error, as in pytest-cov.
- **`--cov-branch` (or `branch = True` in coverage's config) and `--cov --collect-only` hand
  the session to pytest** instead of being refused, since rustest measures lines only and a
  pytest-cov run answers both exactly. Under `--no-pytest-fallback` they are still refused.
- **`time-machine` and `pytest-run-parallel` stay native until a test uses them**, and
  pytest-benchmark's tuning flags are dropped (rather than handing the session off) when the
  plugin is installed. `--pdbcls` is ignored, and `-r fE` in its two-token form is read as
  `-rfE`.

### Fixed

- **`--cov=mypkg` measures the package**, resolved to the directory it imports from as
  pytest-cov does, instead of exiting 4. A suite with `--cov=mypkg` in `addopts` now runs
  unchanged.
- **On a free-threaded build, conftest hooks run in rustest** rather than handing the
  session to pytest, and an exception raised in a thread a test started is reported on
  that test.
- **On Python 3.15, a usage error prints the usage** instead of crashing in `argparse`.

Several of these were real, shipped defects that reported **green** on a broken test,
which is the worst answer a test runner can give.

- **A broken `[tool.rustest]` no longer fails silently.** A malformed `pyproject.toml`, or
  a `codeblocks` value that is not a boolean, used to mean "no opinion": the lookup fell
  through to pytest's ini section and then to the built-in default, so a user who asked for
  code blocks and mistyped got `found no collectors` with no hint why. Both are now errors
  naming the file, and the non-boolean case names the key and the type it actually found.
  The malformed case mattered most in exactly the layout `[tool.rustest]` exists to serve:
  when `pytest.ini` outranks `pyproject.toml`, nothing else parses the file, so the syntax
  error had nowhere else to surface.

- **`-q` no longer swallows the failure report.** `rustest -q` on a red run printed the
  summary line and nothing else: no `FAILURES` section, no `short test summary info`, no
  node ids. A quiet run therefore named nothing that failed and carried no traceback, so it
  could not be diagnosed without re-running at a different verbosity. pytest's `-q` drops
  the session banner and condenses progress but keeps the failure report; probed against
  pytest 8.4.2. `-q` now means "drop the per-test progress lines", which is what it always
  should have meant, and the divergence is pinned against real pytest by
  `test_quiet_still_reports_failures_like_pytest`. This is the rung a CI pipeline is most
  likely to use.

- **The summary line no longer lands in the middle of a redirected run.** With stdout sent
  to a file or a pipe, `3 failed, 2 passed in 0.62s` came out *inside* the `FAILURES` block
  instead of last. The summary goes to stderr while the failure sections go to stdout, and
  nothing flushed stdout between them: redirected stdout is block-buffered and stderr is not,
  so the stderr writes reached the descriptor first and the buffered failure blocks landed on
  top of them at interpreter exit. Through a pipe the position was buffer-size dependent
  rather than consistently wrong -- correct on a small suite and buried on a large one -- so
  anything reading the tail of a log for the verdict worked until it silently did not. Only
  red runs were affected, since a green run has no stdout blocks to be reordered against.
  The same missing flush displaced `worker_stderr`, the teardown errors, the `Exit:` banner,
  the `stopping after N failures (-x)` banner, and `--collect-only`'s `N tests collected`,
  which printed *above* the ids it counts. pytest has no such hazard because its whole
  terminal report is on stdout; rustest keeps the stderr split -- it is what lets
  `rustest --collect-only | xargs` see a clean id list -- and now flushes at every
  stdout-to-stderr hand-off. Pinned by five tests that run a tree with
  `stderr=subprocess.STDOUT`: separate pipes are each individually well-ordered, so a test
  that reads the two streams apart cannot see this at all.

- **A test returning a non-coroutine awaitable no longer fails on Python 3.12 and 3.13.**
  rustest duck-types on `__await__` exactly as pytest does, so a `Future`, an anyio task
  wrapper, or any object with `__await__` is awaited rather than dropped unrun. But the
  awaited object was then handed straight to `asyncio.Runner.run()`, which accepts *only* a
  true coroutine before 3.14 (`Lib/asyncio/runners.py`: `raise ValueError("a coroutine was
  expected, got ...")`). Python 3.14 added a wrapper for arbitrary awaitables, so the
  feature worked there and nowhere else. The symptom was a false **red**: the test failed
  citing asyncio internals rather than anything the user wrote. rustest now reproduces
  3.14's wrapper on the versions that lack it.

- **`unittest.TestCase` failures, errors and skips are no longer reported as PASSED.**
  (#129) Any `unittest`-style test that failed, errored or was skipped showed green. Fixed
  by routing through `unittest.TestResult`'s callbacks the way pytest does, instead of
  discarding the result object.
- **`conftest.py` is no longer imported twice as two distinct module objects.** (#130)
  State written by one test and read via `import conftest` in another now really is shared.
- **`@pytest.mark.skipif` is no longer ignored.** (#131) The guarded body used to run
  anyway; the condition is now evaluated, string conditions included.
- **Bare `@pytest.mark.skip` (no parentheses) no longer destroys the test body.** (#136)
  It used to replace the test function with the decorator's own closure.
- **Bare `@pytest.mark.xfail` (no parentheses) no longer deletes the test from
  collection.** (#137) The test used to vanish with no error and exit 0.
- **A failing `async def` test now fails.** The worker previously called an async test like
  a sync one, got a coroutine back, raised nothing and reported PASSED. Async fixtures
  (`async def` and `async def` + `yield`) are likewise awaited instead of handed over as
  coroutine objects. Found in this project's own suite: 100+ async tests were passing
  vacuously.
- **`pytest.exit()` stops the session.** It was a silent no-op: the compat shim's catch-all
  attribute table manufactured a do-nothing stub, so the call returned, the test passed, and
  every test after it ran anyway. It now raises a real `Exit`; the engine keeps the
  results already produced and exits **2**, which is pytest's answer. `pytest.exit(returncode=N)`'s
  N is not honoured yet, and a `pytest.exit()` at import time is a collection error at exit 2.
- **An `async def` + `yield` test body is no longer a silent pass.** It reported PASSED
  without running; it is now `xfailed` with pytest-asyncio's own reason
  ("Tests based on asynchronous generators are not supported"), matching that plugin exactly.
- **`pytest.warns()` with no argument no longer passes unconditionally.** `expected_warning`
  defaulted to `None` and `None` was read as "assert nothing"; pytest's default is
  `Warning`, because a caller who does not care *which* warning still cares that one
  happened.
- **`pytest.PytestWarning` and its twelve siblings are real `Warning` subclasses.** They
  came out of a catch-all `__getattr__` that manufactured bare `object` subclasses, so
  `warnings.simplefilter("error", pytest.PytestDeprecationWarning)` raised `TypeError` and
  `issubclass(record.category, PytestWarning)` could never be true.
- **`Skipped` and `XFailed` now derive from `BaseException`**, as pytest declares them, so
  a test body's `except Exception:` cannot swallow the runner's own control flow and turn a
  skip into a **pass**.
- **A class-scoped fixture requested by a module-level test is rebuilt per test**, as pytest
  does it (`SubRequest.node` falls back to the function item when there is no class). It was
  being cached for the whole file.
- **A `session`- or `package`-scoped `conftest.py` fixture is built once per worker, not once
  per test file.** It was rebuilt for every file that requested it, even at `-n 1`, so two
  files each got their own instance and each queued its own teardown, where pytest builds one
  and tears it down once. The same applies to a session fixture reached through
  `pytest_plugins`, and to the session-scoped builtins (`tmp_path_factory`, `tmpdir_factory`,
  `cache`, `pytestconfig`). Narrower scopes are unchanged.
- **A conftest reached under two path spellings is one module again on Windows.** The
  content-cache key was case-preserving while the module cache was case-insensitive, so a
  single conftest could produce two fixture blocks, silently reintroducing the per-file
  duplication the fix above exists to remove.
- **`approx`'s comparison table reaches the assertion output.** A failing
  `assert x == approx(y)` printed the generic explanation while the
  `Index | Obtained | Expected` table pytest prints sat unreachable inside the port.
- **Traceback statement ranges match pytest's for compound statements.** A frame stopped on
  a `with`/`for`/`if`/`try` header used to render the entire block onto one traceback line,
  and the longer the block the worse it got.
- `@parametrize` on a **class** now applies to its methods.
- `mock.patch`-injected arguments are no longer mistaken for fixture requests
  (pytest's `num_mock_patch_args`).
- `pytest_plugins = "..."` in a conftest now registers that module's fixtures.
- `request.node`, `request.applymarker`, `request.instance`, `request.cls`,
  `request.function`, `request.module` and `request.path` exist.
- `@mark.usefixtures` is honoured by the fixture closure.
- **Non-coroutine awaitables are awaited.** The guard is now pytest's duck-typed
  `hasattr(result, "__await__")` rather than `inspect.iscoroutine`, so a test (or a fixture)
  handing back a `Future`, a task wrapper or any custom awaitable is run instead of silently
  dropped. A returned *async generator* is a failure, with pytest's own message.
- `-v`'s percent column is over the tests the run *selected*, so a `-x` run stops short of
  100% instead of claiming it finished. That is pytest's `session.testscollected` denominator.
- `deprecated_call()` accepts `FutureWarning`, pytest's third deprecation category, which
  numpy and pandas both use heavily.

- **`monkeypatch` matches pytest's `MonkeyPatch` where suites reach into it.** Found by running
  flask's suite. `delenv(name, False)` and `delitem(d, key, False)` take `raising`
  positionally; `setenv`/`delenv` are undone from `_setitem`, in pytest's order; undo restores
  the whole of `sys.path` after `syspath_prepend`, so paths the code under test added are
  dropped too; and `_pytest.monkeypatch` exports the fixture's own class and the `notset`
  sentinel (it was a placeholder class that could not be instantiated).
- **`--deselect NODEID_PREFIX` runs natively.** It used to hand the whole session to
  pytest. Tests whose node id starts with a prefix are dropped and counted as deselected,
  as pytest counts them, in a run and under `--collect-only`.
- **`--ignore PATH` and `--ignore-glob PATTERN` run natively.** Either used to hand the
  whole session to pytest. The walk skips a file or directory that equals an ignored path
  or matches an ignored glob, as pytest's does.
- **pytest-timeout's `timeout` mark runs natively.** A test marked `timeout(N)` used to send
  the session to pytest when the plugin was installed. The mark now bounds the test as the
  plugin does: a failure where `SIGALRM` exists, and on Windows or with `method="thread"`
  the worker process ends. The `timeout` and `timeout_method` ini keys and `PYTEST_TIMEOUT`
  are honoured the same way. `--timeout`, `session_timeout` and `timeout_func_only` still
  hand off.
- **`pytest_generate_tests` runs natively.** A conftest defining it used to hand the session
  to pytest, and one written in a test module or on a test class was silently ignored, so
  its tests were collected without their parameters. The hook now runs at all three
  levels with a `metafunc` that answers `fixturenames`, `function`, `cls`, `module`,
  `config`, `definition` and `parametrize`, and the ids come out in pytest's order.
  `metafunc.parametrize(scope=...)` with a scope wider than the function still hands off.
- **anyio tests run natively.** With anyio installed, an `async def` test marked `anyio`
  used to send the whole session to pytest. It now gets the `anyio_backend` fixture as
  under pytest (ids like `test_x[asyncio]` and `test_x[trio]`), and the test and its async
  fixtures run on anyio's own test runner for that backend, trio included.
  `anyio_mode = auto` and the `free_tcp_port` family of fixtures still hand off.
- **rustest's import hook no longer makes a blocking call for each import.** It called
  `os.path.abspath` on every module found, which blocking-call detectors such as
  blockbuster reject when a lazy import happens inside a running event loop.
- **pytest-env runs natively.** With the plugin installed, the `env` ini lines (with their
  `D:` and `R:` flags) or the `[tool.pytest_env]` table set the environment before any
  worker starts, as pytest-env 1.2.0 does. It used to hand the session to pytest.
- **Seven more installed plugins no longer hand the session off on sight.**
  pytest-rerunfailures, pytest-benchmark, pytest-repeat, pytest-order and pytest-socket are inert until
  something uses them, so a session stays with rustest until a selected test carries their
  mark (`flaky`, `benchmark`, `repeat`, `order`, `disable_socket` and its siblings) or requests their fixture, or a flag or ini
  key of theirs asks for the behaviour. pytest-sugar and pytest-instafail only change
  terminal output.
- **More of `config` is answered in a conftest hook.** `config.inicfg` (the config file's raw
  values), `config.stash` and its older spelling `config._store` no longer hand the session
  to pytest, and a hook may read the names of a parametrized test's marks
  (`{m.name for m in item.iter_markers()}`).
- **Unregistering pytest's logging plugin stays with rustest.** A fixture that calls
  `pytestconfig.pluginmanager.unregister(name="logging-plugin")` and registers it again
  afterwards, so no handler of pytest's sits on the root logger, no longer hands off.
  Any other use of the plugin manager inside a test still does.
- **Free-threaded Python stays free-threaded.** Importing rustest's Rust extension on a
  free-threaded build (3.14t) turned the GIL back on in rustest's main process, with
  CPython's warning. The extension now declares that it runs without the GIL. Tests
  already ran in workers with the GIL off.
- **A first run splits a large test file across workers.** Splitting a costly file used
  to need the duration record a previous run leaves, so a first run (and a CI job with
  no cached `.rustest_cache`) kept such a file on one worker. With no record at all, a
  file that is more than one worker's share of the suite by size is now split evenly by
  test count. Once a record exists it decides, as before.
- **A session that had to be handed to pytest starts there the next time.** rustest
  used to collect, and sometimes half run, such a suite on every invocation before
  starting over under pytest (flask: about 12 s against pytest's 5 s). The reason is now
  remembered in the cache directory and reused while the arguments, the rustest and
  Python versions and every `.py` and config file under the rootdir are unchanged.
- **`-n 1` on a handed-off session runs plain pytest**, not pytest-xdist with a single
  worker, which starts noticeably slower for the same result.
- **Four mark shapes pydantic's suite uses now work as in pytest**:
  `pytestmark = pytest.mark.parametrize(...)` on a module or class parametrizes every test
  under it; `ids=` takes any iterable (`ids=CASES.keys()`); `skipif` takes several
  conditions and skips when one holds; `from _pytest.mark import Mark, MarkDecorator`
  imports the real classes, with no import-time warning.
- **A session handed to pytest with rustest's own choice of xdist workers pins
  `PYTHONHASHSEED`** (when unset), so a suite that parametrizes from a set collects the same
  ids in every worker. A user's own `-n` or seed is left alone.
- **A hand-off under `-p no:cacheprovider` no longer passes `-o cache_dir`**, which pytest 9
  refuses as an unknown option; and a user's own `-o cache_dir=` now reaches pytest.
- **`doctest_namespace` is provided**: an empty session dict, as in pytest. rustest runs
  no doctests, but a suite whose autouse fixture fills it (networkx) errored on every test.
- **Stacked `parametrize` numbers duplicate ids per decorator**, as pytest does:
  `@parametrize("y", [1, 2])` over `@parametrize("x", ["a", b"a"])` gives `[a0-1]`, where
  rustest gave `[a-1_0]`. Found on urllib3's suite, where 240 node ids differed.
- **`config.getoption(name, default=X)` returns `X` for an option nobody declared**, as
  pytest does. A conftest hook that asked this way sent the whole session to pytest, and
  under `--no-pytest-fallback` the hook did not run at all.
- **A worker process that dies no longer names a passing test as the crash.** Results are
  buffered, so the message now says the crash is at or shortly after the named test.
- **Long parametrize values get pytest 9.2's ids.** From pytest 9.2 an auto-generated id for a
  `str` or `bytes` value over 100 characters is `<argname><index>`. rustest follows the
  installed pytest: the short id from 9.2 on, the full value before. The
  `parametrize_long_str_id_strategy` ini option is not read; only its default applies.
- **A test or fixture that reads `config.pluginmanager` hands the session to pytest** instead
  of failing with `AttributeError`.
- **`request.fixturenames` works inside a fixture** (#144). It existed on the item only, so
  a fixture reading it raised `AttributeError`.
- **Linux aarch64 and musllinux wheels** (#152, matrix from #153). An aarch64 container or an
  Alpine image no longer builds rustest from source.
- **`request.node.funcargs` is the closure's values**, filled in as each fixture is set up,
  as pytest's `item.funcargs` is.
- **A fixture's finalizers run even when its setup failed.** A finalizer registered with
  `request.addfinalizer` before the fixture raised was dropped; pytest schedules it anyway.
- **An xfail mark applied after setup counts.** `request.applymarker(pytest.mark.xfail(...))`
  from a fixture or from the test body was recorded and ignored, so the test reported FAILED
  (or passed) where pytest reports XFAIL (or XPASS): pytest evaluates the marks again around
  the call, and now so does rustest.
- **A `pytest_plugins = ["pytester"]` test module hands the session to pytest** instead of
  failing to collect: pytester is pytest's in-process runner.
- **The pytest fallback's report counts deselected tests under pytest-xdist** (it reported 0).
- **`-p no:NAME` is no longer reported as an ignored option**: it is honoured.
- **`@pytest.mark.asyncio` on a class no longer breaks its static and class methods.** The
  mark was copied onto the class's coroutine members by re-setting them on the class, which
  turned a `@staticmethod async def` helper into a method that received `self` and failed
  collection for a `@classmethod` one. `-o cache_dir=PATH` is honoured too.
- **`--collect-only --lf` and `--ff` list what pytest lists.** `--lf` printed the whole
  collection. pytest's last-failed filter acts in two places and depends on whether a
  failure was recorded at module level, so a reimplementation was wrong in three probed
  shapes; the session is now handed to pytest (with the reason on stderr), or refused with
  exit 4 under `--no-pytest-fallback`, until the engine applies its own last-failed logic.
- **String `skipif` conditions skip, and a bare `skip` says what pytest says.**
  `@pytest.mark.skipif("sys.platform == 'win32'")` was evaluated when the decorator ran and
  stored as a bare boolean, which the worker then rejected for having no reason. Marks now keep
  their arguments as written and the worker evaluates them at run time. A bare `@pytest.mark.skip`
  reports `unconditional skip`. A string condition on a class no longer sees the class's own
  attributes, as in pytest.
- **pytest's generic classes subscript as runtime annotations.** `pytest.CaptureFixture[str]`, `pytest.ExceptionInfo[E]`, `FixtureDef`, `CallInfo`, `RaisesExc`, `RaisesGroup` and `StashKey` raised `TypeError` when the annotation was evaluated.

### Known gaps

> **Rewritten in the Phase 4 convergence wave, because the list had drifted into being
> wrong.** It offered `--v1` as an escape from an engine that no longer exists, listed eight
> fixtures that are provided, said `pytest.exit()` does nothing three bullets below a Fixed
> entry saying it stops the session, and called `pythonpath` unread and `rustest.run()` a v1
> entry point. A stale limitations list is worse than none: a reader routes around a problem
> that was fixed, and trusts the entries that are still wrong. Every bullet below was
> re-probed against pytest 8.4.2.

- **A `path::node::id` argument selects the *file*, not the node, and does so silently.** This is the
  gap most likely to bite, because copying a node id out of a failure report and re-running
  it is pytest muscle memory, and `short test summary info` and `--llm`'s `id` field both
  hand you one. Measured against pytest 8.4.2 on the same five-test file: pytest resolves
  `test_mixed.py::test_a` to that one test, and answers a *bogus* id with
  `collected 0 items` / `no tests ran`. rustest ignores everything after `::` in a path
  argument and runs **all five**, including for the bogus id, so a CI line aimed at one
  test quietly runs the file, and can go red for a neighbour or green for a test that no
  longer exists. *Workaround:* select with `-k` instead, which does understand the
  parametrized id: `rustest test_mixed.py -k "2-4"` deselects the other two. Node ids
  themselves are byte-identical to pytest's; it is only *selection by* them that is missing.
- **No plugin system and no hook system.** By design. A `conftest.py` that defines hooks
  loads fine and its *fixtures* are used; its hooks are ignored. See
  `user_guide/pytest-plugins.md` for what replaces the ten most popular plugins.
- **No item reordering**, and the visible symptom is a *setup-count* difference rather than
  an ordering one. pytest groups tests that share a higher-scoped parametrized fixture
  (`_pytest/fixtures.py::reorder_items`); that pass needs the whole session's item list,
  which a per-file worker does not have. Two tests sharing a module-scoped
  `params=["a", "b"]` fixture cost **2** setups under pytest (grouped) and **4** here
  (interleaved), both measured, so anything the fixture accumulates is reset twice as
  often. Node ids stay correct; the collected *order* differs, which is what an id
  comparison sees.
- `session`/`package` scope is per **worker**, not per run: a worker is handed a subset of the
  files, so a suite spread over several workers gets one session-fixture instance per worker
  process. That is pytest-xdist's contract, and `-n 1` gives pytest's exactly. `package`
  scope is additionally not torn down at the package boundary. A *parametrized* fixture above
  function scope is still re-set-up per file, because its value-cache key carries the
  parameter.
- **Nine fixtures are still not provided**: `capsysbinary`, `capfdbinary`, `capteesys`,
  `doctest_namespace`, `pytester`, `testdir`, `record_property`, `record_testsuite_property`
  and `record_xml_attribute`. Requesting one is a loud error naming the fixture, never a
  silent skip. Everything else pytest ships is here: `capsys`, `capfd`, `caplog`, `cache`,
  `mocker`, `monkeypatch`, `pytestconfig`, `recwarn`, `request`, `tmp_path`,
  `tmp_path_factory`, `tmpdir` and `tmpdir_factory`.
- **No `pytest_generate_tests` hook.** Decorator metadata (function *and* class level) and
  fixture `params=` are the only sources of parametrization.
- **No `xfail_strict` ini and no `--runxfail`.** The `strict=` *keyword* on the mark works,
  including strict xpass; only the ini and the flag are missing.
- **No warnings channel.** pytest's own diagnostics (the `PytestCollectionWarning` for a
  class with `__init__`, the "usefixtures() without arguments has no effect" note) are not
  printed, and neither `-W` nor the `filterwarnings` ini is honoured. The *behaviour* in each
  case matches pytest; only the message is missing.
- **`PYTEST_ADDOPTS` is not read.** The `addopts` *ini* is applied (pytest's
  `Config._preparse`); options exported into the environment are not.
- **A test that introspects the `pytest` module's identity cannot pass.** rustest installs
  its own implementation under that name, so a test asserting on the real module object
  (rather than using its API) is structurally out of reach. Exactly one test in the
  sixteen-suite sweep does this.
- **No `xdist_group` equivalent**, and worker distribution is at **file** granularity. A
  suite sharing a database, a port or a filesystem path across files needs `-n 1`.
- **Async tests sharing a loop scope run sequentially**, but so do pytest's. pytest-asyncio
  drives each coroutine through `asyncio.Runner.run`, which cannot be re-entered; probed on
  pytest-asyncio 1.2.0 with two tests each awaiting `asyncio.sleep(0.30)` on one
  session-scoped loop, the second started 3 ms *after* the first finished. This is listed so
  it is not mistaken for a divergence: `loop_scope` itself is implemented.
- **Reporting-only flags are accepted and ignored**, each with a line on stderr naming it:
  `-r<chars>`, `--tb=...`, `--durations=...`, `--strict-markers`/`--strict-config`/`--strict`,
  `-p`/`-p no:`, `--import-mode=...`, `--showlocals`/`-l`, `--full-trace`. Anything *not* on
  that list is still a usage error, because a flag that changes what runs must never be
  ignored quietly.

Two entries this list used to carry are gone, and both were sharp: **`pythonpath`** is now
read (`type="paths"` and all) and applied to the worker's `sys.path` before anything is
imported, so a `src/` layout works with no editable install; and **capture is no longer
uniformly stream-level**: `capsys` redirects `sys.stdout`/`sys.stderr` exactly as pytest's
does, while `capfd` redirects the file descriptors and does catch a subprocess or a C
extension (probed both ways against pytest).

- **pytest's "Unknown config option" warning** for an unknown key in a config file is not
  printed; the run is otherwise the same.
- **Selecting a class that contains no tests exits 4** (`ERROR: not found`) where pytest exits 5
  (no tests collected). Loud, and never runs the wrong tests.
- **pytest 9's `strict_config` and `strict_parametrization_ids`**, set directly or through
  `strict = true`, are not implemented: a config warning stays a warning, and duplicate
  parametrize ids are made unique, where pytest 9 errors on both. A project whose pytest 9 run
  is clean under them is unaffected.

### Performance

**Not what this release was about**, and reported here rather than advertised. The rewrite
bought compatibility; the numbers below are where speed happens to stand as a result, stated
with their bounds rather than as a headline multiplier. Deeper performance work is planned
for a later release. Full method, per-suite table and caveats in
`user_guide/performance.md`.

- **1.2x to 5.7x** wall-clock across sixteen real open-source pytest suites, run
  sequentially on one machine, each target's two runners one after the other.
- **1.3x** aggregated over all sixteen, a figure dominated by one suite that is
  almost entirely its own test bodies. **2.74x** across the other fifteen.
- **~37x** on warm collection and **~8x** on marginal per-test framework overhead
  (500 files / 5,000 tests: 8.39s → 227.6ms, and 933.6µs → 117.9µs per test).
- **4.0x** on the 5,000-test synthetic baseline (pytest 8.30s, rustest 2.07s).
- Any speedup is bounded by a suite's *framework share*, the fraction of wall clock that
  is not the user's own code. That fraction is measured per suite in the performance guide,
  and it is why a 1.2x on one suite and a 5.7x on another can be the same result.
- **The marginal-overhead figure is noisy on a loaded machine** and should not be quoted
  from a single reading: a byte-identical control build reported 93.6, 61.9, 37.1, 94.1,
  16.0 and 37.0 µs/test across six consecutive runs during one investigation.

### Documentation

- The site moved from zensical/MkDocs to a small in-repo build (`scripts/build_site.py`):
  markdown-it for the pages, Tailwind's standalone binary for styling, and no Node or Quarto.
  Content lives in a flat `user_guide/` directory; the API reference is **generated** on every
  build from `python/rustest`'s docstrings by griffe, replacing five hand-maintained pages that
  had drifted from the signatures. Pages that show a run play a real terminal recording.
- A new home page: a one-line way to try rustest on your own project
  (`uv run --with rustest rustest`, with pip as the alternative), measured
  first-run and after-one-edit times for sixteen real suites with both runners on the same
  worker count, and the plugins rustest makes unnecessary. The guide is roughly a third of
  its former length, and every install command shows uv first.
- A documented way off pytest: once rustest runs a whole suite itself, switch the imports to
  rustest's and drop pytest and its plugins (pytest compatibility, "Dropping pytest"). The
  guide's examples use rustest's API throughout.
- Every restatement of the old **"8.5x average, up to 19x"** figure is gone. It was a
  measurement of the *v1* engine, which no longer exists, and it had propagated across six
  pages and the README hero.
- CI's documentation-code-block gate widened from four subdirectories to the whole site.
  That immediately caught 36 broken examples on pages that had never been tested.
- **The gate itself was rebuilt to execute for real** (see "Breaking changes: documentation
  code block execution" above). The old mechanism wrapped each block in a function and called
  it, so a `def test_*` inside a block was defined and never invoked; 303 tests passed under
  that mechanism on this repository's own docs, 596 pass under the real one — nearly double,
  because previously invisible test bodies now run, and 109 of them turned out to be broken.
  `user_guide/markdown-testing.md` was rewritten to match.
- `pytest-plugins.md` no longer tells readers that rustest cannot run tests in parallel and
  that they should keep using pytest-xdist. `-n` has shipped for the whole of this arc.

### Reconciliation with 0.17.0 and 0.18.0

This branch forked before 0.17.0 and does **not** carry those tags, so this section exists so
that nothing shipped on the release line looks dropped when the two histories meet. Every
user-facing fix in 0.17.0 and 0.18.0 was checked against this engine, one at a time. 36
items: **19 moot under the new engine, 8 ported, 9 deferred**. The full evidence table is in
`RELEASE-CHECKLIST.md`.

- **0.18.0's `--llm` (#128) is ported**, flag surface intact, payload rebuilt on the new report
  at schema version 2. See the entry under **Added** above.
- **0.17.0's twelve pytest-compat fixes (#124, closing #118/#120/#121) are all covered**, and
  most of them by code that goes further than the fix did. Indirect parametrization, class-level
  `indirect` propagation, session-scoped async fixtures on the session loop,
  `asyncio_default_*_loop_scope` from the ini, `setup_method`/`teardown_method` on plain
  classes, class-method fixtures sharing the test's instance, `getfixturevalue()` on async
  fixtures, `@patch` tests running instead of being skipped, `xfail` with `strict`/`condition`,
  and relative imports from nested packages: each is implemented here as a port of the pytest
  source rather than as a targeted patch, and each has its own entry above or its own pin.
  Two of the twelve have **no counterpart on purpose**: "test parameters resolve before
  autouse" was a v1 workaround and pytest's order is the opposite one (autouse first, then a
  scope sort), which is what this engine does; and "autouse fixtures included in loop-scope
  auto-detection" patched a rustest-invented heuristic that does not exist here, because loop
  scope comes from the mark and the ini exactly as in pytest-asyncio.
- **0.17.0's async event-loop shutdown fix (#122) is structurally unnecessary here.** It
  hand-rolled cancel-all-tasks, `gather(..., return_exceptions=True)` and `shutdown_asyncgens`
  around `loop.close()`. This engine closes every loop through `asyncio.Runner.close()`, whose
  stdlib implementation does all of that *and* `shutdown_default_executor()`, and registers the
  close on the scope's teardown bucket at loop creation, so it happens by construction rather
  than at two hand-placed call sites.
- **0.17.0's deduplication refactor (#123) is already here**, commit for commit: this branch
  carries the eleven original commits that 0.17.0 shipped as one squash.
- **0.17.0's documentation-accuracy pass (#126) is partly re-authored rather than taken.** The
  feature-status half is applied (`-m` is no longer described as planned, and the worker-count
  flag is no longer spelled `-j`, it is `-n`), but its console-output half could not be: the
  replacement text it introduced is v1's spinner-and-progress-bar rendering, which this engine
  does not produce either.

**Nothing was dropped silently.** The nine items this arc deliberately did *not* carry
across are enumerated, with their reasons, in the "Deferred from the 0.17/0.18 delta" table
in `RELEASE-CHECKLIST.md`.

## [0.18.0] - 2026-07-24

### Added

- **`--llm` JSONL output mode**: `--llm` now emits machine-readable JSONL (one JSON object per line) optimized for LLM coding agents, replacing the earlier plain-text format
  - Signal-only: a `meta` header, one line per failure/collection error, and a `summary` sentinel line last; passing and skipped tests are counted in `summary` to keep output minimal
  - Deterministic (buffered and sorted) for stable prompt caching and diffs; no ANSI, no Unicode, ASCII-only
  - Canonical re-runnable node IDs, first-class `expected`/`actual`, and a `rerun` list of failures to reproduce
  - `-v` adds the failing code line and per-skip lines; `-vv` adds the traceback frame chain
  - Captured stdout/stderr attached per failure, tail-truncated to 50 lines (`stdout_omitted`/`stderr_omitted`); `--llm-full` disables truncation
  - `--llm-schema` prints the versioned JSON Schema for the output and exits

## [0.17.0] - 2026-04-06

### Fixed

- **Pytest Compatibility - Indirect Parametrize**: Fixed `indirect=True` in `@pytest.mark.parametrize` to pass values via `request.param` instead of treating them as fixture names
  - Also fixed class-level `@parametrize(indirect=[...])` not propagating to test methods

- **Pytest Compatibility - Async Event Loop Management**: Fixed multiple event loop issues causing "attached to a different loop" errors
  - Session-scoped async fixtures now use the session event loop instead of the test's function loop
  - Function-scoped async fixture teardowns now use the test's effective event loop scope
  - Added support for reading `asyncio_default_test_loop_scope` and `asyncio_default_fixture_loop_scope` from `pyproject.toml` `[tool.pytest.ini_options]`
  - Autouse fixtures are now included in loop scope auto-detection

- **Pytest Compatibility - Test Class Support**: Fixed several class-based test issues
  - `setup_method()` and `teardown_method()` are now auto-called for plain test classes
  - Class-method fixtures (`@pytest.fixture` on methods) now share the same instance as test methods
  - `teardown_method()` runs in a `finally` block to ensure cleanup on failure

- **Pytest Compatibility - Fixture Resolution**: Fixed fixture resolution ordering and async support
  - Test parameter fixtures now resolve before autouse fixtures, matching pytest's scope-ordered resolution
  - Autouse fixtures are sorted by scope (session first) before resolution
  - `request.getfixturevalue()` now supports async and async generator fixtures

- **Async Event Loop Lifecycle**: Fixed improper event loop shutdown causing resource leaks and performance regression in `--pytest-compat` mode (#122)
  - `close_event_loop` now awaits pending task cancellation before closing, ensuring async resources (DB connections, sockets) are properly released
  - `close_event_loop` now calls `shutdown_asyncgens()` so async generator fixture `finally` blocks execute
  - Function-scoped event loops are now explicitly closed after each test instead of leaking until GC

- **Pytest Compatibility - Decorator Support**: Added support for `unittest.mock.patch` and `@mark.xfail`
  - `@patch` decorated tests now run correctly in `--pytest-compat` mode instead of being skipped
  - `@mark.xfail` failures are treated as expected, with `strict` and `condition` support

- **Pytest Compatibility - Module Loading**: Fixed relative import resolution in test packages
  - Corrected `__package__` assignment in `ensure_parent_packages_loaded` for nested `__init__.py` modules

### Changed

- **Code Deduplication**: Surgical refactoring to eliminate redundant code across Rust and Python layers (#123)

### Docs

- **Documentation Accuracy**: Fixed outdated console output examples and inaccurate feature status indicators (#126)

## [0.16.2] - 2026-03-30

### Fixed

- **Pytest Compatibility**: Fixed three critical compatibility issues discovered during testing of popular Python projects
  - **Underscore-Prefixed Fixtures**: Fixed fixture discovery to properly detect underscore-prefixed fixtures (e.g., `_patch_for_completion` in click)
  - **_pytest Stub Modules**: Added stub modules for `_pytest` internal API compatibility (10 stub modules, only active with `--pytest-compat`)
  - **Config Fixtures**: Added `rustestconfig` and `pytestconfig` fixtures for configuration access

### Added

- **Pytest Migration UX**: Smart detection of pytest usage with helpful migration guidance
  - Detects `@pytest.fixture` in conftest.py and test files, suggesting `--pytest-compat` mode
  - Fast text scan for `import pytest` / `from pytest import` before collection begins
  - Enriched "Unknown fixture" error messages with `--pytest-compat` hint when pytest fixtures are detected
  - Caveat about compat mode limitations included in warning messages
- **Test Coverage**: Added 13+ new test cases for config fixtures and 12+ Rust unit tests for pytest import detection
- **Validation Testing**: Validated fixes against 24 popular Python projects (click, httpx, pytest-asyncio, flask, pydantic, etc.)

## [0.16.1] - 2025-12-05

### Added

- **Collection Feedback**: Visual feedback during test collection process
  - Shows live spinner with progress updates as files are discovered
  - Displays collection summary with file count and duration
  - Helps users understand that rustest is working when scanning large codebases
  - New collection events: `CollectionStartedEvent`, `CollectionProgressEvent`, `CollectionCompletedEvent`

### Fixed

- **Fixture Discovery**: Fixed named fixture discovery in conftest.py files
  - Fixtures with `name` parameter on `@fixture` decorator are now correctly registered under their custom name
  - Applied `extract_fixture_name()` consistently across all fixture loading functions
  - Improved error messages for unknown fixtures to list all available fixtures alphabetically

- **Test Cancellation**: Fixed Ctrl+C responsiveness during test execution
  - Added signal checking at strategic points in Rust execution loop
  - Tests can now be cancelled with Ctrl+C at any time during execution
  - Graceful termination with proper KeyboardInterrupt propagation

### Changed

- **Collection Performance**: Optimized test collection speed with parallel discovery
  - Parallel file discovery using rayon for concurrent directory traversal
  - Consolidated conftest discovery to single parallel pass (eliminates redundant walks)
  - Optimized Python introspection using `__code__.co_varnames` instead of `inspect.signature()`
  - Optimized function type detection using `__code__.co_flags` for faster checks

## [0.16.0] - 2025-12-03

### Added

- **Parallel Async Test Execution**: Performance improvement for async tests with shared event loop scopes
  - Tests that share the same event loop scope (class, module, or session) now run concurrently using `asyncio.gather()`
  - Speeds up I/O-bound async tests (10x+ in many cases)
  - Automatic batching of tests by loop scope for optimal parallelization
  - Respects fixture scopes and boundaries (shared fixtures resolved once, function fixtures per-test)
  - Graceful error handling with `return_exceptions=True` for fault tolerance
  - Falls back to sequential execution in fail-fast mode
  - A test suite of 40+ tests covering edge cases, error isolation, and concurrent fixture access

- **Per-Test Timeout Support**: Built-in timeout functionality for async tests without external plugins
  - New `timeout` parameter for `@mark.asyncio()` decorator: `@mark.asyncio(timeout=5.0)`
  - Each test's timeout is independent - timeouts don't affect other parallel tests
  - Implemented via `asyncio.wait_for()` for clean cancellation handling
  - Works with both sequential and parallel async execution
  - Supports integer and float timeout values
  - Validation with clear error messages for invalid values (negative, zero, non-numeric)
  - Combines with the loop_scope parameter: `@mark.asyncio(loop_scope="module", timeout=10.0)`

- **Test Coverage**: Expanded test suite
  - New `tests/test_regression_bugs.py` for tracking and preventing bug regressions
  - New `tests/test_fixture_dependency_chains.py` for complex fixture dependency testing
  - New `tests/test_parametrize_data_types.py` for parametrization edge cases
  - Expanded `python/tests/test_builtin_fixtures.py` with edge case coverage
  - Expanded `python/tests/test_cli.py` with return code and edge case tests
  - Total test count increased to 850+ tests

- **Async Testing Documentation**: Documentation overhaul for async testing
  - New "What is Async?" section for beginners with clear explanations
  - Detailed "Built-in Timeout Support" section highlighting feature advantages
  - Timeout best practices and common pitfalls documentation
  - Performance comparison tables showing advantages over pytest-asyncio
  - Migration guide with before/after examples for pytest-asyncio users
  - Updated best practices recommending timeout usage for all async tests

### Fixed

- **Thread-Local Safety**: Improved ACTIVE_RESOLVER thread-local safety with pointer verification
  - Added release-mode assertion for resolver stack integrity (upgraded from debug_assert to assert)
  - Prevents potential memory safety issues in multi-threaded contexts

- **Parametrized Fixture Bounds Checking**: Added bounds checking for parametrized fixture resolution
  - Prevents panics when accessing fixture parameters out of range
  - Better error handling for edge cases in fixture parametrization

- **Class Cache Management**: Clear class cache on package boundary changes
  - Ensures proper cache invalidation when moving between test packages
  - Prevents stale fixture data from affecting subsequent tests

- **MonkeyPatch Validation**: Fixed `MonkeyPatch.setattr()` to validate dotted paths
  - Now correctly rejects paths without at least one dot
  - Provides clear error messages for invalid attribute paths

- **Type Comparison Flexibility**: Relaxed `approx.py` type strictness
  - Allows list vs tuple comparison for better pytest compatibility
  - More forgiving numeric comparison behavior

### Changed

- Async test execution strategy now prioritizes parallel execution for shared loop scopes
- Error handling in async batch execution now uses `BaseException` instead of `Exception` for proper cancellation support
- Documentation now emphasizes parallel execution and timeout as key differentiators from pytest-asyncio

## [0.15.0] - 2025-12-02

### Added

- **Event Stream Architecture with Rich Terminal Rendering**: Complete redesign of the test output system for real-time feedback
  - Event-based architecture enabling multiple output consumers (terminal, VS Code, JSON, etc.)
  - Terminal output using the rich library, with progress bars
  - Real-time file-level progress indicators showing test execution status
  - Compact progress display with green checkmarks (✓) for passing files, red (✗) for failures
  - Live progress percentage and test counts with duration tracking
  - Automatic terminal width adaptation for responsive display
  - Foundation for parallel test execution and IDE integrations

- **Async Event Loop Detection**: Automatic event loop management for async tests and fixtures
  - Automatic loop scope detection based on fixture dependency analysis
  - Tests automatically use the widest async fixture scope (function → class → module → session)
  - Eliminates "Task got Future attached to a different loop" errors
  - Session-scoped async fixtures work with function-scoped tests
  - Explicit control available via `@mark.asyncio(loop_scope="...")` when needed
  - Pytest-asyncio compatible with better automatic defaults
  - Beginner-friendly documentation in `docs/async-event-loops.md`

- **Native Fixture Resolution**: Fixture resolution integrated into the Rust execution engine
  - `request.getfixturevalue()` now calls directly into Rust backend for improved performance
  - `@mark.usefixtures` eagerly resolves specified fixtures in Rust execution layer
  - Generator fixtures fetched via `getfixturevalue` correctly trigger teardown logic
  - Fixture request gained nodeid and marks support
  - Thread-safe fixture resolver activation for concurrent access

- **Nested Conftest Discovery**: Fixture discovery for nested project structures
  - Automatically loads ancestor conftest.py files for nested test directories
  - Async autouse fixture support in nested conftest files
  - Proper fixture scope resolution across directory hierarchies
  - `RUSTEST_RUNNING` environment variable for detecting rustest execution context

- **Advanced CLI Output Control**: Flexible output formatting options for different environments
  - `--color` flag with three modes:
    - `auto` (default): Colors ON locally, OFF in CI environments
    - `always`: Force colors ON everywhere
    - `never`: Force colors OFF everywhere
  - Automatic CI detection across all major providers (GitHub Actions, GitLab CI, CircleCI, Travis CI, Jenkins, etc.)
  - `--ascii` flag for ASCII-only output (PASS/FAIL/SKIP instead of Unicode symbols)
  - Clean, readable logs in CI without manual configuration

- **VHS Demo Recording Infrastructure**: Automated terminal demo generation for documentation
  - VHS tape files for generating terminal recordings
  - Automated regeneration in CI when output code changes
  - Multiple output formats (GIF, PNG, WebM)
  - Task runner integration (`poe demos`)

### Changed

- Pytest compatibility banner now uses rich Panel formatting for consistent styling
- Event loop creation strategy changed from isolated per-test to scope-based sharing
- `@mark.asyncio` decorator no longer wraps functions; only applies metadata for Rust execution layer
- Output rendering moved from Python to event-stream architecture for better performance
- Improved test output formatting with better error display during progress tracking

### Fixed

- **Multiple @parametrize Cross-Products**: Fixed cartesian product expansion when multiple `@parametrize` decorators are applied
  - Multiple decorators now correctly create cross-products of all parameter combinations
  - Example: `@parametrize("a", [1,2,3])` + `@parametrize("b", [4,5])` now creates 6 tests (3×2)
  - Previously only parameters from one decorator would be used
  - Indirect parameter lists from multiple decorators properly merged

- **Async Fixture Event Loop Isolation**: Fixed critical event loop mismatch bugs
  - Session-scoped async fixtures no longer cause "different loop" errors with function tests
  - Function-scoped async fixtures correctly reuse session event loops when needed
  - Class-based tests with `@mark.asyncio` no longer override smart loop detection
  - Fixed `@mark.asyncio` defaulting to `loop_scope="function"` inappropriately

- **skipif String Condition Evaluation**: `@mark.skipif` now correctly evaluates string conditions using module globals
  - String expressions like `skipif("sys.platform == 'win32'")` now work correctly
  - Condition evaluation uses proper module context

- **Fixture Name Extraction**: Corrected fixture name extraction from `@mark.usefixtures` arguments
  - Fixed regression in argument parsing for usefixtures decorator
  - Proper handling of fixture name lists

- **Rust Deprecation Warnings**: Updated to modern PyO3 APIs
  - Replaced deprecated `Python::with_gil` with `Python::attach`
  - Removed unnecessary `.clone()` on Copy types

- **Test Skip Detection**: Improved pytest-only test detection for rustest-native features
  - Loop scope detection tests properly skip when running with pytest
  - Integration tests correctly detect execution context
  - No more collection errors in pytest-compat mode

## [0.14.0] - 2025-11-24

### Added

- **Request Fixture Value Support**: Implemented `request.getfixturevalue()` for dynamic fixture resolution
  - Global fixture registry for runtime fixture lookup
  - Supports fixture dependencies and per-test caching
  - Clear error messages for async fixtures (use direct injection instead)
  - Fixes ~250 test failures in production pytest codebases
  - Thread-safe fixture registry access with proper locking

- **External Fixture Module Loading**: Support for loading fixtures from external Python modules
  - `rustest_fixtures` field in conftest.py (preferred, clear naming)
  - `pytest_plugins` field for backwards compatibility
  - Import fixtures from separate Python files for better organization
  - Supports all fixture types (sync, async, scoped, parametrized)
  - NOT a full plugin system - just simple Python module imports

- **Dynamic Marker Application**: Implemented `request.applymarker()` for runtime marker application
  - Apply markers conditionally based on fixture values or runtime conditions
  - Supports skip, skipif, xfail, and custom markers
  - Proper exception handling for test control flow (Skipped, XFailed, Failed)
  - Enables ~52 previously failing tests in production codebases

- **Class-level Parametrization**: Full support for `@parametrize` decorator on test classes
  - Parametrize all test methods in a class with the same parameters
  - Cartesian product expansion when combined with method-level parametrization
  - Matches pytest behavior for class and method parameter combinations

- **Documentation**: Fixture organization guides
  - New section on loading fixtures from external modules
  - Clear comparison between rustest_fixtures (preferred) and pytest_plugins (compat)
  - Clarification that this is NOT about pytest's plugin ecosystem
  - Examples showing directory structure and practical usage patterns

### Changed

- Skipped tests are now correctly counted as "skipped" instead of "failed"
  - Improved UX with accurate test categorization
  - Proper detection of both `rustest.decorators.Skipped` and `pytest.skip.Exception`

### Fixed

- **Error Message Display**: Fixed critical bug where error messages weren't shown for failing tests
  - Used `MultiProgress::suspend()` to properly display errors while progress bars are active
  - Errors now show: test name, file location, error type, code context, expected vs actual values
  - Users can now see WHY tests failed, not just that they failed

- **Async Fixture Support**: Implemented full async fixture support in pytest-compat mode
  - Async coroutine fixtures properly awaited using `asyncio.run()`
  - Async generator fixtures use `anext()` instead of `__next__()`
  - Async test functions automatically detected and awaited
  - Proper teardown handling for both sync and async generators
  - Mixed sync/async fixture dependency chains fully supported

- **Markdown Code Block Discovery**: Disabled markdown file discovery in pytest-compat mode
  - Prevents syntax errors from documentation examples
  - Markdown code blocks only discovered in rustest native mode
  - Improves compatibility with pytest test suites

- **@patch Decorator Handling**: Auto-skip tests using `@patch` decorator in pytest-compat mode
  - Clear skip message: "@patch decorator not supported. Use monkeypatch fixture instead."
  - Prevents confusing "Unknown fixture" errors
  - Points users to the monkeypatch alternative with migration examples

## [0.13.0] - 2025-11-22

### Added

- **pytest-mock Compatible Mocker Fixture**: Mocking support built in, with no pytest-mock dependency
  - `mocker.patch()` - Patch objects and modules
  - `mocker.patch.object()` - Patch object attributes
  - `mocker.patch.multiple()` - Patch multiple attributes
  - `mocker.patch.dict()` - Patch dictionaries
  - `mocker.spy()` - Spy on method calls while preserving behavior
  - `mocker.stub()` and `mocker.async_stub()` - Create stub functions
  - Direct access to `Mock`, `MagicMock`, `AsyncMock`, etc.
  - Automatic cleanup of all patches after test completion
  - Full pytest-mock API compatibility for easy migration

- **Indirect Parametrization**: Full support for fixture-based parametrization without pytest-lazy-fixtures plugin
  - `indirect` parameter accepts: `False` (default), `True`, `["param1", "param2"]`, or `"param"`
  - When `indirect=True`, parameter values are treated as fixture names and resolved
  - Enables clean patterns for fixture-based test variations
  - Example: `@parametrize("data", ["fixture1", "fixture2"], indirect=True)`

- **Fixture Renaming**: Support for `name` parameter in `@fixture()` decorator
  - Register fixtures under different names: `@fixture(name="client") def client_fixture(): ...`
  - Access fixture as "client" in tests instead of "client_fixture"
  - Full pytest compatibility for fixture naming patterns

- **Documentation Restructure**: Dual-audience documentation for beginners and pytest users
  - **New to Testing** section: Beginner-friendly progressive guides (why test, first test, basics, fixtures, parametrization, organizing)
  - **Coming from pytest** section: Migration guides, feature comparison, plugin replacements, coverage integration, limitations
  - Home page rebuilt with split-column Material Design cards for each audience
  - Coverage.py integration guide with CI/CD examples
  - Plugin replacement guide showing built-in alternatives
  - Honest assessment of unsupported features and trade-offs

### Changed

- **README Simplification**: Streamlined README to provide a concise, high-level overview
  - Condensed verbose sections into brief bullet points
  - Simplified performance benchmarks - reduced from 4 detailed tables to 1 summary table with link to full analysis
  - Streamlined Quick Start section with focused examples
  - Replaced detailed learning path lists with 4 key documentation links
  - Reduced overall README length by ~60% while maintaining all essential information
  - All detailed content remains available on the documentation site

## [0.12.0] - 2025-11-21

### Added

- **Fixture Parametrization**: Full pytest-compatible fixture parametrization support
  - `@fixture(params=[...])` decorator parameter for parametrized fixtures
  - Custom IDs with `pytest.param()` for better test identification
  - Callable `ids` parameter for dynamic ID generation
  - Cartesian product expansion when multiple parametrized fixtures are used
  - Support for all fixture scopes (function, class, module, package, session)
  - Works with yield fixtures and fixture dependency chains
  - `request.param` attribute for accessing current parameter value

- **pytest Compatibility**: Compatibility improvements reaching a 91.5% pass rate on real-world pytest test suites
  - `pytest.skip()` function for dynamic test skipping at runtime
  - `pytest.xfail()` function for marking expected failures
  - `pytest.fail()` function for explicit test failures
  - Fixed `pytest.mark.skipif()` signature to accept both positional and keyword `reason` argument
  - `@mark.asyncio` now accepts non-async functions, for pytest compatibility
  - Support for `argvalues` parameter name in `parametrize()` (pytest standard)

- **Built-in Fixtures**: Essential pytest fixtures
  - `caplog` fixture for capturing and asserting on logging output
    - Access to `records`, `messages`, `text`, and `record_tuples` properties
    - `set_level()` and `at_level()` methods for log level control
    - Context manager support for temporary level changes
  - `cache` fixture for persistent data storage between test runs
    - JSON-based storage in `.rustest_cache/` directory
    - Dict-style access with `get()` and `set()` methods
    - `mkdir()` for creating cache directories

- **Request Object**: Fixture metadata and configuration access
  - `request.node` object for test metadata and marker access
    - `node.name` and `node.nodeid` for test identification
    - `node.get_closest_marker(name)` for marker retrieval
    - `node.add_marker(marker)` for dynamic marker addition
    - `node.keywords` and `node.listextrakeywords()` for marker inspection
  - `request.config` object for configuration access
    - `config.getoption(name, default)` for command-line option access
    - `config.getini(name)` for ini configuration values
    - `config.option` namespace for attribute-style option access
    - `config.rootpath` for project root directory path

- **Markdown Testing Improvements**: Documentation testing with better error messages
  - Line numbers in codeblock test names (e.g., `codeblock_0_line_14`)
  - pytest-style display names for markdown tests (e.g., `file.md::codeblock_0::line_14`)
  - Clear error location display (e.g., "at file.md:L14:7")
  - Improved traceback formatting with descriptive filenames
  - HTML comment skip markers: `<!--rustest.mark.skip-->` (primary), `<!--pytest.mark.skip-->` and `<!--pytest-codeblocks:skip-->` (compatibility)
  - Documentation testing guide in CLAUDE.md

### Changed

- Improved pytest compatibility from ~70% to ~85% based on real-world testing
- Better error messages for markdown code block failures, with precise location information
- Simplified CI markdown testing configuration using bash brace expansion

### Fixed

- Fixed `pytest.mark.skipif()` signature mismatch that blocked pydantic and other projects
- Fixed infinite loop when testing markdown files containing `run()` examples
- Fixed documentation code blocks to be executable and validated in CI

## [0.11.0] - 2025-11-16

### Added

- **Rust-Based Output Formatting**: Complete rewrite of the output formatting system in Rust, for performance and responsiveness
  - Real-time file spinner output with progress indicators during test execution
  - All output formatting now implemented in Rust for faster rendering
  - Phase 1: Real-time spinner output for file processing feedback
  - Phase 2 & 3: Complete error formatting pipeline in Rust with Python cleanup

- **Pytest Compatibility Mode**: Better pytest compatibility for running tests
  - Improved compatibility with pytest's test discovery and execution patterns

### Changed

- Output formatting pipeline is now entirely Rust-based for improved performance
- Reorganized and optimized project structure with improved documentation
- Cleaned up temporary exploration files and proof-of-concept examples

### Fixed

- Fixed tests and linting issues following output formatting implementation

## [0.10.0] - 2025-11-12

### Added

- **Error Message Formatting**: Improved test failure output, with human-readable error presentation
  - Clear error headers showing exception type and message with visual indicators (red arrows)
  - vitest-style Expected/Received output with color coding for better clarity
  - pytest-style error formatting with code context showing 3 lines of surrounding code
  - Automatic frame introspection to extract actual vs expected values from Python assertions
  - Value substitution in assertion output (e.g., `assert result == expected` becomes `assert 42 == 100`)
  - Support for multiple error message patterns and comparison operators
  - Clickable file links in error messages (path:line format)

- **Improved Test Failure Reporting**: New verbose mode options
  - FAILURES summary section at the end of verbose output showing all failures together
  - Inline failure display during test execution for immediate feedback
  - Better visual hierarchy with color-coded output

### Changed

- Error formatting now parses Python tracebacks to present failures in a more debuggable format
- Rust code now inspects Python frames before they're lost to extract detailed error context

## [0.9.1] - 2025-11-12

### Added

- **Pytest-Compatible Directory Exclusion**: Test discovery now exactly mimics pytest's behavior for excluding directories, preventing tests from being discovered in virtual environments and build artifacts.
  - Implements pytest's default `norecursedirs` patterns: `*.egg`, `.*`, `_darcs`, `build`, `CVS`, `dist`, `node_modules`, `venv`, `{arch}`
  - Virtualenv detection via marker files:
    - `pyvenv.cfg` for standard Python virtual environments (PEP 405)
    - `conda-meta/history` for conda environments
  - Pattern matching compatible with pytest's fnmatch-style behavior
  - Excludes hidden directories (starting with `.`) automatically
  - A test suite of 21 tests covering all exclusion scenarios

### Fixed

- Test discovery no longer finds tests in `venv`, `.venv`, and other virtual environment directories when running `rustest` without a path argument
- Hidden directories (`.git`, `.pytest_cache`, etc.) are now properly excluded from test discovery

## [0.9.0] - 2025-11-12

### Added

- **Autouse Fixtures**: Implement pytest-compatible autouse fixture support, allowing fixtures to automatically execute for all tests in their scope without explicit request.
  - Autouse fixtures work across all scopes (function, class, module, session)
  - Support fixture dependencies for autouse fixtures
  - Documentation with examples for common use cases
  - Fully compatible with yield (setup/teardown) fixtures

### Changed

- Optimized CLI report batching to improve performance when processing large test suites

## [0.8.3] - 2025-11-12

### Fixed

- Prevented `mark.parametrize` from treating argument names as missing fixtures when values are provided directly, restoring expected behavior for fixture-using tests.

### Changed

- Clarified the accompanying regression tests with straightforward arithmetic scenarios and fixture usage so the decorator behavior is easier to follow.

## [0.8.2] - 2025-11-11

### Fixed

- Further fixing of auto path discovery to further mimic pytest behavior

## [0.8.1] - 2025-11-11

### Added

- **`pyproject.toml` pythonpath configuration support**
  - Automatically reads `tool.pytest.ini_options.pythonpath` from pyproject.toml
  - Makes rustest work identically to pytest for import path configuration
  - No more manual PYTHONPATH setup or wrapper scripts needed
  - Falls back to automatic detection if no configuration present
  - Example: Add `pythonpath = ["src"]` to your pyproject.toml

### Changed

- Import path discovery now prioritizes pyproject.toml configuration over auto-detection
- Project root detection now locates pyproject.toml files accurately

### Fixed

- Library root detection to properly find project root and apply pythonpath configuration

## [0.8.0] - 2025-11-10

### Added

- **Pytest Builtin Fixtures**: Added support for pytest's built-in fixtures including:
  - `tmp_path` and `tmp_path_factory` for temporary directory management with pathlib
  - `tmpdir` and `tmpdir_factory` for py.path compatibility
  - `monkeypatch` fixture for patching attributes, environment variables, and sys.path
  - Full fixture scope support (function, session)

- **Benchmark Suites**: Generate richer benchmark suites, with support for more pytest features and wider performance testing

### Changed

- Improved documentation with project logo and branding
- Test fixture infrastructure improved for pytest compatibility

## [0.7.0] - 2025-11-10

### Added

- **PYTHONPATH Discovery**: Automatic sys.path setup that mimics pytest's behavior. Eliminates the need for manual `PYTHONPATH="src"` configuration when working with projects using src-layout or flat-layout patterns.
  - Walks up from test files to find the project root (first directory without `__init__.py`)
  - Automatically detects and adds `src/` directories for projects using src-layout pattern
  - Path setup is integrated into the test discovery pipeline before module loading
  - Works transparently with both standard and src-layout project structures

- **Last-Failed Workflow Options**:
  - `--lf` / `--last-failed`: Rerun only tests that failed in the last run
  - `--ff` / `--failed-first`: Run failed tests first, then all other tests
  - `-x` / `--exitfirst`: Exit instantly on first error or failed test
  - These pytest-compatible options keep full API compatibility and use Rust-based caching

### Changed

- Integrated Rust-based caching system (`.rustest_cache/`) for fast test result tracking
- Test discovery pipeline extended to support filtering and reordering based on cache data
- Improved CLI argument parsing to support new workflow options

### Fixed

- Package import errors in src-layout and regular project structures by implementing automatic PYTHONPATH discovery
- Pytest fixture compatibility in integration tests by updating pytest discovery configuration

## [0.6.0] - 2025-11-10

(See previous releases for earlier changelog entries)
