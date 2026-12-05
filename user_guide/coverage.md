# Coverage (`--cov`)

rustest measures line coverage itself, with [PEP 669](https://peps.python.org/pep-0669/)
`sys.monitoring`, and writes the result as an ordinary **coverage.py data file**. Nothing about
the output is rustest-specific: `coverage report`, `coverage html`, Codecov, diff-cover and
everything else that reads `.coverage` works on it unchanged.

## Install

`coverage` is an optional extra, so a run that never asks for coverage never pays for it:

```bash
pip install 'rustest[cov]'
```

Without it, `--cov` exits 4 with a message saying exactly that.

## Use

```bash
rustest --cov=src tests/                     # measure src/, print the terminal table
rustest tests/ --cov                         # measure the whole rootdir
rustest --cov=src --cov=plugins tests/       # two source trees
rustest --cov=src --cov-report=xml tests/    # Cobertura XML at coverage.xml
rustest --cov=src --cov-report=xml:build/cov.xml --cov-report=term tests/
rustest --cov=src --cov-report=html --cov-fail-under=90 tests/   # HTML in htmlcov/, fail below 90%
rustest --cov=src --no-cov tests/            # coverage off, whatever else says otherwise
```

`--cov` takes a **path to a directory**. With no value it measures the rootdir, meaning the
directory whose config file rustest resolved, which is not necessarily the one you are
standing in.

Its value is optional, so a bare `--cov` will swallow whatever follows it on the command
line. `rustest --cov tests/` measures `tests/` and runs the tests in the current directory,
which is almost never what you meant. Put the paths first (`rustest tests/ --cov`), or attach
the source with `=` (`rustest --cov=src tests/`).

The combined data lands in `.coverage`, in the directory you ran from, which is coverage.py's
own default. So this works with no further arguments:

```bash
rustest --cov=src tests/
coverage html          # or: coverage report, coverage json, coverage lcov, coverage annotate
```

Your project's `[report]` settings (`[tool.coverage.report]` in `pyproject.toml`, or the
`[report]` section of `.coveragerc`) apply to every report, because those reports *are*
coverage.py's: `exclude_lines`, `exclude_also`, `omit`, `include`, `precision`,
`skip_covered`, `sort`, `fail_under`.

## Reports

`--cov-report` takes pytest-cov's types, repeatable; for each type the last one given wins:

| `--cov-report=` | Writes |
| --- | --- |
| `term` | the terminal table; the default when `--cov` is given |
| `term-missing` | the table with a `Missing` column |
| `term:skip-covered`, `term-missing:skip-covered` | the same, without the fully covered files |
| `html[:DIR]` | an HTML report, default `htmlcov` |
| `xml[:PATH]` | Cobertura, default `coverage.xml` |
| `json[:PATH]` | default `coverage.json` |
| `lcov[:PATH]` | default `coverage.lcov` |
| `annotate[:DIR]` | annotated source files |
| `markdown[:PATH]`, `markdown-append[:PATH]` | a Markdown table, written or appended |
| *(empty)*: `--cov-report=` | no report at all; the data file is still written |

Each file report prints pytest-cov's line afterwards (`Coverage HTML written to dir htmlcov`).

## Failing under a threshold

`--cov-fail-under MIN` (or `fail_under` in the `[report]` section) fails the run when the
total is below `MIN`. A run that was otherwise green, exit 0 or 5, exits **1**, with
pytest-cov's messages: `ERROR: Coverage failure: total of ... is less than fail-under=...`
and a `FAIL Required test coverage of N%` line. A run that already failed keeps its own code.

## Switching it off

`--no-cov` turns coverage off whatever else says otherwise, so a project whose `addopts`
carries `--cov` can still run one quick pass without it. `--cov-report`,
`--cov-fail-under` and `--cov-branch` without `--cov` do nothing, as under pytest-cov.

## What is supported

| | |
| --- | --- |
| `--cov[=DIR]` | Yes, repeatable; no value means the rootdir |
| `--cov-report` | Yes, every pytest-cov type; see [Reports](#reports) |
| `--cov-fail-under`, `--no-cov` | Yes |
| `--cov-branch`, `branch = True` in `.coveragerc` / `[tool.coverage.run]` | Handed to pytest. See below |
| `--cov` with `--collect-only` | Handed to pytest |
| `--cov-append`, `--cov-config`, `--cov-context` | Not implemented |

## Branch coverage goes to pytest

rustest measures lines only, and reporting a line percentage against a threshold a user set
for *branches* would overstate it. So a session that asks for branches, with `--cov-branch`
or with `branch = True` in your coverage configuration, is **handed to pytest**, where
pytest-cov measures them, and runs at pytest's speed. With `--no-pytest-fallback` it is
refused instead, exit 4:

```
ERROR: branch = True in the coverage configuration asks for branch coverage, which rustest
does not implement: it measures line coverage only. ...
```

To keep rustest's speed and still get branch data:

```bash
coverage run --branch --source=src -m rustest tests/
coverage report
```

That runs rustest under coverage.py's own tracer, which measures branches, at coverage.py's
cost rather than `sys.monitoring`'s.

## How it works, and what it costs

Every worker enables `sys.monitoring` `PY_START` events before it imports anything. The handler
decides once per file whether that file is inside a measured tree; if it is, it arms `LINE`
events **on that code object only** and, either way, answers `DISABLE` so the code object never
fires `PY_START` again. The `LINE` handler records the line and answers `DISABLE` too, retiring
that location for the rest of the run. This is the shape coverage.py's own `sysmon` core uses.

The consequence is the cost profile:

| | measured |
| --- | --- |
| a run **without** `--cov` | no monitoring tool is registered at all, exactly zero |
| a line in a loop, after its first execution | +0.001 to 0.004 µs per call (indistinguishable from noise) |
| the first execution of a code object in a measured file | ≈ 3 to 7 µs, once |
| the first execution of a code object **outside** the measured trees | ≈ 0.4 to 0.5 µs, once |
| `import coverage`, per worker, at start-up | ≈ 250 ms |

So the per-test cost is proportional to how much *new* code a test reaches, not to how long it
runs, and it is zero when `--cov` is absent.

Each worker writes its own `.coverage.<host>.<pid>.<random>` file, coverage.py's parallel-mode
naming, and the orchestrator merges them with `Coverage.combine`, the same code path
`coverage combine` runs after `coverage run -p`.

## Accuracy

rustest's executed line sets are diffed against coverage.py's own runs of the same suites. On
CPython 3.14 they are **identical** to coverage.py's default (`sysmon`) core, including
import-time lines, conftest bodies, fixture teardowns run at session end, generators, async
tests, `unittest.TestCase` classes and files the suite never imported (which report 0%, as
they do under `coverage run`).

There is one documented difference, and it is a difference between coverage.py's *own* two
cores rather than between rustest and coverage.py: a bare annotation in a class body
(`x: int`) exists only in the PEP 649 `__annotate__` code object. coverage.py's `sysmon` core
skips those code objects outright and its C tracer does not, so the C tracer records the line
and `sysmon` does not. rustest skips them, which means it agrees with `sysmon`, coverage.py's
default on 3.14.
