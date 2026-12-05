# CLI usage

`rustest <paths>` is the whole invocation. There is one engine and the pytest
compatibility shim is always installed, so `import pytest` resolves to rustest's own
implementation on every run. No flag turns that on and no flag turns it off. Two flags
that used to exist are gone and now **exit 4** with a message naming the change:

| Removed flag | What replaced it |
|---|---|
| `--pytest-compat` | Nothing. Compatibility is the default behaviour, not a mode. See [pytest compatibility](pytest-compat.md). |
| `--v1` | Nothing. The legacy engine it selected was deleted, not frozen. |

`--v2` and `--v2-collect-only` existed during the rewrite, while naming the engine still
distinguished something. Neither reached a release, so neither is listed above as a
removal. Collect-only is spelled `--collect-only` (or `--co`), as in pytest.

## Quick reference

```bash
rustest --help
```

```
usage: rustest [-h] [-k PATTERN] [-m MARK_EXPR] [--deselect NODEID_PREFIX]
               [--ignore PATH] [--ignore-glob PATTERN] [-n WORKERS] [-s] [-v]
               [-q] [--ascii] [--color {auto,always,never,yes,no}] [--watch]
               [--strict-markers] [--no-pytest-fallback] [-o OPTION=VALUE]
               [--maxfail NUM] [--asyncio-concurrency N] [--codeblocks]
               [--no-codeblocks] [--lf] [--ff] [-x] [--report-json PATH]
               [--cov [SOURCE]] [--cov-report TYPE] [--cov-fail-under MIN]
               [--no-cov] [--cov-branch] [--llm] [--llm-full] [--llm-schema]
               [--version] [--collect-only]
               [paths ...]

Run Python tests at blazing speed with a Rust powered core.

positional arguments:
  paths                 Files or directories to collect tests from.

options:
  -h, --help            show this help message and exit
  -k, --pattern PATTERN
                        Substring to filter tests by (case insensitive).
  -m, --marks MARK_EXPR
                        Run tests matching the given mark expression (e.g.,
                        "slow", "not slow", "slow and integration").
  --deselect NODEID_PREFIX
                        Deselect tests whose node id starts with this prefix
                        (repeatable), as pytest does.
  --ignore PATH         Ignore this file or directory during collection
                        (repeatable), as pytest does.
  --ignore-glob PATTERN
                        Ignore paths matching this glob during collection
                        (repeatable), as pytest does.
  -n, --workers WORKERS
                        Number of worker processes to use (default: 4, capped
                        by CPU count).
  -s, --no-capture      Do not capture stdout/stderr during test execution.
  -v, --verbose         List every test with its outcome (one PASSED/FAILED
                        line per test when piped).
  -q, --quiet           Show only the overall progress bar (bare letters when
                        piped). Failures are still reported.
  --ascii               Draw the terminal display with ASCII characters only.
  --color {auto,always,never,yes,no}
                        Colorize the output (default: auto).
  --watch               Run the tests, then rerun on every save (changed test
                        files plus last time's failures; everything when a
                        source file changes). Keys: Enter rerun, a all, f
                        failed, p file filter, t name filter, q quit. Needs a
                        terminal.
  --strict-markers, --strict
                        An unregistered mark is an error (a
                        PytestUnknownMarkWarning otherwise).
  --no-pytest-fallback  Run with rustest even when the session needs pytest (a
                        conftest hook that changes what runs, -p PLUGIN, or an
                        option rustest does not have). Without it such a
                        session is handed to pytest.
  -o, --override-ini OPTION=VALUE
                        Override an ini option, e.g. -o addopts=. Supported
                        key: addopts. Registered here for --help and usage
                        errors; the values are consumed by
                        _extract_ini_overrides before the config is resolved,
                        because addopts has to be known before argv is
                        assembled.
  --maxfail NUM         Exit after the first NUM failures or errors (0 means
                        no limit).
  --asyncio-concurrency N
                        Overlap up to N consecutive `concurrent`-marked async
                        tests (overrides [tool.rustest] asyncio_concurrency; 0
                        is off).
  --codeblocks          Collect and run python code blocks in markdown files
                        named as arguments.
  --no-codeblocks       Do not collect code blocks, overriding any config
                        setting.
  --lf, --last-failed   Rerun only the tests that failed in the last run.
  --ff, --failed-first  Run previously failed tests first, then all other
                        tests.
  -x, --exitfirst       Exit instantly on first error or failed test.
  --report-json PATH    Write a machine-readable JSON report to PATH.
  --cov [SOURCE]        Measure line coverage of SOURCE (a directory;
                        repeatable). With no value, measures the rootdir.
                        Needs the `cov` extra.
  --cov-report TYPE     Coverage report to produce (pytest-cov's types):
                        `term` (default), `term-missing`, `html`, `xml`,
                        `json`, `lcov`, `annotate`, `markdown`. Repeatable.
  --cov-fail-under MIN  Fail the run if the total coverage is less than MIN
                        percent.
  --no-cov              Switch coverage off, whatever other --cov options say.
  --cov-branch          Branch coverage, which rustest does not measure: the
                        session goes to pytest.
  --llm                 Emit the run as JSONL on stdout for LLM tooling: one
                        object per line, meta first and a summary sentinel
                        last. Replaces the human output entirely.
  --llm-full            With --llm: attach captured output whole, instead of
                        the last 50 lines. Refused on its own, because it
                        would be inert.
  --llm-schema          Print the JSON Schema for --llm output on stdout and
                        exit 0. Runs nothing; every other option is ignored.
  --version             Print the rustest version on stdout and exit 0. Runs
                        nothing.
  --collect-only, --co  Collect tests and print their node ids one per line,
                        without running anything. Honours -k, -m and -n. Exits
                        0 with tests, 5 with none, 2 on collection errors.
                        None of the other options apply.

```

## Basic commands

### Running all tests

```bash
# Run all tests in current directory
rustest

# Run all tests in specific directory
rustest tests/

# Run tests in multiple directories
rustest tests/ integration/ e2e/
```

### Test discovery and directory exclusion

Rustest discovers test files matching `test_*.py` and `*_test.py`, and skips the directories pytest skips. Both lists are pytest's own ini defaults, `python_files` and `norecursedirs`, so a tree collects the same files under either runner.

#### Automatically excluded directories

The following directories are excluded from test discovery to prevent running tests from dependencies:

**Virtual Environments:**
- `venv` - named outright in `norecursedirs` (`.venv` is caught by the `.*` rule below)
- Any directory containing `pyvenv.cfg` (PEP 405 marker)
- Any directory containing `conda-meta/history` (conda environments)

**Build Artifacts:**
- `build` - Build output directories
- `dist` - Distribution packages
- `*.egg` - Python egg directories

**Hidden Directories:**
- `.*` - Any directory starting with a dot (`.git`, `.pytest_cache`, `.tox`, etc.)

**Version Control:**
- `CVS`, `_darcs` - Legacy version control systems
- `{arch}` - GNU Arch revision-control directories

**Other:**
- `node_modules` - Node.js dependencies
- `__pycache__` - pruned unconditionally, ahead of the list above, exactly as pytest prunes it

#### Why this matters

When you run `rustest` without specifying a path, it searches the current directory for tests. Without directory exclusion, rustest would discover and run tests from your virtual environment's site-packages, which can be slow and produce confusing results:

```bash
# Without exclusions (old behavior):
rustest  # Would find thousands of tests in venv/lib/python3.11/site-packages/

# With exclusions (current behavior):
rustest  # Only finds your project's tests
```

#### Customizing test discovery

If you need to test specific directories that would normally be excluded, explicitly specify them:

```bash
# Test a specific directory that would normally be excluded
rustest .venv/custom_tests/

# Test specific files in build directory
rustest build/generated_tests/test_*.py
```

::: {.callout-tip title="Pytest Compatibility"}
The list is pytest's default `norecursedirs`, plus the two prunes pytest applies
unconditionally: `__pycache__`, and any directory that looks like a virtualenv root.
An explicit path argument bypasses all of it, which is why the examples above work.
:::

### Running specific files

```bash
# Run a single test file
rustest tests/test_math.py

# Run multiple files
rustest tests/test_math.py tests/test_strings.py

# Run markdown files (needs --codeblocks, or [tool.rustest] codeblocks = true in config --
# this repository sets the config key, which is why the plain form works from its own root)
rustest README.md user_guide/*.md --codeblocks
```

Markdown has to be **named**, as it is above. A directory argument collects no `.md` at
all, because pytest walking the same tree collects none either.

A `path::node::id` argument selects what pytest selects, so a node id copied out of a
failure report can be pasted straight back. A function id selects every parametrized
case, `"::test_p[1]"` one case, a class id its methods. Several ids run in argument
order, and `-k`, `-m`, `--lf` and `--ff` then filter what the ids selected. An id that
matches nothing is a usage error, exit 4, with pytest's `ERROR: not found: <path>::<id>`
message. With `--codeblocks`, an id into a `.md` file works the same way: a block id
selects every test defined in that block.

```bash
rustest tests/test_math.py::test_add
rustest "tests/test_math.py::test_p[1]" tests/test_math.py::TestC::test_one
rustest tests/test_math.py::TestC -k "one"
```

The one difference: selecting a class that contains no tests exits 4 here and 5 under
pytest.

## Filtering tests

### Pattern matching (-k)

Filter tests by name pattern:

```bash
# Run tests with "user" in the name
rustest -k "user"
# Matches: test_user_login, test_create_user, test_user_email, etc.

# Run tests with "auth" in the name
rustest -k "auth"
# Matches: test_authentication, test_authorize, etc.

# Multiple patterns (OR logic)
rustest -k "user or admin"
# Matches tests with either "user" OR "admin"

# Exclude patterns (NOT logic)
rustest -k "test_user and not slow"
# Matches tests with "test_user" but NOT "slow"
```

An identifier matches if it is a case-insensitive substring of any of the test's node
names, which is pytest's own rule. Those names are:

- The test function's name, with its `[param_id]` suffix when it is parametrized, so
  `-k "test_param[1]"` selects a single case
- Every enclosing class name, outermost first
- The file's basename, including the `.py`
- Every directory component of the file's path below the rootdir
- The name of every mark the test carries

One difference from pytest is worth knowing if you rely on it: pytest treats
`parametrize` as a mark, so `-k parametrize` there selects every parametrized case.
Rustest consumes `@parametrize` into the test's id and records no mark of that name, so
the same expression selects nothing.

### Examples

```bash
# Run all database tests
rustest -k "database"

# Run integration tests
rustest -k "integration"

# Run all tests except slow ones
rustest -k "not slow"

# Run critical user tests
rustest -k "user and critical"
```

## Test workflow options

### Last failed tests (--lf)

Rerun only tests that failed in the previous run. This is helpful for quickly iterating on fixes:

```bash
# First run - some tests fail
rustest test_workflow.py
```

```
================================== FAILURES ===================================
_______________________________ test_failing_1 ________________________________
Traceback (most recent call last):
  File "/path/to/test_workflow.py", line 8, in test_failing_1
    assert 2 + 2 == 5, "Math is broken"
AssertionError: Math is broken
assert (2 + 2) == 5
_______________________________ test_failing_2 ________________________________
Traceback (most recent call last):
  File "/path/to/test_workflow.py", line 14, in test_failing_2
    assert "world".startswith("x"), "String doesn't start with x"
AssertionError: String doesn't start with x
assert False
 +  where False = <built-in method startswith of str object at 0x...>('x')
 +    where <built-in method startswith of str object at 0x...> = 'world'.startswith
=========================== short test summary info ===========================
FAILED test_workflow.py::test_failing_1
FAILED test_workflow.py::test_failing_2

2 failed, 3 passed in 0.39s
```

Your own message and the rewritten expression both survive: `AssertionError: Math is broken`
is what you wrote, and `assert (2 + 2) == 5` underneath is rustest showing its work.

```bash
# Run only the 2 failed tests
rustest test_workflow.py --lf
```

```
... the same two FAILURES blocks ...
=========================== short test summary info ===========================
FAILED test_workflow.py::test_failing_1
FAILED test_workflow.py::test_failing_2

2 failed, 3 deselected in 0.30s
```

The word to watch is **deselected**: the other three were not run, not skipped. The summary
line always accounts for every collected test, so `2 + 3` still adds up to the 5 that were
found.

::: {.callout-tip title="Cache Location"}
Failed test information is stored in `.rustest_cache/v/cache/lastfailed`, created
and updated after every run. The path inside `.rustest_cache/` is pytest's own
cache-value layout, and the document is pytest's `{nodeid: true}` map, so the `cache`
fixture reads the same file: `cache.get("cache/lastfailed", {})`.

Entries for tests that did not run this time are kept, which is what makes a `--lf`
loop converge. Run the 3 failures, fix 1, and the next `--lf` still knows about the
other 2. A test that passes or skips loses its entry.
:::

### Failed first (--ff)

Run previously failed tests first, then continue with all other tests. This helps you see failures quickly while still running the full suite:

```bash
# Run failed tests first, then all others
rustest test_workflow.py --ff
```

Everything runs, but the previously-failing tests go first. Add `-v` to see the reordering,
since at the default rung the order is not visible:

```
test_workflow.py::test_failing_1 FAILED                                 [ 20%]
test_workflow.py::test_failing_2 FAILED                                 [ 40%]
test_workflow.py::test_passing_1 PASSED                                 [ 60%]
test_workflow.py::test_passing_2 PASSED                                 [ 80%]
test_workflow.py::test_passing_3 PASSED                                 [100%]
... FAILURES blocks ...

2 failed, 3 passed in 0.47s
```

`test_failing_1` and `test_failing_2` are declared third and fifth in the file, but ran
first and second. That is `--ff`. Nothing is deselected here, so the counts match a plain
run; only the order changed.

### Fail fast (-x)

Stop execution immediately after the first test failure. Useful for quick feedback during development:

```bash
# Stop on first failure
rustest test_workflow.py -x
```

```
... the test_failing_1 FAILURES block ...
=========================== short test summary info ===========================
FAILED test_workflow.py::test_failing_1
stopping after 1 failures (-x)

1 failed, 2 passed in 0.31s
```

Three tests ran instead of five, and `stopping after 1 failures (-x)` says why. The counts
only ever describe what actually ran.

### Combining workflow options

Combine `--ff` and `-x` to run failed tests first and stop on first failure:

```bash
# Run failed tests first, stop on first failure
rustest test_workflow.py --ff -x
```

```
... the test_failing_1 FAILURES block ...
=========================== short test summary info ===========================
FAILED test_workflow.py::test_failing_1
stopping after 1 failures (-x)

1 failed in 0.33s
```

One test ran: `--ff` put a known failure first and `-x` stopped there. This is the tightest
loop available for iterating on a fix.

### Watch mode (--watch)

`rustest --watch` runs the tests, then waits and reruns them every time you save:

```bash
rustest --watch
rustest tests/ --watch -k database
```

What it watches: every `.py` file, plus `pytest.ini`, `pyproject.toml`, `setup.cfg` and `tox.ini`,
under the project's rootdir (and under any path you named outside it). Hidden directories
(`.git`, `.venv`, `.rustest_cache` and the like), `__pycache__`, `node_modules`, `*.egg-info` and
the project's `norecursedirs` are left out, as is any directory holding a `pyvenv.cfg` (a
virtual environment, whatever it is called). It polls the files' modification times, so there is
nothing to install and it behaves the same on every platform; a save is picked up within about
half a second, and a burst of saves becomes one run.

What a rerun runs, for now: a changed **test file** runs again together with the tests that failed
last time (by node id); a changed **source file**, `conftest.py` or config file runs everything
selected, and the line under the run says so. rustest does not yet track which tests depend
on which source files. Only test files inside what a normal run would collect (your path
arguments, else `testpaths`, else the rootdir) rerun: saving a test file outside the
selection does nothing, and the `p` filter narrows the selection, it never widens it.

Keys, read without pressing Enter after them:

| Key | Does |
|---|---|
| `Enter` | Rerun everything selected (under the current filters) |
| `a` | Run all tests, and clear the filters (the header says so) |
| `f` | Rerun only the tests that failed last time |
| `p` | Filter by file name: asks for a substring or a glob of the path relative to the rootdir, empty clears it |
| `t` | Filter by test name (`-k`): asks for an expression, empty clears it |
| `h` | Show this list of keys |
| `q` or Ctrl-C | Quit |

The screen is cleared before each run and a header line says what triggered it; keys typed while
a run is in progress are discarded, and an arrow or function key is ignored. Ctrl-D (or
Ctrl-C) at a prompt cancels it. Ctrl-C during a run stops that run and keeps watching. The
terminal is restored if the watch is terminated or suspended (Ctrl-Z). A failing run never
ends the watch, and quitting exits `0`.

`--watch` needs a terminal (stdin and stdout), and refuses `--llm` and `--collect-only`, with exit
code `4`. A session that needs pytest (see
[When rustest hands a session to pytest](pytest-compat.md#when-rustest-hands-a-session-to-pytest))
is refused too, rather than rerun under pytest; pass `--no-pytest-fallback` to watch it with
rustest.

### Workflow use cases

```bash
# Quick fix iteration - run only what failed
rustest --lf

# CI pipeline - see failures first but run everything
rustest --ff

# Local development - fast feedback on first issue
rustest -x

# Super fast iteration - fix one failure at a time
rustest --ff -x

# Combine with pattern filtering
rustest -k "database" --lf      # Only failed database tests
rustest -k "integration" -x     # Stop on first integration test failure
```

::: {.callout-tip title="Pytest Compatibility"}
These options work exactly like pytest's `--lf`, `--ff`, and `-x` flags, so your existing workflow carries over.
:::

## Output control

Rustest has two displays, and picks one by where its output goes.

### In a terminal

When stdout is a terminal, the run is drawn live:

- a spinner while tests are collected, then `✓ Collected N tests from M files` with the time
  it took;
- an overall progress bar, plus one row per file that is still unfinished (a spinner, the
  path, a bar, `done/total` and elapsed time), which is usually one per worker;
- each file, the moment its last test finishes, becomes a permanent `✓ path` (green) or
  `✗ path` (red) line above the live area, with the summed time of its tests;
- after the run, each failure as a header (`test_name (path)`), a rule, `✗ Type: message`
  with any assertion explanation, the source lines around the failing line with `→`
  marking it, and `Expected:` / `Received:` for a failed `==` assertion;
- a summary line led by `✓ passed`, `✗ failed` and `⊘ skipped`, followed by every other
  bucket pytest counts (deselected, xfailed, xpassed, errors) and the duration.

`-v` lists every test under its file line, with its outcome and any skip or xfail reason.
`-q` keeps only the overall bar, the failures and the summary.

### When stdout is not a terminal

Piped, redirected, or in a CI job without a terminal, rustest writes pytest's own progress
lines instead (a CI runner that allocates a pseudo-terminal gets the live display):
one line per file by default (`test_a.py ..F.s  [ 34%]`), one `PASSED`/`FAILED` line per
test under `-v`, and bare letters under `-q`, followed by pytest's `FAILURES` section and
summary. Results print in file order whatever `-n` is, and the progress section is
byte-identical to serial pytest's, so anything that parses pytest output keeps working.
Separator rules and the `-v` percent column are laid out against the terminal's column
count; a redirected stdout has none, so they fall back to 80 columns unless `COLUMNS` is set.

If nothing is found, either display reports pytest's `no tests ran` and the run exits 5
(pytest's `EXIT_NOTESTSCOLLECTED`).

### Colour and characters

`--color` takes pytest's `yes`/`no`/`auto` as well as rustest's `always`/`never`. `yes`
and `no` override everything; `auto` follows pytest's rule: `PY_COLORS`, then `NO_COLOR`,
then `FORCE_COLOR`, then whether the stream is a terminal. With colour off, a terminal
still gets the live display, uncoloured.

`--ascii` draws the terminal display with ASCII only: `[OK]`, `PASS`/`FAIL`/`SKIP`,
`#`/`-` bars and `-` rules. It is chosen automatically when the terminal's encoding cannot
show the glyphs. Piped output is pytest's and is unaffected.

### Capture mode

By default, rustest captures stdout/stderr during tests:

```bash
# Default: capture output
rustest

# Disable capture to see print statements
rustest --no-capture
```

Example with output:

```python
def calculate():
    return 42


def test_with_print():
    print("Debug information")
    print(f"Value: {calculate()}")
    assert calculate() == 42
```

```bash
# Won't see prints
rustest

# Will see prints
rustest --no-capture
```

### Machine-readable output (`--llm`)

`--llm` replaces the human output with **JSONL**: one JSON object per line, a meta
header first and a summary sentinel last. It exists for LLM coding agents and other tools
that parse test output rather than read it.

```bash
rustest tests/ --llm              # failures + summary, as JSONL on stdout
rustest tests/ --llm --llm-full   # do not truncate captured output
rustest --llm-schema              # print the JSON Schema and exit 0
```

The exit code is unchanged, and `stdout` is JSONL and nothing else. See
[LLM Output Mode](llm-output.md) for the full contract, the verbosity ladder and
the `--lf` agent loop.

## Markdown code block testing

### Enable/Disable

Markdown code blocks are **off by default**. Naming a `.md` file with nothing enabling the
tier is a usage error, exit 4 with `found no collectors for <path>`. That is pytest's own
answer for the same argument, since pytest collects nothing from a `.md` file either. `--codeblocks`
and `--no-codeblocks` are a tri-state pair: pass one to force it on or off for a single run,
or leave both unset and `[tool.rustest] codeblocks` (or the pytest ini section's own
`codeblocks` key) decides:

```bash
# Nothing enables the tier: a usage error, exit 4
rustest README.md user_guide/*.md

# --codeblocks turns it on for this run, no config needed
rustest README.md user_guide/*.md --codeblocks

# --no-codeblocks turns it off for this run, even if config turned it on
rustest README.md user_guide/*.md --no-codeblocks

# A directory argument collects no markdown either way -- a directory walk never
# picks up .md, which is what pytest does with the same tree
rustest tests/

# Markdown alongside a normal test tree, both named
rustest tests/ README.md --codeblocks
```

Naming a `.md` file with `--codeblocks` off (explicitly, or by leaving everything unset) is
a **usage error**, exit 4 with `found no collectors for <path>`, matching `pytest
README.md` exactly. Reach for `--no-codeblocks` when a command line is shared between the
two runners and their answers have to agree, or when config has turned the tier on and one
run needs it off. See [Markdown Testing](markdown-testing.md) for the config spellings, the
node-id shape a block with inner tests produces, and the full execution model.

## Command-line reference

### Full command format

```bash
rustest [OPTIONS] [PATHS...]
```

### Options

| Option | Description |
|--------|-------------|
| `[PATHS...]` | Paths to test files or directories. With **no** path argument the `testpaths` ini decides the roots, falling back to the current directory when it is unset. Passing `.` explicitly is an argument, and suppresses `testpaths`, exactly as under pytest |
| `-k PATTERN, --pattern PATTERN` | Substring to filter tests by (case insensitive) |
| `-m MARK_EXPR, --marks MARK_EXPR` | Run tests matching mark expression (e.g., "slow", "not slow") |
| `--deselect NODEID_PREFIX` | Deselect tests whose node id starts with this prefix (repeatable), as pytest does |
| `--ignore PATH` | Leave this file or directory out of collection (repeatable), as pytest does |
| `--ignore-glob PATTERN` | Leave paths matching this glob out of collection (repeatable), as pytest does |
| `-n WORKERS, --workers WORKERS` | Number of worker processes (default 4, capped by CPU count) |
| `-s, --no-capture` | Don't capture stdout/stderr during test execution. Output reaches **stderr**, because a worker's stdout is the orchestrator protocol channel |
| `-v, --verbose` | List every test with its outcome: under its file line in a terminal, as pytest's `PASSED`/`FAILED` lines with the percent column when piped |
| `-q, --quiet` | Show only the overall progress bar in a terminal, bare letters when piped. The failure report is still printed, as it is under pytest's own `-q`. `-v` and `-q` cancel out, as they do under pytest |
| `-o, --override-ini OPTION=VALUE` | Override an ini option, e.g. `-o addopts=`. Supported key: `addopts` |
| `--maxfail NUM` | Exit after the first `NUM` failures or errors (`0` means no limit) |
| `--watch` | Run, then rerun on every save: changed test files plus last time's failures, everything when a source file changes. Needs a terminal; see [Watch mode](#watch-mode---watch) |
| `--no-pytest-fallback` | Run with rustest even when the session needs pytest (a conftest hook that changes what runs, `-p PLUGIN`, an option rustest does not have). Without it such a session is handed to pytest; see [When rustest hands a session to pytest](pytest-compat.md#when-rustest-hands-a-session-to-pytest) |
| `--ascii` | Draw the terminal display with ASCII only (`[OK]`, `PASS`/`FAIL`/`SKIP`, `#`/`-` bars). Chosen automatically when the terminal cannot encode the glyphs; piped output is unaffected |
| `--color {auto,always,never,yes,no}` | Colorize the output. `yes`/`always` and `no`/`never` override everything; `auto` follows pytest's rule (`PY_COLORS`, `NO_COLOR`, `FORCE_COLOR`, then a terminal). Piped output is coloured as pytest colours it; failure sections there stay plain |
| `--codeblocks` | Collect and run python code blocks in markdown files named as arguments. Off by default; see [Markdown Testing](markdown-testing.md) |
| `--no-codeblocks` | Do not collect code blocks, overriding any config setting that turned them on |
| `--lf, --last-failed` | Rerun only tests that failed in the last run |
| `--ff, --failed-first` | Run failed tests first, then all other tests |
| `-x, --exitfirst` | Exit instantly on first error or failed test (`--maxfail=1`) |
| `--report-json PATH` | Write a machine-readable JSON report to `PATH` |
| `--cov [SOURCE]` | Measure line coverage of `SOURCE` (a directory; repeatable, no value means the rootdir). Needs `pip install 'rustest[cov]'`. See [Coverage](coverage.md) |
| `--cov-report TYPE` | `term` (default), `term-missing`, `html[:DIR]`, `xml[:PATH]`, `json[:PATH]`, `lcov[:PATH]`, `annotate[:DIR]`, `markdown[:PATH]`, `markdown-append[:PATH]`, or empty for no report. Repeatable; the last of each type wins |
| `--cov-fail-under MIN` | Exit 1 when total coverage is below `MIN` percent (also coverage.py's `[report] fail_under`) |
| `--no-cov` | Switch coverage off, whatever other `--cov` options say |
| `--cov-branch` | Branch coverage: rustest measures lines only, so the session is handed to pytest (refused, exit 4, under `--no-pytest-fallback`) |
| `--llm` | Emit the run as JSONL on stdout for LLM tooling. See [LLM output](llm-output.md) |
| `--llm-full` | With `--llm`: attach captured output whole instead of the last 50 lines. Refused on its own |
| `--llm-schema` | Print the JSON Schema for `--llm` output and exit 0 |
| `--version` | Print the installed version (`rustest 1.0.0rc1`) and exit 0. Runs nothing |
| `--collect-only`, `--co` | Collect and print node ids, one per line, without running anything. Honours `-k`, `-m` and `-n`; refuses `--llm`, since a run that executes nothing has no result to report; `--cov` hands the session to pytest. With `--lf`/`--ff` the session is handed to pytest, which answers exactly (exit 4 under `--no-pytest-fallback`) |
| `-h, --help` | Show help message and exit |

### pytest flags that are accepted and ignored

A handful of pytest options change how pytest *reports* rather than what it runs, and they
are the kind of thing that sits in a project's `addopts` for years. Rustest accepts them,
does nothing with them, and prints one line on stderr per flag naming what it dropped:

```
NOTE: --tb=short is a pytest reporting option rustest does not implement; it was ignored.
```

The full list: `--tb`, `--durations`, `--durations-min`, `--import-mode`,
`--strict-config`, `-p`, `--showlocals`, `-l`,
`--full-trace`, `--pdbcls`, and `-r` with any report characters (`-ra`, `-rfE`, or `-r fE` as two words). Each is
accepted in both spellings, `--tb=short` and `--tb short`, and the value is dropped with
the flag rather than left behind to be read as a path.

With pytest-benchmark installed, its tuning flags (`--benchmark-sort`, `--benchmark-warmup`,
`--benchmark-min-rounds` and the like) are dropped too, without a note: a test that uses the
`benchmark` fixture takes the session to pytest, flags included, and no other test reads them.

Anything outside that list is still a usage error, exit 4. The division is deliberate: a
flag that changes what *runs* must never be ignored quietly, so `--doctest-modules` is
refused rather than swallowed. Use `-o addopts=` to run a project whose ini carries such a
flag without editing the project.

A conftest's `pytest_*` hooks get a note of the same kind: they are not run, and one `NOTE:` line on
stderr names each one found in a loaded conftest (see [pytest plugins](pytest-plugins.md)).

## Checking the version

```bash
rustest --version    # -> rustest 1.0.0rc1
```

Prints the installed version on `stdout` and exits 0, running nothing. Like `--llm-schema`,
it is a question rather than a run, so it is answered without collecting anything. That
means it works from a directory with no tests in it, and from a project whose `addopts`
this runner would otherwise refuse.

The string is read from the installed distribution's metadata, which is the same source the
`meta` line of [`--llm`](llm-output.md) reports, so the two cannot disagree.

## Exit codes

Rustest uses pytest's exit codes:

| Code | Meaning |
|---|---|
| `0` | All tests passed |
| `1` | One or more tests failed |
| `2` | Session interrupted: a collection error, or `pytest.exit()` |
| `3` | Internal error. The worker pool itself failed, and the line on stderr starts `INTERNALERROR:` |
| `4` | Usage error: an unrecognised or removed flag, or a flag that would be inert |
| `5` | No tests were collected |

Exit **4** is the one worth knowing about when upgrading. This CLI refuses flags it cannot
honour rather than accepting them silently, so you get it from:

- `--pytest-compat` or `--v1`, both removed
- any flag rustest does not recognise
- `--llm-full` without `--llm`, which would otherwise be inert
- `--cov-branch`, or `branch = True` in the coverage configuration, under
  `--no-pytest-fallback` (otherwise the session goes to pytest)
- `--llm` alongside `--collect-only`, and `--cov` alongside it under `--no-pytest-fallback`
- `-o`/`--override-ini` naming any key but `addopts`
- a path argument that does not exist, or a `-k`/`-m` expression that does not parse

An unrecognised flag prints pytest's `inifile:` and `rootdir:` lines under the error,
whether you typed it or a config file did, so you know which file to check. A *removed*
flag prints them only when it really did come out of `addopts`.

Use in scripts:

```bash
#!/bin/bash

if rustest; then
    echo "Tests passed!"
else
    echo "Tests failed!"
    exit 1
fi
```

## Real-world examples

### Development workflow

```bash
# Quick test during development
rustest -k "test_feature" --no-capture

# Test specific component
rustest tests/test_user_service.py

# Test and see debug output
rustest --no-capture

# Fix-iterate workflow with last failed
rustest --lf                      # Run only failed tests
# Fix the issue, then run again
rustest --lf                      # Verify the fix

# Fast feedback during TDD
rustest -x                        # Stop on first failure
# Fix issue
rustest -x                        # Continue to next failure

# Maximum speed iteration
rustest --ff -x                   # Run failed tests first, stop on first failure
```

### CI/CD pipeline

```bash
# Run all tests
rustest

# Run fast tests only
rustest -k "not slow"

# Run smoke tests
rustest -k "smoke"

# Run different test levels separately
rustest -k "unit"
rustest -k "integration"
rustest -k "e2e"

# See failures first but run everything
rustest --ff                      # Failed tests run first for quick feedback

# Quick CI feedback (fail fast on main branch)
rustest -x                        # Stop on first failure to save CI time
```

### Pre-commit checks

```bash
# Run fast tests before commit
rustest -k "not slow and not integration"

# Test changed files only (with git)
rustest $(git diff --name-only '*.py' | grep test_)
```

### Documentation testing

```bash
# Test README examples
rustest README.md --codeblocks --no-capture

# Test one page, verbosely
rustest user_guide/fixtures.md -v --codeblocks

# Test every page on the site: this is the line CI runs. No --codeblocks needed here
# because this repository's own pyproject.toml sets [tool.rustest] codeblocks = true.
rustest README.md user_guide/*.md
```

The site's pages live in a flat `user_guide/` directory, so one glob reaches all of them.
Each block executes in its own fresh namespace, which is why every block has to import
what it uses.

## Advanced usage

### Testing specific patterns

```bash
# Test only parametrized tests
rustest -k "case_"

# Test only fixture-related tests
rustest -k "fixture"

# Test specific test class
rustest -k "TestUserService"

# Test specific method in class
rustest -k "TestUserService and test_create"
```

### Combining options

```bash
# Multiple options together
rustest tests/ -k "integration" --no-capture

# Test specific directory with pattern
rustest integration/ -k "database" --no-codeblocks

# Complex pattern with output
rustest -k "user and (create or update)" --no-capture
```

### Using with other tools

#### With coverage

rustest measures line coverage itself, and writes coverage.py's own data format:

```bash
pip install 'rustest[cov]'

rustest --cov=src tests/                  # terminal table
rustest --cov=src --cov-report=xml tests/ # Cobertura XML

# the run wrote an ordinary .coverage, so every other report is one command away
coverage html
```

Branch coverage is not measured: `--cov-branch` hands the session to pytest. To keep rustest, run it under coverage.py:

```bash
coverage run --branch --source=src -m rustest tests/
coverage report
```

See [Coverage](coverage.md) for the full surface and its accuracy.

#### With timeout

```bash
# Using timeout command (Unix/Linux)
timeout 60 rustest  # 60 second timeout
```

#### With watch tools

```bash
# Using entr (requires entr installed)
find . -name "*.py" | entr rustest

# Using watch
watch -n 2 rustest
```

## Module invocation

Run rustest as a Python module:

```bash
# Same as rustest command
python -m rustest

# With options
python -m rustest tests/ -k "user"

# Useful in environments without PATH setup
python3 -m rustest
```

## Environment variables

Rustest respects standard Python environment variables:

```bash
# Set Python path
PYTHONPATH=/path/to/src rustest

# Control Python behavior
PYTHONDONTWRITEBYTECODE=1 rustest

# Debug mode
PYTHONDEVMODE=1 rustest
```

`COLUMNS` overrides the terminal width rustest lays its separator rules and `-v` percent
column out against, which is the one way to make redirected output match a chosen width.
For the `pythonpath` ini, which does the same job as `PYTHONPATH` but travels with the
project, see [Project Structure](project-structure.md).

**`PYTEST_ADDOPTS` is not read.** The `addopts` *ini* is applied and prepended to your
arguments, as pytest does it, but options exported into the environment are ignored.

One variable is set *by* rustest in each worker's environment, for suites that need to know
which runner they are under:

| Variable | Value |
|---|---|
| `RUSTEST_RUNNING` | `1` on every rustest run |

A second variable, `RUSTEST_ENGINE`, existed while rustest shipped two engines and a suite
might need to tell them apart. There is one engine, so it named nothing and was removed
before 1.0.0. Use `RUSTEST_RUNNING` for "am I under rustest?".

## Troubleshooting

### No tests found

```bash
# Check test discovery
rustest tests/

# Verify file patterns
rustest tests/test_*.py

# Check current directory
rustest .
```

### Import errors

```bash
# Set PYTHONPATH
PYTHONPATH=src:python rustest

# Or use Python module
python -m rustest
```

### See test output

```bash
# Use --no-capture to see print statements
rustest --no-capture
```

## Best practices

### Use pattern matching effectively

```bash
# Good - specific patterns
rustest -k "test_user_authentication"

# Good - logical grouping
rustest -k "integration and not slow"

# Less effective - too broad
rustest -k "test"
```

### Organize tests for easy filtering

```python
# Name tests with clear patterns
def test_unit_calculation():  # Can filter with -k "unit"
    pass

def test_integration_database():  # Can filter with -k "integration"
    pass

def test_slow_full_workflow():  # Can filter with -k "slow"
    pass
```

### Use --no-capture selectively

```bash
# During debugging - see all output
rustest --no-capture

# In CI - keep output clean
rustest

# For specific tests
rustest -k "debug" --no-capture
```

## Next steps

- [Python API](python-api.md) - Run tests programmatically
- [Writing Tests](writing-tests.md) - Create discoverable tests
- [Marks & Skipping](marks.md) - Organize tests for filtering
