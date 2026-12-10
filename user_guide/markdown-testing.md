# Markdown code block testing

rustest can run the Python code blocks in your Markdown files as tests, so an example that stops
working fails the build. pytest collects nothing from `.md`, so this is a rustest extension; it
covers pytest-codeblocks' ground, including its skip markers, with no plugin.

```bash
rustest README.md docs/*.md --codeblocks
```

## Enabling it

Off by default. Highest precedence first:

| Source | Spelling | Files |
| --- | --- | --- |
| CLI | `--codeblocks` / `--no-codeblocks` | n/a |
| rustest config | `[tool.rustest]` `codeblocks = true` | `pyproject.toml` |
| pytest config | `codeblocks = true` in the pytest ini section | `pyproject.toml`, `pytest.ini`, `.pytest.ini`, `tox.ini`, `setup.cfg` |

```toml
# pyproject.toml
[tool.rustest]
codeblocks = true
```

Prefer `[tool.rustest]`: a key in pytest's section makes a real `pytest --strict-config` run
fail. `[tool.rustest]` is read from **exactly** `<rootdir>/pyproject.toml`, not from any other
`pyproject.toml` above or below it.

With the setting off, naming a `.md` file exits 4 with `found no collectors for <path>`, as
pytest does. `--codeblocks` turns it on for one run:

{{< termshow file="markdown-testing-enable" autoplay="false" loop="false" >}}

`--no-codeblocks` turns it off for one run, even when config turns it on.

## Naming the files

**Markdown files must be named as arguments.** A directory argument collects none, as under
pytest, so `rustest docs/` reports `no tests ran` while `rustest docs/*.md` runs them:

{{< termshow file="markdown-testing-naming" autoplay="false" loop="false" >}}

## How a block executes

Each Python block runs as a fresh module, at **collect time**, through the same collector a
`.py` test file goes through. A block with no test function is one node, named
`codeblock_<index>_line_<line>` after its opening fence and passing if its statements run. A
block that defines `def test_*` functions gives one node per function, and they really run:

```python
from rustest import fixture


@fixture
def sample():
    return "test"


def test_uses_a_fixture(sample):
    assert sample == "test"
```

Fixtures (from the block or a `conftest.py` above the page), `@parametrize`, `Test*` classes and
xunit-style `setup_function`/`setup_module` all work, as in a `.py` file. Tracebacks name the
Markdown file and line. This page has one block of each kind; the second run selects one test
with `-k`:

{{< termshow file="markdown-testing-nodes" autoplay="false" loop="false" >}}

What follows from running at collect, exactly as for a `.py` module's top-level code:

- **Blocks do not share state.** Each one is its own module and must import what it uses.
- **`--collect-only` runs the body.**
- **Deselecting does not stop a block's top-level code.** `-k`, `-m` and `--lf` choose which
  *tests* run; a block's statements outside any `def` have already run.
- **Autouse fixtures reach a block's `def test_*` functions but not its top-level statements.**
  Move code that needs an autouse fixture into a `def test_*`.
- **A block's top-level output is not captured.** It reaches stderr live, and `--report-json`
  records no `stdout` for that node. Output inside a `def test_*` is captured normally.

The fresh-namespace rule in practice: the last block here fails because `x` was defined in the
block before it (the first block is skip-marked):

{{< termshow file="markdown-testing-skip" autoplay="false" loop="false" >}}

## A failing block is a failing test

A block that raises is a failing test with its traceback, not a collection error. Other blocks
on the page are unaffected, and the exit code is 1, not 2:

{{< termshow file="markdown-testing-failing" autoplay="false" loop="false" >}}

If a block raises after defining some tests:

{{< termshow file="markdown-testing-raises-late" autoplay="false" loop="false" >}}

- Tests defined before the raise are collected and run on their own merits.
- The block gets its own `codeblock_N_line_M` node carrying the error.
- Tests after the raise were never defined, so they do not appear at all.
- The block node replays the collect-time outcome; the body does not run a second time.

## Selecting doc examples

Every node from a block carries a `codeblock` mark:

```bash
rustest README.md tests/ -m "not codeblock"              # everything except doc examples
rustest user_guide/fixtures.md -k codeblock_3_line_84    # every test in that one block
```

## Skipping code blocks

An HTML comment directly above a fence stops that block from being compiled or run:

````markdown
<!--rustest.mark.skip-->
```python
result = some_external_api()
```
````

One line may sit between the marker and the fence; any more and the marker is ignored. A skipped
block reports as skipped with the reason `Skipped via HTML comment marker`.

::: {.callout-warning title="A skip marker is permanent, and it is silent"}
A skipped block is never checked again, so nothing tells you when it stops being correct. Use
the marker only when a block genuinely cannot run (it needs a service, a package you will not
depend on, or it is deliberately incomplete). If it only needs setup, write the setup.
:::

::: {.callout-note title="pytest compatibility"}
For compatibility with pytest-codeblocks, `<!--pytest.mark.skip-->` and `<!--pytest-codeblocks:skip-->` also work.
:::

## Language filtering

Only Python blocks are tested. The language is the text after the opening fence, lowercased,
so ```` ```Python ```` counts and ```` ```pycon ```` does not. To show code that fails on
purpose, use a `text` block, or assert the failure:

```python
from rustest import raises

with raises(ZeroDivisionError):
    1 / 0
```

## In CI and pre-commit

```yaml
# .github/workflows/ci.yml
- name: Test documentation examples
  run: python -m rustest README.md user_guide/*.md --codeblocks
```

Drop `--codeblocks` if your config sets it. Name the pages with a glob: a bare directory in that
position tests nothing, and the step still goes green.

pre-commit passes changed filenames to the hook, which is the naming the collector needs:

```yaml
# .pre-commit-config.yaml
- repo: local
  hooks:
    - id: test-docs
      name: Test documentation examples
      entry: rustest --codeblocks
      language: system
      files: \.md$
```

## From Python

`run(codeblocks=...)` is tri-state and defaults to `None`, meaning config decides, so
`run(paths=["README.md"])` with no config collects nothing:

<!--rustest.mark.skip-->
```python
from rustest import run

exit_code = run(paths=["README.md"], codeblocks=True)
```

## Limitations

- Interactive console transcripts are not recognised; render them as `text`.
- Assertion rewriting does not apply inside a block: a failing `assert` is a bare
  `AssertionError`, without the `assert 41 == 42`-style comparison.
- `-n` distributes work by **file**, so a page with many blocks runs on one worker while separate
  pages run in parallel.
