# Project structure and import paths

Which directories rustest puts on `sys.path`, and what to do when an import fails. rustest reads
the same configuration pytest does, so a suite that imports under pytest imports here too, with
no changes.

## The short answer

Set `pythonpath` in your pytest config:

```toml
[tool.pytest.ini_options]
pythonpath = ["src"]
```

## What ends up on sys.path

rustest uses pytest's default `prepend` import mode, and only that. Three sources, in order:

1. **Every `pythonpath` ini entry**, prepended in each worker before any test module or
   `conftest.py` is imported.
2. **The package root of each test file**, inserted at `sys.path[0]` as the file is imported:
   the first directory above the file that does **not** contain an `__init__.py`.
3. **The directory you ran rustest from**, because workers are launched with `python -m` and
   inherit the working directory.

Nothing else is inferred. rustest does not look for a `src/` directory or search upward for a
project root.

## Configuration with pythonpath

`pythonpath` takes a list, every entry prepended, and rustest reads it from every file pytest
does:

```toml
# pyproject.toml
[tool.pytest.ini_options]
pythonpath = ["src", "lib"]
```

```ini
# pytest.ini, .pytest.ini or tox.ini use [pytest]; setup.cfg uses [tool:pytest]
[pytest]
pythonpath = src
```

Entries resolve against the directory holding the config file (or, with no config file, the
directory you invoked rustest from), so they do not move with your shell. A `[pytest]` section
in `setup.cfg` is rejected with pytest's own message; use `[tool:pytest]` there.

`-o pythonpath=...` hands the session to pytest, which applies it. rustest overrides only
`addopts` and `cache_dir` itself; under `--no-pytest-fallback` any other key exits 4.

### Which config file wins

rustest resolves the rootdir and ini file with pytest's algorithm, so the answer matches the
`rootdir:` and `configfile:` lines in pytest's header. Walking up from the common ancestor of
your path arguments, the first *qualifying* file wins, checked in this order in each directory:

| File | Qualifies when |
|---|---|
| `pytest.ini` | always, even when empty |
| `.pytest.ini` | it has a `[pytest]` section |
| `pyproject.toml` | it has a `[tool.pytest.ini_options]` table |
| `tox.ini` | it has a `[pytest]` section |
| `setup.cfg` | it has a `[tool:pytest]` section |

A packaging-only `pyproject.toml` does not stop the search. If nothing qualifies, the rootdir is
the nearest ancestor with a `setup.py`, else the common ancestor itself.

### How the package root is found

From a test file, rustest walks up while each directory has an `__init__.py`. The walk also
stops at a directory whose name is not a valid Python identifier (such as `my-tests`).

```text
myproject/                  <- no __init__.py: the package root
mypackage/                  has __init__.py
mypackage/tests/            has __init__.py
mypackage/tests/test_a.py   imported as mypackage.tests.test_a
```

A file with no `__init__.py` beside it gets its own directory as the package root and its bare
stem as the module name.

## Supported project layouts

### Src layout

```text
myproject/
├── pyproject.toml      # pythonpath = ["src"]
├── src/mypackage/__init__.py
└── tests/test_module1.py
```

This layout **requires** `pythonpath = ["src"]`. Without it, `src/` is on no path and the import
fails. One entry covers every package under `src/`.

### Flat layout

```text
myproject/
├── mypackage/__init__.py
└── tests/test_module1.py
```

`from mypackage import ...` resolves through rule 3 when you run from `myproject/`, and stops
resolving if you run from `tests/`. Set `pythonpath = ["."]` to make it work from anywhere.

### Tests inside the package

```text
myproject/
└── mypackage/
    ├── __init__.py
    └── tests/
        ├── __init__.py
        └── test_module1.py
```

With `tests/__init__.py`, the package root is `myproject/` and `from mypackage import module1`
works with no configuration. Without it, the package root is `mypackage/tests`, the module is
bare `test_module1`, and `mypackage` imports only through the directory you ran from.

### Monorepo

Give each project its own config file and run them separately (`rustest project1/tests/`,
`rustest project2/tests/`); each run resolves its rootdir from the paths you give it.

## Troubleshooting import issues

### ModuleNotFoundError: no module named 'mypackage'

1. **Is `pythonpath` set?** A src layout needs it, and so does a flat layout run from anywhere
   but the project root.
2. **Is rustest reading the config you think?** The rootdir is resolved from the paths you pass,
   so `rustest ../other/tests` can land on a different file. Check the table above, and that your
   `pyproject.toml` actually has `[tool.pytest.ini_options]`.
3. **Is the `__init__.py` there?** A directory without one is a namespace package and resolves by
   different rules.
4. **Is the import spelled from the right root?** `src/` goes on the path, not `src/mypackage/`,
   so write `from mypackage.module import function`.
5. **Print the path** from a test, and run it with `-s` so the output is not captured:

```python
import sys


def test_debug_path():
    print("sys.path:", sys.path)
```

### Imports work in pytest but not rustest

Both read the same `pythonpath`, so the usual cause is an installed plugin doing it under pytest
(a session that needs one is handed to pytest). `conftest.py` is imported normally, and its own
`pytest_configure` runs, so `sys.path` edits there take effect. `--import-mode` is accepted and
ignored with a note on stderr; rustest implements `prepend` only.

### Tests pass from the project root but fail from the test directory

Your imports resolve through the directory you ran from (rule 3). Name that directory in
`pythonpath` and the run stops depending on where it started.

## Best practices

- **Set `pythonpath` explicitly**, even when the layout works without it. pytest reads it too.
- **Use absolute imports.** A relative import resolves only when the test module was imported as
  part of a package, which depends on the `__init__.py` chain.
- **Don't `sys.path.append('../src')` in a test file.** It resolves against the working
  directory and breaks when someone runs from elsewhere.
- **Make shared helpers a package.** With `tests/__init__.py` and `tests/helpers/__init__.py`,
  `myproject/` is the package root and `from tests.helpers.utils import helper` resolves.

Path setup happens once per **worker**, not once per run, so a `conftest.py` that edits
`sys.path` runs in every worker that loads it.

## Migration from pytest

| Feature | Status |
|---|---|
| `pythonpath` in `pyproject.toml`, `pytest.ini`, `.pytest.ini`, `tox.ini`, `setup.cfg` | Read, with pytest's file precedence |
| rootdir and ini resolution | pytest's `determine_setup` algorithm |
| `prepend` import mode | The only mode; it is pytest's default |
| `conftest.py`, including `sys.path` edits | Imported from the rootdir down |
| Fixtures from a `pytest_plugins` module | Registered |
| Hooks from a `pytest_plugins` module | The ones rustest runs for a conftest run natively; any other hands the session to pytest |
| `--import-mode=importlib` / `append` | Accepted, ignored, reported on stderr |
| `-o pythonpath=...` | Hands the session to pytest; only `addopts` and `cache_dir` are overridden natively |
