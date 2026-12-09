# Installation

rustest needs Python 3.12, 3.13 or 3.14. To try it on an existing project first:

::: {.panel-tabset}
#### uv
```bash
uv run --with "rustest==1.0.0rc1" rustest
```
#### pip
```bash
pip install "rustest==1.0.0rc1"
rustest
```
:::

The uv line runs your suite under rustest in your project's own environment without adding rustest to the project. If the results match pytest's, keep it.

## Install

Install into the same environment as the project you are testing, so your tests can import your code:

::: {.panel-tabset}
#### uv
```bash
uv add --dev "rustest==1.0.0rc1"
```
#### pip
```bash
pip install "rustest==1.0.0rc1"
```
:::

::: {.callout-warning title="Name the version: the current release is a pre-release"}
`1.0.0rc1` is a release candidate. pip and uv skip pre-releases unless told otherwise, so a
plain `pip install rustest` installs the previous stable version. To let them pick a
pre-release on their own, use `pip install --pre rustest` or
`uv pip install --prerelease allow rustest`.
:::

rustest does not depend on pytest. To stop using pytest and its plugins altogether, see
[Dropping pytest](pytest-compat.md#dropping-pytest).

## Supported platforms

Prebuilt wheels cover Linux (x86_64 and aarch64, glibc and musl), macOS arm64 and Windows
x86_64. On any other platform pip builds from the source distribution, which needs a Rust
toolchain ([rustup](https://rustup.rs)) and a C compiler.

## Check the installation

```bash
rustest --version
python -m rustest --version   # when the rustest script is not on PATH
```

To build rustest from source, see the [development guide](development.md). Next: the
[quick start](quickstart.md), or [pytest compatibility](pytest-compat.md) if you already have a
pytest suite.
