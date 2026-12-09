# rustest

rustest runs your pytest suite faster, with no code changes. Parallel workers, async tests,
mocking and coverage are built in, and node ids, outcomes and exit codes match pytest's.

Try it on your project without adding anything to it:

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

- **Faster.** Measured on sixteen real open-source suites; see [Performance](performance.md).
- **Built in.** pytest-xdist, pytest-asyncio, pytest-mock and pytest-cov are not needed. If
  they are installed, rustest runs their features itself ([pytest plugins](pytest-plugins.md)).
- **No code changes.** `import pytest`, fixtures, `conftest.py`, marks and parametrize ids
  work as they are. A session that needs a plugin rustest does not run is handed to pytest,
  with one line saying why ([when that happens](pytest-compat.md#when-rustest-hands-a-session-to-pytest)).

Next: the [quick start](quickstart.md), or [coming from pytest](pytest-compat.md).
