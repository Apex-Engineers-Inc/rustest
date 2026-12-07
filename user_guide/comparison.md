# Comparison with pytest

rustest runs your existing pytest suite unchanged and agrees with pytest on node ids,
outcomes and exit codes. Where it cannot do that, because a session needs pytest's plugin
and hook system, it does not guess: it hands the whole session to pytest, which runs it at
pytest's own speed. So the question this page answers is not "will my suite break" but
"how much of it runs on rustest's own engine, and what changes when it does".

The feature table is the part that matters. Compatibility is what this release was built
for. Speed is reported at the end, and it is not the reason to switch.

## Feature comparison

How to read the rustest column:

- **Yes**: rustest runs it natively and the outcome matches pytest's.
- **Partly**: it works, with the limit named in the notes.
- **Handed to pytest**: rustest gives the whole session to pytest, so it still runs, at
  pytest's speed. See [when this happens](pytest-compat.md#when-rustest-hands-a-session-to-pytest).
- **No**: not available. The notes say what you get instead.

### Test discovery

| Feature | pytest | rustest | Notes |
|---|---|---|---|
| `test_*.py` / `*_test.py` files | Yes | Yes | The file walk and the `python_files` ini are handled in Rust |
| Test functions (`test_*`) | Yes | Yes | |
| Test classes (`Test*`) | Yes | Yes | Including fixtures defined as class methods |
| `-k` keyword expressions | Yes | Yes | pytest's grammar, matched against path segments, class names, the function name with its `[param]` suffix, and mark names |
| `path::node::id` selection | Yes | Yes | Selects what pytest selects, in argument order; an unknown id is exit 4 with pytest's message |
| `unittest.TestCase` | Yes | Yes | `setUp` / `tearDown` / `setUpClass` and unittest's own skip decorators |
| Markdown code blocks | With pytest-codeblocks | Yes, off by default | Turn on with `--codeblocks`. Python fences in a `.md` file named as an argument, not reached by a directory walk. A `def test_*` inside a block runs as its own node |

### Fixtures

| Feature | pytest | rustest | Notes |
|---|---|---|---|
| `@fixture` and dependency injection | Yes | Yes | Resolved in the Python worker, as pytest resolves them |
| Scopes: function, class, module, package, session | Yes | Yes | `package` is cached for the worker's lifetime rather than torn down at the package boundary |
| Yield fixtures (setup and teardown) | Yes | Yes | |
| Fixture methods in test classes | Yes | Yes | |
| Fixture parametrization | Yes | Yes | `@fixture(params=[...])` with `request.param` |
| `conftest.py` fixtures | Yes | Yes | |

### Built-in fixtures

| Fixture | pytest | rustest | Notes |
|---|---|---|---|
| `tmp_path` / `tmp_path_factory` | Yes | Yes | |
| `tmpdir` / `tmpdir_factory` | Yes | Yes | The legacy `py.path` spelling |
| `monkeypatch` | Yes | Yes | Attributes, environment variables, dict items, `sys.path` |
| `capsys` / `capfd` | Yes | Yes | Stream-level and descriptor-level capture, as in pytest |
| `caplog` | Yes | Yes | Root-logger handler; sets no level, as pytest's does not |
| `cache` | Yes | Yes | Stored under `.rustest_cache`, shared with `--lf` |
| `mocker` | With pytest-mock | Yes | Built in |
| `pytestconfig`, `recwarn`, `request` | Yes | Yes | `pytestconfig` is the object `request.config` returns |
| `record_property`, `doctest_namespace` | Yes | Yes | `doctest_namespace` is an empty dict; rustest runs no doctests |
| `pytester` | Yes | Handed to pytest | Only the test files that use it go to pytest; rustest runs the rest and reports both as one run |
| `capsysbinary`, `capfdbinary`, `capteesys`, `testdir`, `record_testsuite_property`, `record_xml_attribute` | Yes | No | Requesting one is an error that names the fixture |

### The `request` object

| Attribute | pytest | rustest | Notes |
|---|---|---|---|
| `request.param` | Yes | Yes | |
| `request.node` | Yes | Partly | Answers `name`, `nodeid`, `path`, `cls`, `module`, `function`, `instance`, `keywords`, `own_markers`, `iter_markers`, `get_closest_marker`, `add_marker`, `config`. No `session`, `parent` or `listchain`: those raise `AttributeError` |
| `request.config` | Yes | Partly | `rootpath`, `rootdir`, `invocation_params.dir`, `cache`; `getini` for six carried values and a conftest's own `addini` keys; `getoption` for a conftest's own options. Anything else returns the default you pass, or raises. `inipath` is always `None` |
| `request.session` | Yes | No | Raises `AttributeError`; rustest has no collection tree for a session object to belong to |

### Test helpers

| Helper | pytest | rustest | Notes |
|---|---|---|---|
| `raises`, `warns`, `deprecated_call` | Yes | Yes | |
| `skip`, `xfail`, `fail`, `importorskip` | Yes | Yes | |
| `approx` | Yes | Yes | |
| `pytest.exit()` | Yes | Yes | Ends the session with exit 2, or with `returncode=N` |

### Async

| Feature | pytest | rustest | Notes |
|---|---|---|---|
| `@pytest.mark.asyncio` | With pytest-asyncio | Yes | Built in |
| Async fixtures | With pytest-asyncio | Yes | |
| Event loop scopes | With pytest-asyncio | Yes | `loop_scope` for function, module and session |

### Parametrization

| Feature | pytest | rustest | Notes |
|---|---|---|---|
| `@parametrize`, stacked, multiple sets | Yes | Yes | Including `pytest.param(..., id=...)` |
| Parametrize alongside fixtures | Yes | Yes | |
| `indirect=` | Yes | Yes | Routed through the fixture of the same name, as in pytest |
| `pytest_generate_tests` | Yes | Yes | In a conftest, a module or a class. `metafunc.parametrize(scope=...)` wider than function is handed to pytest |
| Node ids | Yes | Yes | Byte-identical to pytest's, so a `-k` expression or a CI failure list carries over |

### Marks

| Feature | pytest | rustest | Notes |
|---|---|---|---|
| `skip` / `skipif` | Yes | Yes | Called and bare |
| `xfail` | Yes | Yes | `strict=`, `raises=`, `run=False`, and the `xfail_strict` / `strict_xfail` / `strict` inis |
| `--runxfail` | Yes | Handed to pytest | |
| Custom marks, with or without arguments | Yes | Yes | Including module-level `pytestmark` and class-level marks |
| `-m` selection | Yes | Yes | Full boolean expressions, parentheses, mark keyword arguments |
| Unregistered-mark warning, `--strict-markers` | Yes | Yes | |

### Configuration

| Feature | pytest | rustest | Notes |
|---|---|---|---|
| `pytest.ini`, `pyproject.toml`, `tox.ini`, `setup.cfg` | Yes | Yes | rootdir and ini resolution follow pytest's rules |
| `addopts`, `PYTEST_ADDOPTS` | Yes | Yes | An option rustest does not understand hands the session to pytest |
| `pythonpath` ini | Yes | Yes | Applied to the worker's `sys.path` before any import |

### Running and reporting

| Feature | pytest | rustest | Notes |
|---|---|---|---|
| Assertion introspection | Yes | Yes | Assertions are rewritten; a failure shows the values (`assert 41 == 42`) |
| Parallel execution | With pytest-xdist | Yes | Built in: `-n` / `--workers` (default 4, capped by CPU count). Under `-n` a long file can be split across workers |
| Output capture, `-s` | Yes | Yes | |
| Reordering tests by fixture scope | Yes | No | rustest keeps source order, so a parametrized higher-scoped fixture is set up more often |
| Pass/fail/skip summary, tracebacks | Yes | Yes | pytest's `FAILURES` and short summary sections |
| `--durations` | Yes | Partly | Accepted and ignored with a note; per-test times are in `--report-json` |
| JSON report | With pytest-json-report | Yes | `--report-json`, and `--llm` for JSONL |
| Coverage | With pytest-cov | Yes | `--cov`, line coverage, with pytest-cov's report types (`term`, `term-missing`, `html`, `xml`, `json`, `lcov`, `annotate`, `markdown`) |
| JUnit XML (`--junitxml`) | Yes | Handed to pytest | rustest does not write JUnit XML itself |
| HTML reports | With pytest-html | Handed to pytest | |
| Colored output | Yes | Yes | `--color` with pytest's precedence: a live display in a terminal, pytest's progress lines when piped |

### Extension points

| Feature | pytest | rustest | Notes |
|---|---|---|---|
| Common conftest hooks | Yes | Yes | `pytest_addoption`, `pytest_configure`, `pytest_sessionstart`, `pytest_collection_modifyitems`, `pytest_generate_tests`, the per-test hooks and the session-end hooks run natively |
| Other hooks | Yes | Handed to pytest | `pytest_runtest_protocol`, `pytest_collect_file` and the rest |
| Plugins (`-p NAME`, installed `pytest11` plugins) | Yes | Handed to pytest | Not loaded, [by design](pytest-plugins.md). Plugins that cannot change an outcome are allowed, and some only hand off once a test uses them |
| Custom collectors | Yes | Handed to pytest | They are written with `pytest_collect_file` |

## When rustest cannot run a session

A hook in one directory's `conftest.py` can affect tests anywhere, so running part of a
session under rustest and part under pytest would give wrong answers. When rustest finds
something only pytest can honour, it prints one line on stderr naming the reason, then runs
`python -m pytest` with your arguments and returns pytest's exit code. Here a conftest
collects tests from YAML files with `pytest_collect_file`, a custom collector rustest does
not run:

{{< termshow file="fallback" autoplay="false" loop="false" >}}

The output after the first line is pytest's own. `--no-pytest-fallback` turns the
hand-off off, and rustest then runs what it can and names each hook it skipped. The full
list of triggers is in [pytest compatibility](pytest-compat.md#when-rustest-hands-a-session-to-pytest).

## Choosing between them

### rustest fits when

- Your suite uses the everyday pytest surface: fixtures, parametrization, marks,
  `conftest.py`, the common hooks.
- You want parallelism, coverage, mocking and asyncio without installing four plugins.
- You want the Python examples in your markdown docs to execute as tests, `def test_*`
  functions included. See [Markdown testing](markdown-testing.md).
- Your suite spends a real share of its wall clock in the framework rather than in your own
  test bodies. That share is the ceiling on any speedup; [Performance](performance.md)
  shows how to estimate it.

### Stay on pytest when

- You depend on plugins such as pytest-django or pytest-html. rustest would hand every
  session to pytest, so it adds a step and saves nothing. The
  [plugin guide](pytest-plugins.md) lists what is built in instead.
- Your suite relies on hooks rustest does not run, or on custom collectors. Those sessions
  go to pytest anyway.
- Your test bodies dominate the wall clock. A runner cannot make your own code faster, and
  one of the sixteen suites benchmarked is in exactly that position.

## Running both side by side

You do not have to choose all at once. Inside a rustest run, `import pytest` resolves to
rustest's implementation; under pytest it is pytest. The same source runs under either:

```bash
pytest tests/
rustest tests/
```

Both read the same configuration files, so a `[tool.pytest.ini_options]` table, `addopts`
and `pythonpath` apply to both. Migrating `import pytest` to `from rustest import ...` is
optional; it buys typed exports for your IDE. Markdown is the one argument shape that
differs: rustest collects code blocks from a `.md` file you name, once `--codeblocks` or
`[tool.rustest] codeblocks = true` turns the tier on. The step-by-step version is in
[pytest compatibility](pytest-compat.md#migration).

This example runs unchanged under both runners:

```python
import pytest


@pytest.fixture
def cart():
    return {"apples": 2, "pears": 1}


@pytest.mark.parametrize("item,count", [("apples", 2), ("pears", 1)])
def test_count(cart, item, count):
    assert cart[item] == count


def test_total():
    assert 0.1 + 0.2 == pytest.approx(0.3)
    with pytest.raises(ValueError, match="invalid"):
        raise ValueError("invalid input")
```

### Differences you can observe

- **Session fixtures are per worker.** A `session`-scoped fixture is built once per worker
  process, and each worker gets a subset of the files. At `-n 1` that is pytest's
  behaviour; across a pool it is pytest-xdist's. Shared state crosses files within a worker,
  not across the pool.
- **No reordering.** pytest groups tests that share a higher-scoped parametrized fixture;
  rustest keeps source order. A module-scoped `params=["a", "b"]` fixture is set up twice
  under pytest and four times under rustest.
- **Fewer pytest internals.** `request.session`, `node.parent` and most of `_pytest` are not
  there. Code that reaches for them gets an `AttributeError` or an import error, never a
  plausible wrong answer.

The complete list, each with its cost, is in
[pytest compatibility](pytest-compat.md#known-gaps-with-their-cost).

## Performance

Speed is reported here, not advertised. The rewrite behind this release went into
compatibility; performance work comes later.

Sixteen real open-source pytest suites were run under both runners, with node ids and
outcome counts diffed to confirm both did the same work: 13 matched exactly, 3 differed
only in ways the ledger explains, none diverged. rustest was **1.2x to 5.7x** faster per
suite. Over all sixteen together it is **1.3x**, because one suite is almost entirely its
own test code; over the other fifteen, **2.74x**.

On a generated 500-file, 5,000-test suite, warm collection takes 227.6ms against pytest's
8.39s (about 37x), and marginal per-test overhead is 117.9µs against 933.6µs (about 8x).
That overhead figure is noisy on a loaded machine, so a single reading of it is not a
result.

Your number depends on your suite's framework share: the fraction of wall clock that is not
your own test bodies. [Performance](performance.md) has the per-suite table and every
caveat.

## Ecosystem

pytest has hundreds of plugins and direct support in most Python IDEs. rustest is younger,
has no plugin system by design, and has a much smaller surface. Tools that shell out to a
test command and read node ids work with either, because rustest's ids are byte-identical
to pytest's. Tools that load pytest as a library and hook its internals have nothing to hook
in rustest, and such a session goes to pytest.

Not planned, by design: a plugin system and custom collectors. Not implemented: JUnit XML
and HTML reports written by rustest itself.

## See also

- [pytest compatibility](pytest-compat.md): the full compatibility ledger
- [pytest plugins](pytest-plugins.md): what to use instead of popular plugins
- [Performance](performance.md): the per-suite measurements
- [Quick start](quickstart.md): try rustest on your suite
