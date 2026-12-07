# Upgrade guide

This page covers upgrading **rustest itself**. If you are coming from pytest rather than
from an older rustest, start at [pytest compatibility](pytest-compat.md). You probably do not
need to change any code at all.

For the full record of every change, see the [Changelog](changelog.md).

## Upgrading from an earlier rustest

This release is a ground-up rewrite of rustest's engine, done so that it runs your existing
pytest suite unchanged: the goal was agreeing with pytest on node ids, outcomes and exit
codes, and being stable and predictable while doing it. The previous engine is deleted, not
frozen, and there is no flag that runs it. The boundary is pytest's plugin and hook system:
the conftest hooks most suites define run natively, and a session that needs anything else is
handed to pytest whole ([when](pytest-compat.md#when-rustest-hands-a-session-to-pytest),
[plugins](pytest-plugins.md)). Everything below is a change you may have to act on.

### `--pytest-compat` is gone

It used to opt into a compatibility *mode*. That mode is now the only behaviour: every run
installs the shim, so `import pytest` resolves to rustest's own implementation whether you
ask for it or not. A flag that can only ever be a no-op is worse than no flag, so passing it
now **exits 4** with a message naming the change.

**Action:** delete `--pytest-compat` from any CI command line, pre-commit hook, `addopts` or
script. `rustest tests/` does what it used to ask for.

### `--v1` is gone

Same exit code, different reason: the engine it selected no longer exists. There is nothing
to fall back to, which means the gap list in [pytest compatibility](pytest-compat.md) is now
the *complete* statement of what rustest does and does not do. No "use `--v1` for this"
escape hatch remains.

Here is what each removed flag prints:

{{< termshow file="migration-guide-removed-flags" autoplay="false" loop="false" >}}

### Option abbreviations are no longer accepted

`--work 4`, `--no-cap` and `--report=x` used to be read as `--workers`, `--no-capture` and
`--report-json`, because argparse expands a unique prefix by default. pytest's parser does
not, and an abbreviation could swallow a conftest's own option that happens to be a prefix of
a rustest flag. An abbreviation is now an unrecognized argument, which hands the session to
pytest.

**Action:** spell every flag in full.

### The public fixture classes are the ones a test receives

`rustest.Cache`, `CaptureFixture`, `LogCaptureFixture`, `MockerFixture`, `TmpPathFactory`,
`TmpDirFactory` and `FixtureRequest` used to be the previous engine's classes, which no
fixture handed out; `isinstance(cache, rustest.Cache)` was false. They are now the engine's
own, so `type(request) is rustest.FixtureRequest` holds. What went with the old classes:
`Cache.makedir`, `cache["key"]`, `caplog.start_capture` and `rustest.LogRecord`
(`caplog.records` holds the standard library's `logging.LogRecord`). Inside a rustest run,
`pytest.Config.getoption` on an unknown option raises as pytest's does, and names pytest never
had (`pytest.capsys`, `pytest.Node`, `pytest.TmpPathFactory`) are gone.

**Action:** none, unless you constructed these classes by hand or used one of the removed
members.

### Python 3.12 is the floor

`requires-python` is `>=3.12`. The engine's coverage integration uses `sys.monitoring`
unconditionally, and that module does not exist before 3.12. Python 3.10 and 3.11 are no
longer supported.

### `rustest.run()` changed shape

This is the breaking change most likely to bite a programmatic caller, because it changes
both the arguments and the return type. Every argument is now **keyword-only**, and several
were renamed:

| Before | Now |
|---|---|
| `capture_output=` | `capture=` |
| `pytest_compat=` | gone; the shim is always installed |
| `no_color=True` | `color="never"` |
| `verbose=` (bool) | `verbosity=` (`-1`, `0` or `1`) |
| `enable_codeblocks=` | `codeblocks=` |
| `pattern=` | `keyword=` |
| returns a `rustest.reporting.RunReport` | returns an **`int`**: pytest's exit code |

`codeblocks=` also changed its default, from `True` to `None`, which means "the config
decides", as on the command line. `run(paths=["README.md"])` with nothing in
`[tool.rustest]` or the pytest ini section now collects nothing; pass `codeblocks=True`
where a script relied on the old default. The full signature is on
[the Python API page](python-api.md).

`run` is now the engine entry point directly rather than a translating wrapper, and that
is deliberate. A compatibility shim would have accepted `pytest_compat=False` and silently
done the opposite, and would have returned an integer where the old type hint promised a
`RunReport`. Instead an old call raises `TypeError` immediately, naming the keyword it does
not recognise.

If you were reading counts off the returned report, pass `report_json=` and read the JSON
file, or use [`--llm`](llm-output.md) if a machine is consuming it.

### `indirect=` parametrization now means what pytest means

`@parametrize(..., indirect=["thing"])` routes the value through the fixture named `thing`
via `request.param`, which is pytest's rule. It used to be rustest-specific: the parameter
*value* was read directly as a fixture name. See [Parametrization](parametrization.md).

### `--llm` output is schema 5

If you have tooling pinned to rustest 0.18's `--llm` JSONL, it will not read this output. The
`meta` line now carries `"schema_version": 5` and the failure objects changed shape: one
whole `msg` instead of six shredded fields, all six status buckets in the summary, and `line`
omitted rather than reported as `0` when there is no frame. A consumer pinned to version 1
should **refuse** rather than half-read, and the published schema marks `schema_version` as
`const: 5` so it can. Run `rustest --llm-schema` for the current contract, and see
[LLM output](llm-output.md).

### Markdown code blocks are off by default, and now execute for real

This is not the same feature it used to be. Two changes, both breaking:

**It is off by default.** Naming a `.md` file used to collect its python fences
unconditionally; now nothing collects until `--codeblocks`, `[tool.rustest] codeblocks =
true`, or the pytest ini section's `codeblocks = true` turns it on. Without one of those,
naming a `.md` file is a usage error, exit 4, `found no collectors for <path>`, which is
pytest's own answer for the same argument.

```bash
rustest README.md user_guide/*.md               # exit 4 unless something enables it
rustest README.md user_guide/*.md --codeblocks   # tests the docs
rustest tests/                                   # a directory never picks up .md, either way
```

**A block's `def test_*` functions really run now, each as its own node.** The old mechanism
indented a block into `def run_codeblock(): <body>` and called the wrapper, so any test
function the block defined was a local of that wrapper: defined, never called, its
assertions never checked. A block now execs at module level, at collect time, and is
enumerated the same way a `.py` file is: a `def test_*` inside it collects and runs as its
own node, `page.md::codeblock_N_line_M::test_name`, and fixtures, `@parametrize`, `Test*`
classes and xunit hooks all work inside it. This surfaced 109 previously invisible failures
on this repository's own docs. That is the feature doing its job rather than a regression,
but it is real work if your own markdown relies on the tier.

Everything that follows from real execution is a further breaking change in its own right:
node ids for a block with tests gain a segment, a broken block is now a failing *test*
rather than a file-level collection error (exit 1, not 2), a stale `--lf` entry for the old
single-node id will not match, an autouse fixture no longer reaches a block's top-level
statements (only the tests inside it) because the body now runs before any fixture closure
exists, deselecting a block with `-k`/`-m`/`--lf` no longer stops its body from running
(collect-time execution again, the same as a `.py` module's top-level code), and a block's
own top-level output is no longer captured or attached to its node. See the Changelog's
"documentation code block execution" entry for the full nine-item list, and
[Markdown testing](markdown-testing.md) for the mechanism itself.

## Older releases

The 0.3 to 0.4 to 0.5 upgrade notes that used to live here have been removed. They described
a runner that predates the current engine by a dozen releases, and
[`CHANGELOG.md`](changelog.md) is the actual historical record.

## Links

- [GitHub Repository](https://github.com/Apex-Engineers-Inc/rustest)
- [Issue Tracker](https://github.com/Apex-Engineers-Inc/rustest/issues)
- [PyPI Package](https://pypi.org/project/rustest/)
