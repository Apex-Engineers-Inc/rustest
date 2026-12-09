# rustest

rustest runs your pytest suite faster, with no code changes. Parallel workers, async tests,
`mocker` and coverage are built in, and node ids, outcomes and exit codes match pytest's.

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

1. **Try it.** The command above, in your project, nothing changed.
2. **Compare.** Same node ids, outcomes and exit code as pytest. See [Performance](performance.md) for the measured speed.
3. **Keep it.** `uv add --dev "rustest==1.0.0rc1"` (pip: `pip install "rustest==1.0.0rc1"`).
4. **Go native (optional).** Swap `import pytest` for `from rustest import ...` and drop pytest and its plugins. See [Dropping pytest](pytest-compat.md#dropping-pytest).

- **Built in.** pytest-xdist, pytest-asyncio, pytest-mock and pytest-cov are not needed
  ([pytest plugins](pytest-plugins.md)).
- **No code changes.** `import pytest`, fixtures, `conftest.py`, marks and parametrize ids
  work as they are.
- **Safety net.** A session rustest cannot run (a plugin or hook it does not run) is handed to
  pytest whole, with one line saying why, so results are always pytest's
  ([when that happens](pytest-compat.md#when-rustest-hands-a-session-to-pytest)).

Next: the [quick start](quickstart.md), or [coming from pytest](pytest-compat.md).
