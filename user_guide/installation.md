# Installation

rustest installs from PyPI like any Python package and needs Python 3.12, 3.13 or 3.14.
Install it into the same environment as the project you are testing, so that your tests can
import your code.

::: {.callout-warning title="Name the version: the current release is a pre-release"}
`1.0.0rc1` is a release candidate. pip and uv skip pre-releases unless told otherwise, so a
plain `pip install rustest` installs the previous stable version instead of this one. Every
command below names the version for that reason.
:::

## With pip

```bash
pip install "rustest==1.0.0rc1"
```

Or let pip consider pre-releases in general:

```bash
pip install --pre rustest
```

## With uv

If you use [uv](https://github.com/astral-sh/uv), add rustest to your project:

```bash
uv add "rustest==1.0.0rc1"
```

Naming a pre-release version needs no extra flag. To let uv pick a pre-release on its own:

```bash
uv pip install --prerelease allow rustest
```

## Supported platforms

Prebuilt wheels cover Linux (x86_64 and aarch64, glibc and musl), macOS arm64 and Windows
x86_64. On any other platform pip builds from the source distribution, which needs a Rust
toolchain ([rustup](https://rustup.rs)) and a C compiler.

## Check the installation

`--version` prints the installed version and runs no tests:

```bash
rustest --version
```

The same works through Python, which is useful when the `rustest` script is not on your
PATH:

```bash
python -m rustest --version
```

## Working on rustest itself

To build rustest from source or contribute to it, see the
[development guide](development.md).

## Next steps

The [quick start](quickstart.md) walks through writing and running your first tests. If you
already have a pytest suite, run `rustest` where you would run `pytest`, and read
[pytest compatibility](pytest-compat.md) for what it does not cover.
