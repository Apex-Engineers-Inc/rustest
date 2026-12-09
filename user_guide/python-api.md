# Python API

`rustest.run()` runs a suite from Python and returns pytest's exit code as an `int`. It is the
entry point the `rustest` command calls.

<!--rustest.mark.skip-->
```python
import sys

from rustest import run

sys.exit(run(paths=["tests"]))
```

An **empty** `paths` means no path was given, so `testpaths` decides, as under pytest. The exit
codes are pytest's; see [CLI usage](cli.md#exit-codes).

::: {.callout-warning title="Changed in 1.0"}
`run()` is now **keyword-only** and returns an **`int`**, not a `RunReport`. `capture_output`,
`pytest_compat`, `no_color` and `verbose` are gone (`color="never"` replaces `no_color`), and an
old call raises `TypeError` naming the keyword. See the [upgrade guide](migration-guide.md).
:::

## Arguments

All keyword-only.

| Argument | Type | Default | CLI equivalent |
|---|---|---|---|
| `paths` | `Sequence[str]` | *required* | positional paths |
| `workers` | `int \| None` | `None` (4, capped by CPU count) | `-n` / `--workers` |
| `keyword` | `str \| None` | `None` | `-k` |
| `mark_expr` | `str \| None` | `None` | `-m` |
| `report_json` | `str \| None` | `None` | `--report-json` |
| `fail_fast` | `bool` | `False` | `-x` |
| `max_fail` | `int` | `0` (no limit) | `--maxfail` |
| `last_failed_mode` | `"none"` / `"only"` / `"first"` | `"none"` | `--lf` / `--ff` |
| `capture` | `bool` | `True` | `-s` clears it |
| `codeblocks` | `bool \| None` | `None` (config decides, off by default) | `--codeblocks` / `--no-codeblocks` |
| `verbosity` | `int` | `0` | `-q` is `-1`, `-v` is `1` |
| `cov` | `Sequence[str] \| None` | `None` | `--cov` |
| `cov_report` | `Sequence[str] \| None` | `None` | `--cov-report` |
| `cov_fail_under` | `float \| None` | `None` (the coverage config's `fail_under`) | `--cov-fail-under` |
| `llm` | `bool` | `False` | `--llm` |
| `llm_full` | `bool` | `False` | `--llm-full` |
| `color` | `"auto"` / `"yes"` / `"no"` (or `"always"` / `"never"`) | `"auto"` | `--color` |
| `ascii` | `bool` | `False` | `--ascii` |
| `pytest_fallback` | `bool` | `False` | the CLI turns it on; `--no-pytest-fallback` turns it off |
| `strict_markers` | `bool` | `False` | `--strict-markers` |

- `pytest_fallback=True` stops at the collection barrier, before anything runs, when a conftest
  or plugin defines a hook only pytest can honour, and raises `rustest.core.NeedsPytest` (its
  `reasons` name each hook; it is not exported from `rustest`). The default `False` runs the
  session and prints a `NOTE` on stderr naming the hooks it did not run.
- `cov=None` means no coverage, and is the only value that registers no `sys.monitoring` tool in
  the workers. `cov=[""]`, what a bare `--cov` produces, measures the rootdir. Coverage needs the
  `cov` extra; see [Coverage](coverage.md).
- Output always goes to the process's streams; `run()` never returns it as a string. Captured
  streams are not terminals, so they get pytest's plain progress lines.

## Getting results

For detail, pass `report_json=` and read the file:

<!--rustest.mark.skip-->
```python
import json

from rustest import run

run(paths=["tests"], report_json="report.json", verbosity=-1)

with open("report.json", encoding="utf-8") as fh:
    report = json.load(fh)

print(report["summary"]["passed"], "passed")
for test in report["tests"]:
    if test["status"] in {"failed", "error"}:
        print(test["id"], "->", test["message"].splitlines()[-1])
```

The report (schema version 2) has `version`, `rootdir`, `exit_code`, `summary` (`total`, the six
status counts, `deselected`, `duration`), `tests` and `collection_errors`. Each test has `id`,
`status`, `duration` and, when it failed, `message`. `tests` is in manifest order at any `-n`.
The six statuses are `passed`, `failed`, `skipped`, `xfailed`, `xpassed` and `error` (setup or
teardown raised).

For a tool or agent rather than a script, [`--llm`](llm-output.md) is usually a better fit:
failures only, on stdout, with a published schema.

## The iterate-on-failures loop

<!--rustest.mark.skip-->
```python
from rustest import run

if run(paths=["tests"]) != 0:
    # ... make a fix ...
    run(paths=["tests"], last_failed_mode="only")
```

## What is not here

`run()` is a runner, not a framework API. There is no programmatic hook for changing
collection, registering fixtures outside a `conftest.py`, or subscribing to test events: rustest
does not run pytest's plugin system ([details](pytest-plugins.md)). To react to individual
results, read the `report_json` file or consume [`--llm`](llm-output.md).
