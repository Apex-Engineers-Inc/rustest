# LLM output mode (`--llm`)

`--llm` replaces the terminal output with **JSONL**, one JSON object per line. It is built for
coding agents (Claude Code, Cursor, Copilot and similar tools) and for any script that parses
test results rather than reading them. A run with one failure costs three lines, and each
failure line carries the assertion with its values already filled in.

```bash
rustest tests/test_auth.py --llm
```

The examples on this page are real output, from a small project in `C:/tmp/llm-repo` on
Windows; your `rootdir` and traceback paths will be your own.

```json
{"t":"meta","schema_version":5,"tool":"rustest","version":"1.0.0rc1","rootdir":"C:/tmp/llm-repo","total":2}
{"t":"fail","id":"tests/test_auth.py::test_login","file":"tests/test_auth.py","line":13,"status":"failed","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\llm-repo\\tests\\test_auth.py\", line 13, in test_login\n    assert response.status == 200\nAssertionError: assert 401 == 200\n +  where 401 = <test_auth.Response object at 0x00000195FA4A7A10>.status","stdout":"POST /login user=admin"}
{"t":"summary","total":2,"passed":1,"failed":1,"skipped":0,"xfailed":0,"xpassed":0,"error":0,"deselected":0,"collection_errors":0,"duration":0.439,"exit_code":1}
```

**stdout is JSONL and nothing else.** Every diagnostic without a line type (the workers' own
stderr, a `pytest.exit()` banner, a `--cov` table) goes to stderr, so
`rustest --llm > results.jsonl` produces a valid document with nothing to strip. There is no
live progress and no colour; `--color` and `--ascii` have nothing to change.

**`--llm` never changes the exit code.** 0 clean, 1 failures, 2 collection errors, 5 nothing
collected: the same codes the terminal output returns for the same run.

## Why JSONL

An agent reading test output needs two things: what broke and why, so it can act; and whether
everything else stayed green, as one number. JSONL gives both, with three properties that
matter to a machine reader:

- **Unambiguous.** Test names, paths and messages contain spaces and colons. JSON string
  escaping removes the guesswork of splitting space-delimited text.
- **Deterministic.** Lines come out in manifest order (pytest's collection order), which the
  engine reassembles whichever worker finished first. Identical failures produce identical
  bytes across runs and across `-n`, apart from `split` lines, which say how `-n` divided a
  file. That is what makes prompt caching and run-to-run diffs work.
- **Signal only.** By default only failures and errors get lines. Passing and skipped tests
  are counted in the summary, so a 5,000-test run with two failures costs four lines.

## Output structure

Lines are written once, when the run completes, in this order:

1. `meta`: the header, always first.
2. `split`: one per file divided across workers under `-n`.
3. `error`: one per collection error, then one per teardown failure.
4. `fail`: one per failed or errored test, in manifest order.
5. `skip`: one per skipped, xfailed or xpassed test, **only** under `-v`.
6. `terminal_summary`: when a `pytest_terminal_summary` hook wrote something.
7. `summary`: always last.

Errors come before failures on purpose. A file that did not import is a larger problem than an
assertion that did not hold, because none of its tests were attempted.

This `-v` run over a project with a teardown error, a setup error, two failures, a skip and an
xfail shows the order:

```json
{"t":"meta","schema_version":5,"tool":"rustest","version":"1.0.0rc1","rootdir":"C:/tmp/llm-repo","total":8}
{"t":"error","scope":"teardown","id":"tests/test_db.py::test_last","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\llm-repo\\tests\\test_db.py\", line 7, in pool\n    raise RuntimeError(\"pool already closed\")\nRuntimeError: pool already closed"}
{"t":"fail","id":"tests/test_auth.py::test_login","file":"tests/test_auth.py","line":13,"status":"failed","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\llm-repo\\tests\\test_auth.py\", line 13, in test_login\n    assert response.status == 200\nAssertionError: assert 401 == 200\n +  where 401 = <test_auth.Response object at 0x000001A2C9DD7A10>.status","stdout":"POST /login user=admin"}
{"t":"fail","id":"tests/test_db.py::test_query","file":"tests/test_db.py","line":16,"status":"error","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\llm-repo\\tests\\test_db.py\", line 16, in connection\n    raise ConnectionError(\"database is not running\")\nConnectionError: database is not running"}
{"t":"fail","id":"tests/test_net.py::TestNet::test_timeout","file":"tests/test_net.py","line":3,"status":"failed","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\llm-repo\\tests\\test_net.py\", line 9, in test_timeout\n    client.connect()\n    ~~~~~~~~~~~~~~^^\n  File \"C:\\tmp\\llm-repo\\tests\\test_net.py\", line 3, in connect\n    raise TimeoutError(\"connection timed out after 5s\")\nTimeoutError: connection timed out after 5s"}
{"t":"skip","id":"tests/test_slow.py::test_big","file":"tests/test_slow.py","status":"skipped","reason":"not ready"}
{"t":"skip","id":"tests/test_slow.py::test_rounding","file":"tests/test_slow.py","status":"xfailed","reason":"rounding bug"}
{"t":"summary","total":8,"passed":3,"failed":2,"skipped":1,"xfailed":1,"xpassed":0,"error":2,"deselected":0,"collection_errors":0,"duration":0.496,"exit_code":1}
```

::: {.callout-note title="Completion sentinel"}
The `summary` line is always the last line of a completed run. If it is missing, the run was
interrupted, and your tooling can rely on that.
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
| `total` | Tests selected for this run, after `-k`/`-m` deselection, so a reader knows the size of the run from the first line |
| `pytest_fallback` | Present only when the session was handed to pytest, listing why. A failure's `msg` is then pytest's own traceback text. See [When rustest hands a session to pytest](pytest-compat.md#when-rustest-hands-a-session-to-pytest) |

### `fail`

```json
{"t":"fail","id":"tests/test_net.py::TestNet::test_timeout","file":"tests/test_net.py","line":3,"status":"failed","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\llm-repo\\tests\\test_net.py\", line 9, in test_timeout\n    client.connect()\n    ~~~~~~~~~~~~~~^^\n  File \"C:\\tmp\\llm-repo\\tests\\test_net.py\", line 3, in connect\n    raise TimeoutError(\"connection timed out after 5s\")\nTimeoutError: connection timed out after 5s"}
```

| Field | Meaning |
|-------|---------|
| `id` | Node id, `path::Class::test[param]`, path relative to `rootdir` |
| `file` | The `id` up to the first `::`, so you never have to split it |
| `line` | Line of the innermost traceback frame, the frame that raised. Here that is line 3, inside `connect`, not line 9 in the test. **Omitted** when the message is not a traceback |
| `status` | `failed` (the test body raised) or `error` (a fixture raised during setup, so the body never ran) |
| `msg` | The whole failure message. See [The message is the payload](#the-message-is-the-payload) |
| `stdout` / `stderr` | Captured output, present only when non-empty. See [Captured output](#captured-output) |
| `stdout_omitted` / `stderr_omitted` | Number of lines dropped by truncation, when any were |

### `error`

A failure that is not a test's own outcome: a file that never imported, or a fixture teardown
that raised after the test itself passed (pytest's `ERROR at teardown of test_x`).

```json
{"t":"error","scope":"teardown","id":"tests/test_db.py::test_last","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\llm-repo\\tests\\test_db.py\", line 7, in pool\n    raise RuntimeError(\"pool already closed\")\nRuntimeError: pool already closed"}
{"t":"error","scope":"collection","file":"tests/test_broken.py","msg":"Traceback (most recent call last):\n ... \n  File \"C:\\tmp\\llm-coll\\tests\\test_broken.py\", line 3\n    y = 2\nIndentationError: unexpected indent"}
```

The collection `msg` above is shortened at the `...`: the real message also carries
the frames of rustest's importer and of `importlib` above the file's own.

| Field | Meaning |
|-------|---------|
| `scope` | `collection`: the file never imported, so none of its tests ran. `teardown`: a fixture raised while a test's teardown ran it; the test's own fixture, or a class-, module- or session-scoped one whose scope ended with that test |
| `id` | For `scope: "teardown"`, the test whose teardown raised. Absent only when a worker died and the engine could not tell which test it was |
| `file` | For `scope: "collection"` only |
| `msg` | The engine's message, verbatim |

::: {.callout-note title="Changed in schema 3"}
`id` was added. Schema 2 reported a teardown error with no test attached; schema 3 names the
test whose teardown raised, as pytest's `ERROR at teardown of` does.
:::

::: {.callout-warning title="A collection error interrupts the run"}
As under pytest, one file that fails to import exits 2 even when the other files collected,
and none of their tests run. The `summary` line then has `total` 0 and `collection_errors`
1 or more, which is what stops an agent reading "no failures" off an aborted run.
:::

### `skip` (with `-v`)

```json
{"t":"skip","id":"tests/test_slow.py::test_rounding","file":"tests/test_slow.py","status":"xfailed","reason":"rounding bug"}
```

`status` is `skipped`, `xfailed` or `xpassed`. A non-strict XPASS appears here rather than
being dropped, because it is a test whose `xfail` mark has gone stale. A *strict* XPASS is
reported as `failed` and gets a `fail` line.

### `split`

```json
{"t":"split","file":"tests/test_slow.py","workers":["gw0","gw1","gw2"],"tests":[4,4,4]}
```

Under `-n`, a long file's tests can run in more than one worker, as they can under
`pytest -n`. rustest cuts them into contiguous slices: `workers[i]` ran the next `tests[i]`
tests, in collection order. Each slice is its own module instance, so a module- or
class-scoped fixture sets up once per slice. This line answers "why did my module fixture run
three times". A file whose tests all ran in one worker gets no line. See
[pytest compatibility](pytest-compat.md#a-long-test-file-can-be-split-across-workers) for when
a file is split. The `split` line was added in schema 5.

### `terminal_summary`

```json
{"t":"terminal_summary","text":"================================= environment =================================\ndatabase: postgres 16 (docker)"}
```

What the session's `pytest_terminal_summary` hooks wrote, in one `text` field, as the terminal
output would print it. This one came from a conftest hook calling
`terminalreporter.write_sep("=", "environment")` and `write_line(...)`. The line is absent when
no hook wrote anything. The `terminal_summary` line was added in schema 4.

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

The counts are the engine's own, not a tally of the lines above. They are correct under `-q`,
where no `skip` lines are written, and under `--maxfail`, where `total` is the selection rather
than what ran.

::: {.callout-important title="Check `stopped_early`"}
`{"failed":1,"passed":0,"total":9}` reads as "one failure in a suite of nine" even when eight
of the nine never ran. Check for `stopped_early` before concluding anything about the tests
that produced no line.
:::

### Two meanings of "error"

Two counts share the word, and they are deliberately different numbers:

- `summary.error` counts **tests** whose setup or teardown raised. A setup error has a `fail`
  line with `"status":"error"`. A teardown error has an `error` line with
  `"scope":"teardown"`, and because the test body itself passed, that test is also counted in
  `passed`. In the run above, `test_last` is one of the 3 passed and one of the 2 errors.
- `summary.collection_errors` counts **files** that never imported. They have `error` lines
  with `"scope":"collection"`, and only they mean the report is incomplete.

The terminal summary line folds the two together, because a person wants one number. A
machine reader needs the distinction.

## The message is the payload

`msg` carries the worker's failure message **whole**: the traceback with rustest's own frames
filtered out, ending in the assertion with its values filled in.

```text
Traceback (most recent call last):
  File "C:\tmp\llm-repo\tests\test_auth.py", line 13, in test_login
    assert response.status == 200
AssertionError: assert 401 == 200
 +  where 401 = <test_auth.Response object at 0x00000195FA4A7A10>.status
```

rustest rewrites assertions, so the message reports the **values**: `assert 401 == 200`, and
where the 401 came from, not only the source text `assert response.status == 200`. For a coding
agent this is the most useful string in the run, and it needs no parsing.

::: {.callout-note title="Changed in schema 2"}
Schema 1 (rustest 0.18) split this string into `error`, `msg`, `expected`, `actual`, `code`
and `frames` with six regexes over the traceback. The `expected`/`actual` pair appeared only
for comparisons a regex recognised, and the rewritten values were lost. Schema 2 emits the
message whole.

The one field still read from the text is `line`, because the runner's internal wire carries
no line number. It is taken from the last frame and **omitted** when there is no frame, rather
than set to `0` as schema 1 did.
:::

## Verbosity

`-q` and `-v` change what each failure costs, without changing the line order:

```bash
rustest tests/ --llm -q     # failures without captured output: the cheapest useful mode
rustest tests/ --llm        # plus captured stdout/stderr, last 50 lines
rustest tests/ --llm -v     # plus one skip line per skipped, xfailed or xpassed test
```

`-qv` cancels out to the default, as it does for the terminal output.

## Captured output

Captured `stdout` and `stderr` are attached to the failure that produced them, truncated to
the **last 50 lines**, because the output just before a failure is the part worth spending
tokens on. The number of dropped lines is reported in `stdout_omitted` / `stderr_omitted`, so
you can tell a short capture from a truncated one and decide whether a rerun is worth it.
`--llm-full` keeps everything:

```bash
rustest tests/ --llm --llm-full
```

`--llm-full` without `--llm` is a usage error (exit 4): it would change nothing, and rustest
refuses options that would do nothing rather than accepting them silently.

## Discovering the schema

`--llm-schema` prints a JSON Schema (draft 2020-12) describing every line type, and exits 0,
so a tool can learn the format without reading this page:

```bash
rustest --llm-schema
```

It answers before any collection happens, so it works even in a directory whose configuration
would make a run fail. The document's `version` field matches `schema_version` on the `meta`
line.

## The agent loop

The mode is designed around one loop:

```bash
rustest --llm           # find what is broken
# ...fix it...
rustest --lf --llm      # re-check only what failed
```

`--lf` (last-failed) narrows the selection to the tests that failed last time, so the second
run's stream carries only the relevant `fail` lines and a `total` equal to the number of
failures. Collection is cached between runs (warm collection of a 500-file, 5,000-test suite
measured 227.6 ms; see [Performance](performance.md)), so the inner loop costs a fraction of a
second and a handful of tokens.

This is why the `summary` line has no `rerun` array. Schema 1 shipped one because the loop
was "read the ids back out and pass them to the next run". rustest's last-failed cache does
that job with no round trip. The `fail` lines still carry every `id` if you want to choose a
subset yourself: an `id` is accepted as an argument, as under pytest, so
`rustest --llm tests/test_x.py::test_a` runs that one test.

## Combining with other options

| Option | Under `--llm` |
|------|---------------|
| `-n` | No effect on the output. Lines are in manifest order at any worker count, apart from `split` lines |
| `-k` / `-m` | Narrow the run; `total` and `deselected` in the summary account for each other |
| `--lf` / `--ff` | Narrow or reorder the selection, and the stream follows |
| `-x` / `--maxfail` | Cut the run short and set `stopped_early` on the summary |
| `--cov` | Works. The coverage table goes to **stderr**, so stdout stays JSONL |
| `--report-json` | Works, independently of `--llm`. Write both if you also want the full report on disk |
| `-s` | Works, but captures are then empty, because the tests wrote straight to the terminal |
| `--collect-only` | **Refused** (exit 4). It runs no test, so a `summary` line would describe a run that never happened. Its stdout is already machine-readable: one node id per line |

## Edge cases

- **No tests collected:** a `meta` line and an all-zero `summary` with `exit_code` 5. Still a
  complete document, so your parser needs no special case.
- **All tests skipped, default verbosity:** counted in `summary`; `skip` lines appear only
  under `-v`.
- **Non-ASCII node ids:** escaped as `\uXXXX` rather than written raw, so the document
  survives a console whose encoding is not UTF-8.
- **Line endings in captures:** normalised to `\n`, so Windows and Linux workers write the
  same bytes for the same output.
