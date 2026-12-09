# Upgrade guide

What to change when upgrading from an **earlier rustest release**. Coming from pytest? This is
not your page: you need no code changes. Run `uv run --with "rustest==1.0.0rc1" rustest` in
your project and read [pytest compatibility](pytest-compat.md). Every change below is in the
[Changelog](changelog.md).

This release replaces rustest's engine so that it runs your pytest suite with no code changes.
The previous engine is deleted and no flag runs it. A session rustest cannot run is handed to
pytest whole, with one line saying why
([when](pytest-compat.md#when-rustest-hands-a-session-to-pytest), [plugins](pytest-plugins.md)).

## Upgrading from an earlier rustest

### `--pytest-compat` and `--v1` are gone

Both now **exit 4** with a message naming the change. The compatibility shim is always
installed, so `--pytest-compat` would be a no-op; the engine `--v1` selected no longer exists,
so [pytest compatibility](pytest-compat.md) is the complete list of what rustest does not do.

**Action:** delete both from CI command lines, pre-commit hooks, `addopts` and scripts.

{{< termshow file="migration-guide-removed-flags" autoplay="false" loop="false" >}}

### Option abbreviations are no longer accepted

`--work 4`, `--no-cap` and `--report=x` used to expand to `--workers`, `--no-capture` and
`--report-json`. pytest's parser does not expand prefixes, and an abbreviation could swallow a
conftest's own option. An abbreviation is now an unrecognized argument, which hands the
session to pytest.

**Action:** spell every flag in full.

### The public fixture classes are the ones a test receives

`rustest.Cache`, `CaptureFixture`, `LogCaptureFixture`, `MockerFixture`, `TmpPathFactory`,
`TmpDirFactory` and `FixtureRequest` are now the classes fixtures hand out, so
`type(request) is rustest.FixtureRequest` holds. Removed with the old classes:
`Cache.makedir`, `cache["key"]`, `caplog.start_capture` and `rustest.LogRecord`
(`caplog.records` holds `logging.LogRecord`). `pytest.Config.getoption` on an unknown option
now raises as pytest's does, and `pytest.capsys`, `pytest.Node` and `pytest.TmpPathFactory`,
which pytest never had, are gone.

**Action:** none, unless you constructed these classes by hand or used a removed member.

### Python 3.12 is the floor

`requires-python` is `>=3.12`: coverage uses `sys.monitoring`, which does not exist before
3.12. Python 3.10 and 3.11 are no longer supported.

### `rustest.run()` changed shape

Every argument is now **keyword-only**, it returns an `int` (pytest's exit code), and several
arguments were renamed. An old call raises `TypeError` naming the keyword it does not
recognise.

| Before | Now |
|---|---|
| `capture_output=` | `capture=` |
| `pytest_compat=` | gone; the shim is always installed |
| `no_color=True` | `color="never"` |
| `verbose=` (bool) | `verbosity=` (`-1`, `0` or `1`) |
| `enable_codeblocks=` | `codeblocks=` |
| `pattern=` | `keyword=` |
| returns a `rustest.reporting.RunReport` | returns an **`int`**: pytest's exit code |

`codeblocks=` now defaults to `None` ("the config decides") instead of `True`, so
`run(paths=["README.md"])` collects nothing unless config enables code blocks; pass
`codeblocks=True` where a script relied on the old default. For counts, pass `report_json=`
and read the file, or use [`--llm`](llm-output.md). Full signature:
[Python API](python-api.md).

### `indirect=` parametrization now means what pytest means

`@parametrize(..., indirect=["thing"])` routes the value through the fixture named `thing` via
`request.param`. It used to read the value itself as a fixture name. See
[Parametrization](parametrization.md).

### `--llm` output is schema 5

Tooling pinned to rustest 0.18's `--llm` JSONL will not read it. The `meta` line carries
`"schema_version": 5`; failures carry one whole `msg` instead of six fields; the summary has
all six status buckets; `line` is omitted rather than `0` when there is no frame. The
published schema marks `schema_version` as `const: 5` so a consumer pinned to version 1 can
refuse. `rustest --llm-schema` prints the current contract; see [LLM output](llm-output.md).

### Markdown code blocks are off by default, and now execute for real

**Off by default.** Nothing in a `.md` file collects until `--codeblocks`, or
`codeblocks = true` in `[tool.rustest]` or the pytest ini section, turns it on. Without it,
naming a `.md` file exits 4 with `found no collectors for <path>`, as pytest does. A directory
argument never picks up `.md` files.

```bash
rustest README.md user_guide/*.md --codeblocks
```

**A block's `def test_*` functions really run, each as its own node**
(`page.md::codeblock_N_line_M::test_name`). They used to be defined inside a wrapper and never
called. Fixtures, `@parametrize`, `Test*` classes and xunit hooks now work inside a block.
On this repository's own docs, that surfaced 109 previously invisible failures.

What follows from that:

- node ids for a block with tests gain a segment, so a stale `--lf` entry will not match;
- a broken block is a failing test (exit 1), not a collection error (exit 2);
- a block's top-level code runs at collect time, so `-k`/`-m`/`--lf` deselection does not stop
  it, and autouse fixtures reach only the tests inside it;
- a block's own top-level output is no longer captured or attached to its node.

The Changelog's "documentation code block execution" entry has the full list;
[Markdown testing](markdown-testing.md) covers the mechanism.

## Older releases

For releases before this one, the [Changelog](changelog.md) is the record.
