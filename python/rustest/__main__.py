"""Module executed when running ``python -m rustest``."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from typing import Final

#: Where a run leaves the size of its pool (``src/engine/cache.rs::record_pool_size``), and what
#: a session that went to pytest removes. Only the default cache directory, and only from the
#: directory a run starts in: anywhere else the workers start with the pool, as they always did.
CACHE_DIR: Final = ".rustest_cache"
POOL_FILE: Final = os.path.join(CACHE_DIR, "workers")

#: Command lines that run nothing, or not in this pool, or go to pytest.
_NO_POOL: Final = frozenset(
    ("--co", "--collect-only", "--watch", "--version", "--help", "-h", "--llm-schema", "--pdb")
)


def workers_to_prestart(argv: Sequence[str], recorded: str) -> int:
    """How many workers a run of *argv* will want, judging by the last run's (*recorded*).

    A guess made before anything is parsed, and only ever a guess at speed: a worker too many is
    ended when the pool is complete, and one too few is started then.
    """
    if not recorded.isdecimal() or any(arg in _NO_POOL or arg.startswith("-p") for arg in argv):
        return 0
    count = min(int(recorded), os.cpu_count() or 1)
    files: set[str] = set()
    for index, arg in enumerate(argv):
        if arg in ("-n", "--workers"):
            asked = argv[index + 1] if index + 1 < len(argv) else ""
        else:
            asked = arg.removeprefix("--workers=").removeprefix("-n") if arg[:1] == "-" else ""
        if asked.isdecimal():
            count = min(count, int(asked))
        elif arg[:1] != "-" and arg.partition("::")[0].endswith(".py"):
            files.add(arg.partition("::")[0])
    return min(count, len(files)) if files else count


def _prestart(argv: Sequence[str]) -> None:
    """Start the workers the last run here used, so they boot while the CLI does."""
    try:
        with open(POOL_FILE, encoding="ascii") as file:
            recorded = file.read()
    except (OSError, ValueError):
        return
    if count := workers_to_prestart(argv, recorded):
        from . import rust

        rust.prestart(sys.executable, count, os.path.abspath(CACHE_DIR))


def main() -> int:
    """The ``rustest`` command: :func:`rustest.cli.main`, with the workers started first."""
    _prestart(sys.argv[1:])
    from .cli import main as cli_main

    return cli_main()


if __name__ == "__main__":
    sys.exit(main())
