# Coverage (`--cov`)

`--cov` is built in, so **pytest-cov is not needed**. It takes pytest-cov's options (`--cov`,
`--cov-report`, `--cov-fail-under`, `--no-cov`) and writes an ordinary coverage.py `.coverage`
data file, so `coverage report`, `coverage html`, Codecov and diff-cover work on it unchanged.

```bash
rustest --cov=src tests/
```

rustest measures lines only; a session that asks for branch coverage is
[handed to pytest](#branch-coverage-goes-to-pytest).

## Install

The one thing `--cov` needs is coverage.py, as the optional `cov` extra (replacing pytest-cov).
A run that never asks for coverage never loads it. Without it, `--cov` exits 4 with a message
naming the extra.

::: {.panel-tabset}
#### uv
```bash
uv add --dev "rustest[cov]==1.0.0rc1"
```
#### pip
```bash
pip install "rustest[cov]==1.0.0rc1"
```
:::

## Measure a run

```bash
rustest --cov=src tests/                     # measure src/, print the terminal table
rustest tests/ --cov                         # measure the whole rootdir
rustest --cov=src --cov=plugins tests/       # two source trees
rustest --cov=src --cov-report=html --cov-fail-under=90 tests/   # HTML in htmlcov/, fail below 90%
```

The recording measures a small `src/shop` package where `discounts.py` is never imported; the
second command adds the `Missing` column and a 90% threshold:

{{< termshow file="coverage-report" autoplay="false" loop="false" >}}

Files the tests never imported appear at 0%, as under `coverage run`.

### What `--cov` takes

`--cov` takes a **directory**. Two differences from pytest-cov:

- A package name such as `--cov=mypkg` is not resolved; give `--cov=src/mypkg`. A value that is
  not a directory exits 4.
- A bare `--cov` measures the rootdir (the directory of the config file rustest resolved, not
  necessarily the current one). pytest-cov measures everything outside the standard library
  and installed packages.

A bare `--cov` swallows the argument after it: `rustest --cov tests/` measures `tests/` and runs
the tests in the current directory. Write `rustest tests/ --cov` or `rustest --cov=src tests/`.

### Where the data goes

The combined data lands in `.coverage` in the directory you ran from, so any coverage.py
command works afterwards (`coverage html`, `coverage json`, `coverage lcov`, ...). Your
`[tool.coverage.report]` or `.coveragerc` `[report]` settings apply to every report:
`exclude_lines`, `exclude_also`, `omit`, `include`, `precision`, `skip_covered`, `sort`,
`fail_under`.

## Reports

`--cov-report` takes pytest-cov's types. It is repeatable; for each type the last one wins.
Each file report prints pytest-cov's confirmation line, such as
`Coverage HTML written to dir htmlcov`.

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

Under `--llm`, the coverage table goes to stderr so stdout stays JSONL.

## Fail under a threshold

`--cov-fail-under MIN`, or `fail_under` in `[report]`, fails a run whose total is below `MIN`
percent. An otherwise green run (exit 0 or 5) exits **1** with pytest-cov's two messages,
`ERROR: Coverage failure: total of N is less than fail-under=MIN` and
`FAIL Required test coverage of MIN% not reached. Total coverage: N%`. A run that already failed
keeps its own exit code.

## Switch it off

`--no-cov` turns coverage off whatever else is set, so a project whose `addopts` carries
`--cov` can still run a quick pass without it. `--cov-report`, `--cov-fail-under` and
`--cov-branch` without `--cov` do nothing, as under pytest-cov.

## What is supported

| Option | Status |
| --- | --- |
| `--cov[=DIR]` | Supported. Repeatable; no value means the rootdir |
| `--cov-report` | Supported, every pytest-cov type. See [Reports](#reports) |
| `--cov-fail-under`, `--no-cov` | Supported |
| `--cov-branch`, `branch = True` in `.coveragerc` or `[tool.coverage.run]` | Handed to pytest. See below |
| `--cov` with `--collect-only` | Handed to pytest |
| `--cov-append`, `--cov-config`, `--cov-context` | Not implemented |

## Branch coverage goes to pytest

A line percentage checked against a threshold set for branches would overstate your coverage,
so a session asking for branches (`--cov-branch`, or `branch = True` in the coverage config)
is **handed to pytest**, where pytest-cov (which must be installed) measures them. With
`--no-pytest-fallback` it is refused with exit 4:

{{< termshow file="coverage-branch" autoplay="false" loop="false" >}}

To stay on rustest and still get branch data, run it under coverage.py's own tracer, at
coverage.py's tracing cost:

```bash
coverage run --branch --source=src -m rustest tests/
coverage report
```

## Cost and accuracy

rustest records lines with `sys.monitoring` ([PEP 669](https://peps.python.org/pep-0669/)),
the design of coverage.py's own `sysmon` core: each line is recorded once, then switched off.

| Situation | Measured cost |
| --- | --- |
| A run **without** `--cov` | None. No monitoring tool is registered |
| A line in a loop, after its first execution | +0.001 to 0.004 µs per call, indistinguishable from noise |
| First execution of a code object in a measured file | About 3 to 7 µs, once |
| First execution of a code object **outside** the measured trees | About 0.4 to 0.5 µs, once |
| `import coverage`, per worker, at start-up | About 250 ms |

The per-test cost grows with how much *new* code a test reaches, not with how long it runs.
Each worker writes its own coverage.py parallel-mode data file, and they are merged as
`coverage combine` does.

On CPython 3.14 the executed lines are **identical** to coverage.py's default (`sysmon`) core.
The one difference lies between coverage.py's own two cores: a bare class-body annotation
(`x: int`) is recorded by the C tracer but not by `sysmon` or rustest.
