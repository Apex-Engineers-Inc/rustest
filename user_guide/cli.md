# CLI usage

The `rustest` command takes the same arguments you already pass to pytest: paths, node ids,
`-k`, `-m`, `--lf`, `-x`. A command line from your CI config or your shell history works
unchanged, and so does the `addopts` line in your project's config. When a session needs
something only pytest can do (a conftest hook that changes what runs, `-p PLUGIN`, an option
rustest does not have), rustest hands the whole session to pytest; see
[When rustest hands a session to pytest](pytest-compat.md#when-rustest-hands-a-session-to-pytest).

This page covers running and selecting tests, the loop for fixing failures, what the output
looks like, and a reference for every option and exit code.

## Running tests

```bash
rustest                                  # everything under testpaths, or the current directory
rustest tests/                           # one directory
rustest tests/ integration/              # several
rustest tests/test_math.py               # one file
rustest tests/test_math.py::test_add     # one test, by node id
python -m rustest tests/                 # the same, without relying on PATH
```

With no path argument, the `testpaths` ini setting decides where to look, and the current
directory is used when it is unset. Passing `.` explicitly counts as an argument and
suppresses `testpaths`, as it does under pytest.

Markdown files run too, once code-block collection is on; see
[Markdown code blocks](#markdown-code-blocks) below.

### What gets collected

rustest collects files matching `test_*.py` and `*_test.py`, and skips the directories pytest
skips. Both lists are pytest's own defaults (`python_files` and `norecursedirs`), so a tree
collects the same files under either runner, and your project's own values for those keys
apply.

| Skipped | Why |
|---|---|
| `.*` (`.git`, `.venv`, `.tox`, `.pytest_cache`, ...) | Hidden directories |
| `venv` | Named in pytest's `norecursedirs` |
| Any directory containing `pyvenv.cfg` or `conda-meta/history` | A virtual environment or conda environment, whatever it is called |
| `build`, `dist`, `*.egg` | Build output |
| `node_modules` | JavaScript dependencies |
| `CVS`, `_darcs`, `{arch}` | Old version-control systems |
| `__pycache__` | Always pruned, as pytest prunes it |

This is what keeps a bare `rustest` from wandering into your virtual environment's
`site-packages`. A path you name explicitly bypasses all of it, so `rustest build/generated/`
collects from `build/`.

## Selecting tests

### By name (`-k`)

`-k` takes pytest's expression syntax: words combined with `and`, `or`, `not` and
parentheses.

```bash
rustest -k user                        # any test with "user" in its names
rustest -k "user or admin"
rustest -k "user and not export"
rustest -k "TestUserService and create"
```

A word matches if it is a case-insensitive substring of any of these names, which is pytest's
rule:

- the test function's name, including a parametrized `[id]` suffix, so `-k "test_p[1]"`
  selects one case
- every enclosing class name
- the file's basename, including `.py`
- every directory in the file's path below the rootdir
- the name of every mark the test carries

To check what an expression selects before running anything, add `--collect-only` (or
`--co`). The recording below previews `-k user`, then runs a narrower expression:

{{< termshow file="cli-select" autoplay="false" loop="false" >}}

`--co` prints one node id per line and a count of what was collected and deselected.

### By mark (`-m`)

```bash
rustest -m slow
rustest -m "not slow"
rustest -m "slow and integration"
```

See [Marks & skipping](marks.md) for registering marks and for `--strict-markers`.

### By node id

A `path::name` argument selects what pytest selects, so you can paste a node id from a failure
report back onto the command line:

```bash
rustest tests/test_math.py::test_add                       # every case of a parametrized test
rustest "tests/test_math.py::test_p[1]"                    # one case
rustest tests/test_math.py::TestC                          # every method of a class
rustest tests/test_math.py::TestC -k one                   # then filtered
```

Several ids run in argument order, and `-k`, `-m`, `--lf` and `--ff` filter what the ids
selected. An id that matches nothing is a usage error, exit 4, with pytest's
`ERROR: not found: <path>::<id>` message. One difference: selecting a class that contains no
tests exits 4 here and 5 under pytest.

### Leaving paths and tests out

| Option | Effect |
|---|---|
| `--ignore PATH` | Skip this file or directory during collection |
| `--ignore-glob PATTERN` | Skip paths matching this glob |
| `--deselect NODEID_PREFIX` | Drop tests whose node id starts with this prefix |

All three are repeatable and behave as they do under pytest.

## Fixing failures

Four options shorten the loop between a red run and a green one. They work as pytest's do,
and use the same cache layout, so a workflow you built around pytest carries over.

The recordings in this section all use one file with five tests. `test_failing_1` and
`test_failing_2` fail on purpose, and they are declared third and fifth.

### Rerun only what failed (`--lf`)

`--lf` (`--last-failed`) runs only the tests that failed last time. The first command below
runs all five tests; the second collects only the two failures:

{{< termshow file="cli-lf" autoplay="false" loop="false" >}}

The failure report shows your own assertion message (`AssertionError: Math is broken`) and,
under it, the expression rewritten with its values (`assert (2 + 2) == 5`).

In a terminal, the `--lf` run reports `Collected 2 tests`. Piped output, such as a CI log,
uses pytest's summary line instead, which accounts for every test:
`2 failed, 3 deselected`. The other three were not run; they were not skipped.

The record lives in `.rustest_cache/v/cache/lastfailed`, in pytest's cache layout and format
(a `{nodeid: true}` map), so the `cache` fixture reads the same file with
`cache.get("cache/lastfailed", {})`. A test that passes or skips loses its entry. A test that
did not run keeps its entry, which is what lets an `--lf` loop converge: run three failures,
fix one, and the next `--lf` still runs the other two.

### Run failures first (`--ff`)

`--ff` (`--failed-first`) runs everything, but starts with the tests that failed last time.
You see whether your fix worked within the first second, and the rest of the suite still
runs. Add `-v` to see the order:

{{< termshow file="cli-ff" autoplay="false" loop="false" >}}

The two failing tests are listed first although they are declared third and fifth. The counts
match a plain run, because only the order changed.

### Stop at the first failure (`-x`, `--maxfail`)

`-x` (`--exitfirst`) stops the run after the first failure or error. `--maxfail N` stops after
`N` of them, and `--maxfail 0` means no limit.

Combined with `--ff`, a known failure runs first and the run stops there. The recording shows
`-x` alone, then `--ff -x`:

{{< termshow file="cli-x" autoplay="false" loop="false" >}}

With `-x` alone, three of the five tests ran before the first failure (`3/5 run`). With
`--ff -x`, one test ran. The counts describe only what ran, and the report ends with
`stopping after 1 failures (-x)` to say why the run was cut short.

### Watch mode (`--watch`)

`--watch` runs the tests, then reruns them every time you save a file:

```bash
rustest --watch
rustest tests/ --watch -k database
```

**What is watched.** Every `.py` file, plus `pytest.ini`, `pyproject.toml`, `setup.cfg` and
`tox.ini`, under the rootdir and under any path argument outside it. Left out: hidden
directories (`.git`, `.venv`, `.rustest_cache`), `__pycache__`, `node_modules`, `*.egg-info`,
the project's `norecursedirs`, and any directory holding a `pyvenv.cfg`. rustest polls file
modification times, so there is nothing to install and it behaves the same on every
platform. A save is picked up within about half a second, and a burst of saves becomes one
run.

**What a rerun runs.** A changed test file runs again, together with the tests that failed
last time. A changed source file, `conftest.py` or config file runs everything selected, and
the line under the run says so, because rustest does not yet track which tests depend on
which source files. Only test files inside the selection rerun: your path arguments, else
`testpaths`, else the rootdir. Saving a test file outside that selection does nothing.

**Keys.** Read without pressing Enter:

| Key | Does |
|---|---|
| `Enter` | Rerun everything selected, under the current filters |
| `a` | Run all tests and clear the filters |
| `f` | Rerun only the tests that failed last time |
| `p` | Filter by file: a substring or glob of the path relative to the rootdir. Empty clears it. Narrows the selection; never widens it |
| `t` | Filter by test name, as `-k`. Empty clears it |
| `h` | Show the keys |
| `q` or Ctrl-C | Quit |

The screen is cleared before each run, and a header line says what triggered it. Keys typed
during a run are discarded. Ctrl-D or Ctrl-C at a prompt cancels the prompt; Ctrl-C during a
run stops that run and keeps watching. The terminal is restored if the watch is terminated or
suspended (Ctrl-Z). A failing run never ends the watch, and quitting exits 0.

`--watch` needs a terminal on stdin and stdout, and refuses `--llm` and `--collect-only`, with
exit 4. A session that needs pytest is refused too, rather than rerun under pytest; pass
`--no-pytest-fallback` to watch it with rustest.

## Output control

rustest has two displays and picks one by where its output goes.

### In a terminal

When stdout is a terminal, the run is drawn live. This is what a plain run and a `-v` run look
like:

{{< termshow file="first-run" autoplay="false" loop="false" >}}

From top to bottom:

- A spinner while tests are collected, then `✓ Collected N tests from M files` with the time
  it took.
- An overall progress bar, plus one row per unfinished file (usually one per worker).
- Each file, when its last test finishes, becomes a permanent `✓ path` or `✗ path` line with
  the summed time of its tests.
- After the run, each failure: a header with the test name and location, `✗ Type: message`
  with any assertion explanation, the source around the failing line with `→` marking it, and
  `Expected:` / `Received:` for a failed `==`.
- A summary line: passed, failed and skipped, then every other count pytest reports
  (deselected, xfailed, xpassed, errors) and the duration.

`-v` lists every test under its file, with its outcome and any skip or xfail reason. `-q`
keeps only the overall bar, the failures and the summary.

### When stdout is not a terminal

Piped, redirected, or in a CI job without a terminal, rustest writes pytest's own progress
lines instead. A CI runner that allocates a pseudo-terminal gets the live display.

- Default: one line per file (`test_a.py ..F.s  [ 34%]`)
- `-v`: one `PASSED`/`FAILED` line per test
- `-q`: bare letters

Then come pytest's `FAILURES` section and summary line. Results print in file order whatever
`-n` is, and the progress section is byte-identical to serial pytest's, so anything that
parses pytest output keeps working. Separator rules and the `-v` percent column use the
terminal width; a redirected stdout has none, so they fall back to 80 columns unless
`COLUMNS` is set.

If nothing is found, either display reports pytest's `no tests ran`, and the run exits 5.

### Colour and characters

`--color` takes pytest's `yes`/`no`/`auto` as well as `always`/`never`. `yes` and `no`
override everything. `auto` follows pytest's rule: `PY_COLORS`, then `NO_COLOR`, then
`FORCE_COLOR`, then whether the stream is a terminal. With colour off, a terminal still gets
the live display, uncoloured.

`--ascii` draws the terminal display with ASCII only: `[OK]`, `PASS`/`FAIL`/`SKIP`, `#`/`-`
bars and `-` rules. It is chosen automatically when the terminal's encoding cannot show the
glyphs. Piped output is pytest's and is unaffected.

### Seeing `print()` output (`-s`)

rustest captures what tests write to stdout and stderr, and shows it only for failures. To see
it for every test while you debug, pass `-s` (`--no-capture`):

```python
def calculate():
    return 42


def test_with_print():
    print("Debug information")
    print(f"Value: {calculate()}")
    assert calculate() == 42
```

{{< termshow file="cli-capture" autoplay="false" loop="false" >}}

The first run shows nothing from the test, because it passed. Under `-s` the two lines appear.
They go to stderr, because a worker's stdout carries its messages to the orchestrator.

### Machine-readable output (`--llm`, `--report-json`)

`--llm` replaces the human output with JSONL on stdout: one JSON object per line, a `meta`
header first and a `summary` line last. It is built for coding agents and other tools that
parse test output. The exit code is unchanged.

```bash
rustest tests/ --llm              # failures and summary, as JSONL on stdout
rustest tests/ --llm --llm-full   # do not truncate captured output
rustest --llm-schema              # print the JSON Schema and exit 0
```

See [LLM output mode](llm-output.md) for the line types and the `--lf` agent loop.
`--report-json PATH` writes a full JSON report to a file, independently of the display.

## Markdown code blocks

rustest can run the Python code blocks in your Markdown files as tests, so examples in a
README cannot silently go stale. The feature is off by default. Turn it on for one run with
`--codeblocks`, or for the project with `codeblocks = true` in `[tool.rustest]`:

```bash
rustest README.md docs/*.md --codeblocks      # on for this run
rustest README.md --no-codeblocks             # off for this run, whatever the config says
rustest tests/ README.md --codeblocks         # Markdown alongside a test tree
```

Markdown files must be named as arguments. A directory argument collects no `.md` files, as
pytest walking the same tree collects none. Naming a `.md` file while the feature is off is a
usage error, exit 4, `found no collectors for <path>`, which is also what `pytest README.md`
answers. See [Markdown testing](markdown-testing.md) for the configuration keys, node ids and
the execution model.

## Coverage

`--cov` measures line coverage and writes an ordinary coverage.py `.coverage` file, with
pytest-cov's `--cov-report` types and `--cov-fail-under`:

```bash
pip install 'rustest[cov]'
rustest --cov=src tests/
rustest --cov=src --cov-report=xml --cov-fail-under=90 tests/
```

Branch coverage (`--cov-branch`, or `branch = True` in the coverage configuration) is not
measured by rustest; the session goes to pytest. See [Coverage](coverage.md).

## Command-line reference

```bash
rustest [OPTIONS] [PATHS...]
```

`rustest --help` prints the same options.

| Option | Description |
|---|---|
| `PATHS` | Files, directories or node ids. With none, the `testpaths` ini setting decides, falling back to the current directory. An explicit `.` suppresses `testpaths`, as under pytest |
| `-k EXPR`, `--pattern EXPR` | Select tests by name expression. See [By name](#by-name--k) |
| `-m EXPR`, `--marks EXPR` | Select tests by mark expression, e.g. `"slow"`, `"not slow"` |
| `--deselect NODEID_PREFIX` | Drop tests whose node id starts with this prefix. Repeatable |
| `--ignore PATH` | Leave this file or directory out of collection. Repeatable |
| `--ignore-glob PATTERN` | Leave paths matching this glob out of collection. Repeatable |
| `-n N`, `--workers N` | Number of worker processes. Default 4, capped by CPU count |
| `-s`, `--no-capture` | Do not capture stdout/stderr. The output goes to stderr |
| `-v`, `--verbose` | List every test with its outcome. `-v` and `-q` cancel out, as under pytest |
| `-q`, `--quiet` | Show only the overall progress bar (bare letters when piped). Failures are still reported |
| `--ascii` | Draw the terminal display with ASCII only. Chosen automatically when the terminal cannot encode the glyphs |
| `--color {auto,always,never,yes,no}` | Colour the output. See [Colour and characters](#colour-and-characters) |
| `--watch` | Run, then rerun on every save. Needs a terminal. See [Watch mode](#watch-mode---watch) |
| `--strict-markers`, `--strict` | An unregistered mark is an error instead of a `PytestUnknownMarkWarning` |
| `--no-pytest-fallback` | Run with rustest even when the session needs pytest. Without it, such a session is handed to pytest |
| `-o OPTION=VALUE`, `--override-ini OPTION=VALUE` | Override an ini option, e.g. `-o addopts=`. rustest applies `addopts` and `cache_dir`; any other key hands the session to pytest (exit 4 under `--no-pytest-fallback`) |
| `--maxfail N` | Stop after `N` failures or errors. `0` means no limit |
| `--asyncio-concurrency N` | Overlap up to `N` consecutive `concurrent`-marked async tests. Overrides `[tool.rustest] asyncio_concurrency`; `0` is off |
| `--codeblocks` | Collect Python code blocks from Markdown files named as arguments |
| `--no-codeblocks` | Do not collect code blocks, overriding the config |
| `--lf`, `--last-failed` | Run only the tests that failed last time |
| `--ff`, `--failed-first` | Run last time's failures first, then everything else |
| `-x`, `--exitfirst` | Stop after the first failure or error (`--maxfail=1`) |
| `--report-json PATH` | Write a machine-readable JSON report to `PATH` |
| `--cov [SOURCE]` | Measure line coverage of the directory `SOURCE`. Repeatable; no value means the rootdir. Needs `pip install 'rustest[cov]'` |
| `--cov-report TYPE` | `term` (default), `term-missing`, `html[:DIR]`, `xml[:PATH]`, `json[:PATH]`, `lcov[:PATH]`, `annotate[:DIR]`, `markdown[:PATH]`, `markdown-append[:PATH]`, or empty for none. Repeatable; the last of each type wins |
| `--cov-fail-under MIN` | Exit 1 when total coverage is below `MIN` percent |
| `--no-cov` | Switch coverage off, whatever the other `--cov` options say |
| `--cov-branch` | Branch coverage. rustest measures lines only, so the session goes to pytest (exit 4 under `--no-pytest-fallback`) |
| `--llm` | Emit the run as JSONL on stdout. See [LLM output mode](llm-output.md) |
| `--llm-full` | With `--llm`, attach captured output whole instead of the last 50 lines. Refused on its own |
| `--llm-schema` | Print the JSON Schema for `--llm` output and exit 0. Runs nothing |
| `--version` | Print `rustest <version>` and exit 0. Runs nothing |
| `--collect-only`, `--co` | Print node ids, one per line, without running anything. Honours `-k`, `-m` and `-n`. Refuses `--llm`. With `--cov`, `--lf` or `--ff` the session goes to pytest (exit 4 under `--no-pytest-fallback`) |
| `-h`, `--help` | Show the options and exit |

`--version` and `--llm-schema` are answered before anything is collected, so they work in a
directory with no tests and in a project whose `addopts` would otherwise be refused. The
version string comes from the installed package's metadata, the same source the `meta` line of
`--llm` reports.

### pytest flags that are accepted and ignored

Some pytest options change how pytest reports rather than what it runs, and they tend to sit
in a project's `addopts` for years. rustest accepts them, ignores them, and prints one `NOTE:`
line on stderr for each:

{{< termshow file="cli-ignored-flags" autoplay="false" loop="false" >}}

| Flag | Notes |
|---|---|
| `--tb`, `--durations`, `--durations-min`, `--import-mode`, `--pdbcls` | Accepted as `--tb=short` or `--tb short`; the value is dropped with the flag rather than read as a path |
| `--strict-config`, `--showlocals`, `-l`, `--full-trace` | Take no value |
| `-r` with any report characters | `-ra`, `-rfE`, or `-r fE` as two words |
| pytest-benchmark tuning flags (`--benchmark-sort`, `--benchmark-warmup`, ...) | Dropped without a note when pytest-benchmark is installed: a test using the `benchmark` fixture takes the session to pytest, flags included, and no other test reads them |

While the session may still go to pytest, the notes are held back and printed only once the
run has stayed with rustest.

Any other option rustest does not have, such as `--doctest-modules` or `--timeout=5`, changes
what runs, so it is never ignored. The session is handed to pytest, which runs it. Under
`--no-pytest-fallback`, or without pytest installed, it is a usage error, exit 4. To run a
project whose `addopts` carries such a flag without editing the project, override it with
`-o addopts=`.

`-p NAME` is not on the ignored list: it loads a pytest plugin, so it hands the session to
pytest. A conftest's `pytest_*` hooks that rustest does not run each get a `NOTE:` line too;
see [pytest plugins](pytest-plugins.md).

### Removed flags

Two flags from earlier releases now exit 4 with a message naming the change, so a CI config
that still passes one is told what to do:

| Removed flag | Replacement |
|---|---|
| `--pytest-compat` | None needed. The pytest compatibility layer is always installed; see [pytest compatibility](pytest-compat.md) |
| `--v1` | None. The engine it selected was deleted |

Collect-only is spelled `--collect-only` or `--co`, as in pytest.

## Exit codes

rustest uses pytest's exit codes.

| Code | Meaning |
|---|---|
| `0` | All tests passed |
| `1` | One or more tests failed, or coverage fell below `--cov-fail-under` |
| `2` | Interrupted: a collection error, or `pytest.exit()` |
| `3` | Internal error. The worker pool failed, and the line on stderr starts `INTERNALERROR:` |
| `4` | Usage error |
| `5` | No tests were collected |

rustest refuses options it cannot honour instead of accepting them silently, so exit 4 is the
code to know when moving a project over. You get it from:

- `--pytest-compat` or `--v1`
- `--llm-full` without `--llm`, which would do nothing
- `--llm` with `--collect-only`, or `--watch` with either of them
- `--watch` without a terminal, or on a session that needs pytest
- a malformed `-o`/`--override-ini`
- a path that does not exist, a node id that matches nothing, or a `-k`/`-m` expression that
  does not parse
- under `--no-pytest-fallback` only: an option rustest does not have, an `-o` key other than
  `addopts` or `cache_dir`, branch coverage, and `--cov` with `--collect-only`. Without that
  flag these go to pytest instead.

A usage error for an unrecognised option prints pytest's `inifile:` and `rootdir:` lines under
the message, so you know which config file to check. A removed flag prints them only when it
came from `addopts`.

## Environment variables

| Variable | Effect |
|---|---|
| `PYTEST_ADDOPTS` | Read as pytest reads it: after the ini's `addopts`, before the command line. Ignored under `--no-pytest-fallback` |
| `COLUMNS` | Width for separator rules and the `-v` percent column, which is how to give redirected output a chosen width |
| `PY_COLORS`, `NO_COLOR`, `FORCE_COLOR` | Colour, by pytest's rule. See [Colour and characters](#colour-and-characters) |
| `PYTHONPATH` | Passed to the workers as usual. The `pythonpath` ini setting does the same job and travels with the project; see [Project structure](project-structure.md) |

rustest sets one variable in each worker, for suites that need to know which runner they are
under:

| Variable | Value |
|---|---|
| `RUSTEST_RUNNING` | `1` on every rustest run |

`RUSTEST_ENGINE`, which earlier pre-releases set, was removed before 1.0.0. Use
`RUSTEST_RUNNING`.

## Next steps

- [Python API](python-api.md): run tests from Python
- [Writing tests](writing-tests.md): what rustest collects
- [Marks & skipping](marks.md): organise tests for `-m`
