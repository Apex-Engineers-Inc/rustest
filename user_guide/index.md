---
title: "Home"
body-classes: "gd-homepage"
---

<div class="rt-hero">
  <img src="assets/logo.svg" alt="rustest" class="rt-hero-logo" />
  <p class="rt-hero-tagline">A Rust-powered test runner that runs your existing
  pytest suite <em>unchanged</em>.</p>
  <div class="rt-hero-install"><code>pip install &quot;rustest==1.0.0rc1&quot;</code></div>
</div>

::: {.rt-cta}
[Quick start](user-guide/quickstart.md) [Coming from pytest](user-guide/pytest-compat.md) [GitHub](https://github.com/Apex-Engineers-Inc/rustest)
:::

Install rustest, run it where you would run pytest, and your suite runs as it is: `import
pytest`, fixtures, `conftest.py` files, marks and parametrize ids all work, and the node ids,
outcomes and exit code match what pytest reports. There is no compatibility mode to switch on
and nothing in your tests to change.

rustest does not run pytest's plugin and hook system. When a session needs it, rustest prints
one line saying why and hands the whole session to pytest, so the results are still right and
that run goes at pytest's speed ([when this happens](user-guide/pytest-compat.md#when-rustest-hands-a-session-to-pytest),
and [what replaces the popular plugins](user-guide/pytest-plugins.md)).

This is a real run of `rustest examples/tests/ -v` in the rustest repository, recorded as it
appears in a terminal:

{{< termshow file="quickstart" autoplay="false" loop="false" >}}

Each file gets a line with its time, `-v` lists every test under its file with the
parametrize ids pytest would generate, and the summary comes last.

::: {.callout-note title="A release candidate, and what it is for"}
The version is named in the install command because pip and uv skip pre-releases by default:
a plain `pip install rustest` still installs the previous stable release.

The engine in this release was rewritten from the ground up, and the rewrite went into
compatibility, stability and reliability: agreeing with pytest, as measured against a
conformance corpus and sixteen real open-source suites. rustest is also faster than pytest,
but speed is the next body of work, and [Performance](user-guide/performance.md) reports the
current numbers without dressing them up.
:::

## Where to start

::: {.rt-cards}

::: {.rt-card}
::: {.rt-eyebrow}
New to testing
:::

**Start with [Why automated testing?](user-guide/intro-why-test.md)** The beginner track
assumes nothing. It goes from why tests are worth writing, through your first test, fixtures
and parametrization, to organising a suite as it grows.

1. [Why automated testing?](user-guide/intro-why-test.md)
2. [Testing basics](user-guide/intro-testing-basics.md)
3. [Your first test](user-guide/intro-first-test.md)
4. [Making tests reusable](user-guide/intro-fixtures.md)
5. [Organizing your tests](user-guide/intro-organizing.md)
6. [Testing multiple cases](user-guide/intro-parametrization.md)
:::

::: {.rt-card}
::: {.rt-eyebrow}
Coming from pytest
:::

**Run `rustest tests/` and compare.** For most suites that is the whole migration. Then read:

- [pytest compatibility](user-guide/pytest-compat.md): what rustest does not do, and why
- [Comparison with pytest](user-guide/comparison.md): feature by feature
- [Plugin replacements](user-guide/pytest-plugins.md): rustest does not load pytest plugins,
  so this is what covers the popular ones
- [Upgrade guide](user-guide/migration-guide.md): the breaking changes, if you used an older
  rustest
:::

::: {.rt-card}
::: {.rt-eyebrow}
Already running rustest
:::

**Go to the reference.**

- [CLI usage](user-guide/cli.md): every flag
- [LLM output](user-guide/llm-output.md): JSONL for agents and tooling, and the `--llm --lf`
  loop
- [Performance](user-guide/performance.md): the sixteen-suite measurement, and how to work out
  what your own suite will gain
- [API reference](reference/index.html): generated from the source
:::

:::

## What a test looks like

The decorators are pytest's, imported from `rustest`. pytest's own spellings
(`@pytest.fixture`, `@pytest.mark.parametrize`) work too.

```python
import asyncio

from rustest import fixture, mark, parametrize, raises


@fixture
def account():
    return {"balance": 100}


@parametrize("amount,expected", [(10, 110), (25, 125)])
def test_deposit(account, amount, expected):
    account["balance"] += amount
    assert account["balance"] == expected


@mark.asyncio
async def test_balance_lookup(account):
    await asyncio.sleep(0)
    assert account["balance"] == 100


def test_unknown_field(account):
    with raises(KeyError):
        account["overdraft"]
```

The async test needs no plugin. Neither do mocking (the `mocker` fixture) or coverage
(`--cov`).

## When something fails

The failure report is the output you read most, so here is one. This recording is a two-test
file with a wrong subtotal, run once, then rerun with `--lf` so only the failed test runs
again:

{{< termshow file="failure" autoplay="false" loop="false" >}}

The assertion shows the values that produced it (`assert 520 == 500`), and the source of the
failing test is printed with an arrow on the line that raised. The `FAILED` line names the
test by its pytest node id, and the exit code is the one pytest would return.

## What is included

| Feature | What you get |
|---|---|
| pytest's API | `@fixture`, `@parametrize`, `@mark`, `raises`, `approx`, and `import pytest` |
| Async tests | `@mark.asyncio` with pytest-asyncio's loop-scope model, no plugin |
| Mocking | The `mocker` fixture, no pytest-mock |
| Coverage | `--cov` through `sys.monitoring`, no pytest-cov |
| Markdown testing | Python code blocks in `.md` files run as tests (off by default; `--codeblocks`). The examples on this site are tested that way in CI |
| Machine-readable output | `--llm` JSONL, `--report-json`, and pytest's exit codes |
| pytest-shaped failure reports | Rewritten assertions; piped output carries pytest's `FAILURES` and `short test summary info` sections |

## How much faster it is

rustest can only speed up the framework's part of a run, never your own test bodies. On
sixteen real open-source suites its speedup over pytest ranged from **1.2x to 5.7x**, and
how much a suite gains follows from how much of its time is framework rather than test code.
[Performance](user-guide/performance.md) has the full table, the method and the caveats.

## At a glance

- MIT licensed
- Python 3.12 to 3.14
- No plugin system, by design ([the reasoning](user-guide/pytest-plugins.md))
- [Known gaps](user-guide/pytest-compat.md), kept current and checked against a conformance
  corpus that diffs rustest against real pytest

## Community

- [GitHub repository](https://github.com/Apex-Engineers-Inc/rustest)
- [Issue tracker](https://github.com/Apex-Engineers-Inc/rustest/issues)
- [Development guide](user-guide/development.md): how to build and contribute
- [License](https://github.com/Apex-Engineers-Inc/rustest/blob/main/LICENSE)
