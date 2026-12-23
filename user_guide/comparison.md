# Comparison with pytest

rustest runs your existing pytest suite with no code changes and agrees with pytest on node
ids, outcomes and exit codes. A session that needs pytest's plugin and hook system is handed to
pytest whole, with one line saying why. These tables show what runs on rustest's own engine.

## Feature comparison

**Yes**: runs natively, same outcome as pytest. **Partly**: works, with the limit in the notes.
**Handed to pytest**: the whole session runs under pytest, at pytest's speed
([when](pytest-compat.md#when-rustest-hands-a-session-to-pytest)). **No**: not available.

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
| `request.param` | Yes | Yes | |
| `request.node` | Yes | Partly | Answers `name`, `nodeid`, `path`, `cls`, `module`, `function`, `instance`, `keywords`, `own_markers`, `iter_markers`, `get_closest_marker`, `add_marker`, `config`. No `session`, `parent` or `listchain`: those raise `AttributeError` |
| `request.config` | Yes | Partly | `rootpath`, `rootdir`, `invocation_params.dir`, `cache`; `getini` for six carried values and a conftest's own `addini` keys; `getoption` for a conftest's own options. Anything else returns the default you pass, or raises. `inipath` is always `None` |
| `request.session` | Yes | No | Raises `AttributeError`; rustest has no collection tree for a session object to belong to |

### Test helpers and async

| Helper | pytest | rustest | Notes |
|---|---|---|---|
| `raises`, `warns`, `deprecated_call` | Yes | Yes | |
| `skip`, `xfail`, `fail`, `importorskip` | Yes | Yes | |
| `approx` | Yes | Yes | |
| `pytest.exit()` | Yes | Yes | Ends the session with exit 2, or with `returncode=N` |
| `@pytest.mark.asyncio` | With pytest-asyncio | Yes | Built in |
| Async fixtures | With pytest-asyncio | Yes | |
| Event loop scopes | With pytest-asyncio | Yes | `loop_scope` for function, module and session |

### Parametrization and marks

| Feature | pytest | rustest | Notes |
|---|---|---|---|
| `@parametrize`, stacked, multiple sets | Yes | Yes | Including `pytest.param(..., id=...)` |
| Parametrize alongside fixtures | Yes | Yes | |
| `indirect=` | Yes | Yes | Routed through the fixture of the same name, as in pytest |
| `pytest_generate_tests` | Yes | Yes | In a conftest, a module or a class. `metafunc.parametrize(scope=...)` wider than function is handed to pytest |
| Node ids | Yes | Yes | Byte-identical to pytest's, so a `-k` expression or a CI failure list carries over |
| `skip` / `skipif` | Yes | Yes | Called and bare |
| `xfail` | Yes | Yes | `strict=`, `raises=`, `run=False`, and the `xfail_strict` / `strict_xfail` / `strict` inis |
| `--runxfail` | Yes | Handed to pytest | |
| Custom marks, with or without arguments | Yes | Yes | Including module-level `pytestmark` and class-level marks |
| `-m` selection | Yes | Yes | Full boolean expressions, parentheses, mark keyword arguments |
| Unregistered-mark warning, `--strict-markers` | Yes | Yes | |

### Configuration, running and reporting

| Feature | pytest | rustest | Notes |
|---|---|---|---|
| `pytest.ini`, `pyproject.toml`, `tox.ini`, `setup.cfg` | Yes | Yes | rootdir and ini resolution follow pytest's rules |
| `addopts`, `PYTEST_ADDOPTS` | Yes | Yes | An option rustest does not understand hands the session to pytest |
| `pythonpath` ini | Yes | Yes | Applied to the worker's `sys.path` before any import |
| Assertion introspection | Yes | Yes | Assertions are rewritten; a failure shows the values (`assert 41 == 42`) |
| Parallel execution | With pytest-xdist | Yes | Built in: `-n` / `--workers` (default 4, capped by CPU count). Under `-n` a long file can be split across workers |
| Output capture, `-s` | Yes | Yes | |
| Grouping tests by fixture parameter | Yes | Within a file | A session- or package-scoped parametrized fixture used by several files is set up once per file |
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
| Plugins (`-p NAME`, installed `pytest11` plugins) | Yes | Handed to pytest | Not loaded, [by design](pytest-plugins.md). Plugins that cannot change an outcome are allowed in the releases rustest checked, and some only hand off once a test uses them; `ignore_plugins` keeps a session on rustest past one your tests do not need |
| Custom collectors | Yes | Handed to pytest | They are written with `pytest_collect_file` |

## When rustest cannot run a session

rustest prints one line on stderr naming the reason, then runs `python -m pytest` with your
arguments and returns pytest's exit code. Here a conftest collects YAML tests with
`pytest_collect_file`:

{{< termshow file="fallback" autoplay="false" loop="false" >}}

`--no-pytest-fallback` turns the hand-off off. The full list of triggers is in
[pytest compatibility](pytest-compat.md#when-rustest-hands-a-session-to-pytest).

## Choosing between them

Try rustest first: it needs no changes, and the same node ids, outcomes and exit code tell you
whether it fits.

```bash
uv run --with rustest rustest
```

rustest fits when your suite uses the everyday pytest surface (fixtures, parametrization,
marks, `conftest.py`, the common hooks), or you want parallelism, coverage, mocking and asyncio
without extra plugins.

pytest is the better fit when:

- You depend on plugins such as pytest-django or pytest-html. Every session is handed to
  pytest, so rustest saves nothing there.
- Your suite relies on hooks rustest does not run, or on custom collectors.
- Your test bodies dominate the wall clock. No runner makes your own code faster.

## Running both side by side

Keeping both installed is the default path: `uv add --dev rustest`. Inside a
rustest run, `import pytest` resolves to rustest's implementation; under pytest it is pytest.
Both read the same configuration files, so this file, written in pytest's spelling, runs
unchanged under both:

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

The differences you can observe (session fixtures per worker, grouping within a file, fewer pytest
internals) are listed with their cost in
[pytest compatibility](pytest-compat.md#known-gaps-with-their-cost).

Optionally, go native: once rustest runs the whole suite itself, switch `import pytest` to
`from rustest import ...` and drop pytest and its plugins. See
[dropping pytest](pytest-compat.md#dropping-pytest).

## Performance

Across sixteen real open-source pytest suites, wall-clock was **1.2x to 5.7x** faster, and
13 matched pytest exactly, 3 differed in explained ways, none diverged. On a generated 500-file,
5,000-test suite, warm collection is about 37x faster and per-test overhead about 8x lower.
How much you gain depends on how much of your wall clock is not your own test bodies;
[Performance](performance.md) has the per-suite table and every caveat.

## Ecosystem

Tools that shell out to a test command and read node ids work with either runner, because
rustest's ids are byte-identical to pytest's. Tools that load pytest as a library and hook its
internals have nothing to hook in rustest. A plugin system and custom collectors are not planned;
JUnit XML and HTML reports written by rustest itself are not implemented.
