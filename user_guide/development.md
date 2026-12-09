# Development guide

This guide is for people contributing to rustest. You do not need to know Rust to be
useful here: most of the user-facing surface is Python, and the Rust core is a small,
heavily commented crate.

## Prerequisites

### 1. Rust

Install Rust using rustup, the official installer:

```bash
# Install Rust
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh

# Add to PATH
source $HOME/.cargo/env

# Verify installation
rustc --version
cargo --version
```

::: {.callout-note title="What is Rust?"}
Rust is a systems programming language with memory safety and no garbage collector. In
rustest it handles config resolution, the file walk, static collection and the worker
pool; Python provides the API you write tests against.
:::

### 2. uv

Install uv, the Python package manager this project uses:

```bash
# Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# Verify installation
uv --version
```

::: {.callout-note title="What is uv?"}
A faster replacement for pip and virtualenv. It manages Python dependencies, the
virtual environment, and the interpreters themselves.
:::

### 3. Python 3.12-3.14

```bash
# uv manages the interpreter, so ask uv which ones it has
uv python list
```

Any of 3.12, 3.13 or 3.14 works. `uv sync` picks one and `uv run python --version` tells
you which it settled on.

## Setup

### 1. Clone the repository

```bash
git clone https://github.com/Apex-Engineers-Inc/rustest.git
cd rustest
```

### 2. Install Python dependencies

```bash
# Creates virtual environment and installs dependencies
uv sync --all-extras
```

That covers testing, linting and type checking. It deliberately leaves out the
documentation toolchain, which lives in its own environment for a reason described under
[Building documentation locally](#building-documentation-locally).

### 3. Build the Rust extension

```bash
# Compiles Rust code and installs as Python module
uv run maturin develop
```

This compiles `src/` into a native extension and installs it into the virtual environment
as `rustest.rust`. The first build takes a minute or two; later ones are incremental.

::: {.callout-warning title="Common Issue"}
Errors about a missing Rust toolchain mean step 1 did not finish. Run
`source $HOME/.cargo/env` and try again.
:::

### 4. Verify everything works

```bash
# Run example tests
uv run rustest examples/tests/

# Run Python unit tests
uv run poe pytests

# Run Rust tests (both flags are required, see below)
cargo test --no-default-features -- --test-threads=1
```

On Windows the last one needs the Python DLL directory on `PATH` first, or it exits before
running anything. See [Running the Rust tests](#running-the-rust-tests).

## Project structure

Rustest is a hybrid Python/Rust project:

```
rustest/
├── src/                          # Rust core (the rustest-core crate)
│   ├── lib.rs                    # The PyO3 boundary: four functions, nothing else
│   └── engine/                   # The engine
│       ├── config.rs             # rootdir + ini resolution, following pytest's rules
│       ├── collect.rs            # The file walk and the worker pool
│       ├── static_collect.rs     # Tier S: AST collection without importing
│       ├── manifest.rs           # Collection output as data
│       ├── manifest_cache.rs     # Tier S's content-addressed cache
│       ├── execute.rs            # Run orchestration and the run report
│       ├── selection.rs          # The -k / -m expression engine
│       ├── nodeid.rs             # pytest-byte-identical node ids
│       ├── protocol.rs           # The orchestrator/worker wire
│       ├── cache.rs              # The --lf / --ff store
│       └── py.rs                 # The PyO3 functions themselves
│
├── python/rustest/               # Python package (the user-facing API)
│   ├── __init__.py               # Public API, exported lazily
│   ├── __main__.py               # CLI entry point
│   ├── decorators.py             # @fixture, @parametrize, @mark, outcome exceptions
│   ├── _worker.py                # The worker: collection and execution inside Python
│   ├── _builtins.py              # The engine's builtin fixtures, ported from pytest
│   ├── builtin_fixtures.py       # MonkeyPatch
│   ├── cli.py                    # Command-line interface
│   ├── core.py                   # Wrapper around the Rust layer; run() lives here
│   ├── approx.py                 # Numeric comparison helper
│   ├── _pytest_stub/             # The _pytest.* import surface
│   └── compat/pytest.py          # The pytest compatibility layer
│
├── python/tests/                 # Python unit tests
├── tests/                        # Integration tests
├── examples/tests/               # Example test suite
├── conformance/                  # The pytest conformance corpus and its harness
│
├── Cargo.toml                    # Rust dependencies
└── pyproject.toml                # Python dependencies and the poe tasks
```

The Rust side does discovery, config and orchestration. The Python side provides the
decorators, the builtin fixtures and the worker that actually imports and runs your tests.
PyO3 and maturin connect the two.

## Development tasks

Tasks run through `poe` (poethepoet), and are defined under `[tool.poe.tasks]` in
`pyproject.toml`. `uv sync` installs poethepoet into `.venv` rather than onto your `PATH`,
so prefix these with `uv run` (`uv run poe dev`) unless you have activated the virtual
environment or installed poethepoet globally:

| Command | What it does | When to use it |
|---------|-------------|----------------|
| `poe dev` | Rebuild the Rust extension (`maturin develop`) | After changing `.rs` files |
| `poe pytests` | Run `python/tests` under pytest | After changing Python code |
| `poe lint` | `ruff check` over `python` and `conformance` | Before committing |
| `poe typecheck` | `ty check`, strict, over the whole repository | Before committing |
| `poe fmt` | `cargo fmt` | Before committing Rust changes |
| `poe tests` | Run `tests/` and `examples/tests/` under rustest | Verify end-to-end behaviour |
| `poe build` | `uv build` | Building a distribution |
| `poe docs` | Preview the documentation site | Editing `user_guide/` |
| `poe docs-build` | Build the documentation site | Checking the site compiles |
| `cargo check` | Fast-check that Rust compiles | While developing Rust code |

### Running the Rust tests

`cargo test` on its own does not work. Two flags are required, and neither is optional:

```bash
cargo test --no-default-features -- --test-threads=1
```

`--no-default-features` turns off the `extension-module` feature. That feature is correct
for the wheel, where it leaves the CPython symbols undefined for the host interpreter to
supply, but a test binary is an ordinary executable with no host. On Linux it therefore
fails to link, with a wall of `undefined symbol: PyObject_GetAttr` errors. Windows links
`pythonXY.lib` either way, which is why omitting the flag appears to work locally and then
breaks CI.

`--test-threads=1` is required because these tests drive real Python worker pools. Running
them concurrently puts several pools on one machine at once and produces spurious
subprocess timeouts.

::: {.callout-warning title="Windows: the test binary needs the Python DLL directory on PATH"}
Without it the binary exits `0xc0000135` (`STATUS_DLL_NOT_FOUND`) before running a
single test. It links `pythonXY.dll` and does not find it on a bare PATH. This looks
like a crash and is not one. Prepend the uv-managed interpreter's directory:

```powershell
$env:PATH = "$HOME\AppData\Roaming\uv\python\cpython-3.14.2-windows-x86_64-none;$env:PATH"
```

Adjust the version to whatever `uv python list` says the project resolves.
:::

## Formatting and linting

CI fails on formatting, lint and type errors, so run these before you commit. The pre-commit
hooks below run them for you.

```bash
# Rust: run for any Rust change
cargo fmt
cargo fmt --check
cargo clippy --lib -- -D warnings

# Python: run for any Python change
uv run ruff format python
uv run ruff format --check python
uv run ruff check python
uv run ty check
```

## Pre-commit hooks

### Setup (one-time)

```bash
# Install pre-commit hooks
uv run pre-commit install
```

### What it does

On every `git commit`, pre-commit runs:

- `ruff format` and `ruff check --fix` over `python/` and `conformance/`
- `ty check`, strict, over the whole repository
- `cargo fmt` and `cargo clippy --lib -- -D warnings` when Rust files changed
- A copy of the root `CHANGELOG.md` into `user_guide/changelog.md` when the changelog changed
- YAML and TOML syntax checks, trailing-whitespace trimming, end-of-file fixing,
  merge-conflict markers, and case-conflicting filenames

A failing check blocks the commit.

The ruff version in `.pre-commit-config.yaml` is pinned to the version `uv.lock` resolves.
Bumping one means bumping both, or the hook and the CI step disagree about formatting and
each undoes the other. The ty hook runs the project's own `.venv` copy, so it has no second
pin to keep in step.

### Manual usage

```bash
# Run all hooks on all files
uv run pre-commit run --all-files

# Run hooks only on staged files
uv run pre-commit run

# Skip hooks for a single commit (not recommended)
git commit --no-verify
```

### If pre-commit cannot bootstrap a hook environment

The symptom is a `virtualenv` failure rooted in `import ssl`, because the uv-managed
interpreter is missing `libcrypto-3-x64.dll`. Reinstall that interpreter:

```bash
uv python install --reinstall cpython-3.14.2
uv run pre-commit run --all-files
```

This is machine-global and rebuilds the project venv, so do not do it in the middle of
another task. Do not work around it by copying a DLL from a sibling interpreter either:
the freethreaded and standard builds ship different OpenSSL builds.

## Typical workflow

```bash
# 1. Make your changes to Python or Rust files

# 2. If you changed Rust code, rebuild:
poe dev

# 3. Run tests:
poe pytests                                          # Python tests
cargo test --no-default-features -- --test-threads=1 # Rust tests

# 4. Commit your changes (pre-commit runs automatically):
git add .
git commit -m "Your message"
```

## Making your first change

### Adding a Python feature

```bash
# 1. Edit a Python file
vim python/rustest/decorators.py

# 2. Run tests
poe pytests

# 3. Check types and style
poe typecheck
poe lint
```

### Adding a Rust feature

```bash
# 1. Edit a Rust file
vim src/engine/collect.rs

# 2. Rebuild the extension
poe dev

# 3. Run Rust tests
cargo test --no-default-features -- --test-threads=1

# 4. Format code
poe fmt
```

## Testing your changes

### Python tests

```bash
# Run Python unit tests
poe pytests

# Run integration and example tests
poe tests

# Run a specific test file
uv run rustest python/tests/test_decorators.py -v

# Run a specific test
uv run rustest python/tests/test_decorators.py -v -k test_fixture_marks_callable
```

The integration suites are run twice in CI, once under real pytest and once under rustest,
because agreement between the two runners is the property being tested:

```bash
uv run pytest tests/ examples/tests/ -v
uv run python -m rustest tests/ examples/tests/ -v
```

CI also runs every page of the documentation site. Markdown files have to be named rather
than walked:

```bash
uv run python -m rustest README.md user_guide/*.md
```

**Know what this gate does and does not catch.** This tier is off by default (`--codeblocks`,
or `[tool.rustest] codeblocks = true`; this repository sets the latter, which is the only
reason the command above works with no flag). Each `python` block executes **at module
level, at collect time**, and is then handed to the same enumerator a `.py` file goes
through: a `def test_*` inside the block is no longer defined-and-discarded, it collects and
runs as its own node, with real fixture resolution, `@parametrize` and `Test*` classes if the
block uses them. A wrong assertion inside one is caught exactly as it would be in a test
file. That used to be false, and it is why the gate previously reported 109 broken
examples as green:

````markdown
```python
def test_actually_checked():
    assert False   # fails the docs gate now; it did not, before this change
```
````

So the gate catches nearly everything a `.py` file's gate would: import errors, syntax
errors, bad signatures, and a wrong assertion whether it sits at a block's top level or
inside a `def test_*`. Two differences remain, both by design: assertion rewriting does not
apply to a block, so a failure is a bare `AssertionError` with no rewritten
`assert 41 == 42`-style comparison; and an autouse fixture from a `conftest.py` reaches the
tests inside a block but never the block's own top-level statements, because the body runs
before any fixture closure exists. See [Markdown testing](markdown-testing.md) for the full
mechanism.

### Rust tests

The Rust tests all live in `#[cfg(test)]` modules inside `src/`, so there is one binary and
`--lib` selects the same set as the bare invocation.

```bash
# Run all Rust tests
cargo test --no-default-features -- --test-threads=1

# Run tests with output visible
cargo test --no-default-features -- --test-threads=1 --nocapture

# Run a specific test
cargo test --no-default-features walk_is_name_sorted_and_depth_first -- --test-threads=1
```

## Understanding the Rust↔Python bridge

Three pieces:

1. **PyO3** is the Rust library that lets Rust code hold and call Python objects.
2. **Maturin** compiles the crate into a Python extension module, installed as
   `rustest.rust`.
3. `src/lib.rs` is the whole boundary. It registers four `#[pyfunction]`s and does nothing
   else; `python/rustest/core.py` is what calls them.

The four are `resolve_config`, `collect`, `run` and `static_stdlib_allowlist`. The last is
a test aid: it exposes the list of standard-library modules static collection treats as safe
to import, so a test can check that list against each real interpreter instead of trusting a
copy.

**Example:**

```rust
// In src/engine/py.rs - this Rust function...
#[pyfunction]
#[pyo3(name = "resolve_config")]
pub fn py_resolve_config(invocation_dir: &str, args: Vec<String>) -> PyResult<String> {
    // Fast Rust code here
}
```

```python
# ...can be called from Python:
from pathlib import Path

from rustest.rust import resolve_config

# invocation_dir must be absolute; a relative path raises ValueError.
config_json = resolve_config(str(Path.cwd()), ["tests"])
```

## Troubleshooting

### "Cannot import name 'rust'"

**Problem:** The Rust extension isn't built.

**Solution:** Run `uv run maturin develop`

### "error: linker 'cc' not found"

**Problem:** Missing C compiler (needed to compile Rust).

**Solution:**
- Ubuntu/Debian: `sudo apt-get install build-essential`
- macOS: `xcode-select --install`
- Windows: Install Visual Studio C++ Build Tools

### "cargo test" fails with undefined CPython symbols

**Problem:** `--no-default-features` was omitted, so `extension-module` is on and the test
binary has no host interpreter to supply the symbols.

**Solution:** Run `cargo test --no-default-features -- --test-threads=1`. On Linux you may
also need Python development headers: `sudo apt-get install python3-dev`.

### "cargo test" exits 0xc0000135 on Windows without running anything

**Problem:** The test binary cannot find `pythonXY.dll`.

**Solution:** Prepend the uv-managed interpreter's directory to `PATH`, as shown under
[Running the Rust tests](#running-the-rust-tests).

### Tests pass locally but fail in CI

**Problem:** The Rust extension is stale relative to `src/`.

**Solution:** Run `poe dev` to rebuild it.

## Getting help

- **Rust documentation:** https://doc.rust-lang.org/book/
- **PyO3 guide:** https://pyo3.rs/
- **rustest issues:** https://github.com/Apex-Engineers-Inc/rustest/issues

::: {.callout-tip title="For Python developers new to Rust"}
Start with Python-side changes: decorators, the CLI, the builtin fixtures. Those are
where most of the user-visible behaviour lives. When you do open a Rust file, read the
module doc comment first; each one names the pytest source it ports and why.
:::

## Documentation

### Updating CLI documentation

If you change CLI arguments, update the documentation:

```bash
# Automatically update CLI help in docs
uv run python scripts/update_cli_docs.py
```

This script captures the output of `rustest --help` and updates the "Quick Reference" block
in `user_guide/cli.md`. The flags **table** further down that page is hand-maintained, so
adding or removing a flag means editing both.

### Building documentation locally

The site is a small in-repo static build. The only prerequisite is uv: there is no Quarto,
no Node, and no separate environment.

<!--rustest.mark.skip-->
```bash
uv run poe docs         # builds, serves http://localhost:3000, rebuilds on change
uv run poe docs-build   # builds once into site/_site
```

Both run `uv run --group docs python scripts/build_site.py ...`, and a full build takes a few
seconds. Styling is Tailwind v4 through its standalone binary, installed by the
`pytailwindcss` package; the pinned version is `TAILWIND_VERSION` in `scripts/build_site.py`.

The docs toolchain is a `[dependency-groups] docs` group rather than an extra, so
`uv sync --all-extras` (CI, the conformance gates) leaves it out. The conformance gates run
real pytest out of `.venv` and must keep loading exactly what an unpolluted pytest loads, and
a docs dependency that registered a pytest plugin would break that.

### Where documentation lives

| Path | What |
|---|---|
| `user_guide/*.md` | Every page on the site. Flat; the beginner pages are `intro-*.md` |
| `site/nav.toml` | Sidebar order and labels, and the home page's "Where to start" tracks |
| `site/templates/` | The Jinja2 templates, including the home page's hero and conformance band |
| `site/styles.css` | Tailwind's entry file only (theme tokens and `@source` globs); styling is utility classes in the templates |
| `site/static/` | Logos, favicon, `site.js` and the vendored asciinema-player |
| `scripts/build_site.py` | Renders the pages and templates into `site/_site` |
| `scripts/api_json.py` | Reads `python/rustest` for the API reference |
| `demos/` | The terminal recordings pages embed with `termshow` |
| `README.md` | The GitHub and PyPI page; not part of the site |

The API reference is generated on every build. griffe reads `python/rustest` statically
(it does not import it, so the Rust extension need not be built), walks `rustest.__all__` and
parses the Google-style docstrings, and the build writes one page per exported name. Improve
a docstring, or add a name to `__all__`, and the page follows.

Pages are authored in `.md`, not `.qmd`, and that is load-bearing. rustest's own code-block
collector only claims `.md` (`src/engine/collect.rs::is_markdown`), so keeping the extension
is what keeps every example on the site reaching the CI gate at all (with the limits on that
gate described under [Python tests](#python-tests)).

## Quick reference

```bash
# Setup (first time only)
uv sync --all-extras
uv run maturin develop
uv run pre-commit install

# Daily development
poe dev          # Rebuild Rust after changes
poe pytests      # Run Python tests
cargo test --no-default-features -- --test-threads=1

# Update docs after CLI changes
uv run python scripts/update_cli_docs.py

# Before committing
poe lint         # Check Python style
poe typecheck    # Check Python types
poe fmt          # Format Rust code

# Or let pre-commit handle it
git commit -m "message"  # Pre-commit runs all checks
```

## Contributing

1. **Fork the repository** on GitHub
2. **Create a feature branch**: `git checkout -b feature-name`
3. **Make your changes** following the workflow above
4. **Run tests** and ensure pre-commit checks pass
5. **Submit a pull request** with a clear description

Bug fixes, features, documentation, performance work and test improvements are all welcome.
Behaviour changes that touch pytest compatibility should come with a conformance corpus
case, so the new behaviour cannot regress unnoticed.

## See also

- [Performance](performance.md) - measured results and caveats
- [Comparison with pytest](comparison.md) - feature compatibility
- [API reference](../reference/index.html) - code you might modify
