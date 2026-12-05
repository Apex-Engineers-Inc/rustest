<div align="center">

![rustest logo](assets/logo.svg)

</div>

**rustest is a Rust-powered test runner that runs your existing pytest suite unchanged.**

Point it at your tests. There is no compatibility flag, no migration step, and no plugin to
install: `import pytest` resolves to rustest's own implementation on every run. rustest does
not run pytest's plugin and hook system: a session that needs it (a conftest hook that
changes what runs, `-p PLUGIN`, an option rustest does not have) is handed to pytest whole,
with a one-line notice, and runs at pytest's speed ([details](https://apex-engineers-inc.github.io/rustest/user-guide/pytest-compat.html#when-rustest-hands-a-session-to-pytest)).

**[Documentation](https://apex-engineers-inc.github.io/rustest)** · [Quick Start](https://apex-engineers-inc.github.io/rustest/user-guide/quickstart.html) · [Coming from pytest](https://apex-engineers-inc.github.io/rustest/user-guide/pytest-compat.html)

## Try it now

<!--pytest.mark.skip-->
```bash
pip install "rustest==1.0.0rc1"    # or: uv pip install "rustest==1.0.0rc1"
rustest tests/
```

That is the whole migration for most suites.

> **This is a release candidate.** It is named explicitly above because pip and uv skip
> pre-releases by default, so a plain `pip install rustest` still gives you the previous
> stable release. That is deliberate: the candidate is here to be tried, not to land on
> anyone who did not ask for it.

## Does it actually agree with pytest?

This question matters more than speed, so it is measured rather than asserted. Sixteen
real, unmodified open-source pytest suites are run under both runners and graded on **every
node id and every outcome count**:

| Verdict | Count | Meaning |
|---|---:|---|
| **MATCH** | 13 | Every node id and every outcome count identical to pytest's |
| **EXPLAINED** | 3 | Every remaining difference covered by a ledger entry naming its mechanism |
| **DIVERGE** | 0 | A difference with no such entry |

None of the three EXPLAINED rows is rustest getting a test result wrong. **marshmallow**
puts a wall-clock reading inside a node id. **psutil**'s differences are its own timing: a
live CPU-frequency reading, and tests that race a process's start or exit under any parallel
run (pytest-xdist fails one of them too). **rich**'s `test_suppress` introspects the
*identity* of the `pytest` module object rather than using its API, and that is the one class
of test rustest structurally cannot pass. Two of the thirteen MATCH, **fastapi** and
**werkzeug**, were handed to pytest whole when measured, as yours would be, because each used
a plugin rustest did not run. werkzeug's was pytest-timeout's `timeout` mark, which rustest
now runs itself.

Underneath the sweep sits a conformance corpus that diffs rustest against real pytest on
node ids, outcome tallies and exit codes, case by case, on every commit.

## What about speed?

**Speed is not what this release is about.** The rewrite behind it was spent on
compatibility, stability and reliability: on running your pytest suite unchanged and agreeing with
pytest, which is what the table above measures. Making it *fast* is the next body of work,
not this one.

What it does today, honestly: **1.2x to 5.7x** across those same sixteen suites,
**1.3x** aggregated over all of them, **2.74x** across the fifteen that are not dominated
by their own test bodies. Useful, and measured rather than asserted, but a long way from
the headline multipliers rustest used to advertise. Those described an earlier engine that
has since been deleted, and they are gone from every page rather than quietly inherited.

There is deliberately no single headline multiplier, because a test runner can only make the
*framework* part of a run faster, never your code. That share is measurable per suite, and
it is the ceiling:

| Suite | Framework share | Speedup |
|---|---:|---:|
| werkzeug | 1% | 1.62x |
| more-itertools | 13% | 1.82x |
| jsonschema | 24% | 2.91x |
| jinja2 | 72% | 2.38x |
| sqlparse | 74% | 2.23x |
| click | 78% | 2.50x |
| marshmallow | 90% | 2.73x |

**A 1.2x on a body-bound suite and a 5.7x on a framework-bound one are the same result.**
If your suite spends 95% of its wall clock inside your own functions, no runner will give
you more than a few percent, so if speed is your only reason to switch, measure your own
framework share first. The component numbers are where today's difference comes from:

| Component (500 files / 5,000 tests) | pytest | rustest | |
|---|---:|---:|---:|
| Warm collection | 8.39s | 227.6ms | **~37x** |
| Marginal per-test framework overhead | 933.6µs | 117.9µs | **~8x** |

The full table, the method, the machine conditions and the caveats are in
**[Performance](https://apex-engineers-inc.github.io/rustest/user-guide/performance.html)**,
including the suite where rustest was *slower* until a fix landed, and why the overhead
metric above should be quoted carefully.

## The agent loop

`--llm` emits the run as JSONL, failures only, one object per line, with a published schema.
`--lf` reruns only what failed off a warm collection:

<!--pytest.mark.skip-->
```bash
rustest --llm tests/          # full run; failures as JSONL on stdout
# ... apply a fix ...
rustest --llm --lf tests/     # only what failed, ~230ms to collect
```

```json
{"t":"fail","id":"test_auth.py::test_login","file":"test_auth.py","line":8,
 "status":"failed","msg":"...\nAssertionError: assert 401 == 200",
 "stdout":"POST /login user=admin"}
```

One line, one parse: the id, the file, the line, why it failed **with the values**, and what
the test printed on the way there. `rustest --llm-schema` prints the contract.
[Details](https://apex-engineers-inc.github.io/rustest/user-guide/llm-output.html).

## Quick start

Write a test in `test_example.py`:

```python
from rustest import fixture, parametrize, mark, raises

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

pytest's own spellings work too. This is the same file, and it runs identically:

```python
import pytest

@pytest.fixture
def numbers():
    return [1, 2, 3, 4, 5]

@pytest.mark.parametrize("value,expected", [(2, 4), (3, 9)])
def test_square(value, expected):
    assert value ** 2 == expected
```

Run them:

<!--pytest.mark.skip-->
```bash
rustest                      # Run all tests
rustest tests/               # Run a specific directory
rustest -k "test_sum"        # Filter by name
rustest -m "slow"            # Filter by mark
rustest -n 8                 # Set the worker pool size
rustest --lf                 # Rerun last failed
rustest -x                   # Stop on first failure
rustest --cov=src            # Coverage, no plugin needed
```

## What's built in

| | Replaces |
|---|---|
| `@mark.asyncio`, loop scopes | pytest-asyncio |
| The `mocker` fixture | pytest-mock |
| `--cov` / `--cov-report` (via `sys.monitoring`) | pytest-cov |
| A worker pool, `-n` | pytest-xdist (by file; a long file in slices) |
| `--lf` / `--ff` / `-x` / `--maxfail` | built into pytest |
| Python fences in `.md` files run as tests (off by default; `--codeblocks`) | pytest-codeblocks |
| `--llm` JSONL, `--report-json` | no pytest equivalent |

## Compatibility, stated honestly

Compatibility is the default behaviour, not a mode. It is not total, and the gaps are
documented rather than discovered. rustest does **not** have:

- **A plugin system.** By design. A conftest's fixtures load, and the hooks most conftests
  define (`pytest_configure`, `pytest_collection_modifyitems`, `pytest_generate_tests`, the
  per-test and session-end hooks) run natively; any other hook, or an installed plugin that
  changes outcomes, hands the session to pytest. [Why, and what replaces the most popular plugins](https://apex-engineers-inc.github.io/rustest/user-guide/pytest-plugins.html)
- **Seven built-in fixtures**, including `testdir`, `capfdbinary` and
  `record_xml_attribute`. Requesting one is a loud, named error, never a silent skip. A test
  file that uses `pytester` runs under pytest, and only that file
- **`--runxfail`**, which hands the session to pytest
- **Item reordering** for shared higher-scoped parametrized fixtures

The complete, current list is
**[pytest compatibility](https://apex-engineers-inc.github.io/rustest/user-guide/pytest-compat.html)**.
There is no `--v1` escape hatch behind it: the previous engine was deleted, not frozen, so
that page is the whole statement of what rustest does.

## Installation

<!--pytest.mark.skip-->
```bash
pip install "rustest==1.0.0rc1"
# or
uv add "rustest==1.0.0rc1"
```

**Python 3.12 to 3.14.** [Installation guide](https://apex-engineers-inc.github.io/rustest/user-guide/installation.html)

## Upgrading from an older rustest?

`--pytest-compat` and `--v1` are removed and now exit 4; `rustest.run()` is keyword-only and
returns an exit code rather than a `RunReport`; `indirect=` parametrization follows pytest's
semantics; `--llm` output is schema 5; option abbreviations (`--work 4`) are no longer
accepted; and the public fixture classes are now the ones a test receives. See the
**[upgrade guide](https://apex-engineers-inc.github.io/rustest/user-guide/migration-guide.html)**
and the **[changelog](https://apex-engineers-inc.github.io/rustest/user-guide/changelog.html)**.

## Learn more

- **[Quick Start](https://apex-engineers-inc.github.io/rustest/user-guide/quickstart.html)**, five minutes start to finish
- **[New to testing?](https://apex-engineers-inc.github.io/rustest/user-guide/intro-why-test.html)**, a beginner track that assumes nothing
- **[CLI reference](https://apex-engineers-inc.github.io/rustest/user-guide/cli.html)**, every flag
- **[API reference](https://apex-engineers-inc.github.io/rustest/reference/index.html)**, generated from the source

## Contributing

Contributions welcome. See the [development guide](https://apex-engineers-inc.github.io/rustest/user-guide/development.html) for setup.

## License

MIT License. See [LICENSE](LICENSE) for details.
