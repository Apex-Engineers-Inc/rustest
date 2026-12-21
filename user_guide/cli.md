# CLI usage

`rustest` takes the arguments you already pass to pytest (paths, node ids, `-k`, `-m`, `--lf`,
`-x`) and reads your `addopts`, so your existing command line works unchanged. Parallel workers
(`-n`), async tests, `mocker` and `--cov` are built in. A session rustest cannot run is handed to
pytest whole, with one line saying why; see
[When rustest hands a session to pytest](pytest-compat.md#when-rustest-hands-a-session-to-pytest).

## Running tests

```bash
rustest                                  # everything under testpaths, or the current directory
rustest tests/ integration/              # one or more directories
rustest tests/test_math.py               # one file
rustest tests/test_math.py::test_add     # one test, by node id
python -m rustest tests/                 # the same, without relying on PATH
```

With no path, `testpaths` decides; with it unset, the current directory. An explicit `.` counts
as a path and suppresses `testpaths`, as under pytest. Markdown files run too once code blocks
are on; see [Markdown code blocks](#markdown-code-blocks).

### What gets collected

Files matching `test_*.py` and `*_test.py`. Like pytest, rustest skips hidden directories
(`.git`, `.venv`, ...), `venv`, any directory holding `pyvenv.cfg` or `conda-meta/history`,
`build`, `dist`, `*.egg`, `node_modules`, `CVS`, `_darcs`, `{arch}` and `__pycache__`. Your own
`python_files` and `norecursedirs` apply, and a path you name explicitly bypasses the list.

## Selecting tests

### By name (`-k`)

```bash
rustest -k "user and not export"
```

pytest's expression syntax: words with `and`, `or`, `not` and parentheses. A word matches if it
is a case-insensitive substring of any of:

- the test name, including a `[id]` suffix (`-k "test_p[1]"` selects one case)
- every enclosing class name
- the file's basename, including `.py`
- every directory in the file's path below the rootdir
- every mark the test carries

Add `--collect-only` (`--co`) to preview what an expression selects:

{{< termshow file="cli-select" autoplay="false" loop="false" >}}

### By mark (`-m`)

```bash
rustest -m "not slow"
```

See [Marks & skipping](marks.md) for registering marks and `--strict-markers`.

### By node id

```bash
rustest "tests/test_math.py::test_p[1]"     # one case of a parametrized test
rustest tests/test_math.py::TestC -k one    # a class, then filtered
```

Several ids run in argument order, and `-k`, `-m`, `--lf` and `--ff` filter what they selected.
An id that matches nothing exits 4 with pytest's `ERROR: not found: <path>::<id>`. One
difference: a class with no tests exits 4 here and 5 under pytest.

`--ignore PATH`, `--ignore-glob PATTERN` and `--deselect NODEID_PREFIX` are repeatable and
behave as under pytest.

### By what changed (`--affected`)

```bash
rustest --affected
```

The first run runs everything and records which functions each test file called. After that,
a test file is skipped only if its tests passed with every function they call exactly as it is
now. One line on stderr says what ran and why, and the exit code is that of the tests that ran.

It is a selection for the loop of editing and running. Run the whole suite, without
`--affected`, before you merge.

- **Counted for a test file:** the functions its tests called, in your code and your tests;
  the files they opened, the paths they asked about (`os.path.exists`, `Path.is_file`,
  `os.stat`, `entry.stat()` of an `os.scandir` entry) and the directories they listed, in
  the project or outside it. A file a test made in the project and left there counts as the
  run left it.
- **A change to a name runs the test files that use the name.** A new function, class,
  constant or import, a changed signature, default or docstring: these change what a name
  means, not what a file does when it is imported. The test files that run are those that call
  code naming it (`helper`, `module.helper`, `"helper"` in a string) and those that look names
  up in its module as they run (`getattr(module, ...)`, `dir`, `vars`, `eval`, a format
  template or pickled data read from a file). A new, removed or changed method, a changed
  value in a class body (`rate = 0.05`, the default of a dataclass field) or a class's
  docstring runs the test files that call code naming its class or a subclass, and the test
  files with a test class under it. A module's docstring runs those that name `__doc__`. A
  comment or a reformat runs nothing.
- **A test file is its own business.** An edit to anything it defines (a test, a class, a
  list of cases, a constant, `pytestmark`) runs that file and the test files that import from
  it. A line at its top that defines nothing (`sys.path.insert(...)`, `os.environ[...] = ...`)
  is there for what it does to every test: a change to one runs everything.
- **Everything runs** when a change cannot be pinned on single test files: a statement a file
  that is not a test file runs when it is imported, a decorator of your own (or a name in the annotations of a
  function under one), a class's bases, a value in a class that a metaclass or a base's
  `__init_subclass__` builds (an `Enum`), that a field of your own is handed as the class is
  made (`__set_name__`) or that the class's own body reads, a field or a
  `__dunder__` method more or less in a class Python checks as it is made (a `NamedTuple`, a
  class with `__slots__`, a dataclass with bases or subclasses; a field added to a plain
  dataclass in an order it takes runs the class's users), an import that is not sure to work or that loads a
  module of yours where none did, any change beside its functions in a file with `lazy`
  imports, a `conftest.py` or config file, anything an import or a session fixture runs, code
  behind a cache (a decorator named like one, such as `lru_cache`, `cache` or `memoize`, or a
  function that fills a `global` in one of its first calls), a module that came or went, a
  change that half the test files or more call, or a change of Python, rustest or the
  installed packages. The line on stderr names the reason.
- **Always run:** a test file with a test that failed, and one that starts a program which
  may run your code (Python, a shell, a script, a command installed in the environment). A
  tool such as `git` does not count, and a compiled program kept in the project counts as a
  file the tests read. So does a test file whose code hands a file check to a builtin or to
  code that is not yours (`filter(os.path.isfile, paths)`, `map`,
  `asyncio.to_thread(os.path.exists, path)`): which paths it asks about cannot be seen.
- **Tests that depend on each other:** like `--lf`, `-k` and `-n`, `--affected` expects a
  test's result not to depend on which tests ran before it, and does not check. The tests of
  one file always run together. A test that passes only because of what a test in another
  file left behind (a global, a registry, an environment variable, a file), or because of
  what another test file does as it is imported (a class or a decorated function it defines,
  `settings = configure(...)` at its top), can be skipped, or run without it.
- **Not seen:** environment variables; files a C extension reads without Python's `open`;
  edits inside installed packages; a test that calls different code from run to run
  (Hypothesis, `random`); a cache of your own that is not named like one and fills no
  `global` (a module-level dict, a class attribute), or a `global` filled by another
  function than the one that made the value, or by a generator after it has yielded; a
  module's docstring read with `inspect.getdoc` or `help`; a line number a test compares, when the
  lines moved in another file; a name read straight out of `module.__dict__` or a frame's
  `f_globals`; a module imported by a name put together at run time.
- **Runs everything every time:** a project that starts Python or a shell while it is
  imported or in a session fixture. The first line of output says so.

It is a selection, like `--lf`: run without it for the whole suite. It takes files and
directories, not node ids, and cannot be combined with `--lf`, `--ff` or `--cov`. Each set of
paths and selection options keeps its own record, in `.rustest_cache`. If a run cannot be
recorded, the next one runs everything and says so.

## Fixing failures

These work as pytest's do, with the same cache layout. The recordings use one file of five
tests, where `test_failing_1` and `test_failing_2` (declared third and fifth) fail.

### Rerun only what failed (`--lf`)

{{< termshow file="cli-lf" autoplay="false" loop="false" >}}

The second run collects only the two failures. Piped output reports `2 failed, 3 deselected`:
the other three were not run, not skipped.

The record is `.rustest_cache/v/cache/lastfailed`, in pytest's format, so the `cache` fixture
reads it with `cache.get("cache/lastfailed", {})`. A test that passes or skips loses its entry;
one that did not run keeps it, so an `--lf` loop converges as you fix failures one at a time.

### Run failures first (`--ff`)

Runs everything, last time's failures first:

{{< termshow file="cli-ff" autoplay="false" loop="false" >}}

### Stop at the first failure (`-x`, `--maxfail`)

`-x` stops after the first failure or error; `--maxfail N` after `N` (`0` means no limit). With
`--ff -x`, a known failure runs first and the run stops there:

{{< termshow file="cli-x" autoplay="false" loop="false" >}}

The counts describe only what ran, and the report ends with `stopping after 1 failures (-x)`.

### Watch mode (`--watch`)

```bash
rustest tests/ --watch -k database
```

Runs the tests, then reruns on every save.

- **Watched:** every `.py` file plus `pytest.ini`, `pyproject.toml`, `setup.cfg` and `tox.ini`,
  under the rootdir and any path argument outside it. Hidden directories, `__pycache__`,
  `node_modules`, `*.egg-info`, `norecursedirs` and virtual environments are left out. It polls
  modification times; a save is picked up within about half a second, and a burst of saves is one
  run.
- **Rerun:** a changed test file runs again, plus last time's failures. After a change to a
  source file, the tests that called the edited functions run first; if they pass, everything
  selected runs, and a save stops that run. A change to a `conftest.py` or config file, or to
  code no recorded test called, runs everything selected. Test files outside the selection are
  ignored.

| Key | Does |
|---|---|
| `Enter` | Rerun everything selected, under the current filters |
| `a` | Run all tests and clear the filters |
| `f` | Rerun only last time's failures |
| `p` | Filter by file (substring or glob of the path). Narrows, never widens. Empty clears it |
| `t` | Filter by test name, as `-k`. Empty clears it |
| `h` | Show the keys |
| `q` or Ctrl-C | Quit |

Keys need no Enter, and keys typed during a run are discarded. Ctrl-C during a run stops that
run and keeps watching. A failing run never ends the watch, and quitting exits 0.

`--watch` needs a terminal on stdin and stdout, and refuses `--llm` and `--collect-only` (exit
4). A session that needs pytest is refused too; pass `--no-pytest-fallback` to watch it with
rustest.

## Output control

rustest picks one of two displays by where its output goes.

### In a terminal

The run is drawn live:

{{< termshow file="first-run" autoplay="false" loop="false" >}}

A progress bar and one row per unfinished file, then each failure with the source around the
failing line and `Expected:` / `Received:` for a failed `==`, then a summary line. `-v` lists
every test with its outcome and any skip or xfail reason; `-q` keeps only the bar, the failures
and the summary.

### When stdout is not a terminal

Piped, redirected or in CI without a pseudo-terminal, rustest writes pytest's own progress lines:
one line per file by default, one `PASSED`/`FAILED` line per test under `-v`, bare letters under
`-q`. Then pytest's `FAILURES` section and summary line. Results print in file order at any `-n`,
and the progress section is byte-identical to serial pytest's, so tools that parse pytest output
keep working. Without a terminal, width is 80 columns unless `COLUMNS` is set.

If nothing is found, either display reports `no tests ran`, and the run exits 5.

### Colour and characters

`--color` takes `yes`/`no`/`auto` and `always`/`never`. `auto` follows pytest's rule:
`PY_COLORS`, then `NO_COLOR`, then `FORCE_COLOR`, then whether the stream is a terminal.

`--ascii` draws the terminal display with ASCII only. It is chosen automatically when the
terminal's encoding cannot show the glyphs.

### Seeing `print()` output (`-s`)

Output is captured and shown only for failures. `-s` (`--no-capture`) shows it for every test:

```python
def calculate():
    return 42


def test_with_print():
    print("Debug information")
    print(f"Value: {calculate()}")
    assert calculate() == 42
```

{{< termshow file="cli-capture" autoplay="false" loop="false" >}}

Under `-s` the output goes to stderr, because a worker's stdout carries its messages to the
orchestrator.

### Machine-readable output (`--llm`, `--report-json`)

`--llm` writes the run as JSONL on stdout, for coding agents and scripts; see
[LLM output mode](llm-output.md). `--report-json PATH` writes a full JSON report to a file,
independently of the display.

## Markdown code blocks

Off by default. Turn it on with `--codeblocks`, or `codeblocks = true` in `[tool.rustest]`:

```bash
rustest README.md docs/*.md --codeblocks
rustest README.md --no-codeblocks             # off, whatever the config says
```

Markdown files must be named as arguments; a directory argument collects no `.md`. Naming one
while the feature is off exits 4 with `found no collectors for <path>`. See
[Markdown testing](markdown-testing.md).

## Coverage

```bash
rustest --cov=src --cov-report=xml --cov-fail-under=90 tests/
```

pytest-cov is not needed; `--cov` needs only coverage.py (the `cov` extra). Writes an ordinary
`.coverage` file, with pytest-cov's report types. Branch coverage (`--cov-branch`, or
`branch = True` in the coverage config) is not measured by rustest; the session goes to pytest.
See [Coverage](coverage.md).

## Command-line reference

`rustest [OPTIONS] [PATHS...]`. `rustest --help` prints the same options.

| Option | Description |
|---|---|
| `PATHS` | Files, directories or node ids. With none, `testpaths` decides, falling back to the current directory. An explicit `.` suppresses `testpaths` |
| `-k EXPR`, `--pattern EXPR` | Select tests by name expression. See [By name](#by-name--k) |
| `-m EXPR`, `--marks EXPR` | Select tests by mark expression, e.g. `"not slow"` |
| `--deselect NODEID_PREFIX` | Drop tests whose node id starts with this prefix. Repeatable |
| `--ignore PATH` | Leave this file or directory out of collection. Repeatable |
| `--ignore-glob PATTERN` | Leave paths matching this glob out of collection. Repeatable |
| `-n N`, `--workers N` | Number of worker processes. Default 4, capped by CPU count. `auto` or `logical` means one per CPU |
| `-s`, `--no-capture` | Do not capture stdout/stderr. The output goes to stderr |
| `-v`, `--verbose` | List every test with its outcome. `-v` and `-q` cancel out, as under pytest |
| `-q`, `--quiet` | Show only the overall progress bar (bare letters when piped). Failures are still reported |
| `--ascii` | Draw the terminal display with ASCII only |
| `--color {auto,always,never,yes,no}` | Colour the output. See [Colour and characters](#colour-and-characters) |
| `--affected` | Run only the test files that call code changed since they last passed. See [By what changed](#by-what-changed---affected) |
| `--watch` | Run, then rerun on every save. Needs a terminal. See [Watch mode](#watch-mode---watch) |
| `--strict-markers`, `--strict` | An unregistered mark is an error instead of a `PytestUnknownMarkWarning` |
| `--no-pytest-fallback` | Never hand the session to pytest: run it with rustest, or exit 4 with the reason. See [Going native](#going-native-without-pytest) |
| `-o OPTION=VALUE`, `--override-ini OPTION=VALUE` | Override an ini option, e.g. `-o addopts=`. rustest applies `addopts` and `cache_dir`; any other key hands the session to pytest (exit 4 under `--no-pytest-fallback`) |
| `--maxfail N` | Stop after `N` failures or errors. `0` means no limit |
| `--asyncio-concurrency N` | Overlap up to `N` consecutive `concurrent`-marked async tests. Overrides `[tool.rustest] asyncio_concurrency`; `0` is off |
| `--codeblocks` | Collect Python code blocks from Markdown files named as arguments |
| `--no-codeblocks` | Do not collect code blocks, overriding the config |
| `--lf`, `--last-failed` | Run only the tests that failed last time |
| `--ff`, `--failed-first` | Run last time's failures first, then everything else |
| `-x`, `--exitfirst` | Stop after the first failure or error (`--maxfail=1`) |
| `--report-json PATH` | Write a machine-readable JSON report to `PATH` |
| `--cov [SOURCE]` | Measure line coverage of `SOURCE`, a directory or a package name. Repeatable; no value means the rootdir. Needs the `cov` extra |
| `--cov-report TYPE` | `term` (default), `term-missing`, `html[:DIR]`, `xml[:PATH]`, `json[:PATH]`, `lcov[:PATH]`, `annotate[:DIR]`, `markdown[:PATH]`, `markdown-append[:PATH]`, or empty for none. Repeatable; the last of each type wins |
| `--cov-fail-under MIN` | Exit 1 when total coverage is below `MIN` percent |
| `--no-cov` | Switch coverage off, whatever the other `--cov` options say |
| `--cov-branch` | Branch coverage. The session goes to pytest (exit 4 under `--no-pytest-fallback`) |
| `--llm` | Emit the run as JSONL on stdout. See [LLM output mode](llm-output.md) |
| `--llm-full` | With `--llm`, attach captured output whole instead of the last 50 lines. Refused on its own |
| `--llm-schema` | Print the JSON Schema for `--llm` output and exit 0. Runs nothing |
| `--version` | Print `rustest <version>` and exit 0. Runs nothing |
| `--collect-only`, `--co` | Print node ids, one per line, without running anything. Honours `-k`, `-m` and `-n`. Refuses `--llm`. With `--cov`, `--lf` or `--ff` the session goes to pytest (exit 4 under `--no-pytest-fallback`) |
| `-h`, `--help` | Show the options and exit |

`--version` and `--llm-schema` answer before anything is collected, so they work anywhere, even
where `addopts` would be refused.

### pytest flags that are accepted and ignored

Reporting-only pytest options often sit in `addopts`. rustest accepts and ignores them, with one
`NOTE:` line on stderr each:

{{< termshow file="cli-ignored-flags" autoplay="false" loop="false" >}}

| Flag | Notes |
|---|---|
| `--tb`, `--durations`, `--durations-min`, `--import-mode`, `--pdbcls` | `--tb=short` or `--tb short`; the value is dropped with the flag |
| `--strict-config`, `--showlocals`, `-l`, `--full-trace` | Take no value |
| `-r` with any report characters | `-ra`, `-rfE`, or `-r fE` |
| pytest-benchmark tuning flags (`--benchmark-sort`, ...) | Dropped without a note when pytest-benchmark is installed |

The notes print only once the run has stayed with rustest. Any other unknown option (such as
`--doctest-modules` or `--timeout=5`) changes what runs, so the session goes to pytest; under
`--no-pytest-fallback`, or without pytest installed, it exits 4. To run a project whose
`addopts` carries such a flag, override it with `-o addopts=`. `-p NAME` also goes to pytest.

### Going native without pytest

Once rustest runs your whole suite itself, you can drop pytest and its plugins; see
[Dropping pytest](pytest-compat.md#dropping-pytest). A session that would have been handed to
pytest then has nowhere to go and exits 4 with a message naming what needs it. Pass
`--no-pytest-fallback` to get the same behaviour while pytest is still installed, which is how to
check that the suite is ready.

## Exit codes

pytest's exit codes:

| Code | Meaning |
|---|---|
| `0` | All tests passed |
| `1` | One or more tests failed, or coverage fell below `--cov-fail-under` |
| `2` | Interrupted: a collection error, or `pytest.exit()` |
| `3` | Internal error: the worker pool failed (a worker died, or the pool could not start), and the line on stderr starts `INTERNALERROR:`; or, under `--no-pytest-fallback`, a `pytest_configure`, `pytest_sessionstart` or `pytest_collection_modifyitems` hook that rustest's hook runtime ran raised, shown as pytest shows it (`INTERNALERROR>` lines) |
| `4` | Usage error |
| `5` | No tests were collected |

rustest refuses options it cannot honour rather than ignoring them, so exit 4 is the one to know:

- the removed flags `--pytest-compat` (the compatibility layer is always on) and `--v1`
- `--llm-full` without `--llm`; `--llm` with `--collect-only`, or `--watch` with either
- `--watch` without a terminal, or on a session that needs pytest
- `--affected` with `--lf`, `--ff`, `--cov`, a node id, or `-p no:cacheprovider`
- a malformed `-o`, a missing path, a node id that matches nothing, or a `-k`/`-m` that does not
  parse
- under `--no-pytest-fallback` only (otherwise these go to pytest): an unknown option, an `-o`
  key other than `addopts` or `cache_dir`, branch coverage, `--cov` with `--collect-only`

An unrecognised option prints pytest's `inifile:` and `rootdir:` lines under the message, so you
know which config file to check.

## Environment variables

| Variable | Effect |
|---|---|
| `PYTEST_ADDOPTS` | Read as pytest reads it: after the ini's `addopts`, before the command line. Ignored under `--no-pytest-fallback` |
| `COLUMNS` | Width for separator rules and the `-v` percent column |
| `PY_COLORS`, `NO_COLOR`, `FORCE_COLOR` | Colour, by pytest's rule |
| `PYTHONPATH` | Passed to the workers. The `pythonpath` ini setting does the same and travels with the project; see [Project structure](project-structure.md) |
| `RUSTEST_RUNNING` | Set to `1` in every worker by rustest, for suites that need to know their runner. (`RUSTEST_ENGINE` is no longer set.) |
