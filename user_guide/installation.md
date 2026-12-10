# Installation

rustest needs Python 3.12 to 3.15, including the free-threaded builds of 3.14 and 3.15. To try it on an existing project first:

::: {.panel-tabset}
#### uv
```bash
uv run --with rustest rustest
```
#### pip
```bash
pip install rustest
rustest
```
:::

The uv line runs your suite under rustest in your project's own environment without adding rustest to the project. If the results match pytest's, keep it.

## Install

Install into the same environment as the project you are testing, so your tests can import your code:

::: {.panel-tabset}
#### uv
```bash
uv add --dev rustest
```
#### pip
```bash
pip install rustest
```
:::

rustest does not depend on pytest. To stop using pytest and its plugins altogether, see
[Dropping pytest](pytest-compat.md#dropping-pytest).

## Supported platforms

Prebuilt wheels cover Linux (x86_64 and aarch64, glibc and musl), macOS arm64 and Windows
x86_64, for CPython 3.12, 3.13, 3.14 and 3.15 and the free-threaded 3.14t and 3.15t. On a
free-threaded build the GIL stays off while your tests run. On any other platform pip builds from the source distribution, which needs a Rust
toolchain ([rustup](https://rustup.rs)) and a C compiler.

## Check the installation

```bash
rustest --version
python -m rustest --version   # when the rustest script is not on PATH
```

To build rustest from source, see the [development guide](development.md). Next: the
[quick start](quickstart.md), or [pytest compatibility](pytest-compat.md) if you already have a
pytest suite.
