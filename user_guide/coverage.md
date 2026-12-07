# Coverage (`--cov`)

`--cov` measures which lines of your code the tests ran, with the options you know from
pytest-cov: `--cov`, `--cov-report`, `--cov-fail-under` and `--no-cov`. The result is an
ordinary **coverage.py data file**, so `coverage report`, `coverage html`, Codecov,
diff-cover and anything else that reads `.coverage` works on it unchanged.

rustest measures lines only. A session that asks for branch coverage is handed to pytest,
where pytest-cov measures it; see [Branch coverage goes to pytest](#branch-coverage-goes-to-pytest).

## Install

coverage.py is an optional extra, so a run that never asks for coverage never loads it:

```bash
pip install 'rustest[cov]'
```

Without it, `--cov` exits 4 with a message naming the extra.

## Measure a run

```bash
rustest --cov=src tests/                     # measure src/, print the terminal table
rustest tests/ --cov                         # measure the whole rootdir
rustest --cov=src --cov=plugins tests/       # two source trees
rustest --cov=src --cov-report=xml tests/    # Cobertura XML at coverage.xml
rustest --cov=src --cov-report=xml:build/cov.xml --cov-report=term tests/
rustest --cov=src --cov-report=html --cov-fail-under=90 tests/   # HTML in htmlcov/, fail below 90%
rustest --cov=src --no-cov tests/            # coverage off
```

The recording below measures a small `src/shop` package. `cart.py` is partly tested and
`discounts.py` is never imported. The second command adds the `Missing` column and a 90%
threshold:

{{< termshow file="coverage-report" autoplay="false" loop="false" >}}

Files the tests never imported still appear, at 0%, as they do under `coverage run`. The
threshold check fails the run with pytest-cov's two messages.

### What `--cov` takes

`--cov` takes a **path to a directory**. With no value it measures the rootdir: the directory
of the config file rustest resolved, which is not necessarily the directory you are in.

Two differences from pytest-cov:

- A package name such as `--cov=mypkg` is not resolved. Give the directory instead,
  `--cov=src/mypkg`. A value that is not a directory exits 4.
- A bare `--cov` measures the rootdir. pytest-cov measures everything outside the standard
  library and installed packages.

Because the value is optional, a bare `--cov` swallows the argument after it.
`rustest --cov tests/` measures `tests/` and runs the tests in the current directory, which is
rarely what you meant. Put the paths first (`rustest tests/ --cov`), or attach the source with
`=` (`rustest --cov=src tests/`).

### Where the data goes

The combined data lands in `.coverage` in the directory you ran from, which is coverage.py's
own default. Any coverage.py command works afterwards with no further arguments:

```bash
rustest --cov=src tests/
coverage html          # or: coverage report, coverage json, coverage lcov, coverage annotate
```

Your project's `[report]` settings (`[tool.coverage.report]` in `pyproject.toml`, or the
`[report]` section of `.coveragerc`) apply to every report, because the reports are
coverage.py's: `exclude_lines`, `exclude_also`, `omit`, `include`, `precision`,
`skip_covered`, `sort`, `fail_under`.

## Reports

`--cov-report` takes pytest-cov's types. It is repeatable, and for each type the last one
given wins.

| `--cov-report=` | Writes |
| --- | --- |
| `term` | The terminal table. The default when `--cov` is given |
| `term-missing` | The table with a `Missing` column |
| `term:skip-covered`, `term-missing:skip-covered` | The same, without fully covered files |
| `html[:DIR]` | An HTML report, default `htmlcov` |
| `xml[:PATH]` | Cobertura XML, default `coverage.xml` |
| `json[:PATH]` | JSON, default `coverage.json` |
| `lcov[:PATH]` | LCOV, default `coverage.lcov` |
| `annotate[:DIR]` | Annotated source files, next to the source by default |
| `markdown[:PATH]`, `markdown-append[:PATH]` | A Markdown table, written or appended, default `coverage.md` |
| empty: `--cov-report=` | No report. The data file is still written |

Each file report prints pytest-cov's confirmation line afterwards, such as
`Coverage HTML written to dir htmlcov`.

## Fail under a threshold

`--cov-fail-under MIN`, or `fail_under` in the `[report]` section, fails the run when the total
is below `MIN` percent. A run that was otherwise green (exit 0 or 5) exits **1** and prints
pytest-cov's messages, as in the recording above:

- `ERROR: Coverage failure: total of N is less than fail-under=MIN`
- `FAIL Required test coverage of MIN% not reached. Total coverage: N%`

A run that already failed keeps its own exit code.

## Switch it off

`--no-cov` turns coverage off whatever the other options say, so a project whose `addopts`
carries `--cov` can still run one quick pass without it. `--cov-report`, `--cov-fail-under`
and `--cov-branch` without `--cov` do nothing, as under pytest-cov.

## What is supported

| Option | Status |
| --- | --- |
| `--cov[=DIR]` | Supported. Repeatable; no value means the rootdir |
| `--cov-report` | Supported, every pytest-cov type. See [Reports](#reports) |
| `--cov-fail-under`, `--no-cov` | Supported |
| `--cov-branch`, `branch = True` in `.coveragerc` or `[tool.coverage.run]` | Handed to pytest. See below |
| `--cov` with `--collect-only` | Handed to pytest |
| `--cov-append`, `--cov-config`, `--cov-context` | Not implemented |

Under `--llm`, the coverage table goes to stderr so stdout stays JSONL.

## Branch coverage goes to pytest

rustest measures lines only. Reporting a line percentage against a threshold you set for
branches would overstate your coverage, so a session that asks for branches, with
`--cov-branch` or with `branch = True` in the coverage configuration, is **handed to
pytest**. pytest-cov then measures branches, at pytest's speed, which needs pytest-cov
installed.

With `--no-pytest-fallback`, the request is refused instead, with exit 4:

{{< termshow file="coverage-branch" autoplay="false" loop="false" >}}

To keep running under rustest and still get branch data, run it under coverage.py's own
tracer:

```bash
coverage run --branch --source=src -m rustest tests/
coverage report
```

That measures branches at coverage.py's tracing cost rather than the cost described below.

## How it works, and what it costs

Each worker turns on `sys.monitoring` ([PEP 669](https://peps.python.org/pep-0669/))
`PY_START` events before it imports anything. The handler decides once per code object
whether its file is inside a measured tree. If it is, the handler arms `LINE` events **on that
code object only**. Either way it answers `DISABLE`, so the code object never fires `PY_START`
again. The `LINE` handler records the line and also answers `DISABLE`, retiring that location
for the rest of the run. This is the design coverage.py's own `sysmon` core uses.

That design sets the cost:

| Situation | Measured cost |
| --- | --- |
| A run **without** `--cov` | None. No monitoring tool is registered |
| A line in a loop, after its first execution | +0.001 to 0.004 µs per call, indistinguishable from noise |
| First execution of a code object in a measured file | About 3 to 7 µs, once |
| First execution of a code object **outside** the measured trees | About 0.4 to 0.5 µs, once |
| `import coverage`, per worker, at start-up | About 250 ms |

The per-test cost grows with how much *new* code a test reaches, not with how long it runs.

Each worker writes its own `.coverage.<host>.<pid>.<random>` file, coverage.py's
parallel-mode naming, and the orchestrator merges them with `Coverage.combine`, the code path
`coverage combine` runs after `coverage run -p`.

## Accuracy

rustest's executed line sets are compared against coverage.py's own runs of the same suites.
On CPython 3.14 they are **identical** to coverage.py's default (`sysmon`) core, including
import-time lines, conftest bodies, fixture teardowns run at session end, generators, async
tests, `unittest.TestCase` classes, and files the suite never imported (which report 0%, as
they do under `coverage run`).

One difference is documented, and it lies between coverage.py's *own* two cores. A bare
annotation in a class body (`x: int`) exists only in the PEP 649 `__annotate__` code object.
coverage.py's `sysmon` core skips those code objects and its C tracer does not, so the C
tracer records the line and `sysmon` does not. rustest skips them, so it agrees with `sysmon`,
coverage.py's default on 3.14.
