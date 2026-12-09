# Development guide

How to build rustest from source, run its tests and checks, and send a change. Most of the
user-facing surface is Python; the Rust core is a small crate in `src/engine/`.

## Prerequisites

- **Rust**, via rustup: `curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh`,
  then `source $HOME/.cargo/env`.
- **uv**: `curl -LsSf https://astral.sh/uv/install.sh | sh`. uv also manages the Python
  interpreter; any of 3.12, 3.13 or 3.14 works (`uv python list`).
- **A C compiler**, needed to compile Rust: `build-essential` on Ubuntu/Debian,
  `xcode-select --install` on macOS, Visual Studio C++ Build Tools on Windows.

## Setup

```bash
git clone https://github.com/Apex-Engineers-Inc/rustest.git
cd rustest
uv sync --all-extras          # dependencies for testing, linting, type checking
uv run maturin develop        # build src/ into the rustest.rust extension
uv run pre-commit install     # one-time: run the checks on every commit
```

Rerun `uv run maturin develop` (or `uv run poe dev`) after every change to `.rs` files; a
stale extension is the usual cause of "passes locally, fails in CI". If Python reports
"Cannot import name 'rust'", the extension is not built.

## Project structure

```
src/                          # Rust core
├── lib.rs                    # The PyO3 boundary: four functions, nothing else
└── engine/                   # config, collection, static collection, execution, -k/-m, node ids
python/rustest/               # Python package
├── decorators.py             # @fixture, @parametrize, @mark, outcome exceptions
├── _worker.py                # The worker: collection and execution inside Python
├── _builtins.py              # Builtin fixtures, ported from pytest
├── cli.py, core.py           # CLI, and the wrapper around the Rust layer
└── compat/pytest.py          # The pytest compatibility layer
python/tests/                 # Python unit tests
tests/                        # Integration tests
examples/tests/               # Example test suite
conformance/                  # The pytest conformance corpus and its harness
```

Rust does config, discovery and orchestration; the Python worker imports and runs the tests.
`src/lib.rs` exposes `resolve_config`, `collect`, `run` and `static_stdlib_allowlist`, and
`python/rustest/core.py` calls them:

```python
from pathlib import Path

from rustest.rust import resolve_config

# invocation_dir must be absolute; a relative path raises ValueError.
config_json = resolve_config(str(Path.cwd()), ["tests"])
```

## Tasks

Prefix with `uv run` unless the virtual environment is activated. Defined under
`[tool.poe.tasks]` in `pyproject.toml`.

| Command | What it does |
|---|---|
| `poe dev` | Rebuild the Rust extension (`maturin develop`) |
| `poe pytests` | Run `python/tests` under pytest |
| `poe tests` | Run `tests/` and `examples/tests/` under rustest |
| `poe lint` | `ruff check` over `python` and `conformance` |
| `poe typecheck` | `ty check`, strict, over the whole repository |
| `poe fmt` | `cargo fmt` |
| `poe build` | `uv build` |
| `poe docs` | Build the docs site, serve it, rebuild on change |
| `poe docs-build` | Build the docs site once |

## Running the tests

CI runs all of these; all must pass.

```bash
uv run pytest python/tests -v                       # Python unit tests
uv run pytest tests/ examples/tests/ -v             # integration, under pytest
uv run python -m rustest tests/ examples/tests/ -v  # integration, under rustest
uv run python -m rustest README.md user_guide/*.md  # every docs code block
cargo test --no-default-features -- --test-threads=1
```

The integration suites run under both runners because agreement between them is what is
being tested. Markdown files must be named, not walked: a directory argument collects no
`.md`.

### Running the Rust tests

Both flags are required:

- `--no-default-features` turns off `extension-module`. Without it the test binary fails to
  link on Linux (`undefined symbol: PyObject_GetAttr`). Windows links either way, so omitting
  it appears to work locally and then breaks CI.
- `--test-threads=1`, because the tests drive real Python worker pools and concurrent pools
  produce spurious subprocess timeouts.

On Linux you may also need `python3-dev`. To see output, add `--nocapture` after
`--test-threads=1`; to run one test, put its name before the `--`.

::: {.callout-warning title="Windows: the test binary needs the Python DLL directory on PATH"}
Without it the binary exits `0xc0000135` (`STATUS_DLL_NOT_FOUND`) before running a
single test. This looks like a crash and is not one. Prepend the uv-managed interpreter's
directory:

```powershell
$env:PATH = "$HOME\AppData\Roaming\uv\python\cpython-3.14.2-windows-x86_64-none;$env:PATH"
```

Adjust the version to whatever `uv python list` says the project resolves.
:::

### Documentation code blocks

Every `python` block on a page runs as a test, and a `def test_*` inside one runs as its own
node. Two differences from a `.py` file: there is no assertion rewriting, so a failure is a
bare `AssertionError`, and a conftest autouse fixture never reaches a block's top-level
statements. See [Markdown testing](markdown-testing.md).

## Formatting and linting

The pre-commit hooks run these; to run them by hand:

```bash
# Rust
cargo fmt
cargo fmt --check
cargo clippy --lib -- -D warnings

# Python
uv run ruff format python
uv run ruff format --check python
uv run ruff check python
uv run ty check

# Everything
uv run pre-commit run --all-files
```

The ruff version in `.pre-commit-config.yaml` is pinned to what `uv.lock` resolves. Bump
both together, or the hook and CI undo each other's formatting. The ty hook runs the
project's own `.venv` copy, so there is no second pin to keep in step.

::: {.callout-warning title="If pre-commit cannot bootstrap a hook environment"}
The symptom is a `virtualenv` failure rooted in `import ssl`: the uv-managed interpreter is
missing `libcrypto-3-x64.dll`. Run `uv python install --reinstall cpython-3.14.2`, then
`uv run pre-commit run --all-files`. This is machine-global and rebuilds the venv, so not
mid-task. Do not copy the DLL from a sibling interpreter; the freethreaded and standard
builds ship different OpenSSL builds.
:::

## Documentation

<!--rustest.mark.skip-->
```bash
uv run poe docs         # builds, serves http://localhost:3000, rebuilds on change
uv run poe docs-build   # builds once into site/_site
uv run python scripts/update_cli_docs.py   # after changing CLI arguments
```

The only prerequisite is uv. The docs toolchain is a `[dependency-groups] docs` group, not an
extra, so `uv sync --all-extras` leaves it out and the conformance gates' pytest stays
unpolluted.

`update_cli_docs.py` refreshes the "Quick Reference" block in `user_guide/cli.md`; the flags
table further down that page is hand-maintained, so edit both.

| Path | What |
|---|---|
| `user_guide/*.md` | Every page on the site; author in `.md`, not `.qmd`, or the examples stop being tested |
| `site/nav.toml` | Sidebar order and labels |
| `site/templates/` | Jinja2 templates, including the home page |
| `site/static/` | Logos, favicon, `site.js`, the vendored asciinema-player |
| `demos/` | The terminal recordings pages embed with `termshow` |
| `README.md` | The GitHub and PyPI page; not part of the site |

The API reference is generated on every build from `rustest.__all__` and its Google-style
docstrings; improve a docstring and the page follows.

## Contributing

Fork the repository, create a branch, make the change, run the tests and pre-commit checks,
and open a pull request. A behaviour change that touches pytest compatibility should come
with a conformance corpus case so it cannot regress unnoticed. Questions and bugs go to
[rustest issues](https://github.com/Apex-Engineers-Inc/rustest/issues).
