# LLM output mode (`--llm`)

`--llm` replaces the terminal output with **JSONL**, one JSON object per line, for coding agents
and scripts that parse test results. A run with one failure is three lines, and the failure
carries the assertion with its values filled in.

```bash
rustest tests/test_auth.py --llm
```

```json
{"t":"meta","schema_version":5,"tool":"rustest","version":"1.0.0rc1","rootdir":"C:/tmp/llm-repo","total":2}
{"t":"fail","id":"tests/test_auth.py::test_login","file":"tests/test_auth.py","line":13,"status":"failed","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\llm-repo\\tests\\test_auth.py\", line 13, in test_login\n    assert response.status == 200\nAssertionError: assert 401 == 200\n +  where 401 = <test_auth.Response object at 0x00000195FA4A7A10>.status","stdout":"POST /login user=admin"}
{"t":"summary","total":2,"passed":1,"failed":1,"skipped":0,"xfailed":0,"xpassed":0,"error":0,"deselected":0,"collection_errors":0,"duration":0.439,"exit_code":1}
```

- **stdout is JSONL and nothing else.** Worker stderr, a `pytest.exit()` banner and a `--cov`
  table go to stderr, so `rustest --llm > results.jsonl` is a valid document. No progress, no
  colour.
- **The exit code is unchanged**: 0 clean, 1 failures, 2 collection errors, 5 nothing collected.
- **Only failures and errors get lines** by default. Passing and skipped tests are counted in the
  summary.
- **Deterministic.** Lines are in manifest order (pytest's collection order) at any `-n`, so the
  same failures give the same bytes across runs, apart from `split` lines.

## Output structure

Lines are written once, when the run completes, in this order:

1. `meta`: always first.
2. `split`: one per file divided across workers under `-n`.
3. `error`: one per collection error, then one per teardown failure.
4. `fail`: one per failed or errored test.
5. `skip`: one per skipped, xfailed or xpassed test, **only** under `-v`.
6. `terminal_summary`: when a `pytest_terminal_summary` hook wrote something.
7. `summary`: always last.

::: {.callout-note title="Completion sentinel"}
The `summary` line is always the last line of a completed run. If it is missing, the run was
interrupted.
:::

## Line types

### `meta`

```json
{"t":"meta","schema_version":5,"tool":"rustest","version":"1.0.0rc1","rootdir":"C:/tmp/llm-repo","total":8}
```

| Field | Meaning |
|-------|---------|
| `schema_version` | Wire version, an integer. Bumped on any breaking change |
| `tool` | Always `"rustest"` |
| `version` | The rustest package version |
| `rootdir` | Absolute rootdir, with forward slashes. Every `id` and `file` is relative to it |
| `total` | Tests selected for this run, after `-k`/`-m` deselection |
| `pytest_fallback` | Present only when the session was handed to pytest, listing why. A failure's `msg` is then pytest's own traceback text. See [When rustest hands a session to pytest](pytest-compat.md#when-rustest-hands-a-session-to-pytest) |

### `fail`

```json
{"t":"fail","id":"tests/test_net.py::TestNet::test_timeout","file":"tests/test_net.py","line":3,"status":"failed","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\llm-repo\\tests\\test_net.py\", line 9, in test_timeout\n    client.connect()\n    ~~~~~~~~~~~~~~^^\n  File \"C:\\tmp\\llm-repo\\tests\\test_net.py\", line 3, in connect\n    raise TimeoutError(\"connection timed out after 5s\")\nTimeoutError: connection timed out after 5s"}
```

| Field | Meaning |
|-------|---------|
| `id` | Node id, `path::Class::test[param]`, path relative to `rootdir` |
| `file` | The `id` up to the first `::` |
| `line` | Line of the innermost traceback frame, the one that raised (here 3, in `connect`, not 9 in the test). **Omitted** when the message is not a traceback |
| `status` | `failed` (the test body raised) or `error` (a fixture raised during setup, so the body never ran) |
| `msg` | The whole failure message. See [The message is the payload](#the-message-is-the-payload) |
| `stdout` / `stderr` | Captured output, present only when non-empty. See [Captured output](#captured-output) |
| `stdout_omitted` / `stderr_omitted` | Number of lines dropped by truncation, when any were |

### `error`

A failure that is not a test's own outcome: a file that never imported, or a fixture teardown
that raised after the test passed (pytest's `ERROR at teardown of test_x`).

```json
{"t":"error","scope":"teardown","id":"tests/test_db.py::test_last","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\llm-repo\\tests\\test_db.py\", line 7, in pool\n    raise RuntimeError(\"pool already closed\")\nRuntimeError: pool already closed"}
{"t":"error","scope":"collection","file":"tests/test_broken.py","msg":"Traceback (most recent call last):\n ... \n  File \"C:\\tmp\\llm-coll\\tests\\test_broken.py\", line 3\n    y = 2\nIndentationError: unexpected indent"}
```

| Field | Meaning |
|-------|---------|
| `scope` | `collection`: the file never imported, so none of its tests ran. `teardown`: a fixture raised during a test's teardown; the test's own fixture, or a class-, module- or session-scoped one whose scope ended with that test |
| `id` | For `scope: "teardown"`, the test whose teardown raised (added in schema 3). Absent only when a worker died and the engine could not tell which test it was |
| `file` | For `scope: "collection"` only |
| `msg` | The engine's message, verbatim |

::: {.callout-warning title="A collection error interrupts the run"}
As under pytest, one file that fails to import exits 2 and no tests run, even if other files
collected. The `summary` then has `total` 0 and `collection_errors` 1 or more, so an agent does
not read "no failures" off an aborted run.
:::

### `skip` (with `-v`)

```json
{"t":"skip","id":"tests/test_slow.py::test_rounding","file":"tests/test_slow.py","status":"xfailed","reason":"rounding bug"}
```

`status` is `skipped`, `xfailed` or `xpassed`. A non-strict XPASS appears here, since its `xfail`
mark has gone stale; a *strict* XPASS is a `fail` line with `failed`.

### `split`

```json
{"t":"split","file":"tests/test_slow.py","workers":["gw0","gw1","gw2"],"tests":[4,4,4]}
```

Under `-n`, a long file's tests can be cut into contiguous slices across workers:
`workers[i]` ran the next `tests[i]` tests, in collection order. Each slice is its own module
instance, so a module- or class-scoped fixture sets up once per slice. A file that ran in one
worker gets no line. Added in schema 5; see
[pytest compatibility](pytest-compat.md#a-long-test-file-can-be-split-across-workers).

### `terminal_summary`

```json
{"t":"terminal_summary","text":"================================= environment =================================\ndatabase: postgres 16 (docker)"}
```

What the session's `pytest_terminal_summary` hooks wrote, in one `text` field, as the terminal
would print it. Absent when no hook wrote anything. Added in schema 4.

### `summary`

```json
{"t":"summary","total":8,"passed":3,"failed":2,"skipped":1,"xfailed":1,"xpassed":0,"error":2,"deselected":0,"collection_errors":0,"duration":0.496,"exit_code":1}
```

| Field | Meaning |
|-------|---------|
| `total` | Tests selected, after deselection |
| `passed` / `failed` / `skipped` / `xfailed` / `xpassed` / `error` | The six status counts, always present, including zeros |
| `deselected` | Removed by `-k` / `-m` |
| `collection_errors` | Files that failed to import. Each has an `error` line |
| `duration` | Wall-clock seconds for the run, to 3 decimal places |
| `exit_code` | The code the process returns |
| `stopped_early` | `true`, and **present only**, when `-x` or `--maxfail` cut the run short |

The counts are the engine's own, not a tally of the lines, so they are right under `-q` and
under `--maxfail`, where `total` is the selection rather than what ran.

::: {.callout-important title="Check `stopped_early`"}
`{"failed":1,"passed":0,"total":9}` reads as "one failure in nine" even when eight never ran.
Check for `stopped_early` before concluding anything about tests that produced no line.
:::

### Two meanings of "error"

- `summary.error` counts **tests** whose setup or teardown raised. A setup error is a `fail` line
  with `"status":"error"`. A teardown error is an `error` line with `"scope":"teardown"`, and
  since the body passed, that test also counts in `passed`.
- `summary.collection_errors` counts **files** that never imported (`"scope":"collection"`).
  Only these mean the report is incomplete.

## The message is the payload

`msg` carries the failure message **whole**: the traceback with rustest's own frames filtered
out, ending in the assertion rewritten with its values (`assert 401 == 200`, and where the 401
came from), not only the source text. `line` is read from the last frame of that text.

## Verbosity

```bash
rustest tests/ --llm -q     # failures without captured output
rustest tests/ --llm        # plus captured stdout/stderr, last 50 lines
rustest tests/ --llm -v     # plus one skip line per skipped, xfailed or xpassed test
```

`-qv` cancels out to the default.

## Captured output

Captured `stdout` and `stderr` attach to the failure that produced them, truncated to the **last
50 lines**, with the dropped count in `stdout_omitted` / `stderr_omitted`. `--llm-full` keeps
everything. `--llm-full` without `--llm` exits 4.

## Discovering the schema

`rustest --llm-schema` prints a JSON Schema (draft 2020-12) for every line type and exits 0,
before any collection, so it works even where a run would fail. Its `version` field matches
`schema_version` on the `meta` line.

## The agent loop

```bash
rustest --llm           # find what is broken
# ...fix it...
rustest --lf --llm      # re-check only what failed
```

The `--lf` run carries only the relevant `fail` lines and a `total` equal to the number of
failures, off a cached collection (see [Performance](performance.md)). To pick a subset yourself,
pass `id` values as arguments: `rustest --llm tests/test_x.py::test_a`.

## Combining with other options

| Option | Under `--llm` |
|------|---------------|
| `-n` | No effect on the output, apart from `split` lines |
| `-k` / `-m` | Narrow the run; `total` and `deselected` account for each other |
| `--lf` / `--ff` | Narrow or reorder the selection, and the stream follows |
| `-x` / `--maxfail` | Cut the run short and set `stopped_early` |
| `--cov` | Works. The coverage table goes to **stderr** |
| `--report-json` | Works, independently of `--llm` |
| `-s` | Works, but captures are then empty |
| `--collect-only` | **Refused** (exit 4). Its stdout is already one node id per line |

## Edge cases

- **No tests collected:** a `meta` line and an all-zero `summary` with `exit_code` 5.
- **Non-ASCII node ids:** escaped as `\uXXXX`, so the document survives a non-UTF-8 console.
- **Line endings in captures:** normalised to `\n` on every platform.
