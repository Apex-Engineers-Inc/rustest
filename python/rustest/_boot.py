"""What a worker process runs: ``python -m rustest._boot``, then :func:`rustest._worker.main`.

Separate from :mod:`rustest._worker` so something can happen *before* the worker's own ~130
imports: on Windows, their bytecode is read from one file instead of one file each.

**Why.** Opening a file there goes through the antivirus filter, ~1.5 ms per ``.pyc`` measured,
and a worker that imports a web framework opens about 300 -- in every worker, all at once, which
is why a pool of 16 took four times as long to collect as a pool of one. The bundle
(``<cache_dir>/bytecode-<cache_tag>.bin``) is the ``.pyc`` files earlier runs read, whole, by path.
Measured: importing Flask and the worker, 655 ms -> 370 ms.

**It cannot serve stale code.** Only the *bytes* of a ``.pyc`` come from the bundle.
``importlib`` then checks them as it checks the file's: the magic number, and the source's
modification time and size, which it reads from the source itself. A mismatch is compiled from
source and written through ``set_data``, which replaces the entry here too. The one kind of
``.pyc`` importlib does not check against its source, the hash-based one, is never bundled.
An installer deletes the ``.pyc`` files of what it replaces, even where the new source has the
same size and time; so does this, by starting again when ``site-packages`` changed.

Elsewhere opening a file costs microseconds, and the plain import system is left alone.

A second effect of the split: a ``multiprocessing`` child that a test starts re-imports its
parent's ``__main__``, which is now this small module rather than the whole worker.
"""

from __future__ import annotations

import marshal
import os
import sys
from importlib.machinery import SourceFileLoader
from typing import Final

#: The directory the bundle is kept in (the run's ``cache_dir``), set by the orchestrator
#: (``src/engine/collect.rs::BYTECODE_ENV``); unset when nothing may be cached.
ENV: Final = "RUSTEST_BYTECODE_DIR"

#: Fewer new modules than this are not worth rewriting the bundle for.
_WORTH_WRITING: Final = 10
#: ponytail: no eviction. A bundle past this size starts again from what one worker imported.
_MAX_BYTES: Final = 64 * 1024 * 1024


def install_times() -> list[int]:
    """When each ``site-packages`` last gained or lost an entry, as any install makes it."""
    times: list[int] = []
    for path in sys.path:
        if path.endswith(("site-packages", "dist-packages")):
            try:
                times.append(os.stat(path).st_mtime_ns)
            except OSError:
                pass
    return times


def _read(path: str, stamp: object) -> dict[str, bytes]:
    """The bundle at *path*, empty when there is none, it is damaged or not of this *stamp*."""
    try:
        with open(path, "rb") as file:
            written, modules = marshal.loads(file.read())
            return dict(modules) if written == stamp else {}
    except (OSError, ValueError, EOFError, TypeError):
        return {}


class Bundle:
    """The ``.pyc`` reads and writes of this process's ``SourceFileLoader``, through one file."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.path: Final = path
        self.stamp: Final = (sys.version, install_times())
        self.ready: dict[str, bytes] = _read(path, self.stamp)
        self.missed: dict[str, bytes] = {}
        #: A bundled ``.pyc`` was out of date; it would be compiled in every run until replaced.
        self.stale = False
        # The installed packages and the standard library. The project's own modules change
        # with every edit, and would have the bundle rewritten as often.
        self._stable: Final = (
            os.path.join(sys.base_prefix, "").lower(),
            os.path.join(os.path.dirname(__file__), "").lower(),
        )

    def _bundled(self, path: str) -> bool:
        lowered = path.lower()
        return lowered.endswith(".pyc") and (
            "site-packages" in lowered or lowered.startswith(self._stable)
        )

    def note(self, path: str, data: bytes) -> None:
        """Remember the ``.pyc`` *data* read from or written to *path*, for the next run."""
        # Bytes 4-8 are the flags: zero is a timestamp `.pyc`, the kind importlib checks.
        if self._bundled(path) and data[4:8] == b"\0\0\0\0":
            self.missed[path] = bytes(data)

    def install(self) -> None:
        """Route ``SourceFileLoader``'s bytecode reads and writes through this bundle."""
        read, write = SourceFileLoader.get_data, SourceFileLoader.set_data
        served: set[str] = set()

        def get_data(loader: SourceFileLoader, path: str) -> bytes:
            # Popped: a module is loaded once, and what it was loaded from is then garbage.
            if (data := self.ready.pop(path, None)) is not None:
                served.add(path)
                return data
            data = read(loader, path)
            self.note(path, data)
            return data

        def set_data(
            loader: SourceFileLoader, path: str, data: bytes, *, _mode: int = 0o666
        ) -> None:
            self.stale = self.stale or path in served
            self.note(path, data)
            write(loader, path, data, _mode=_mode)

        setattr(SourceFileLoader, "get_data", get_data)
        setattr(SourceFileLoader, "set_data", set_data)

    def save(self) -> None:
        """Add what this process had to open a file for. Best effort: it is only a cache, and
        of two workers writing at once the last one wins and the next run adds the rest."""
        if len(self.missed) < _WORTH_WRITING and not self.stale:
            return
        merged = _read(self.path, self.stamp) | self.missed
        if sum(map(len, merged.values())) > _MAX_BYTES:
            merged = self.missed
        scratch = f"{self.path}.{os.getpid()}"
        try:
            with open(scratch, "wb") as file:
                _ = file.write(marshal.dumps((self.stamp, merged)))
            os.replace(scratch, self.path)
        except OSError:
            try:
                os.unlink(scratch)
            except OSError:
                pass


def main() -> int:
    """Run the worker, importing through the bundle where that is faster."""
    directory = os.environ.get(ENV)
    bundle = None
    if sys.platform == "win32" and directory:
        bundle = Bundle(os.path.join(directory, f"bytecode-{sys.implementation.cache_tag}.bin"))
        bundle.install()
    from rustest import _worker

    code = _worker.main()
    # The run may have turned the cache off, or moved it, after this worker was started.
    if bundle is not None and os.environ.get(ENV) == directory:
        bundle.save()
    return code


if __name__ == "__main__":
    sys.exit(main())
