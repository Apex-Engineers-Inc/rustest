<div align="center">

![rustest logo](https://raw.githubusercontent.com/Apex-Engineers-Inc/rustest/main/assets/logo.svg)

</div>

**rustest runs your pytest suite faster, with no code changes.**

Point it at the tests you already have. `import pytest`, your fixtures, `conftest.py` files,
marks and parametrize ids keep working, and rustest reports the same node ids, the same
outcomes and the same exit code pytest would. Parallel workers, async tests, `mocker` and
coverage are built in: pytest-xdist, pytest-asyncio, pytest-mock and pytest-cov are not needed.

If a session needs something only pytest can do (a plugin or conftest hook rustest does not
run, `-p PLUGIN`), rustest prints one line on stderr saying why and hands the whole session to
pytest, so results are always pytest's.
([When that happens](https://apex-engineers-inc.github.io/rustest/user-guide/pytest-compat.html#when-rustest-hands-a-session-to-pytest).)

**[Documentation](https://apex-engineers-inc.github.io/rustest)** · [Quick start](https://apex-engineers-inc.github.io/rustest/user-guide/quickstart.html) · [Coming from pytest](https://apex-engineers-inc.github.io/rustest/user-guide/pytest-compat.html)

## Try it, compare, keep it

1. **Try it** in your project, changing nothing. With uv:

   <!--pytest.mark.skip-->
   ```bash
   uv run --with rustest rustest
   ```

   With pip:

   <!--pytest.mark.skip-->
   ```bash
   pip install rustest
   rustest
   ```

2. **Compare.** Same node ids, outcomes and exit code as pytest (measured below).
3. **Keep it.** `uv add --dev rustest`, or `pip install rustest`.
4. **Go native (optional).** Once rustest runs the whole suite itself, switch `import pytest`
   to `from rustest import ...` and drop pytest and its plugins from your dev dependencies;
   rustest does not depend on pytest. A session that would have been handed to pytest then
   exits 4 with a message instead.
   [How](https://apex-engineers-inc.github.io/rustest/user-guide/pytest-compat.html#dropping-pytest).

rustest needs Python 3.12 to 3.15, free-threaded builds included, and ships prebuilt wheels
for Linux, macOS and Windows
([installation](https://apex-engineers-inc.github.io/rustest/user-guide/installation.html)).

## Does it agree with pytest?

This is measured, not asserted. Sixteen real, unmodified open-source pytest suites run under
both runners and are graded on every node id and every outcome count:

| Verdict | Suites | Meaning |
|---|---:|---|
| MATCH | 13 | Every node id and every outcome count identical to pytest's |
| EXPLAINED | 3 | Every remaining difference is covered by a ledger entry naming its cause |
| DIVERGE | 0 | A difference with no such entry |

None of the three EXPLAINED suites is rustest getting a test result wrong:

- **marshmallow** puts a wall-clock reading inside a node id, so the ids differ between any
  two runs.
- **psutil** has a live CPU-frequency reading and tests that race a process's start or exit
  under any parallel run. pytest-xdist fails one of them too.
- **rich** has one test, `test_suppress`, that checks the identity of the `pytest` module
  object rather than using its API. That is the one kind of test rustest cannot pass.

Two of the thirteen MATCH suites, fastapi and werkzeug, were handed to pytest when they were
measured, as yours would be, because each used a plugin rustest did not run. werkzeug's was
pytest-timeout's `timeout` mark, which rustest now runs itself.

Beneath the sweep, a conformance corpus diffs rustest against real pytest on node ids,
outcome tallies and exit codes, case by case, on every commit.

## How much faster is it?

Across those sixteen suites, rustest's wall-clock speedup over pytest ranged from **1.2x to
5.7x**. Over all sixteen together it is **1.3x**, because one suite (psutil) spends almost
all of its time in its own test code. Over the other fifteen it is **2.74x**.

There is no single headline number because a test runner can only speed up the framework's
share of a run, never your test bodies. That share is measurable per suite, and it sets the
ceiling:

| Suite | Framework share | Speedup |
|---|---:|---:|
| werkzeug | 1% | 1.62x |
| more-itertools | 13% | 1.82x |
| jsonschema | 24% | 2.91x |
| jinja2 | 72% | 2.38x |
| sqlparse | 74% | 2.23x |
| click | 78% | 2.50x |
| marshmallow | 90% | 2.73x |

A 1.62x on werkzeug and a 2.73x on marshmallow are the same result: werkzeug spends 99% of
its time inside its own tests and marshmallow 10%. If your suite is mostly network calls,
database round-trips or numeric work, expect a few percent, and measure your own framework
share before switching for speed alone.

The gain comes from two components, measured on a generated suite of 500 files and 5,000
tests:

| Component | pytest | rustest | Ratio |
|---|---:|---:|---:|
| Warm collection | 8.39s | 227.6ms | ~37x |
| Marginal per-test framework overhead | 933.6µs | 117.9µs | ~8x |

[Performance](https://apex-engineers-inc.github.io/rustest/user-guide/performance.html) has
the full table, the method and the caveats, including why the overhead figure is noisy on a
loaded machine. Earlier rustest releases advertised much larger multipliers; those measured
an engine that has since been deleted, and they no longer apply. Making rustest faster is
the next body of work.

## Writing tests

Existing pytest tests need no changes. New tests can import from `rustest`. Put this in
`test_example.py`:

```python
from rustest import fixture, mark, parametrize, raises

@fixture
def numbers():
    return [1, 2, 3, 4, 5]

def test_sum(numbers):
    assert sum(numbers) == 15

@parametrize("value,expected", [(2, 4), (3, 9)])
def test_square(value, expected):
    assert value ** 2 == expected

@mark.asyncio
async def test_async():
    result = 42
    assert result == 42

def test_exception():
    with raises(ZeroDivisionError):
        1 / 0
```

Existing pytest spelling runs unchanged:

```python
import pytest

@pytest.fixture
def numbers():
    return [1, 2, 3, 4, 5]

@pytest.mark.parametrize("value,expected", [(2, 4), (3, 9)])
def test_square(value, expected):
    assert value ** 2 == expected
```

The command line follows pytest's:

<!--pytest.mark.skip-->
```bash
rustest                      # run every test under the current directory
rustest tests/               # run one directory
rustest -k "test_sum"        # select by name
rustest -m "slow"            # select by mark
rustest -x                   # stop at the first failure
rustest --lf                 # rerun only what failed last time
rustest -n 8                 # set the worker pool size
rustest --cov=src            # measure coverage
```

## What is built in

These need no plugin:

| rustest | Replaces |
|---|---|
| `@mark.asyncio`, with loop scopes | pytest-asyncio |
| The `mocker` fixture | pytest-mock |
| `--cov` / `--cov-report`, through `sys.monitoring` | pytest-cov |
| A worker pool, `-n` | pytest-xdist (distributes by file; a long file is split into slices) |
| `--lf` / `--ff` / `-x` / `--maxfail` | pytest's own options |
| Python code blocks in `.md` files run as tests (off by default; `--codeblocks`) | pytest-codeblocks |
| `--llm` JSONL output and `--report-json` | No pytest equivalent |

## Output for coding agents

`--llm` writes the run as JSON Lines on stdout: a header line, one line per failure (passing
tests are left out), and a summary line. `--lf` then reruns only what failed. An agent can fix
and re-check in a tight loop without parsing terminal output:

<!--pytest.mark.skip-->
```bash
rustest --llm tests/          # full run; failures as JSONL
# ... apply a fix ...
rustest --llm --lf tests/     # rerun only what failed
```

This is the failure line from a real run, wrapped here for width:

```json
{"t":"fail","id":"test_auth.py::test_login","file":"test_auth.py","line":8,
 "status":"failed","msg":"Traceback (most recent call last):\n  File \"C:\\tmp\\rt-readme\\test_auth.py\", line 8, in test_login\n    assert status == 200\nAssertionError: assert 401 == 200",
 "stdout":"POST /login user=admin"}
```

One parse gives the node id, the file and line, the failed assertion with its values, and
what the test printed. `rustest --llm-schema` prints the schema the output follows
([details](https://apex-engineers-inc.github.io/rustest/user-guide/llm-output.html)).

## What rustest does not do

Compatibility is the default, not a mode, but it is not total. rustest does not have:

- **A plugin system**, by design. A conftest's fixtures load, and the hooks most conftests
  define run natively: `pytest_configure`, `pytest_collection_modifyitems`,
  `pytest_generate_tests`, the per-test hooks and the session-end hooks. Any other hook, or
  an installed plugin that could change outcomes, hands the session to pytest. If your tests
  do not need that plugin, one line in `pyproject.toml` (`ignore_plugins`) keeps it on rustest.
  [Why, and what replaces the popular plugins](https://apex-engineers-inc.github.io/rustest/user-guide/pytest-plugins.html).
- **Seven built-in fixtures**, including `testdir`, `capfdbinary` and
  `record_xml_attribute`. Requesting one is an error that names it, never a silent skip. A
  test file that uses `pytester` runs under pytest, and only that file does.
- **`--runxfail`**. Passing it hands the session to pytest.
- **Grouping tests across files** by the parameter of a `session`- or `package`-scoped
  parametrized fixture. rustest groups them within each file, so such a fixture is set up
  again for every file that uses it.

The complete list is in
[pytest compatibility](https://apex-engineers-inc.github.io/rustest/user-guide/pytest-compat.html).
The previous engine was deleted rather than kept behind a flag, so that page is the whole
statement of what rustest does.

## Upgrading from an older rustest

- `--pytest-compat` and `--v1` are removed; passing either exits 4.
- `rustest.run()` is keyword-only and returns pytest's exit code as an `int` instead of a
  `RunReport`.
- `indirect=` parametrization follows pytest's semantics.
- `--llm` output is schema 5.
- Option abbreviations such as `--work 4` are no longer accepted.
- The public fixture classes are the ones a test receives.
- Python 3.12 is the minimum.
- Markdown code blocks are off by default, and a `def test_*` inside one now runs.

The [upgrade guide](https://apex-engineers-inc.github.io/rustest/user-guide/migration-guide.html)
covers each change, and the
[changelog](https://apex-engineers-inc.github.io/rustest/user-guide/changelog.html) has the
rest.

## Learn more

- [Quick start](https://apex-engineers-inc.github.io/rustest/user-guide/quickstart.html): write and run a first test in five minutes
- [New to testing?](https://apex-engineers-inc.github.io/rustest/user-guide/intro-why-test.html): a beginner track that assumes nothing
- [CLI reference](https://apex-engineers-inc.github.io/rustest/user-guide/cli.html): every flag
- [API reference](https://apex-engineers-inc.github.io/rustest/reference/index.html): generated from the source

## Contributing

Contributions are welcome. The
[development guide](https://apex-engineers-inc.github.io/rustest/user-guide/development.html)
covers setup.

## License

MIT. See [LICENSE](https://github.com/Apex-Engineers-Inc/rustest/blob/main/LICENSE).
