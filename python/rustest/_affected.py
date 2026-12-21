"""Which test files ran which functions: ``--affected``, and what ``--watch`` runs first.

A worker (:func:`start`, :func:`begin`, :func:`write`) records the functions each test *file*
called, by ``sys.monitoring``: one callback per function per test file, whatever the number of
calls.  The parent (:class:`Record`) keeps, per test file, which version of its source file
each of those functions was in when the file's tests last passed, and compares with the files
as they are now.

It is made to cost a run milliseconds.  Nothing is recorded per test, nothing is looked at
after a test, and a recording run parses nothing: a source file is kept, compressed, under the
hash of its bytes, and read as code only once that file has changed (:meth:`Record._at`).  A
file's time and size say whether it has (:meth:`Record._see`); its bytes do only where the
time is too fresh to tell (:data:`_RACY`).

``--affected`` skips a test file only if its tests passed with the functions they call exactly
as they are now.  A change beside the function bodies that only gives names another meaning (a
new function, class, constant or import; a signature, a default, a docstring; a method of a
class made by nobody's code) is pinned on the test files that can tell
(:meth:`Record._narrow`, :meth:`Record._named`): those that ran code naming the name, bare, as
an attribute or in a string, and those that looked names up in its module as they ran
(:data:`_NAMES`: ``getattr``, ``dir``, ``vars``, ``eval``; text, a format template or pickled
data not written in the code finds names anywhere, and so does a place that goes through
module after module, :data:`_SCAN`).  A method that is new, gone or other than it was, or a
literal value its class gives a name (``rate = 2``, a field of a dataclass), is the class's
users' to tell: every test file that ran code naming the class, or a class under it,
and every test file with a class under it (a test class is the runner's to make, and no code
names it).  No lookup on an object or a class is recorded.  Nothing there is taken on trust: a new
header must be sure to evaluate, a new import sure to work and to start no module of the
project where none started (:meth:`Record._bring`, :meth:`Record._early`), by the names the
workers imported files under.

What cannot be pinned on single test files runs everything (:meth:`Record.select`): a change
to what a file that is no test file runs when imported, to a class's bases, to a function or its annotations under
a decorator that is not the runner's, to anything beside the bodies of a file with lazy
imports, or to the order of a file's definitions and imports; to a function called while
importing or collecting, by a fixture of the session or of a package (its teardown too), or
under something that keeps what it made for the test files after the first
(:func:`_keeps_it`: something named like a cache around it, under whatever name; a function
that gives a global a value);
to a function under a decorator of the project's that no test was seen to call (the decorator
may run a copy of it); a module that came or went where an import looks; a config file, the
installed packages, ``PYTHONPATH``, Python or rustest.  A test file is its own business, with
whatever gives it a name (:data:`_OWN`: a test, a class, a value): an edit there runs the
file, and those that import from it.  A statement of its top that gives no name is there for
what it does, and is every test's; so is a directory's first test file or its last.  So does a change that most test files
call: half of them or more is everything.

Always run: a test file one of whose tests failed; one that starts a program which may run the
project's code (another Python, a shell, a script, a program of this environment's or one
handed a path in the project: the code that runs there is not seen); one whose code hands
a function that asks about files to something compiled (``filter(os.path.isfile, paths)``,
``map``: what it is asked there is not seen; handed to a function of Python's, it is seen where
that calls it); one for which nothing could be recorded.  A compiled program kept in the
project (a server its tests start) counts as a file they read.

A file a test file's tests opened through Python counts like a function they called, by its
time and size, in the project or outside it (not in an installed package, nor one the run made
or wrote itself); so does a path they asked about without opening it (``os.stat``,
``os.path.exists``, ``pathlib``), by whether it is there, and a directory they listed, by its
names.  A file of the project written while the tests ran, by something not seen, is not
known to be what they read, and its test files run again; one outside the project is taken
for what a program of the run's made, and goes by how it was left.

A run of some test files that loads a module no run of everything had loaded is followed by
everything (:meth:`Record.update`).

A bug in here costs the record and never the run (:func:`_fail`).

Like ``--lf``, ``-k`` and ``-n``, it takes a test's result not to depend on the test files
that ran before it in the same worker.  Nothing checks that: a test that passes only with
what another file's test left behind (a global, a registry, the environment, a file) is
skipped, or run without it, like any other.  Nor that it does not depend on what another
test file's definitions did as that was imported (a class that files itself under a base, a
function under a decorator that keeps a list, a name given the value of a call that sets
something up: ``settings = configure(...)``).  What is kept on
purpose is seen only as said
above: a cache whose name does not say so, one kept in a dictionary, on a class or on an
object that lives on (a ``cached_property`` of a long-lived object), is not, and the test
files after the first are not tied to what filled it.

Not seen either: environment variables set outside the run; files read by C code without
``open``; a ``.py`` file only asked about or read as text by another program; a line number a
test compares, of code whose file did not change where the test's own file names no line
attribute (:data:`_LINE_ATTRS`); a name read straight out of a namespace
(``module.__dict__``, a frame's ``f_globals``), looked up by compiled code, or by a lookup
function passed around (``map(getattr, ...)`` is seen, a call of ``g = getattr`` handed on
twice is not); a lookup, or a question about a file, by a call through a variable in code
that also uses the name of the first thing that was called there (``again``); a module imported by a name put together at run time; a test whose calls
differ from run to run by themselves (Hypothesis, ``random``, hash order, the time); what a
thread that outlives its test file runs later (recorded as the later file's); a function
that asks about files, handed to another by installed code or as anything but its first
argument; a file outside the project edited while the tests that read it run; edits inside
installed packages, a project linked into ``site-packages`` among them; an edit to a file
that keeps its size and its time and is older than :data:`_RACY`; a program that finds the
project by itself, with no path of it on its command line; a program that appears on the
search path where ``shutil.which`` found none.

It costs speed, never an answer, where: a project takes ``sys.monitoring``'s tool ids 3 and 4
for itself (nothing is recorded; a test that asks for id 4 while the recorder holds it fails;
one that counts the events of a tool of its own sees those it turned off come back, as the
recorder asks for all of them again);
a program that may run the project's code is started while importing or by a session fixture
(everything runs, every time); a test file starts more than :data:`_BUDGET` cached functions
for the first time (the file's calls are every later file's).  Each says so.  It is a
selection, and says what it did not run.

``--watch`` uses the same record only to *order* its work (:meth:`Record.calling`): everything
runs after the test files named here pass.
"""

from __future__ import annotations

import _thread
import ast
import builtins
import contextlib
import copy
import importlib.machinery
from importlib.machinery import ModuleSpec
import io
import marshal
import os
import re
import stat as stat_module
import sys
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence

try:
    from _blake2 import blake2b  # not by way of `hashlib`: that loads OpenSSL, 10 ms
except ImportError:  # a Python built without it
    from hashlib import blake2b
from pathlib import Path
from types import CodeType, GetSetDescriptorType, MemberDescriptorType, ModuleType
import typing
import warnings
import zlib
from typing import Any, Final, Generic, cast

#: The directory each worker of a recorded run writes its part into.
ENV: Final = "RUSTEST_AFFECTED_RECORD"
#: The path recorded for a test file one of whose tests starts a program that may run the
#: project's code, or read its files: what runs there is not seen, so the file always runs.
_PROCESS: Final = "<process>"
#: The audit events that start a process, or an interpreter no recording reaches.
_STARTED: Final = frozenset(
    {"os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.startfile", "subprocess.Popen"}
    | {"_winapi.CreateProcess", "cpython.PyInterpreterState_New", "os.fork", "os.forkpty"}
)
#: Directories that are a tool's, whose files are nobody's data; and the names that come and
#: go in a directory without the project's doing.
_TOOLS: Final = frozenset(
    {".git", ".hg", ".svn", ".tox", ".nox", ".venv", "__pycache__", ".eggs", ".hypothesis"}
    | {".rustest_cache", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
)
_UNLISTED: Final = _TOOLS | {"node_modules", ".coverage", ".idea", ".vscode", ".DS_Store"}
#: The paths that are never what they were: a test file that has one always runs.
_ALWAYS: Final = (_PROCESS,)
#: ... and of one that hands a function which asks about files (``os.path.exists``) to another.
_ASKS: Final = "asks"
#: The name recorded, in place of a function's, for a file opened as data.
_OPENED: Final = "<opened>"
#: The name recorded, in place of a function's, for a module of the project in which a name was
#: looked up as the code ran (``getattr``, ``hasattr``, ``dir``, ``vars``).  Not for a class
#: or an object: whoever has one is held to the class by its name (:meth:`Record._narrow`).
#: As a path: a lookup whose object is not known (``map(getattr, ...)``, ``attrgetter``): any
#: module.
_NAMES: Final = "<names>"
#: ... by the runner, listing what a conftest or a test file holds: for fixtures and hooks.
_LISTED: Final = _NAMES + " listed"
#: In the parent only: the functions that read the line code is at (:func:`parse`).
_LINES: Final = "<lines>"

# --------------------------------------------------------------------------------------
# in a worker
# --------------------------------------------------------------------------------------

# The operating system as it was when this module was imported.  A test may replace these (a
# fake file system, a guard against blocking calls in an event loop), and the record is not
# the test's business.
_abspath, _normcase, _fsdecode = os.path.abspath, os.path.normcase, os.fsdecode
_listdir, _scandir, _stat, _getframe = os.listdir, os.scandir, os.stat, sys._getframe


def _real(path: str) -> str:
    return _normcase(_abspath(path))


def _is(path: str, kind: Callable[[int], bool] = stat_module.S_ISREG) -> bool:
    """Is *path* a file (*kind*: or a directory)?  Not ``os.path.isfile``: see above."""
    try:
        return kind(_stat(path).st_mode)
    except (OSError, ValueError):
        return False


_numbers: dict[tuple[str, str, str], int] = {}  # path, function, "" or an opened file's stamp
_lock = _thread.allocate_lock()
#: Per test file (rootdir-relative, as its tests' ids begin): what its tests called.
_units: dict[str, set[int]] = {}
_unit = ""
#: The files something opened for writing: what one holds at the end is the run's doing.
_wrote: set[str] = set()
#: The directories this process made, and the files it made or emptied: what is in them is
#: the run's own, nothing from before it to compare with.
_made: set[str] = set()
_mine: set[str] = set()
#: The databases something connected to, each as it was then: one that changed was written.
_bases: dict[str, tuple[int, int]] = {}
_placed: dict[str, str] = {}
#: The modules first imported after collection: by a test, or by a wide fixture.
_lazy: set[str] = set()
#: Where this worker's part goes (:data:`ENV`, which is taken out of the environment: a
#: process a test starts is not part of this run).
_directory = ""
#: What each file was when it was first seen running: `(mtime_ns, size)`.
_stamps: dict[str, tuple[int, int]] = {}
#: The name each of the project's files began under as a module ("" for more than one file).
_began: dict[str, str] = {}
#: Called outside any one test file: while importing and collecting, and by fixtures that
#: outlive a file (session, package).
_loading: set[int] = set()
_shared: set[int] = set()
_current: set[int] = _loading
#: The operation that gives a module's global a value, as a function's code has it.
_STORES: Final = __import__("opcode").opmap["STORE_GLOBAL"]
#: How many calls of a function that sets a global are followed until one does: a call that
#: returns counts two, one that raises counts one.
_TRIES: Final = 6
_EXTENDED: Final = __import__("opcode").opmap["EXTENDED_ARG"]
#: ``inspect.CO_GENERATOR``: a function with a ``yield`` that is no coroutine; and the rest
#: of what can be put aside and go on (a coroutine, an async generator).
_GENERATOR: Final = 0x20
_WAITS: Final = 0x80 | 0x100 | 0x200
#: How many cached functions and imports are running (:func:`_keeps_it`), where the recording
#: went before the first of them, how often the events were turned back on for one since the
#: last :func:`_record`, and whether that was once too often.
_under = 0
#: The calls of cached functions and the imports that are under way, by their frames' ``id``;
#: of a function that sets a global, with what its globals were (by ``id``) as it started.
_inside: dict[int, tuple[int, ...] | None] = {}
_outer: set[int] = _loading
_restarts = 0
_spilled = False
#: Did what runs under the calls being followed (:data:`_under`) keep something?
_filled = False
#: ponytail: a test file whose tests start more cached functions and imports than this has
#: everything it calls recorded as shared; by how long a restart takes, if a suite needs more.
_BUDGET: Final = 64
#: The ``sys.monitoring`` tool id while recording, else ``None``.
_tool: int | None = None
#: Counts the switches of what is recorded into (:func:`_record`).
_epoch = 0
#: The traceback of the first thing that went wrong while recording, or empty.
_broken = ""
_KEEPING: Final = re.compile(r"cache|memo(?!ry)|lru")  # (not `memory`)
#: ponytail: how many modules that are not the project's one place may look names up in, for
#: one test file, before it is taken to look in every module (:data:`_NAMES` as a path) and is
#: asked no more.  A place that walks them all gets there in one walk; counting per module if
#: a suite's own loop over a few of them ever gets there too.
_SCAN: Final = 1000
#: Where things are, once :func:`start` has run: the rootdir, this package and the standard
#: library (each with its separator), and where packages install.
_here = _stdlib = _top = ""
_library: tuple[str, ...] = ()
_prefixes: tuple[str, ...] = ()
_temporary: tuple[str, ...] | None = None
_SITE: Final = tuple(os.sep + name + os.sep for name in ("site-packages", "dist-packages"))

_class_dict: Final = type.__dict__["__dict__"].__get__
_mro: Final = type.__dict__["__mro__"].__get__
_qualname: Final = type.__dict__["__qualname__"].__get__


def _number(key: tuple[str, str, str]) -> int:
    """*key*'s number in this worker's part.  Threads record too."""
    number = _numbers.get(key)
    if number is None:
        with _lock:
            number = _numbers.setdefault(key, len(_numbers))
    return number


def _held(thing: object) -> dict[str, Any] | None:
    """*thing*'s own attributes, as its ``__dict__`` is in memory, or ``None``: never by asking
    the object (a lazy module, a proxy, a mock would run code to answer)."""
    try:
        for klass in _mro(type(thing)):
            slot = _class_dict(klass).get("__dict__")
            if slot is not None:
                if type(slot) in (GetSetDescriptorType, MemberDescriptorType):
                    held = slot.__get__(thing)
                    return held if type(held) is dict else None
                break
    except Exception:  # noqa: BLE001 - none
        pass
    return None


def _file(module: object) -> str:
    file = (_held(module) or {}).get("__file__")
    return file if type(file) is str else ""


def _spec(module: object) -> object:
    return (_held(module) or {}).get("__spec__")


def _fail() -> None:
    """Recording broke: this run records nothing (:func:`write`), and goes on."""
    global _broken
    import traceback

    _broken = _broken or traceback.format_exc()


def _guarded(function: Callable[..., Any]) -> Callable[..., Any]:
    """*function*, for the worker to call: a bug in here must not become a test's failure."""

    def call(*args: Any) -> Any:
        try:
            return function(*args)
        except Exception:  # noqa: BLE001
            _fail()
            return None

    return call


def _kind(path: str) -> str:
    """Whether *path* is there, and as what."""
    try:
        mode = _stat(path).st_mode
    except (OSError, ValueError):
        return "-"
    return "d" if stat_module.S_ISDIR(mode) else "f"


def state(path: str) -> str:
    """What the file or directory *path* is, cheaply: a file's time and size, a directory's
    entries (its own time moves when a cache directory appears in it)."""
    try:
        found = _stat(path)
        if not stat_module.S_ISDIR(found.st_mode):
            return repr((found.st_mtime_ns, found.st_size))
        names = _listdir(path)
    except (OSError, ValueError):
        return repr((0, -1))
    return _digest("\n".join(sorted(name for name in names if name not in _UNLISTED)))


def content(path: str) -> str:
    """What *path* holds, to compare across runs: a file's bytes (its time and size can survive
    an edit), else :func:`state`.

    ponytail: files over 16 MB go by time and size."""
    if _is(path) and _stat(path).st_size <= 1 << 24:
        with contextlib.suppress(OSError):
            return blake2b(Path(path).read_bytes(), digest_size=8).hexdigest()
    return state(path)


def _said(path: str) -> str | None:
    """What a ``pyproject.toml`` at *path* says to a run: the tables of pytest and rustest."""
    import tomllib

    try:
        tool = tomllib.loads(Path(path).read_text(encoding="utf-8")).get("tool", {})
        return repr(
            sorted(
                (str(name), repr(table))
                for name, table in tool.items()
                if str(name).startswith(("pytest", "rustest"))
            )
        )
    except (OSError, ValueError, AttributeError):
        return None  # not TOML


def settings(path: str) -> str:
    """What the config file *path* says to a run, to compare across runs: its bytes; for a
    ``pyproject.toml``, the tables of pytest and rustest (``[tool.pytest...]``,
    ``[tool.rustest]``).  The rest is other tools': a file a test reads itself is recorded as
    read (:data:`_OPENED`)."""
    if os.path.basename(path) == "pyproject.toml" and (said := _said(path)) is not None:
        return _digest(said)
    return content(path)


def stamp(path: str) -> tuple[int, int]:
    try:
        info = _stat(path)
    except OSError:
        return (0, -1)
    return (info.st_mtime_ns, info.st_size)


def _uncache(path: str) -> None:
    """Drop the bytecode Python kept for the source file *path*, which has changed.  Python
    takes a ``.pyc`` for current when the source has the size and the second it was compiled
    from: an edit that keeps the size, within a second of the last, would run as it was."""
    import glob
    import importlib.util

    try:
        kept = importlib.util.cache_from_source(path)
        for name in glob.glob(glob.escape(kept[:-4]) + "*.pyc"):  # and the `-O` ones
            os.unlink(name)
    except (OSError, ValueError, NotImplementedError):
        pass


def _installed(path: str) -> bool:
    """Is *path* Python's own or an installed package's, and so not compared file by file?
    Under the rootdir, only where this interpreter installs (a tree named ``site-packages``
    among a packaging tool's test data is the project's)."""
    if path.startswith(_library):
        return True
    if not any(site in path for site in _SITE):
        return False
    return not path.startswith(_top) or path.startswith(_prefixes)


def _scratch(path: str) -> bool:
    """Is the directory *path* in the system's temporary directory, and not in the project?
    What is there changes by itself: another run's folders, which a fixture sweeps."""
    global _temporary
    path += os.sep
    if path.startswith(_top):
        return False
    temporary = _temporary
    if temporary is None:
        # Not imported for this (46 ms): until somebody has, where the environment says.
        tempfile = sys.modules.get("tempfile")
        if tempfile is not None:
            found = [tempfile.gettempdir()]
        else:
            found = [d for name in ("TMPDIR", "TEMP", "TMP") if (d := os.environ.get(name, ""))]
            found = found or ["/tmp"]
        temporary = tuple(_normcase(os.path.realpath(d)) + os.sep for d in found)
        if tempfile is not None:
            _temporary = temporary
    return path.startswith(temporary)


def _native(path: str) -> bool:
    """Is the file *path* a compiled program, by how it begins (PE, ELF, Mach-O)?"""
    try:
        with open(path, "rb") as handle:
            head = handle.read(4)
    except OSError:
        return False
    return head[:2] == b"MZ" or head in (
        *(b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf"),
        *(b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"),
    )


def _own(path: str) -> bool:
    """Did this process make *path*, or the directory it is in?"""
    if path in _mine:
        return True
    while _made:
        if path in _made:
            return True
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return False


def _keeps_it(code: CodeType, scope: dict[str, Any]) -> bool:
    """Does the function of *code*, in the module of *scope*, keep what it makes for later
    callers?  Under a decorator named like a cache: what its name is bound to is not the
    function but something of such a name around it.  Or it gives a global a value (a
    settings object, a connection, built when first asked for).  (What ``functools``' own
    cache is around is told as the cache is called, wherever it is bound: ``keep``.)

    ponytail: by name, and by the ``global`` statement (what ran in the call that first sets
    one, if that is among the function's first few calls, :data:`_TRIES`; a generator that
    sets it after its first ``yield`` is not seen, nor is a value another function made and
    this one only stores); a cache whose name does not say so, one
    kept in a dictionary or on a class, and what an object holds for as long as it lives (a
    ``cached_property``, an attribute set at the first call) are not seen: the test files
    after the first get the value without the call.
    """
    if _STORES in code.co_code[::2]:
        return True
    parts = code.co_qualname.split(".")
    if ("<locals>" in parts or parts[-1] == "__call__") and _says_cache(".".join(parts[:-1])):
        # Made by something named like a cache (`memoize.<locals>.wrapper`), or what calls
        # an object of a class named like one: under whatever name that is bound.
        return True
    found: object = None
    held: dict[str, Any] | None = scope
    for part in code.co_qualname.split("."):
        if held is None or part == "<locals>":
            return False  # made anew at each call of the function around it
        found = held.get(part)
        # (Never `isinstance`: that asks the object, which may answer with code.)
        held = dict(_class_dict(found)) if issubclass(type(found), type) else None
    for _ in range(4):  # a `classmethod`, a `staticmethod`
        if type(found) not in (classmethod, staticmethod):
            break
        found = cast("Any", found).__func__
    kind = type(found)
    around = cast("Any", found).__code__ if kind is type(_keeps_it) else None
    if found is None or around is code:
        return False
    if type(around) is CodeType:
        # (Its file's name, not the path to it: a project lives in `~/.cache/...` too.)
        return _says_cache(around.co_qualname, os.path.basename(around.co_filename))
    return _says_cache(f"{kind.__module__}.{kind.__qualname__}")


def _says_cache(name: str, file: str = "") -> bool:
    """Does *name*, of a function or a class (in the file named *file*), say it keeps what it
    makes?  (Not a ``cached_property``: that keeps it on an object.)"""
    name = name.lower()
    return "property" not in name and _KEEPING.search(f"{file.lower()} {name}") is not None


def start(rootdir: str) -> bool:
    """Start recording; ``False`` when the process has no ``sys.monitoring`` tool id to spare."""
    _ = os.environ.pop("RUSTEST_AFFECTED_POOL", None)  # the engine's, not the tests' children's
    global _here, _stdlib, _library, _directory, _top, _prefixes
    _directory = os.environ.pop(ENV, "") or _directory
    monitoring = sys.monitoring
    events = monitoring.events
    DISABLE = monitoring.DISABLE
    own = _here = _real(os.path.dirname(__file__)) + os.sep
    stdlib = _stdlib = _real(os.path.dirname(os.__file__)) + os.sep
    # Not the interpreter's prefix: a project can live in it (a virtual environment made in
    # the project's directory, an image that installs into `/usr`).
    prefixes = {_real(p) + os.sep for p in (sys.prefix, sys.base_prefix)}
    _prefixes = tuple(prefixes)
    packages: list[str] = []
    with contextlib.suppress(Exception):
        import site

        packages = site.getsitepackages()
    _library = tuple({_real(p) + os.sep for p in packages} - prefixes | {stdlib, own})
    library = _library
    root = _top = _real(rootdir) + os.sep
    devices = ("\\\\.\\",) if sys.platform == "win32" else ("/proc/", "/sys/", "/dev/")
    # Code of the standard library that starts another interpreter with no program to see.
    marks = {
        os.path.join(stdlib, "multiprocessing", "process.py"): "BaseProcess.start",
        os.path.join(stdlib, "concurrent", "interpreters", "__init__.py"): "create",
    }
    marked = tuple(os.sep + os.path.relpath(path, stdlib) for path in marks)
    # Where installed code is, as the modules there spell it (no path is worked out for those).
    spelled = tuple(
        {os.path.dirname(os.__file__) + os.sep, os.path.dirname(__file__) + os.sep}
        | {p + os.sep for p in packages if _real(p) + os.sep in library}
    )
    # The standard library starts a process to ask the system something: no code of the project.
    probes = tuple(
        stdlib + name for name in ("platform.py", "uuid.py", "_osx_support.py", "ctypes")
    )

    def plain(path: str) -> bool:
        """Could *path* be somebody's data: not Python's, an installed package's or a tool's?"""
        if path.startswith(library) or path.startswith(devices) or path.endswith(".pyc"):
            return False
        if (path + os.sep).startswith(root):
            return _TOOLS.isdisjoint(path[len(root) :].split(os.sep))
        return not _installed(path)

    def place(name: str, frame: Any) -> str:
        """How the code of the file *name* is recorded: not at all (""), as the process it
        starts (``<``), as the whole file (``?`` and its number), or by its functions (the
        file's path)."""
        if name.startswith("<") or (name.startswith(spelled) and not name.endswith(marked)):
            return ""  # most files: Python's own and installed ones, as their modules name them
        path = _real(name)
        if path in marks:
            return "<" + marks[path]
        if _installed(path) or _own(path):
            return ""  # ... or written by a test
        whole = not path.endswith(".py")
        loaded = frame.f_globals.get("__file__")
        if type(loaded) is str and loaded.endswith(".pyc"):
            # A module without its source: the file it was loaded from, whatever file its
            # code names.
            path, whole = _real(loaded), True
        try:
            held = _stat(path)
            found = (held.st_mtime_ns, held.st_size) if stat_module.S_ISREG(held.st_mode) else None
        except (OSError, ValueError):
            found = None
        if found is None:
            # A module without its source (a `.pyc` alone): the file it was loaded from.
            path, whole = _real(str(frame.f_globals.get("__file__") or name)), True
            if not _is(path) or _installed(path):
                return ""
            found = stamp(path)
        if whole:
            # A template's code, a script without a suffix: no functions to compare (and the
            # interpreter may never open the file again), so the whole file counts.
            return f"?{_number((path, _OPENED, ''))}"
        _stamps[path] = found
        return path

    #: Every code object seen to start, by ``id``: itself (its ``id`` stays its own), its
    #: number or -1, and whether what it calls is every later test's (:func:`_keeps_it`).
    #: ponytail: kept for the run; a suite that compiles code without end holds it all.
    seen: dict[int, tuple[CodeType, int, bool]] = {}
    hooked: set[int] = set()
    scopes: dict[str, dict[str, Any]] = {}

    #: The code `functools`' cache is around somewhere, by ``id`` (and itself: see `seen`).
    kept: dict[int, CodeType] = {}
    cache: Any = type(__import__("functools").lru_cache(start))
    mro = type.__dict__["__mro__"].__get__

    partial: Any = __import__("functools").partial

    def bare(made: Any) -> Any:
        """What is called in the end: ``lru_cache(partial(read, name))``."""
        for _ in range(4):
            if type(made) is not partial:
                break
            made = made.func
        return made

    def keep(wrapped: object) -> None:
        """A cache of `functools`' is called, around *wrapped*: a function, or a class (then
        what makes one of it).  Wherever the cache is bound: another module, an attribute."""
        wrapped = bare(wrapped)
        kind = type(wrapped)
        found: list[object] = [wrapped]
        if kind is method:
            found = [wrapped.__func__]
        elif issubclass(kind, type):
            found = [
                next((d[name] for c in mro(wrapped) if name in (d := _class_dict(c))), None)
                for name in ("__init__", "__new__")
            ]
        for made in found:
            if type(made) in (classmethod, staticmethod):
                made = cast("Any", made).__func__
            if type(made) is not function:
                continue
            code = cast("Any", made).__code__
            if id(code) in kept:
                continue
            kept[id(code)] = code
            known = seen.get(id(code))
            if known is not None and not known[2]:
                # It ran before, by itself, and is not asked about again: now it is.
                seen[id(code)] = (code, known[1], True)
                monitoring.restart_events()

    #: Per module namespace, by ``id``: how many names it held when it was looked through,
    #: and the code a `functools` cache bound there is around, under whatever name.
    wrapped: dict[int, tuple[int, frozenset[int]]] = {}

    def around(scope: dict[str, Any]) -> frozenset[int]:
        """What the caches bound in *scope* are around (``read = lru_cache(_read)``): the
        first call of one can come from where no event tells of it (``map(read, names)``)."""
        known = wrapped.get(id(scope))
        if known is None or known[0] != len(scope):
            found = set[int]()
            for value in list(scope.values()):
                if type(value) is cache:
                    made: Any = bare(getattr(value, "__wrapped__", None))  # (none: by hand)
                    if type(made) is method:
                        made = made.__func__
                    if type(made) is function:
                        found.add(id(made.__code__))
            known = wrapped[id(scope)] = (len(scope), frozenset(found))
        return known[1]

    def classify(code: CodeType) -> tuple[CodeType, int, bool]:
        name = code.co_filename
        path = _placed.get(name)
        if path is None:
            frame = _getframe(2)
            path = _placed[name] = place(name, frame)
            scopes[name] = frame.f_globals
            if code.co_name == "<module>" and path in _stamps:
                # Under which name: a test can take it out of `sys.modules` again.
                began = frame.f_globals.get("__name__")
                if type(began) is str:
                    _began[began] = path if _began.get(began, path) == path else ""
        if not path:
            return (code, -1, False)
        if path[:1] == "<":
            if code.co_qualname == path[1:]:
                return (code, _number((_PROCESS, "", "")), False)
            return (code, -1, False)
        if path[:1] == "?":
            return (code, int(path[1:]), False)
        # ponytail: the globals of the first code seen of a file stand for the file; one run
        # into two namespaces can only make more of its functions look kept, never fewer
        qualname = code.co_qualname
        scope = scopes[name]
        keeps = (
            qualname == "<module>"
            or id(code) in kept
            or _keeps_it(code, scope)
            or id(code) in around(scope)
        )
        return (code, _number((path, qualname, "")), keeps)

    def started(code: CodeType, _offset: int) -> Any:
        """A function starts: once per function and test file, whatever the number of calls."""
        try:
            # A thread still in here when the recording moves on must not turn the event off
            # for whoever is recorded next.
            epoch = _epoch
            known = seen.get(id(code))
            if known is None:
                known = seen[id(code)] = classify(code)
            number = known[1]
            if number >= 0:
                _current.add(number)
                if known[2] and _current is not _loading:
                    return enter(code, number)
            return DISABLE if epoch == _epoch else None
        except Exception:  # noqa: BLE001 - never the test's problem
            _fail()
            return DISABLE

    def resumed(code: CodeType, _offset: int) -> Any:
        """A generator or a coroutine goes on: it may have started for another test file."""
        try:
            epoch = _epoch
            known = seen.get(id(code))
            if known is None:
                known = seen[id(code)] = classify(code)
            if known[1] >= 0:
                _current.add(known[1])
            return DISABLE if epoch == _epoch else None
        except Exception:  # noqa: BLE001 - never the test's problem
            _fail()
            return DISABLE

    def thrown(code: CodeType, _offset: int, _exception: BaseException) -> None:
        """... or is closed, or handed an exception (an event that cannot be turned off)."""
        _ = resumed(code, _offset)

    def enter(code: CodeType, number: int) -> Any:
        """A cached function or an import starts under a test or a wide fixture: the tests
        after this get what it makes without the call, so what runs until it ends is theirs
        too."""
        global _under, _outer, _current, _restarts, _spilled, _filled
        names: tuple[str, ...] | None = None
        if code.co_name == "<module>":
            _lazy.add(_placed.get(code.co_filename, ""))
        elif _STORES in code.co_code[::2]:
            names = stored.get(id(code))
            if names is None:
                raw, found, more = code.co_code, set[str](), 0
                for at in range(0, len(raw), 2):
                    arg = raw[at + 1] | more
                    more = arg << 8 if raw[at] == _EXTENDED else 0
                    if raw[at] == _STORES:
                        found.add(code.co_names[arg])
                names = stored[id(code)] = tuple(found)
                tries[id(code)] = _TRIES
        if id(code) not in hooked:
            hooked.add(id(code))
            wanted = events.PY_RETURN
            if names is not None and code.co_flags & (_GENERATOR | _WAITS):
                # A fixture that sets a global and yields: the test that runs until it goes
                # on is not what made the value.
                wanted |= events.PY_YIELD
            monitoring.set_local_events(tool, code, wanted)
        frame = _getframe(2)  # this call of it: another may return before it does
        if names is None:
            _filled = True
            _inside[id(frame)] = None
        else:
            # What it keeps is made by the call that sets the global (`left`): the first,
            # mostly (`if _conf is None: _conf = load()`).  A call that sets none kept
            # nothing, and what ran under it stays the test file's own.
            scope = frame.f_globals
            _inside[id(frame)] = tuple(id(scope.get(name)) for name in names)
        if _under == 0:
            # (Asked for only now: an exception leaves a function very often.)
            _ = monitoring.register_callback(tool, events.PY_UNWIND, unwound)
            _outer, _current = _current, set[int]()
            if _restarts < _BUDGET:
                _restarts += 1
                monitoring.restart_events()  # what ran before may run again under this
            else:
                _spilled = True
        # ponytail: one count for every thread; a thread that runs beside a cached call is
        # recorded as under it
        _under += 1
        _current.add(number)
        return None  # every start of one is seen

    #: The globals each function that sets one names, and how much longer its calls are
    #: followed for one that does (:data:`_TRIES`).
    stored: dict[int, tuple[str, ...]] = {}
    tries: dict[int, int] = {}

    def left(code: CodeType, weight: int) -> None:
        """A call that is followed returns (*weight* 2), raises (1) or is put aside (0: a
        coroutine at an ``await``, which is followed on until it has set its global).  One
        that set a global made what the later test files get, with all that ran under it;
        the function is not followed again.

        ponytail: its first calls only (a global first set after them is not seen), and by
        the global being another object than before"""
        global _filled
        frame = _getframe(2)
        key = id(frame)
        if key not in _inside:
            return
        was = _inside[key]
        if was is not None:
            scope = frame.f_globals
            done = was != tuple(id(scope.get(name)) for name in stored[id(code)])
            if done:
                _filled = True
            elif weight == 0:
                return
            else:
                tries[id(code)] = tries.get(id(code), 0) - weight
            if done or tries[id(code)] <= 0:
                known = seen.get(id(code))
                if known is not None:
                    seen[id(code)] = (code, known[1], False)
        _ = _inside.pop(key, None)
        _leave()

    def returned(code: CodeType, _offset: int, _value: object) -> Any:
        try:
            if _under and id(code) in hooked:
                left(code, 2)
        except Exception:  # noqa: BLE001
            _fail()

    def yielded(code: CodeType, _offset: int, _value: object) -> Any:
        try:
            if _under and id(code) in hooked:
                left(code, 2 if code.co_flags & _GENERATOR else 0)
        except Exception:  # noqa: BLE001
            _fail()

    def unwound(code: CodeType, _offset: int, _exception: BaseException) -> None:
        if _under:
            try:
                if id(code) in hooked:
                    left(code, 1)
            except Exception:  # noqa: BLE001
                _fail()

    # (Asked of an object's type, never of the object: `isinstance` lets it answer with code.)
    paths = (str, bytes, os.PathLike)
    launchers = frozenset(
        "sh bash zsh dash fish ksh csh cmd powershell pwsh env xargs make nohup sudo time"
        " timeout uv uvx py tox nox poetry pdm hatch pipx conda mamba pip".split()
    )

    def opaque(event: str, args: tuple[Any, ...]) -> bool:
        """Could the program being started run the project's code, or read its files?  Python,
        a shell or a launcher, a script, a program of the project or of this environment, or
        one handed a path of the project.

        ponytail: a program that finds the project by itself (``git`` in its working
        directory, a server reading a configuration file it was not handed) is not seen; nor
        is a compiled program of the project's that runs Python itself."""
        if event not in ("subprocess.Popen", "_winapi.CreateProcess", "os.exec", "os.posix_spawn"):
            return True
        program, argv = args[0], args[1]
        cwd = args[2] if len(args) > 2 and event != "os.exec" else None
        if not issubclass(type(cwd), (str, bytes, os.PathLike)):
            cwd = "."
        if issubclass(type(argv), (str, bytes)):
            import shlex

            words = [w.strip('"') for w in shlex.split(_fsdecode(argv), posix=False)]
        else:
            words = [_fsdecode(a) for a in argv or () if issubclass(type(a), paths)]
        if program is None:
            if not words:
                return True
            program = words[0]
        text = _fsdecode(program)
        stem, suffix = os.path.splitext(os.path.basename(text).lower())
        if suffix not in ("", ".exe") or stem.startswith(("python", "pypy")) or stem in launchers:
            return True
        home = os.path.dirname(sys.executable)
        if os.path.dirname(text):
            full = _real(text)
        else:
            import shutil  # 30 ms: not for a path

            # By the search path, and beside the interpreter, where Windows looks first.  A
            # name nothing is found for starts nothing (Python 3.15 on Windows also reports
            # each start a second time with no usable command line).
            found = shutil.which(text) or shutil.which(text, path=home)
            full = "" if found is None else _real(found)
        if full.startswith(_real(home) + os.sep):
            return True  # of this environment: a script's launcher
        if full.startswith(root):
            # The project's own program, built or kept in it (a server the tests start): not
            # Python, so what it does changes when its file does.  A script is run by another.
            if not plain(full) or not _native(full):
                return True
            _ = met(full, full, "")
        for word in words[1:]:
            for part in (word, word.partition("=")[2]):
                if part and not part.startswith("-"):
                    path = _real(os.path.join(_fsdecode(cast("str", cwd)), part))
                    if (path + os.sep).startswith(root) and plain(path) and _kind(path) != "-":
                        return True
        return False

    def probing(frame: Any) -> bool:
        """Is it the standard library asking the system something (``platform``, ``uuid``,
        ``ctypes.util``), and not the project, that starts a process here?"""
        while frame is not None:
            if _normcase(frame.f_code.co_filename).startswith(probes):
                return True
            frame = frame.f_back
        return False

    finders = ("pkgutil.py", os.path.join("importlib", "metadata"))

    def machinery(listing: bool) -> bool:
        """Is it the import system or the test runner reading this, and not the project?  By
        who asked, through the standard library's own file helpers.  *listing*: a directory
        is looked into, not a file read."""
        frame: Any = _getframe(2)
        while frame is not None:
            name = _normcase(frame.f_code.co_filename)
            if name.startswith(own):
                return True
            if name.startswith("<frozen importlib"):
                if listing:
                    return True
                # An import, whose code is recorded as it runs; or a file's bytes asked of a
                # loader (`py_compile`, `pkgutil.get_data`): then whoever asked decides.
                # (`get_data`: the worker's own, around the loader's.)
                while frame is not None and (
                    frame.f_code.co_filename.startswith("<frozen imp")
                    or frame.f_code.co_name == "get_data"
                ):
                    if frame.f_code.co_name in ("get_code", "exec_module", "_find_and_load"):
                        return True
                    frame = frame.f_back
                continue
            if name.startswith(stdlib) and not any(site in name for site in _SITE):
                if listing and name[len(stdlib) :].startswith(finders):
                    return True
            elif not name.startswith("<frozen "):
                return f"{os.sep}_pytest{os.sep}" in name
            frame = frame.f_back
        return False

    watched = _STARTED | {
        *("open", "os.listdir", "os.scandir", "os.mkdir", "shutil.copyfile", "sqlite3.connect"),
        *("os.rename", "os.remove"),
        "_winapi.CopyFile2",  # what `shutil.copy2` and `copytree` copy with on Windows
    }
    #: What somebody read or asked about, by its path (as it was asked for too, an absolute
    #: one): its number, or -1 for none of the project's business.  A source file under `*`
    #: (who reads it decides), a listing under `/`.
    quick: dict[str, int] = {}
    #: ... and what somebody asked about without reading it, as it was asked for.
    asked: dict[str, int] = {}
    reading = frozenset({"r", "rb", "rt"})

    def met(path: str, key: str, how: str) -> int:
        """The number of what *path* is to whoever reads it: what it holds (*how* is empty:
        compared when the run is over, :meth:`Record.update`) or what is in it (a listing).
        A file the run made itself counts where it stays, in the project (a settings file
        written when there is none): as the run left it, like any it wrote."""
        number = quick.get(key)
        if number is None:
            if not plain(path) or (how and _scratch(path)):
                number = -1
            elif _own(path) and (how or not (path + os.sep).startswith(root)):
                number = -1  # the run's own, and gone with it
            else:
                number = _number((path, _OPENED, how and "/" + state(path)))
            quick[key] = number
        if number >= 0:
            _current.add(number)  # (under a cache: every later test file's, `_leave`)
        return number

    def audited(event: str, args: tuple[Any, ...]) -> None:
        if event not in watched or _tool is None:
            return
        try:
            target = args[0] if args else None
            if event == "open" and type(target) is str and args[1] in reading:
                number = quick.get(target)
                if number is not None:
                    if number >= 0:
                        _current.add(number)
                    return
            if event in ("os.rename", "os.remove"):
                # A log file turned over, a file written beside its place and put there: as
                # the run left it, like what it opened to write.
                moved = [_real(_fsdecode(a)) for a in args[:2] if issubclass(type(a), paths)]
                _wrote.update(moved)
                if event == "os.rename" and len(moved) == 2 and _own(moved[0]):
                    _mine.add(moved[1])
                return
            if event in _STARTED:
                # The code that runs there is not seen.  Started while importing or by a
                # wide fixture: every test's.
                if opaque(event, args) and not probing(_getframe(1)):
                    _current.add(_number((_PROCESS, "", "")))
                return
            if target is None:
                target = "."
            if event == "sqlite3.connect":
                text = _fsdecode(target) if issubclass(type(target), paths) else ""
                if text[:5] == "file:":
                    text = text[5:].partition("?")[0]
                if not text or text[:1] == ":":
                    return  # in memory
                target = text
            if not issubclass(type(target), paths):
                return
            path = _real(_fsdecode(target))
            if event == "os.mkdir":
                if _kind(path) == "-":  # asked before it is made: `exist_ok` asks for those there
                    _made.add(path)
                return
            if event == "open":
                mode, flags = args[1], args[2] if len(args) > 2 else 0
                if issubclass(type(mode), str):
                    writes = any(c in mode for c in "wax+")
                    reads = "r" in mode or ("a" in mode and "+" in mode)
                    fresh = "w" in mode or ("x" in mode and _kind(path) == "-")
                else:
                    access = flags & (os.O_WRONLY | os.O_RDWR)
                    writes = bool(access or flags & (os.O_CREAT | os.O_TRUNC | os.O_APPEND))
                    reads = access != os.O_WRONLY and not flags & (os.O_TRUNC | os.O_EXCL)
                    # (Asked for only if it is not there: one that is stays what it held.
                    # ponytail: one emptied is taken for the test's, also when that fails.)
                    fresh = bool(flags & os.O_TRUNC) or (
                        flags & (os.O_CREAT | os.O_EXCL) == (os.O_CREAT | os.O_EXCL)
                        and _kind(path) == "-"
                    )
                if writes:
                    _wrote.add(path)
                    if fresh:
                        _mine.add(path)
                if not reads:
                    return
            elif event in ("shutil.copyfile", "_winapi.CopyFile2"):
                if len(args) > 1 and issubclass(type(args[1]), paths):
                    _mine.add(_real(_fsdecode(args[1])))
            elif event == "sqlite3.connect":
                _ = _bases.setdefault(path, stamp(path))
            elif _getframe(1).f_code is state.__code__:
                return  # this module looking, for the record
            listing = event in ("os.listdir", "os.scandir")
            if path.endswith(".py") or listing:
                if machinery(listing):
                    return  # imported, which is recorded by what it runs; or looked for, not read
                _ = met(path, ("/" if listing else "*") + path, "/" if listing else "")
                return
            number = met(path, path, "")
            if type(target) is str and os.path.isabs(target):
                quick[target] = number
        except Exception:  # noqa: BLE001 - never the test's problem
            _fail()

    builtin = type(len)
    # (`Any`: to a type checker, `len` is a function like any other)
    function: Any = type(start)
    method: Any = type(Path().exists)
    slots = (type(object.__getattribute__), type(object().__getattribute__))
    looking = frozenset({getattr, hasattr, dir, vars, setattr, delattr, globals, locals})
    asking_all = ("__getattribute__", "__getattr__", "__setattr__", "__delattr__", "__dir__")
    getters: tuple[object, ...] = ()
    with contextlib.suppress(Exception):
        import gc
        import operator

        # ... and what finds every object there is, whatever names it
        getters = (operator.attrgetter, operator.methodcaller, gc.get_objects, gc.get_referrers)
    unpickler: type | None = None
    bound_kind: type = builtin
    loads: object = None
    mine: list[bytes] = []  # the project's modules by their first names, as pickled data has them
    counted = [0]
    with contextlib.suppress(Exception):
        import _pickle

        # ... and what makes objects of the classes its data names
        getters = (*getters, _pickle.load)
        unpickler = _pickle.Unpickler
        # (A method written in C that is told its class is of a type of its own.)
        bound_kind = type(unpickler(__import__("io").BytesIO()).load)
        loads = _pickle.loads
    running = (eval, exec)
    # What asks whether a file is there, or what it is, without opening it.
    asking = frozenset(
        f
        for f in (
            *(getattr(os, name, None) for name in ("stat", "lstat", "access")),
            *(
                getattr(os.path, name, None)
                for name in ("exists", "isfile", "isdir", "lexists", "islink", "isjunction")
            ),
        )
        if type(f) is builtin
    )
    formats = (str.format, str.format_map)
    descriptor: Any = type(str.format)
    named_kinds = (function, builtin, bound_kind, descriptor, *slots, cache)
    special = frozenset({*asking, *looking, *running, loads, *getters, *formats})
    entry: Any = getattr(os, "DirEntry", None)
    entry_asks = frozenset({"stat", "is_file", "is_dir", "is_symlink", "is_junction"})
    named = frozenset(
        {"__subclasses__", "format", "format_map", *entry_asks}
        | ({n for n in dir(unpickler) if n[:1] != "_"} if unpickler is not None else set())
    )
    # The standard library's own that run text the project hands them.
    texts = tuple(stdlib + name for name in ("doctest.py", "timeit.py", "code.py"))
    missing = monitoring.MISSING
    which = os.path.join(os.path.dirname(os.__file__), "shutil.py")
    this = started.__code__.co_filename
    package = this[: -len("_affected.py")]
    runner = package + "_worker.py"
    anywhere = (_NAMES, "", "")
    #: A module's numbers by its file: its names', or none where it can never be the project's.
    modules: dict[tuple[object, bool], tuple[int, ...]] = {}
    #: Per place a module is looked at (file, first line, offset): the recording it counts
    #: for, and the modules that are not the project's it has seen there since.
    scans: dict[tuple[str, int, int], list[int]] = {}
    module_dict = _class_dict(ModuleType)["__dict__"].__get__
    type_name = _class_dict(type)["__name__"].__get__
    #: Told to the engine: this place is asked every time (`call_filter`).
    live = object()

    def look(code: CodeType, offset: int, module: object, epoch: int) -> Any:
        """A name is looked up in *module*: whoever runs is held to the names of its file, if
        that is the project's.  A place that goes through module after module that is not (a
        clock freezer patching every module loaded, ``inspect.getmodule``) is going through
        all there are: held to the names of any module, and not asked again."""
        file = module_dict(module).get("__file__")
        listed = code.co_filename.startswith(package)
        numbers = modules.get((file, listed))
        if numbers is None:
            path = _real(file) if type(file) is str and file else ""
            if path in _stamps:
                # (The runner finding fixtures and hooks: `_LISTED`.)
                found = (_number((path, _LISTED if listed else _NAMES, "")),)
                numbers = modules[(file, listed)] = found
            else:
                numbers = ()
                if not path or _installed(path):
                    modules[(file, listed)] = numbers
        if numbers:
            _current.update(numbers)
            return None
        name = code.co_filename
        if name.startswith(package):
            return None  # the runner and its fixtures (the capture, `monkeypatch`): no scan
        key = (name, code.co_firstlineno, offset)
        count = scans.get(key)
        if count is None or count[0] != epoch:
            scans[key] = [epoch, 1]
            return None
        count[1] += 1
        if count[1] < _SCAN:
            return None
        _current.add(_number(anywhere))
        return DISABLE if epoch == _epoch else None

    def foreign(made: Any) -> bool:
        """Is the function *made* Python's own or an installed package's?"""
        name = cast("str", made.__code__.co_filename)
        return name[:1] == "<" or _installed(_real(name))

    def again(code: CodeType, kind: type, target: object, first: object) -> Any:
        """The answer for a call there is nothing to keep of.  Not asked again where the code
        names what it calls and hands it nothing that can be called (`helper(x)`,
        `self.method(x)`, `os.getcwd()`).  Called through a variable or out of a table
        (`RULES[kind](value)`, a decorator's `fn(*args)`), the next thing called there may be
        anything (`getattr`, `os.path.isfile`), and so may the next function handed on
        (`map(fn, paths)`): asked every time, which the engine answers for what is plainly
        nothing (`call_filter`)."""
        # ponytail: by the name what is called has, anywhere in the code that calls it; by
        # the instruction that loads it, if a table's first entry ever shares a name there
        if kind is method:
            made = cast("Any", target).__func__
            said = made.__name__ if type(made) is function else ""
        elif kind is type:
            said = type_name(target)
        elif kind in named_kinds:
            said = getattr(target, "__name__", "")  # (of Python's own kinds: runs no code)
        else:
            said = ""  # an object that is called: whatever holds it
        if code.co_filename.startswith((package, "<frozen importlib")):
            return DISABLE
        # (`callable`: asks the type, not the object.)
        return DISABLE if said in code.co_names and not callable(first) else live

    def called(code: CodeType, _offset: int, target: object, first: object) -> Any:
        """A call is about to be made: of something that looks a name up?  Then whoever runs
        is held to the names there are where it looks (:data:`_NAMES`), not only to the
        functions it reaches."""
        try:
            epoch = _epoch
            kind = type(target)
            # Most calls are of nothing looked for below, all of which is Python's own and
            # written in C: a function (seen as it starts), a class, a method of a list.
            if kind is function or kind is method:
                dull = True
            elif kind is builtin or kind is descriptor or kind is bound_kind:
                dull = target not in special and cast("Any", target).__name__ not in named
            elif kind is type:
                dull = target not in special
            elif kind is cache:
                keep(getattr(target, "__wrapped__", None))
                dull = True
            else:
                dull = kind not in slots or cast("Any", target).__name__ not in asking_all
            if dull:
                handed = type(first)
                if handed is cache:
                    # `map(read, names)`: filled by a call no event tells of.
                    keep(getattr(first, "__wrapped__", None))
                elif handed in (builtin, type, descriptor, bound_kind):
                    # Something the recorder listens for, handed on?  To a function of the
                    # project's, it is seen where that calls it or hands it on; one of
                    # Python's or a package's may call it from C
                    # (`asyncio.to_thread(os.path.exists, path)`), and that counts where the
                    # project hands it over.
                    ours = _placed.get(code.co_filename, "")[:1] not in "<?"
                    if kind is function and not (ours and foreign(target)):
                        pass
                    elif first in asking:
                        if ours:
                            # `filter(os.path.isfile, paths)`: asks later, of what cannot be
                            # seen.  ponytail: in the project's code only, whose test files
                            # then run every time; by the paths, if the engine ever sees a
                            # call made in C
                            _current.add(_number((_PROCESS, _ASKS, "")))
                    elif handed is builtin and first in looking:
                        _current.add(_number(anywhere))  # looks later, where this cannot see
                    elif not ours:
                        pass
                    elif first in special:
                        # `map(eval, lines)`, `map(pickle.loads, blobs)`
                        _current.add(_number(anywhere))
                    elif (handed is builtin or handed is bound_kind) and (
                        said := cast("Any", first).__name__
                    ) in named:
                        # `map(template.format, rows)`, `map(unpickler.load, ...)`
                        owner = cast("Any", first).__self__
                        if said[:6] != "format" or type(owner) is not str or _FIELD.search(owner):
                            _current.add(_number(anywhere))
                return again(code, kind, target, first) if epoch == _epoch else None
            if (kind is descriptor or kind is bound_kind) and (
                cast("Any", target).__name__ in entry_asks
            ):
                # `entry.stat()`, `entry.is_file()` of what `os.scandir` gives: asks about
                # the file, of which the listing has only the name.
                # ponytail: where the project asks; `os.walk` and `glob` asking whether an
                # entry is a directory are held to the names listed
                owner = getattr(target, "__self__", first)
                if type(owner) is not entry or _placed.get(code.co_filename, "")[:1] in "<?":
                    return again(code, kind, target, first) if epoch == _epoch else None
                path = _real(_fsdecode(cast("Any", owner).path))
                if not path.endswith((".py", ".pyc")) and not _scratch(path):
                    _ = met(path, path, "")
                return None
            if kind is builtin and type(template := cast("Any", target).__self__) is str:
                if template in code.co_consts:
                    return None  # `"...".format(...)`, as below: the commonest of these
            if kind is builtin and target in asking:
                name = code.co_filename
                if name.startswith(("<frozen importlib", package)) or name == which:
                    # The import system, the runner; `shutil.which`, which asks for every
                    # suffix in every directory of the search path (a program that is
                    # started is seen as that).
                    return DISABLE
                if type(first) is str:
                    number = asked.get(first)
                    if number is not None:
                        if number >= 0:
                            _current.add(number)
                        return None
                elif not issubclass(type(first), paths):
                    return None  # a file that is open already
                path = _real(_fsdecode(cast("str", first)))
                if path.endswith((".py", ".pyc")) or _scratch(path):
                    # ponytail: a source file is gone by as code; one only asked about (is
                    # it there, how long is it) is not seen.  Nor is what is in the system's
                    # temporary directory from before the run: that changes by itself
                    # (another run's folders, which a fixture sweeps).
                    number = -1
                elif machinery(False):
                    return None
                else:
                    number = met(path, path, "")
                if type(first) is str and os.path.isabs(first):
                    asked[first] = number  # (not `quick`: what a file holds still counts)
                return None
            if kind is builtin and target in looking:
                if code.co_filename == this or code.co_filename.startswith("<frozen importlib"):
                    # The recorder, looking for the record; the import system, looking for
                    # what an import statement names (which is read where it is written).
                    return DISABLE
                if code.co_filename == runner and target is not dir and target is not vars:
                    # The runner asking what it found whether it is a fixture, a test, marked:
                    # names no project function has (`_narrow`).  Where it lists what a file
                    # or a class holds (a conftest, a plugin, a test class and its bases), it
                    # looks for the project's names like anyone.
                    return DISABLE
                if first is missing:
                    # `globals()` anywhere; `vars()`, `dir()`, `locals()` where a module or
                    # a class is being made (in a function: its own variables)
                    names = code.co_names
                    whole = code.co_name == "<module>" or target is globals
                    if whole:
                        path = _placed.get(code.co_filename, "")
                        if path and path[:1] not in "<?":
                            _current.add(_number((path, _NAMES, "")))
                    elif "__qualname__" in names and "__module__" in names:
                        _current.add(_number(anywhere))
                    # (else a function's own variables.)  The same each time it is asked.
                    return DISABLE if epoch == _epoch else None
                if not issubclass(type(first), ModuleType):
                    # At an object or a class: whoever has one named the class, or looked
                    # for it in a module, and is held to its methods by that (`_narrow`:
                    # ``used``).  In a module, a lookup finds what nobody names.
                    # (Never `isinstance`: that asks the object, which may answer with code.)
                    # Asked again: the next thing looked at here may be a module.  (The
                    # engine answers this one before Python is called: `call_filter`.)
                    return None
                return look(code, _offset, first, epoch)
            if kind is builtin and target in running:
                # Text run as code finds the names of the module it is run in, which is the
                # caller's unless it says otherwise (`vars(module)`: seen above).
                path = _placed.get(code.co_filename, "")
                if path and path[:1] not in "<?":
                    _current.add(_number((path, _NAMES, "")))
                    if type(first) is not str or first not in code.co_consts:
                        # Not written there, where its words can be read: it can name what
                        # any module has (`eval(file.read())`, `eval(f"lib.{name}")`).
                        _current.add(_number(anywhere))
                    return None
                if _normcase(code.co_filename).startswith(texts):
                    _current.add(_number(anywhere))
                    return None
                return DISABLE if epoch == _epoch else None
            if kind in slots and getattr(target, "__name__", "") in asking_all:
                owner = getattr(target, "__self__", missing)
                thing = first if owner is missing else owner
                if not issubclass(type(thing), ModuleType):
                    return None
                return look(code, _offset, thing, epoch)
            if target is loads and type(first) in (bytes, bytearray):
                # Data names a class by its module: none of the project's, none looked up.
                if counted[0] != len(_began):
                    counted[0] = len(_began)
                    mine[:] = {name.partition(".")[0].encode() for name in list(_began)}
                if any(name in cast(bytes, first) for name in mine):
                    _current.add(_number(anywhere))
                    return DISABLE if epoch == _epoch else None
                return None
            if type(first) is str and first in code.co_consts and target in getters[:2]:
                # `attrgetter("name")`: written there, and read as any other name is.
                # ponytail: by its first name; the rest are taken to be written there too
                return None
            if (
                target is loads
                or any(target is getter for getter in getters)
                or (type(first) is builtin and first in looking)
                or getattr(target, "__name__", "") == "__subclasses__"  # finds a new class
                or (
                    unpickler is not None
                    # `Unpickler(file).load()`, of a class of the project's too: bound to it,
                    # or handed it first.  (Of its type: asks no object anything.)
                    and issubclass(type(getattr(target, "__self__", first)), unpickler)
                )
            ):
                _current.add(_number(anywhere))  # looks later, where this cannot see
                return DISABLE if epoch == _epoch else None
            if getattr(target, "__name__", "") in ("format", "format_map"):
                # A template that is not written there (read from a file, put together) can
                # name what any object it is given has: `"{cfg.LIMIT}".format(cfg=module)`.
                template = first if any(target is f for f in formats) else None
                if template is None and kind is builtin:
                    template = getattr(target, "__self__", None)
                if type(template) is str:
                    if template in code.co_consts:
                        return None  # the next one through here may not be written there
                    if _FIELD.search(template):
                        _current.add(_number(anywhere))
                        return DISABLE if epoch == _epoch else None
                    return None  # the next one through here may be another
            return again(code, kind, target, first) if epoch == _epoch else None
        except Exception:  # noqa: BLE001 - never the test's problem
            _fail()
            return DISABLE

    for tool in (4, 3):
        try:
            monitoring.use_tool_id(tool, "rustest affected")
        except ValueError:
            continue
        _ = monitoring.register_callback(tool, events.PY_START, started)
        _ = monitoring.register_callback(tool, events.PY_RETURN, returned)
        _ = monitoring.register_callback(tool, events.PY_YIELD, yielded)
        asked_first: Any = called
        with contextlib.suppress(Exception):  # a source tree without the engine built
            from .rust import call_filter

            # Every `getattr` there is comes by here: the engine answers for those that
            # look at no module, and asks `called` about the rest.
            plain_lookups = [getattr, hasattr, setattr, delattr, dir, vars]
            plain_lookups += [object.__getattribute__, object.__setattr__, object.__delattr__]
            # ... and for a place it was told to ask every time (`live`), when what is called
            # there is plainly nothing: by the first questions of `called`, asked there.
            asked_first = (
                call_filter(
                    called,
                    plain_lookups,
                    missing,
                    list(special),
                    [cache],
                    live,
                    [descriptor, *slots],
                    sorted(named | set(asking_all)),
                    list(asking_all),
                )
                or called
            )
        _ = monitoring.register_callback(tool, events.CALL, asked_first)
        _ = monitoring.register_callback(tool, events.PY_RESUME, resumed)
        _ = monitoring.register_callback(tool, events.PY_THROW, thrown)
        monitoring.set_events(
            tool,
            events.PY_START | events.PY_RESUME | events.PY_THROW | events.PY_UNWIND | events.CALL,
        )
        try:
            # Python tells a hook of every `id()` and attribute set there is: the engine's
            # looks at the event's name before anything of Python's is called.
            from .rust import audit_filter

            audit_filter(audited, sorted(watched))
        except Exception:  # noqa: BLE001 - a source tree without the engine built
            sys.addaudithook(audited)
        global _tool
        _tool = tool
        return True
    return False


def _leave() -> None:
    """A cached function or an import is over; with the last of them, what ran under them is
    the test file's again, and every later one's."""
    global _under, _current, _filled
    if _under > 1:
        _under -= 1
    elif _under:
        if _tool is not None:
            _ = sys.monitoring.register_callback(_tool, sys.monitoring.events.PY_UNWIND, None)
        kept, _current = _current, _outer
        _under = 0
        _outer.update(kept)
        if _filled:  # (not a call that set no global: `enter`)
            _loading.update(kept)
        _filled = False


def _record(calls: set[int]) -> set[int]:
    """Record into *calls* from here on; answers where the recording went until now."""
    global _current, _epoch, _under, _restarts, _spilled
    _under = min(_under, 1)
    _inside.clear()
    _leave()  # one that never ended (a generator let go of) ends here
    lines = getattr(sys.modules.get("linecache"), "cache", None)
    if lines:
        # `inspect.getsource`, a traceback's text: read once and kept, and whoever reads the
        # project's next is to be seen reading it.
        for name, held in list(lines.items()):
            if len(held) == 4 and _placed.get(name, "")[:1] not in "<":
                _ = lines.pop(name, None)
    before, _current = _current, calls
    if _spilled:
        _loading.update(before)
        _spilled = False
    _restarts = 0
    _epoch += 1
    sys.monitoring.restart_events()
    return before


@_guarded
def switch(calls: set[int]) -> set[int]:
    """The end of a wide fixture's setup or teardown: record into *calls* again, which
    :func:`shared` answered."""
    return _record(calls)


@_guarded
def begin(test_id: str) -> None:
    """What runs from here on is the tests of *test_id*'s file.

    ponytail: one record per test file, not per test: turning the events back on costs every
    function the next test calls its first call again (about a millisecond a test); per test
    once that is cheap."""
    global _unit
    file = test_id.partition("::")[0]
    if file != _unit:
        _unit = file
        _ = _record(_units.setdefault(file, set()))


@_guarded
def shared() -> set[int]:
    """What runs from here on is every test's: the setup or teardown of a fixture that
    outlives a test file.  Undone by :func:`switch` with the answer."""
    return _record(_shared)


def write(directory: str = "") -> None:
    """This worker's part of the record; recording ends here, before the interpreter starts
    taking this module apart under the callbacks.  A ``.failed`` file in its place when
    recording broke: the run is then no record of anything (:meth:`Record.update`)."""
    global _tool
    directory = directory or _directory
    try:
        if _tool is not None:
            events = sys.monitoring.events
            sys.monitoring.set_events(_tool, 0)
            for event in (
                events.PY_START,
                events.PY_RESUME,
                events.PY_THROW,
                events.PY_RETURN,
                events.PY_YIELD,
                events.PY_UNWIND,
                events.CALL,
            ):
                _ = sys.monitoring.register_callback(_tool, event, None)
            sys.monitoring.free_tool_id(_tool)
            _tool = None
            with contextlib.suppress(Exception):
                from .rust import call_filter

                _ = call_filter(None)
            with contextlib.suppress(Exception):
                from .rust import audit_filter

                audit_filter(None)
        _ = _record(_loading)
        _wrote.update(path for path, then in list(_bases.items()) if stamp(path) != then)
        names = list(_numbers)
        units = {unit: list(numbers) for unit, numbers in list(_units.items())}
        shared = list(_loading | _shared)
        # Where an import looked: something new there can be what the next one finds.
        searched = sorted(
            path
            for path in {_real(str(name)) for name in list(sys.path_importer_cache)}
            if not _installed(path + os.sep)
            and not (path + os.sep).startswith((_stdlib, _here))
            and not _own(path)
            and _is(path, stat_module.S_ISDIR)  # asked last: most are installed packages
        )
        # The project's classes whose making ran nobody's code: no metaclass but Python's, no
        # `__init_subclass__` above them.  What their methods are, only their users can tell.
        import abc

        plain: dict[tuple[str, str], bool] = {}
        todo: list[type] = [object]
        met = {id(object)}
        homes: dict[str, str] = {}
        tells: dict[type, bool] = {}

        def told(kind: type) -> bool:
            """Is a value of *kind* handed the class it is in as that is made (a field of
            the project's, with a ``__set_name__``)?  Python's own only keep the name."""
            known = tells.get(kind)
            if known is None:
                known = tells[kind] = _class_dict(kind).get("__module__") not in (
                    None,
                    "builtins",
                    "functools",
                ) and any("__set_name__" in _class_dict(base) for base in _mro(kind))
            return known

        below = type.__dict__["__subclasses__"]
        while todo:
            for klass in below(todo.pop()):
                if id(klass) in met:
                    continue
                met.add(id(klass))
                todo.append(klass)
                home = _class_dict(klass).get("__module__")
                if type(home) is not str:
                    continue
                path = homes.get(home)
                if path is None:
                    file = _file(sys.modules.get(home))
                    path = homes[home] = _real(file) if file else ""
                if path in _stamps:
                    key = (path, _qualname(klass))
                    plain[key] = (
                        plain.get(key, True)
                        and type(klass) in (type, abc.ABCMeta)
                        and all(
                            base in (object, Generic)
                            or "__init_subclass__" not in _class_dict(base)
                            for base in _mro(klass)[1:]
                        )
                        and not any(told(type(v)) for v in list(_class_dict(klass).values()))
                    )
        # What is imported, whole, and under which name: the project's files, and the rest.
        # A name is the project's with no file ("") where it cannot be told what importing
        # it does: a module without its source, one kept from being imported (`None`).  The
        # rest only where the import system put it there: under its own name, installed.
        named: dict[str, str] = dict(_began)
        outside: list[str] = []
        held: list[tuple[str, object]] = list(sys.modules.items())  # `None`: kept from it
        for name, module in held:
            file = _file(module)
            path = _real(file) if file else ""
            if path in _stamps:
                if named.setdefault(name, path) != path:
                    named[name] = ""
                continue
            if module is None or (path and not _installed(path) and not path.startswith(_here)):
                named.setdefault(name, "")
            elif (
                type(spec := _spec(module)) is ModuleSpec
                and spec.name == name
                and (path or spec.origin in ("built-in", "frozen"))
            ):
                outside.append(name)  # not a package of folders alone, which may be anyone's
        data = marshal.dumps(
            (
                names,
                units,
                shared,
                dict(_stamps),
                list(_wrote),
                searched,
                sorted(_lazy),
                sorted(key for key, made in plain.items() if made),
                named,
                outside,
            )
        )
    except Exception:  # noqa: BLE001
        _fail()
        data = b""
    if _broken:
        _ = Path(directory, f"{os.getpid()}.failed").write_text(_broken, encoding="utf-8")
    else:
        _ = Path(directory, f"{os.getpid()}.bin").write_bytes(data)


# --------------------------------------------------------------------------------------
# in the parent
# --------------------------------------------------------------------------------------

#: A file as compared: each function's body by qualified name; the *shape*, everything that
#: runs when the file is imported, by what it is; each function's first line; the last part
#: of every name it imports, anywhere in it (:func:`parse`).
Parsed = tuple[dict[str, str], dict[str, str], dict[str, str], list[str]]
#: An import at the top of a file: its key, the modules it names, what it binds.
_Asked = tuple[str, list[str], list[tuple[str, str, str]]]
_Entry = tuple[str, str, str]  # path, qualified name, body digest
_FORMAT: Final = 13
#: The body, or the shape, of something edited while the run was using it: equal to nothing.
_UNKNOWN: Final = "?"
_SUFFIXES: Final = tuple(importlib.machinery.all_suffixes())
#: The shape's keys that are a test file's own business, as its tests are: whatever gives the
#: file a name (a function, a class, a value).  A statement that gives none is there for what
#: it does (``sys.path.insert(...)``, ``os.environ[...] = ...``): that is every test's.
_OWN: Final = (
    *("def ", "marked ", "decorated ", "evaluated ", "class ", "type ", "const ", "bound "),
    *("import ", "order", "code", "unsure", "doc", "warns", "unbound", "classes", "fields "),
)
#: The classes of Python's own that take a ``[subscript]``, in an annotation.
_GENERIC: Final = frozenset({"list", "dict", "set", "frozenset", "tuple", "type"})
#: The methods whose header says how Python itself finds names on a class.
_FINDERS: Final = frozenset(
    {
        *("__getattr__", "__getattribute__", "__setattr__", "__delattr__", "__dir__"),
        *("__init_subclass__", "__set_name__", "__class_getitem__", "__new__"),
    }
)
#: What a header's defaults and annotations may not hold, to be taken as doing nothing.
_RUNS: Final = (
    *(ast.Call, ast.Await, ast.Yield, ast.YieldFrom, ast.NamedExpr),
    *(ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp),
)
#: The decorators that say how a function is reached and nothing else.
_PLAINLY: Final = frozenset({"staticmethod", "classmethod", "property"})
#: The kinds of key that only give names: a change in them is a change to those names.
_NAMED: Final = ("def ", "class ", "const ", "import ")
_WORD: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: Where a decorator comes from that does nothing to the project when it is applied.
_TAME: Final = sys.stdlib_module_names | {"pytest", "rustest"}
#: The calls that import the module their first argument names.
#: Where Python keeps the line a function, a frame or a traceback is at: read with no call.
_LINE_ATTRS: Final = frozenset(
    {"co_firstlineno", "tb_lineno", "f_lineno", "co_lines", "co_positions", "co_linetable"}
    | {"co_lnotab"}
)
#: A field of a format string that takes an attribute of what it is given.
_LINE_WORDS: Final = tuple(name.encode() for name in _LINE_ATTRS)
_FIELD: Final = re.compile(r"\{[^{}!:]*\.")
#: A string that can be the name of a module.
_DOTTED: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*\Z")
#: What a file does when imported besides giving names, in its ``order``.
_ACTS: Final = ("decorated ", "evaluated ", "type ")
#: The keys of a shape that are no name's: what importing the file does, as a whole.
_WHOLE: Final = frozenset(
    {"coding", "order", "code", "stmts", "unsure", "doc", "warns", "unbound", "lazily", "classes"}
)
#: The modules of Python's own that do something to be seen when they are imported.
_LOUD: Final = frozenset({"antigravity", "this", "idlelib", "test", "turtledemo", "__hello__"})


#: A file's time and size closer than this to the run that read them may hide a later edit
#: (a file system that keeps time by the second or two): such a file goes by what it holds.
_RACY: Final = 2_000_000_000
#: A file a run of this made outside the project: nothing from before to compare with.
_ITS_OWN: Final = "="


def _stats(paths: Iterable[str]) -> dict[str, os.stat_result | None]:
    """What each of *paths* is, ``None`` for nothing there.  A directory many of them are in
    is listed once: on Windows that answers for every file in it without asking again."""
    found: dict[str, os.stat_result | None] = {}
    folders: dict[str, list[str]] = {}
    for path in paths:
        folders.setdefault(os.path.dirname(path), []).append(path)
    for folder, inside in folders.items():
        listed: dict[str, os.DirEntry[str]] | None = None
        if len(inside) >= 3:
            with contextlib.suppress(OSError):
                with _scandir(folder) as entries:
                    listed = {os.path.normcase(entry.name): entry for entry in entries}
        for path in inside:
            try:
                if listed is None:
                    found[path] = _stat(path)
                else:
                    entry = listed.get(os.path.basename(path))
                    found[path] = None if entry is None else entry.stat()
            except (OSError, ValueError):
                found[path] = None
    return found


def _fact(
    path: str,
    how: str,
    found: os.stat_result | None,
    wrote: bool,
    began: int,
    own: bool,
    quiet: bool = False,
) -> str:
    """What a run read at *path*, as the record keeps it (*how*: empty for what a file holds,
    else the listing of a directory as it was read).  A file by its time and size, which
    answer the next run without a read; by its bytes where those were too fresh to
    (:data:`_RACY`).  *wrote*: the run wrote it itself; *began*: when the run did; *own*: of
    the project; *quiet*: it is as it was just before the run."""
    if how:
        return how if "/" + state(path) == how else _UNKNOWN
    if found is None:
        return "-"
    if stat_module.S_ISDIR(found.st_mode):
        return "d"
    if not wrote and not quiet and found.st_mtime_ns >= began:
        # Written while the tests ran, by something not seen (an editor, a program a test
        # started, a test on another worker): not known to be what the test read.  Outside
        # the project, taken for what a program of the run's made: gone by as it was left.
        return _UNKNOWN if own else _ITS_OWN + repr((found.st_mtime_ns, found.st_size))
    if wrote or found.st_mtime_ns >= began - _RACY:
        return f"~{content(path)}"
    return repr((found.st_mtime_ns, found.st_size))


def _same(path: str, body: str, found: os.stat_result | None) -> bool:
    """Is *path* still what :func:`_fact` said (*body*)?"""
    if body[:1] == _ITS_OWN:
        return found is not None and body[1:] == repr((found.st_mtime_ns, found.st_size))
    if body[:1] == "/":  # a listing, or the lack of a directory to list
        return "/" + state(path) == body
    if body == "-" or found is None:
        return body == "-" and found is None
    if body == "d" or stat_module.S_ISDIR(found.st_mode):
        return body == "d" and stat_module.S_ISDIR(found.st_mode)
    if body[:1] == "~":
        return body[1:] == content(path)
    return body == repr((found.st_mtime_ns, found.st_size))


class Unrecorded(Exception):
    """A run could not be recorded; the message says why."""


def _importable(directory: str, tests: Collection[str]) -> str:
    """What an import can find in *directory*, the test files in *tests* aside: a new name can
    be what the next import finds in place of an older one, or of an ``ImportError``."""
    try:
        with _scandir(directory) as entries:
            found = [
                entry.name
                for entry in entries
                if entry.name not in _UNLISTED
                and os.path.join(directory, os.path.normcase(entry.name)) not in tests
                and (entry.name.endswith(_SUFFIXES) or entry.is_dir())
            ]
    except OSError:
        return ""
    return _digest("\n".join(sorted(found)))


def _digest(text: str) -> str:
    return blake2b(text.encode("utf-8", "surrogatepass"), digest_size=8).hexdigest()


def _dump(node: ast.AST) -> str:
    """*node* as text that says what it is and not where: comments, blank lines and the way
    a statement is laid out are not in it."""
    return ast.dump(node)


def _eager(tree: ast.Module) -> bool:
    """Are the annotations of *tree* evaluated as the file is imported?  Before Python 3.14,
    without the ``__future__`` import."""
    return sys.version_info < (3, 14) and not any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in tree.body
    )


def _inert(*nodes: ast.AST | None) -> bool:
    """Do *nodes* (defaults, annotations) run nothing of the project's when they are evaluated?"""
    return not any(
        isinstance(n, _RUNS) for node in nodes if node is not None for n in ast.walk(node)
    )


def _constant(node: ast.stmt) -> str | None:
    """The name *node* gives a literal, if that is all it does: ``LIMIT = 10``."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target, value, note = node.targets[0], node.value, None
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        target, value, note = node.target, node.value, node.annotation
    else:
        return None
    if not isinstance(target, ast.Name) or target.id[:2] == "__" == target.id[-2:]:
        return None
    if not _inert(note):
        return None
    try:
        _ = ast.literal_eval(value)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return None
    return target.id


def _checked(node: ast.ClassDef) -> bool:
    """Is the class of *node* one Python looks through as it is made, with no decorator: a
    named tuple, one with ``__slots__``?"""
    return any(ast.unparse(base).endswith("NamedTuple") for base in node.bases) or any(
        isinstance(target, ast.Name) and target.id == "__slots__"
        for part in node.body
        if isinstance(part, (ast.Assign, ast.AnnAssign))
        for target in (part.targets if isinstance(part, ast.Assign) else [part.target])
    )


def _fields(node: ast.ClassDef, simple: bool) -> str:
    """What a decorator or a base of Python's own that looks through the class of *node* as
    it is made can refuse: the names it gives values, each with or without one and of what
    kind, and its ``__dunder__`` methods.  For a ``dataclass`` and nothing else (*simple*)
    whose fields are in an order it takes, with values it takes: only that, whether one has
    a default, and the methods."""
    told: list[str] = []
    defaults = False
    for part in node.body:
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Pass)):
            continue
        if isinstance(part, ast.Expr) and isinstance(part.value, ast.Constant):
            continue
        target = value = None
        if isinstance(part, ast.AnnAssign):
            target, value = part.target, part.value
        elif isinstance(part, ast.Assign) and len(part.targets) == 1:
            target, value = part.targets[0], part.value
        if not isinstance(target, ast.Name):
            simple = False
            told.append("?")
            continue
        form = ":" if isinstance(part, ast.AnnAssign) else ""
        if value is not None:
            try:
                _ = hash(ast.literal_eval(value))
                form += "="
            except Exception:  # noqa: BLE001 - not a literal, or one that cannot be a default
                form += "=?"
                simple = False
        if form == ":" and defaults:
            simple = False  # no default after one that has: `dataclass` refuses it
        defaults = defaults or form == ":="
        told.append(target.id + form)
    dunders = sorted(
        part.name
        for part in node.body
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef))
        and (part.name[:2] == "__" or part.name in ("_make", "_replace", "_asdict"))
    )
    if simple:
        return f"ok{'+' if defaults else '-'} {' '.join(dunders)}"
    return _digest("\0".join([*told, "", *dunders]))


def _reads(node: ast.ClassDef) -> set[str]:
    """The names the body of the class of *node* reads as the class is made: anywhere but
    inside its methods' bodies."""
    parts: list[ast.AST] = []
    for part in node.body:
        if isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)):
            held = part.args
            every = [*held.posonlyargs, *held.args, *held.kwonlyargs, held.vararg, held.kwarg]
            parts += [a.annotation for a in every if a is not None and a.annotation is not None]
            parts += [*part.decorator_list, *held.defaults]
            parts += [d for d in (*held.kw_defaults, part.returns) if d is not None]
        elif isinstance(part, ast.ClassDef):
            parts += [*part.decorator_list, *part.bases, *(k.value for k in part.keywords)]
        else:
            parts.append(part)
    return {
        inner.id
        for part in parts
        for inner in ast.walk(part)
        if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load)
    }


def _binds(node: ast.stmt) -> str | None:
    """The first name *node* gives a value, if giving names values is all it is written to
    do: ``HERE = Path(__file__).parent``, ``app, client = make()``."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        targets = [node.target]
    else:
        return None
    names = [part for target in targets for part in ast.walk(target)]
    if not all(isinstance(part, (ast.Name, ast.Tuple, ast.List, ast.Store)) for part in names):
        return None  # `app.debug = True`, `os.environ["X"] = "1"`, `first, *rest = ...`
    return next((part.id for part in names if isinstance(part, ast.Name)), None)


def parse(source: bytes) -> Parsed:
    """*source* as :data:`Parsed`.  By what the code is (:func:`_dump`): comments, blank lines
    and layout do not count, but for where each function is (for the tests that look at lines).

    The shape's keys: ``def f`` and ``class C`` hold the header with its docstring, which a
    decorator can read (``marked f`` when every decorator is Python's, pytest's or rustest's
    own, ``decorated f`` with any other, which can do anything when the file is imported;
    ``evaluated f`` a function whose defaults or annotations call something; ``type C`` a class
    with bases that are not a test case's or Python's own, whose making can run their code);
    ``const X`` a module-level name given a literal; ``import <statement>`` a module-level
    import, valued with the names a test file could be imported under, ``|``, the modules it
    can load; ``coding`` the source encoding; ``order`` everything a file does when imported,
    in order, a line each: a key of the above (under ``!`` when the name is bound twice, so
    that which comes first matters) or ``=`` for any other statement; ``stmts`` those other
    statements, in order; ``code`` them and the constants, each with the definition or import
    it follows (a table filled by decorators, ``__subclasses__()``, a name used before the
    import that binds it); ``unsure`` the functions and classes whose header is not sure to be
    evaluated without an error (a default that is a name not surely bound above it, an
    attribute; an annotation where annotations are evaluated), each with what is evaluated.  A literal a class is given
    (``size = 1``) is part of that class's key.

    The bodies hold, beside each function's, ``<names>``: what can be found by name in the
    module (:data:`_NAMES`)."""
    with warnings.catch_warnings(record=True) as warned:
        warnings.simplefilter("always")
        tree = ast.parse(source)
        # What `ast.parse` takes and Python does not: an `await` outside a function, an
        # argument named twice, a `__future__` import below the first statement.
        _ = compile(tree, "<affected>", "exec", dont_inherit=True)
    text = source.decode("utf-8", "surrogateescape").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    bodies: dict[str, str] = {}
    import tokenize

    shape = {"coding": tokenize.detect_encoding(io.BytesIO(source).readline)[0]}
    places: dict[str, str] = {}
    order: list[str] = []
    stems: set[str] = set()
    liners: set[str] = set()  # the functions that read where code is, with no call to show it
    if warned:  # under `-W error` it is an error, where the file is compiled anew
        shape["warns"] = _digest("\n".join(sorted(str(warning.message) for warning in warned)))
    if (told := ast.get_docstring(tree, clean=False)) is not None:
        shape["doc"] = _digest(told)  # `__doc__`, which anything can read
    # The names the file gives a value by anything but an import, anywhere in it; and those
    # it takes a value from again (`del`, the name an `except` gives).
    owned: set[str] = set()
    unbound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load):
                (unbound if isinstance(node.ctx, ast.Del) else owned).add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            owned.add(node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name is not None:
            unbound.add(node.name)
    # `typing`'s own `TYPE_CHECKING`, by the names this file has for it.
    never: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ("typing", "typing_extensions"):
            never.update(a.asname or a.name for a in node.names if a.name == "TYPE_CHECKING")
        elif isinstance(node, ast.Import):
            never.update(
                (a.asname or a.name) + ".TYPE_CHECKING"
                for a in node.names
                if a.name in ("typing", "typing_extensions")
            )
        if isinstance(node, (ast.Import, ast.ImportFrom)) and getattr(node, "is_lazy", 0):
            shape["lazily"] = "1"  # loaded where it is first used: by whom cannot be told
    if "__lazy_modules__" in owned:
        shape["lazily"] = "1"
    todo: list[ast.AST] = [tree]
    while todo:
        node = todo.pop()
        if isinstance(node, ast.If):
            test = node.test
            word = ast.unparse(test) if isinstance(test, (ast.Name, ast.Attribute)) else ""
            if word in never and word.partition(".")[0] not in owned:
                todo.extend(node.orelse)  # never run: what it imports loads nothing
                continue
        # Every part of a name: importing `a.b` imports `a`.  And any name handed to a call,
        # which may be importing it (`import_module`, under whatever name).
        if isinstance(node, ast.Import):
            stems.update(part for alias in node.names for part in alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            stems.update(alias.name for alias in node.names)
            stems.update((node.module or "").split("."))
        elif isinstance(node, ast.Call) and node.args:
            first = node.args[0]
            if (
                isinstance(first, ast.Constant)
                and isinstance(first.value, str)
                and _DOTTED.match(first.value)
            ):
                stems.update(first.value.split("."))
        todo.extend(ast.iter_child_nodes(node))
    bound: dict[str, str] = {}  # a name the module imports, and the package it is from
    typed: dict[str, str] = {}  # those from `typing`, and what they are there
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.partition(".")[0]
                bound[alias.asname or top] = top
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                bound[alias.asname or alias.name] = (
                    "" if node.level else (node.module or "").partition(".")[0]
                )
                if not node.level and node.module == "typing":
                    typed[alias.asname or alias.name] = alias.name
    twice: set[str] = set()  # bound more than once where it is defined: the last one counts
    once: set[str] = set(bound)

    def count(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            name = None
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = prefix + node.name
                if isinstance(node, ast.ClassDef):
                    count(node.body, name + ".")
            elif (name := _constant(node)) is not None:
                name = prefix + name
            if name is not None:
                (twice if name in once else once).add(name)

    count(tree.body, "")

    def tame(root: str) -> bool:
        if root in owned:
            return False  # the file's own `property`, `cache`: it does what the file says
        return bound.get(root, "builtins" if hasattr(builtins, root) else "") in _TAME

    have: set[str] = set()  # the names surely bound at module level, above where `walk` is
    ever: set[str] = set()  # those that were, anywhere in it
    classes: set[str] = set()  # those of them a class statement bound
    unsure: list[str] = []
    # Annotations are evaluated as the file is imported: before Python 3.14, without the
    # `__future__` import.
    eager = _eager(tree)

    def a_type(node: ast.expr) -> bool:
        """Is *node*, one side of ``X | Y`` in an annotation, sure to take the ``|``?"""
        if isinstance(node, ast.Constant):
            return node.value is None
        if isinstance(node, ast.Name):
            return (
                node.id in classes
                or bound.get(node.id) == "typing"
                or (node.id not in have and isinstance(getattr(builtins, node.id, None), type))
            )
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return a_type(node.left) and a_type(node.right)
        return isinstance(node, ast.Subscript) and sure(node, True)

    def sure(node: ast.expr | None, note: bool = False) -> bool:
        """Is evaluating *node* (a default; with *note*, an annotation) sure not to fail, and
        to run nothing?"""
        if node is None or isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.Name):
            return (node.id in have and node.id not in unbound) or hasattr(builtins, node.id)
        if isinstance(node, (ast.Tuple, ast.List)):
            return all(sure(part, note) for part in node.elts)
        if isinstance(node, ast.UnaryOp):
            value = node.operand.value if isinstance(node.operand, ast.Constant) else None
            if isinstance(node.op, ast.Not):  # of anything else, it asks the object
                return isinstance(node.operand, ast.Constant)
            if isinstance(node.op, ast.Invert):
                return type(value) is int
            return type(value) in (int, float, complex)
        if isinstance(node, ast.Dict):
            return not node.keys
        if note and isinstance(node, ast.Subscript):
            root = node.value
            return (
                isinstance(root, ast.Name)
                and (
                    bound.get(root.id) == "typing" or (root.id in _GENERIC and root.id not in have)
                )
                and sure(node.slice, True)
            )
        if note and isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return a_type(node.left) and a_type(node.right)
        return False

    def annotated(node: ast.expr | None) -> bool:
        """Is the annotation *node* sure to be evaluated without an error, where annotations
        are?  Its parts (:func:`sure`), and then the subscripts and ``|`` it gives them
        (``Optional[int, str]``): by evaluating it, with a class of no one's in place of each
        of the project's."""
        if node is None:
            return True
        if not sure(node, True):
            return False
        names: dict[str, object] = {}
        for part in ast.walk(node):
            if isinstance(part, ast.Name):
                if part.id in typed:
                    names[part.id] = getattr(typing, typed[part.id], None)
                elif part.id in have:
                    names[part.id] = type(part.id, (), {})
                else:
                    names[part.id] = getattr(builtins, part.id, None)
        try:
            code = compile(ast.Expression(node), "<annotation>", "eval", dont_inherit=True)
            _ = eval(code, {"__builtins__": {}}, names)  # noqa: S307 - names and literals only
        except Exception:  # noqa: BLE001 - whatever `typing` says of it
            return False
        return True

    def made(bases: list[str]) -> bool:
        """Can a class be made of *bases*, all Python's own?  Not of ``bool``, nor of two
        that do not go together."""
        try:
            _ = type("_", tuple(getattr(builtins, base) for base in bases), {})
        except Exception:  # noqa: BLE001
            return False
        return True

    def text_of(first: int, last: int) -> str:
        return "\n".join(lines[first - 1 : last])

    def chain(key: str, more: str) -> None:
        shape[key] = _digest("\0".join([shape.get(key, ""), more]))

    def simple(node: ast.ClassDef) -> bool:
        """Is the class of *node* a ``dataclass`` of the standard library's and nothing else:
        no base, no other decorator?"""
        if node.bases or node.keywords or len(node.decorator_list) != 1:
            return False
        made = node.decorator_list[0]
        if isinstance(made, ast.Call):
            if made.args or not all(isinstance(k.value, ast.Constant) for k in made.keywords):
                return False
            made = made.func
        root = made.value if isinstance(made, ast.Attribute) else made
        return (
            isinstance(root, ast.Name)
            and root.id not in owned
            and bound.get(root.id) == "dataclasses"
            and (made.attr if isinstance(made, ast.Attribute) else root.id) == "dataclass"
        )

    def walk(
        body: list[ast.stmt], prefix: str, owner: str = "", reads: Collection[str] = ()
    ) -> None:
        after = ""  # the definition or import a statement follows: moved past one, it changed
        for index, node in enumerate(body):
            end = node.end_lineno or node.lineno
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                after = name = prefix + node.name
                first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                code = node.body
                documented = ast.get_docstring(node, clean=False) is not None
                if documented:
                    code = code[1:]
                decorators = [ast.unparse(d) for d in node.decorator_list]
                # (By its first name, whatever it is called with: `dataclass(frozen=True)`.)
                roots = {(_WORD.match(decorator) or [""])[0] for decorator in decorators}
                head = copy.copy(node)
                nothing: list[ast.stmt] = [ast.Pass()]
                head.body = node.body[:1] if documented else nothing
                if isinstance(node, ast.ClassDef):
                    bases = [ast.unparse(base) for base in node.bases]
                    plain = not node.keywords and all(
                        b.endswith("TestCase")
                        or (b not in bound and isinstance(getattr(builtins, b, None), type))
                        for b in bases
                    )
                    kind = "class" if plain else "type"
                    if not all(b not in have and hasattr(builtins, b) for b in bases) or not (
                        made(bases)
                    ):
                        unsure.append(f"{name}:")
                    if not all(tame(root) for root in roots):
                        kind = "decorated"
                    elif roots and kind != "type":
                        kind = "marked"
                else:
                    held = node.args
                    notes = [
                        a.annotation for a in (*held.posonlyargs, *held.args, *held.kwonlyargs)
                    ]
                    notes += [a.annotation for a in (held.vararg, held.kwarg) if a is not None]
                    kind = "evaluated"
                    if _inert(*held.defaults, *held.kw_defaults, *notes, node.returns) and _inert(
                        *getattr(node, "type_params", ())
                    ):
                        kind = "def"
                    if not all(tame(root) for root in roots):
                        kind = "decorated"
                    elif roots and not (set(decorators) <= _PLAINLY and roots.isdisjoint(bound)):
                        kind = "marked"
                    run = [*held.defaults, *held.kw_defaults]
                    safe = all(sure(default) for default in run)
                    if eager:
                        run += [*notes, node.returns]
                        safe = safe and all(annotated(n) for n in (*notes, node.returns))
                    if not safe:
                        told = "\0".join(_dump(n) for n in run if n is not None)
                        unsure.append(f"{name}:{_digest(told)}")
                key = f"{kind} {name}"
                # What the header says, however it is laid out; for a function, then the
                # docstring: who can tell the one from the other differs.
                if isinstance(node, ast.ClassDef):
                    chain("classes", name + "\0" + _dump(head))
                    if node.decorator_list or _checked(node):
                        shape[f"fields {name}"] = _fields(node, simple(node))
                told = _dump(head.body[0]) if documented else ""
                head.body = nothing
                signed, _, noted = shape.get(key, ".").partition(".")
                shape[key] = (
                    _digest(signed + "\0" + _dump(head)) + "." + _digest(noted + "\0" + told)
                )
                order.append(("!" if name in twice else "") + key)
                if isinstance(node, ast.ClassDef):
                    walk(code, name + ".", key, _reads(node))
                else:
                    rest = "\0".join(_dump(statement) for statement in code)
                    bodies[name] = _digest(bodies.get(name, "") + rest)
                    if any(
                        isinstance(part, ast.Attribute) and part.attr in _LINE_ATTRS
                        for statement in code
                        for part in ast.walk(statement)
                    ):
                        liners.add(name)
                    # Where it is, and how it is laid out: a line of it can be read off a
                    # traceback.
                    places[name] = places.get(name, "") + f"@{first}:{_digest(text_of(first, end))}"
                if not prefix:
                    have.add(node.name)
                    ever.add(node.name)
                    if isinstance(node, ast.ClassDef):
                        classes.add(node.name)
                continue
            if not prefix and isinstance(node, (ast.Import, ast.ImportFrom)):
                base = ""
                if isinstance(node, ast.ImportFrom):
                    base = "." * node.level + (node.module or "")
                dot = "." if base.strip(".") else ""
                modules = [base + dot + alias.name for alias in node.names]
                if base:
                    modules.append(base)
                names = sorted({module.rpartition(".")[2] for module in modules})
                after = imported = f"import {ast.unparse(node)}"
                order.append(imported)
                shape[imported] = " ".join(names) + "|" + " ".join(sorted(modules))
                have.update(alias.asname or alias.name.partition(".")[0] for alias in node.names)
                ever.update(have)
                continue
            statement = _dump(node)
            chain("code", "\0".join([after, statement]))
            given = _constant(node)
            if (
                given is None
                and prefix
                and isinstance(node, ast.AnnAssign)
                and node.value is None
                and isinstance(node.target, ast.Name)
                and node.target.id[:2] != "__"
                and _inert(node.annotation)
            ):
                given = node.target.id  # a field with no value: `name: str` in a dataclass
            if isinstance(node, ast.AnnAssign) and eager and not annotated(node.annotation):
                given = None
            if given in reads:
                # Read as the class is made (`@on(EVENT)` on a method, another value made of
                # it): no value of its own, but part of what making the class does.
                given = None
            if given is not None and prefix:
                # A value the class gives a name: whoever holds the class can tell.
                chain(f"const {prefix}{given}", statement)
                order.append(("!" if prefix + given in twice else "") + f"const {prefix}{given}")
            elif given is not None:
                chain(f"const {given}", statement)
                order.append(("!" if given in twice else "") + f"const {given}")
            elif not prefix and (named := _binds(node)) is not None:
                chain(f"bound {named}", statement)  # (`_narrow`: as any statement that runs)
                order.append("=")
            elif not (
                isinstance(node, ast.Pass)
                or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
            ):  # a docstring, `...` and `pass` do nothing
                chain("stmts", prefix + "\0" + statement)  # whose it is: a class's, or not
                order.append("=")
            if not prefix:
                targets: list[ast.expr] = []
                if isinstance(node, ast.Assign):
                    targets = node.targets
                elif isinstance(node, ast.AnnAssign) and node.value is not None:
                    targets = [node.target]
                elif isinstance(node, ast.Delete):
                    have.difference_update(n.id for n in ast.walk(node) if isinstance(n, ast.Name))
                for target in targets:
                    have.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
                ever.update(have)

    walk(tree.body, "")
    if liners:
        places[_LINES] = " ".join(sorted(liners))
    shape["order"] = "\n".join(order)
    if unsure:
        shape["unsure"] = " ".join(unsure)
    if unbound & ever:
        shape["unbound"] = " ".join(sorted(unbound & ever))
    # What looking a name up in the module finds: every definition in it (a class found there
    # is found as it is).
    bodies[_NAMES] = _digest(
        "\n".join(f"{key}\0{value}" for key, value in shape.items() if key not in _WHOLE)
    )
    return bodies, shape, places, sorted(stems - {""})


def _loads(shape: Mapping[str, str], mine: Collection[str] = ()) -> set[str]:
    """The modules the imports of *shape* can load, Python's own top-level ones aside (taking
    ``import xml.dom.minidom`` away can cost another file its ``xml.dom``) unless the project
    has one of that name (*mine*)."""
    return {
        module
        for key, value in shape.items()
        if key.startswith("import ")
        for module in value.partition("|")[2].split()
        if "." in module or module not in sys.stdlib_module_names or module in mine
    }


def _acts(entry: str) -> bool:
    """Does *entry*, of a shape's ``order``, run something as the file is imported?"""
    return entry == "=" or entry.lstrip("!").startswith(_ACTS)


def _beyond(shape: Mapping[str, str]) -> bool:
    """Does importing a test file of *shape* do more than give it its names?"""
    return any(not key.startswith(_OWN) and key != "coding" for key in shape)


def _local(
    old: Mapping[str, str],
    new: Mapping[str, str],
    mine: Collection[str] = (),
    loaded: Collection[str] | None = None,
    elsewhere: Callable[[], Mapping[str, int]] | None = None,
) -> bool:
    """Do *old* and *new*, one test file's shapes, differ only in what is the file's own
    (:data:`_OWN`), with imports that load nothing less than before?  (A module they load
    that no run has loaded yet is seen after the run: :meth:`Record.update`; one loaded later
    in the run before: :meth:`Record._sooner`.)  *mine*: :func:`_loads`.  *loaded*: the
    modules the recorded run had; what an import took from one of them that is none itself
    was a name (``from models import fee, tax`` without ``fee``).  *elsewhere*: how many
    test files load each module, this one counted; what another still loads is not lost."""

    def rest(shape: Mapping[str, str]) -> dict[str, str]:
        return {key: value for key, value in shape.items() if not key.startswith(_OWN)}

    lost = _loads(old, mine) - _loads(new, mine)
    if loaded is not None:
        lost = {
            module
            for module in lost
            if module[:1] == "." or module in loaded or module.rpartition(".")[0] not in loaded
        }
    if lost and elsewhere is not None and rest(old) == rest(new):
        # (Asked for last: it goes through every test file.)
        counts = elsewhere()
        lost = {module for module in lost if module[:1] == "." or counts.get(module, 0) < 2}
    return rest(old) == rest(new) and not lost


def _above(path: str) -> set[str]:
    """Where the ``__init__.py`` of each package the file *path* can be in would be."""
    found = set[str]()
    folder = os.path.dirname(path)
    while folder not in found:
        found.add(folder)
        folder = os.path.dirname(folder)
    return {os.path.join(folder, "__init__.py") for folder in found}


def _bindings(shape: Mapping[str, str]) -> set[str]:
    """The names a file of *shape* binds at its top by a definition, a literal or an import."""
    found = set[str]()
    for key in shape:
        kind, _, name = key.partition(" ")
        if kind == "import":
            with contextlib.suppress(SyntaxError, IndexError):
                held = ast.parse(name).body[0]
                if isinstance(held, (ast.Import, ast.ImportFrom)):
                    found.update(a.asname or a.name.partition(".")[0] for a in held.names)
        elif name and "." not in name:
            found.add(name)
    return found.difference(shape.get("unbound", "").split())


def _from(node: ast.ImportFrom, home: str) -> bool:
    """Can the ``from ... import`` statement *node* be importing from the file *home*?  By the
    last part of the module's name, which is all a relative import or a re-export shows."""
    stem = os.path.splitext(os.path.basename(home))[0]
    if stem == "__init__":
        stem = os.path.basename(os.path.dirname(home))
    module = (node.module or "").rpartition(".")[2]
    return not module or os.path.normcase(module) == os.path.normcase(stem)


#: Where a name is mentioned, in place of a function: among a class's bases (then the class),
#: in an annotation.
_BASES: Final = "<bases> "
_NOTE: Final = "<note>"


def _folded(node: ast.BinOp) -> list[str]:
    """The strings the compiler makes of *node* where it is of constants only
    (``"fre" + "sh"``): they are in the code as if they were written there."""
    parts = (ast.Constant, ast.BinOp, ast.operator, ast.expr_context)
    if not all(isinstance(part, parts) for part in ast.walk(node)):
        return []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            code = compile(ast.Expression(node), "<folded>", "eval", dont_inherit=True)
    except Exception:  # noqa: BLE001 - whatever the compiler says of it
        return []
    return [text for text in code.co_consts if isinstance(text, str)]


def _mentions(tree: ast.Module) -> dict[str, set[tuple[str | None, bool]]]:
    """Where *tree* names each word it names: ``(where, as a bare name?)``.  Where: the
    function at module or class level it is in; ``None`` for what runs as the file is
    imported; :data:`_BASES` and the class, among the bases of one; :data:`_NOTE` in an
    annotation outside a function's body (and the function, for one of its header).  Not as a bare name: as an attribute, or anywhere in a
    string.  Docstrings, the strings of ``__all__`` and the name a constant is given do not
    count."""
    found: dict[str, set[tuple[str | None, bool]]] = {}
    # The names that are the runner's, which does not evaluate an annotation, and those that
    # say how a function is reached and nothing else.
    given_here = {
        *(n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and type(n.ctx) is not ast.Load),
        *(
            n.name
            for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        ),
    }
    quiet = set(_PLAINLY)
    for node in tree.body:
        if isinstance(node, ast.Import):
            quiet.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name in ("pytest", "rustest")
            )
        elif isinstance(node, ast.ImportFrom) and not node.level:
            if (node.module or "").partition(".")[0] in ("pytest", "rustest"):
                quiet.update(alias.asname or alias.name for alias in node.names)
    quiet -= given_here

    def unread(decorators: list[ast.expr]) -> bool:
        """Is a function under *decorators* handed to no one who may read its annotations as
        the file is imported?"""
        for root in decorators:
            while isinstance(root, (ast.Call, ast.Attribute)):
                root = root.func if isinstance(root, ast.Call) else root.value
            if not (isinstance(root, ast.Name) and root.id in quiet):
                return False
        return True

    def note(
        region: str | None, nodes: Iterable[ast.AST | None], given: ast.AST | None = None
    ) -> None:
        for part in nodes:
            for node in ast.walk(part) if part is not None else ():
                if isinstance(node, ast.Name):
                    if node is not given:
                        found.setdefault(node.id, set()).add((region, True))
                elif isinstance(node, ast.Attribute):
                    found.setdefault(node.attr, set()).add((region, False))
                elif isinstance(node, (ast.Global, ast.Nonlocal)):
                    for word in node.names:
                        found.setdefault(word, set()).add((region, True))
                elif isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
                    text = node.value
                    if isinstance(text, bytes):
                        text = text.decode("latin-1")
                    for word in set(_WORD.findall(text)):
                        found.setdefault(word, set()).add((region, False))
                elif isinstance(node, ast.BinOp):
                    for text in _folded(node):
                        for word in set(_WORD.findall(text)):
                            found.setdefault(word, set()).add((region, False))

    def documented(body: list[ast.stmt]) -> bool:
        first = body[0] if body else None
        return (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
            # (one read as a template is words like any: `render.__doc__.format(cfg=settings)`)
            and not _FIELD.search(first.value.value)
        )

    def walk(body: list[ast.stmt], prefix: str) -> None:
        for node in body[1:] if documented(body) else body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                held = node.args
                every = [*held.posonlyargs, *held.args, *held.kwonlyargs, held.vararg, held.kwarg]
                notes = [*(a.annotation for a in every if a is not None), node.returns]
                # Under a decorator, the decorator has them when the file is imported
                # (`inspect.signature`, `singledispatch`, a web framework's routes).
                lazily = unread(node.decorator_list)
                note(f"{_NOTE} {prefix}{node.name}" if lazily else _NOTE, notes)
                note(None, [*node.decorator_list, *held.defaults, *held.kw_defaults])
                note(None, getattr(node, "type_params", ()))
                inside = node.body[1:] if documented(node.body) else node.body
                note(prefix + node.name, inside)
            elif isinstance(node, ast.ClassDef):
                note(_BASES + prefix + node.name, node.bases)
                note(None, [*node.decorator_list, *node.keywords])
                note(None, getattr(node, "type_params", ()))
                walk(node.body, prefix + node.name + ".")
            else:
                targets: list[ast.expr] = []
                if isinstance(node, ast.Assign):
                    targets = node.targets
                elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                    targets = [node.target]
                if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
                    continue
                given = targets[0] if not prefix and _constant(node) is not None else None
                if isinstance(node, ast.AnnAssign):
                    note(_NOTE, [node.annotation])
                    note(None, [node.target, node.value], given)
                else:
                    note(None, [node], given)

    walk(tree.body, "")
    return found


class Record:
    """Per test file, the functions its tests called and their text when they last ran."""

    def __init__(self, rootdir: str, file: str | None = None, environment: object = None) -> None:
        """*file*: where it is kept between runs.  *environment*: what makes all of it worthless
        when it differs (Python, rustest, installed packages, config files)."""
        self._rootdir = rootdir
        self._file = file
        #: The configuration files (:func:`settings`): a name one of them gives is used.
        self.settings: list[str] = []
        self._environment = repr((_FORMAT, environment))
        #: Each file as it was last read: its stamp, its version (by its bytes), and whether
        #: the stamp was too fresh to stand for the bytes (:data:`_RACY`).
        self._parsed: dict[str, tuple[tuple[int, int], str, bool]] = {}
        #: The source of every version the record speaks of, compressed, and whether it names
        #: an attribute that says where code is (:data:`_LINE_ATTRS`).  Nothing is worked out
        #: from one until something in its file changed: a run that records pays for no
        #: parsing (:meth:`_at`).
        self._sources: dict[str, tuple[bool, bytes]] = {}
        self._memo: dict[str, Parsed | None] = {}
        self._texts: dict[str, bytes] = {}
        #: What each file the tests read was at the last :meth:`select` (:func:`_stats`).
        self._read: dict[str, os.stat_result | None] = {}
        self._clear()
        self._unusable = "there is no record of a complete run yet"
        if file is None:
            return
        try:
            saved = marshal.loads(Path(file).read_bytes())
            if saved[0] == self._environment:
                _, entries, tests, shared, self._shapes, self._parsed, self._files = saved[:7]
                self._searched = dict(saved[7])
                self._lazy = set(saved[8])
                self._failed, self._always = set(saved[9]), set(saved[10])
                self._plain = {(path, name) for path, name in saved[11]}
                self._modules, self._loaded = dict(saved[12]), set(saved[13])
                self._count = dict(saved[14])
                self._sources, self._memo = dict(saved[15]), dict(saved[16])
                self._entries = {entry: number for number, entry in enumerate(entries)}
                self._tests = {test: set(numbers) for test, numbers in tests.items()}
                self._shared = set(shared)
                self.complete = True
            else:
                if saved[0].startswith(f"({_FORMAT}, ") and type(saved[5]) is dict:
                    # a file as it was read and parsed is what it was
                    self._parsed, self._sources, self._memo = saved[5], saved[15], saved[16]
                self._unusable = (
                    "a module was added or removed, or the configuration, the installed packages,"
                    + " Python or rustest changed"
                )
        except (OSError, ValueError, EOFError, TypeError, IndexError):
            self._clear()  # none yet, or cut short: everything runs

    def _clear(self) -> None:
        #: Did a run of everything fill it?  Until one does, a test file missing here may just
        #: not have run, so nothing can be skipped.
        self.complete = False
        self._entries: dict[_Entry, int] = {}
        #: Per test file (rootdir-relative): what its tests called.
        self._tests: dict[str, set[int]] = {}
        self._shared: set[int] = set()
        #: What each recorded file did when imported (:func:`parse`): the version it was, or
        #: the shape itself where that is not a version's (edited as the tests ran, or taken
        #: on by the tests that could see the change, :meth:`_narrow`).
        self._shapes: dict[str, dict[str, str] | str] = {}
        #: Test files that run whatever changed: one of their tests ran and nothing was
        #: recorded for the file.
        self._always: set[str] = set()
        #: Every test file there was (rootdir-relative), imported or not, and its stamp.
        self._files: dict[str, tuple[int, int]] = {}
        #: The directories an import looked in, each with its :func:`_importable`.
        self._searched: dict[str, str] = {}
        #: The modules first imported after collection, by a test or a wide fixture.
        self._lazy: set[str] = set()
        #: The tests that failed when they last ran: their files run until they pass.
        self._failed: set[str] = set()
        #: How many tests each test file had when it last ran.
        self._count: dict[str, int] = {}
        #: The classes (file, qualified name) whose making ran nobody's code, as a run saw.
        self._plain: set[tuple[str, str]] = set()
        #: The project's modules a run left imported whole, each with its file ("" when two
        #: files went by the name); and every other module a run left imported.
        self._modules: dict[str, str] = {}
        self._loaded: set[str] = set()
        #: Worked out from the above, until the record changes: :meth:`_reaching`,
        #: :meth:`_package`, :meth:`_edges`, :meth:`_seen`.
        self._reach: dict[str, set[str]] = {}
        self._names: dict[str, list[str]] = {}
        self._edge: dict[str, list[_Asked]] = {}
        self._took: set[tuple[str, str]] = set()
        #: The files whose names changed and nothing else, for the last :meth:`select`: each
        #: with its shape now, which is the files' once the tests that see those names ran.
        self._narrowed: dict[str, dict[str, str]] = {}
        #: How many test files load each module (:meth:`_elsewhere`), per selection.
        self._counts: dict[str, int] | None = None

    def __len__(self) -> int:
        """How many tests it knows."""
        return sum(self._count.values())

    def _path(self, name: str) -> str:
        return os.path.normcase(os.path.abspath(os.path.join(self._rootdir, name)))

    def _see(
        self, path: str, ran: tuple[int, int] | None = None
    ) -> tuple[tuple[int, int], str, bool] | None:
        """The file *path* as it is on disk (:attr:`_parsed`), or ``None`` when it cannot be
        read.  Not parsed: by its stamp when that has not moved, else by its bytes.
        *ran*: the stamp a worker loaded it with; where that is the one held, the worker ran
        what is known and nothing is looked at (an edit since is the next selection's)."""
        held = self._parsed.get(path)
        if held is not None and held[0] == ran and not held[2]:
            return held
        now = stamp(path)
        if held is None or held[0] != now or held[2]:
            try:
                data = Path(path).read_bytes()
            except OSError:
                return None
            version = blake2b(data, digest_size=8).hexdigest()
            if held is not None and (held[0] != now or held[1] != version):
                _uncache(path)
            if version not in self._sources:
                lines = any(word in data for word in _LINE_WORDS)
                self._sources[version] = (lines, zlib.compress(data, 1))
            import time

            held = self._parsed[path] = (now, version, time.time_ns() - now[0] < _RACY)
        return held

    def _at(self, version: str) -> Parsed | None:
        """The file of *version*, parsed; ``None`` when it cannot be (or is no version)."""
        if version not in self._memo:
            found = None
            if version in self._sources:
                with contextlib.suppress(SyntaxError, ValueError, RecursionError, zlib.error):
                    found = parse(zlib.decompress(self._sources[version][1]))
            self._memo[version] = found
        return self._memo[version]

    def _now(self, path: str) -> Parsed | None:
        """*path* as it is on disk, or ``None`` when it cannot be read or parsed."""
        held = self._see(path)
        return None if held is None else self._at(held[1])

    def _shape(self, path: str) -> dict[str, str]:
        """What the file *path* did when imported, as recorded; empty for one not recorded."""
        held = self._shapes.get(path)
        if isinstance(held, str):
            parsed = self._at(held)
            return {_UNKNOWN: ""} if parsed is None else parsed[1]
        return held or {}

    def _imports(self, version: str, stem: str) -> bool:
        """Does the file of *version* import something whose last part is *stem*, by any
        spelling and anywhere in it?  Parsed only where the word is in its text."""
        if stem.isascii() and version in self._sources:
            if version not in self._texts:
                with contextlib.suppress(zlib.error):
                    self._texts[version] = zlib.decompress(self._sources[version][1]).lower()
            if stem.lower().encode() not in self._texts.get(version, stem.lower().encode()):
                return False
        parsed = self._at(version)
        return parsed is not None and stem in map(os.path.normcase, parsed[3])

    def update(
        self,
        directory: str,
        statuses: Mapping[str, str],
        whole: Collection[str] | None,
        files: Iterable[str] | None = None,
        began: int = 0,
    ) -> str | None:
        """Take in a run: what its workers wrote into *directory*, and each test's status.
        *whole*: the test files (rootdir-relative) it ran, ``None`` for everything.
        *files*: every test file there is, when that is known.  *began*: when the run did
        (``time.time_ns()``).

        Answers why a run of only some test files was not enough, when it was not: it did
        something the files it left out would have seen.  :class:`Unrecorded` when a worker's
        part is missing: half a run is a record of nothing, and the record stays as it was."""
        try:
            names = sorted(os.listdir(directory))  # not `glob`: 5 ms to import
            for name in names:
                if name.endswith(".failed"):
                    said = Path(directory, name).read_text(encoding="utf-8")
                    raise Unrecorded(said.strip().rpartition("\n")[2])
            # Each on a thread of its own: where a virus scanner looks at a new file as it is
            # first opened (15 ms a file), they are looked at together.
            import threading

            held: dict[str, bytes] = {}

            def take(name: str) -> None:
                with contextlib.suppress(OSError):
                    held[name] = Path(directory, name).read_bytes()

            threads = [
                threading.Thread(target=take, args=(n,)) for n in names if n.endswith(".bin")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            if len(held) != len(threads):
                raise Unrecorded("a worker's part of the record could not be read")
            parts = [marshal.loads(held[name]) for name in sorted(held)]
        except (OSError, ValueError, EOFError, TypeError) as exc:
            raise Unrecorded(str(exc)) from exc
        if files is not None:
            files = list(files)
            seen = {os.path.normcase(name) for name in files}
            for test in statuses:
                file = test.partition("::")[0]
                if file.endswith(".py") and os.path.normcase(file) not in seen:
                    raise Unrecorded(f"{file} holds tests, where --affected does not look")
        files = list(files or ())
        present = {self._path(name) for name in files}
        lazy = {path for part in parts for path in part[6]}
        searched = {directory for part in parts for directory in part[5]}
        loaded = {path: seen for part in parts for path, seen in part[3].items()}
        ran = {path: self._see(path, seen) for path, seen in loaded.items()}
        gone = {path for path, held_now in ran.items() if held_now is None and not _is(path)}
        wrote = {path for part in parts for path in part[4]}
        top = self._path("") + os.sep
        began = began or 1 << 62
        # A file the selection looked at just before the run is what it was then, unless the
        # run wrote it; one edited since reads differently to the next selection.
        want = {
            path for part in parts for path, name, how in part[0] if name == _OPENED and not how
        }
        before = {path: self._read[path] for path in want & self._read.keys() - wrote}
        read = {
            path: found
            for path, found in before.items()
            if found is None or found.st_mtime_ns < began - _RACY
        }
        read.update(_stats(want - read.keys()))
        # Looked at again, and as it was before the run: nobody wrote it meanwhile.
        quiet = {
            path
            for path, was in before.items()
            if was is not None
            and (now := read[path]) is not None
            and (was.st_mtime_ns, was.st_size) == (now.st_mtime_ns, now.st_size)
        }
        if whole is None:
            self._clear()
            self.complete = True
            self._files = {name: stamp(self._path(name)) for name in files}
        else:
            tests = {self._path(name) for name in [*self._files, *whole]}
            for part in parts:
                for path in part[3].keys() - gone - self._shapes.keys() - tests:
                    return f"{os.path.basename(path)} ran, which no run of everything had loaded"
            self._failed = {t for t in self._failed if t.partition("::")[0] not in whole}
            for name in whole:
                _ = self._tests.pop(name, None)
                _ = self._count.pop(name, None)
                self._always.discard(name)
                _ = self._shapes.pop(self._path(name), None)  # taken anew below
                self._files[name] = stamp(self._path(name))
            for path, shape in self._narrowed.items():
                now = self._now(path)
                if now is not None and now[1] == shape:
                    self._shapes[path] = self._parsed[path][1]
        self._narrowed = {}
        self._reach, self._names, self._edge, self._took = {}, {}, {}, set()
        self._plain |= {(path, name) for part in parts for path, name in part[7]}
        for part in parts:
            for name, path in part[8].items():
                if self._modules.setdefault(name, path) != path:
                    self._modules[name] = ""
            self._loaded.update(part[9])
        self._lazy |= lazy
        for folder in searched - self._searched.keys():
            self._searched[folder] = _importable(folder, present)
        edited = {
            path
            for part in parts
            for path, seen in part[3].items()
            if path not in gone and ((held_now := ran[path]) is None or held_now[0] != seen)
        }
        recorded: set[str] = set()
        for part in parts:
            names, units, shared, stamps = part[:4]
            for path in stamps.keys() - gone:  # gone: a module a test wrote, and removed
                if path in edited:
                    self._shapes[path] = {_UNKNOWN: ""}
                else:
                    _ = self._shapes.setdefault(path, self._parsed[path][1])
            numbers: list[int] = []
            for path, qualname, opened in names:
                name = qualname.partition(".<locals>")[0]
                if name == _OPENED:
                    # What the run itself wrote is what the next run starts from.
                    body = _fact(
                        path,
                        opened,
                        read.get(path),
                        path in wrote,
                        began,
                        (path + os.sep).startswith(top),
                        path in quiet,
                    )
                elif path in gone:
                    body = ""
                elif path[:1] == "<" or path in edited:
                    body = _UNKNOWN
                else:  # the version of the file it ran: compared when that changes
                    body = self._parsed[path][1]
                numbers.append(self._entries.setdefault((path, name, body), len(self._entries)))
            self._shared |= {numbers[n] for n in shared}
            for unit, called in units.items():
                # Its tests may have run on more than one worker.
                self._tests.setdefault(unit, set()).update(numbers[n] for n in called)
                recorded.add(unit)
        for test, status in statuses.items():
            file = test.partition("::")[0]
            self._count[file] = self._count.get(file, 0) + 1
            if status in ("failed", "error"):
                self._failed.add(test)
            if file not in recorded and status != "skipped":
                self._always.add(file)
        return None

    def ordered(self, whole: Collection[str], ids: Collection[str]) -> list[str]:
        """The test files *whole* and *ids*, in the order a run of everything takes them:
        as the walk meets them (a directory's entries by name)."""
        return sorted({*whole, *ids}, key=lambda f: f.split("/"))

    def failing(self, statuses: Mapping[str, str]) -> None:
        """A run cut short showed these failing: their files run until they pass."""
        self._failed |= {t for t, status in statuses.items() if status in ("failed", "error")}

    def save(self) -> str | None:
        """Keep it for the next run; answers why it could not, which costs that run its speed."""
        if self._file is None or not self.complete:
            return None
        used = sorted(set().union(self._shared, *self._tests.values()))
        entries = list(self._entries)
        number = {old: new for new, old in enumerate(used)}
        parsed = {path: held for path, held in self._parsed.items() if path in self._shapes}
        versions = {held[1] for held in parsed.values()}
        versions.update(entries[n][2] for n in used)
        versions.update(shape for shape in self._shapes.values() if isinstance(shape, str))
        data = marshal.dumps(
            (
                self._environment,
                [entries[n] for n in used],
                {test: [number[n] for n in called] for test, called in self._tests.items()},
                [number[n] for n in self._shared],
                self._shapes,
                parsed,
                self._files,
                self._searched,
                list(self._lazy),
                list(self._failed),
                list(self._always),
                sorted(self._plain),
                self._modules,
                sorted(self._loaded),
                self._count,
                {v: held for v, held in self._sources.items() if v in versions},
                {v: held for v, held in self._memo.items() if v in versions and held is not None},
            )
        )
        scratch = f"{self._file}.{os.getpid()}"
        try:
            os.makedirs(os.path.dirname(self._file), exist_ok=True)
            _ = Path(scratch).write_bytes(data)
            os.replace(scratch, self._file)
        except OSError as exc:
            with contextlib.suppress(OSError):
                os.unlink(scratch)
            return str(exc)
        return None

    def _stale(self, paths: Collection[str]) -> set[int]:
        """The entries in *paths* whose function reads differently now, and every opened file
        that is not what it was."""
        stale: set[int] = set()
        read = self._read = _stats({path for path, name, _ in self._entries if name == _OPENED})
        files = {
            path: self._see(path) for path in {entry[0] for entry in self._entries} if path in paths
        }
        for (path, name, body), number in self._entries.items():
            if name == _OPENED:
                same = _same(path, body, read[path])
            elif path not in paths or body == "":
                continue
            else:
                seen = files[path]
                if seen is not None and seen[1] == body:
                    continue  # the file is as the tests ran it
                then = self._at(body)
                held = _NAMES if name == _LISTED else name
                was = None if then is None else then[0].get(held, "")
                if was == "":
                    continue  # a class body, a lambda: part of the shape
                now = None if seen is None else self._at(seen[1])
                same = was is not None and now is not None and now[0].get(held) == was
            if not same:
                stale.add(number)
        return stale

    def calling(self, changed: Iterable[str]) -> list[str]:
        """``--watch``'s guess: the test files that called a function edited in *changed*.
        Empty when none is known, or when they are most of the suite: no point in running
        them first."""
        stale = self._stale({os.path.normcase(os.path.abspath(path)) for path in changed})
        found = [test for test, called in self._tests.items() if not stale.isdisjoint(called)]
        # ponytail: half by count; by recorded seconds if one slow file ever dominates
        return found if len(found) * 2 <= len(self._tests) else []

    def _imported(self, path: str, name: str) -> bool:
        """Does another recorded file import the test file *path* (*name*), by any spelling
        and anywhere in it, or a test of another file call into it?"""
        stem = os.path.normcase(os.path.splitext(os.path.basename(path))[0])
        if any(
            self._imports(held[1], stem)
            for other, held in self._parsed.items()
            if other != path and other in self._shapes
        ):
            return True
        inside = {number for entry, number in self._entries.items() if entry[0] == path}
        return any(
            not inside.isdisjoint(called)
            for test, called in self._tests.items()
            if test.partition("::")[0] != name
        )

    def _sooner(self, old: Mapping[str, str], new: Mapping[str, str]) -> str | None:
        """A module the imports of *new*, a test file's shape, load and those of *old* did not,
        which the recorded tests first imported after collection: what it does when imported,
        it would now do before every test."""
        for module in sorted(_loads(new, self._modules) - _loads(old, self._modules)):
            tail = os.path.normcase(module.strip(".").replace(".", os.sep))
            ends = (f"{os.sep}{tail}.py", f"{os.sep}{tail}{os.sep}__init__.py")
            if tail and any(path.endswith(ends) for path in self._lazy):
                return module
        return None

    def _users(self, path: str, name: str) -> set[str] | None:
        """The test files that import the test file *path* (*name*), or one that does, by any
        spelling: they see what it defines.  ``None`` when something else uses it: a file that
        is not a test file, or a test of a file that does not import it and ran its code."""
        mine = {self._path(file): file for file in self._files}
        users: set[str] = set()
        todo = [path]
        while todo:
            used = todo.pop()
            stem = os.path.normcase(os.path.splitext(os.path.basename(used))[0])
            for other, held in self._parsed.items():
                if other == used or other not in self._shapes:
                    continue
                if self._imports(held[1], stem):
                    user = mine.get(other)
                    if user is None:
                        return None
                    if user != name and user not in users:
                        users.add(user)
                        todo.append(other)
        # Not by having looked names up in it (a tool that goes through every module): that
        # test holds the file's names, and runs when they change.
        inside = {
            number
            for entry, number in self._entries.items()
            if entry[0] == path and not entry[1].startswith(_NAMES)
        }
        seen = users | {name}
        for test, called in self._tests.items():
            if test.partition("::")[0] not in seen and not inside.isdisjoint(called):
                return None
        return users

    def _reaching(self, goal: str) -> set[str]:
        """The recorded files that can come to import the file *goal* while they are being
        imported themselves: when it runs, they may be half imported, with half their names.
        By every part of every name a file imports or hands to a call, anywhere in it.  Not
        by a package the file is in itself, by the name a run imported it under: that one is
        imported before it, whoever asks."""
        if goal in self._reach:
            return self._reach[goal]
        stems: dict[str, list[str]] = {}
        for file in self._shapes:
            base = os.path.splitext(os.path.basename(file))[0]
            if base == "__init__":
                base = os.path.basename(os.path.dirname(file))
            stems.setdefault(os.path.normcase(base), []).append(file)
        users: dict[str, set[str]] = {}
        found: set[str] = set()
        for file in self._shapes:
            now = self._now(file)
            if now is None:
                found.add(file)
                continue
            parts = [part for part in (self._package(file) or "").split(".") if part]
            above = {self._modules.get(".".join(parts[: n + 1])) for n in range(len(parts))}
            for stem in now[3]:
                for target in stems.get(os.path.normcase(stem), ()):
                    if target not in above:
                        users.setdefault(target, set()).add(file)
        todo = [goal]
        while todo:
            for user in users.get(todo.pop(), ()):
                if user not in found and user != goal:
                    found.add(user)
                    todo.append(user)
        self._reach[goal] = found
        return found

    def _package(self, path: str) -> str | None:
        """The package the file *path* is in, by the name a run imported it under ("" for
        none); ``None`` when no run did, or under more than one."""
        if not self._names:
            for name, file in self._modules.items():
                self._names.setdefault(file, []).append(name)
        names = self._names.get(path, ())
        if len(names) != 1:
            return None
        if os.path.basename(path) == "__init__.py":
            return names[0]
        return names[0].rpartition(".")[0]

    def _asked(self, path: str, shape: Mapping[str, str]) -> list[_Asked] | None:
        """The imports at the top of the file *path* of *shape*, in order: each with the
        modules it names, by their whole names and parents first, and what it binds:
        ``(name, module, what of the module)``.  ``None`` when that cannot be told: one is
        relative and the file has no one package (:meth:`_package`); one is lazy; one names a
        module that more than one file was, or that is the project's by no file seen."""
        if "lazily" in shape:
            return None
        package = self._package(path)
        found: list[_Asked] = []
        for entry in shape.get("order", "").split("\n"):
            if not entry.startswith("import "):
                continue
            try:
                node = ast.parse(entry[7:]).body[0]
            except (SyntaxError, IndexError):
                return None
            modules: list[str] = []
            binds: list[tuple[str, str, str]] = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    parts = alias.name.split(".")
                    modules += [".".join(parts[: n + 1]) for n in range(len(parts))]
                    if alias.asname is not None:
                        binds.append((alias.asname, alias.name, ""))
                    else:
                        binds.append((parts[0], parts[0], ""))
            elif isinstance(node, ast.ImportFrom):
                parts = (node.module or "").split(".") if node.module is not None else []
                if node.level:
                    base = [part for part in (package or "").split(".") if part]
                    if node.level > len(base):
                        return None
                    parts = [*base[: len(base) - node.level + 1], *parts]
                module = ".".join(parts)
                modules += [".".join(parts[: n + 1]) for n in range(len(parts))]
                binds += [(alias.asname or alias.name, module, alias.name) for alias in node.names]
            else:
                return None
            if any(self._modules.get(module) == "" for module in modules):
                return None
            found.append((entry, modules, binds))
        return found

    def _edges(self, file: str) -> list[_Asked]:
        """:meth:`_asked` of a recorded file, as it was."""
        if file not in self._edge:
            self._edge[file] = self._asked(file, self._shape(file)) or []
        return self._edge[file]

    def _gives(self, module: str, name: str) -> bool:
        """Does the project's *module* bind *name* at its top itself, other than by importing
        its own module of that name?  Then ``from module import name`` is that, and loads
        nothing."""
        file = self._modules.get(module)
        if file is None:
            return False  # a package of folders alone: nothing but its modules
        if file not in self._shapes:
            return True
        shape = self._shape(file)
        for key in shape:
            kind, _, held = key.partition(" ")
            if held == name and kind != "import" and key not in _WHOLE:
                return True
        inner = f"{module}.{name}"
        return any(
            bound == name and not (source == module and what == name) and source != inner
            for _, _, binds in self._edges(file)
            for bound, source, what in binds
        )

    def _loads_of(self, asked: _Asked) -> list[str]:
        """The modules the import *asked* has started once it is through, in order: those it
        names, then a module of the project it takes from its package."""
        _, modules, binds = asked
        found = list(modules)
        for _, module, name in binds:
            inner = f"{module}.{name}"
            if name and inner in self._modules and not self._gives(module, name):
                found.append(inner)
        return found

    def _start(self, module: str, reaching: Collection[str], started: set[str]) -> None:
        """Take *module* as started, and with it every module that then is: those the imports
        at the top of a file name, where the file is whole by then (not one of *reaching*,
        which may be half imported, with imports yet to run)."""
        todo = [module]
        while todo:
            name = todo.pop()
            if name in started:
                continue
            started.add(name)
            file = self._modules.get(name, "")
            if file in reaching or file not in self._shapes:
                continue
            for held in self._edges(file):
                todo.extend(self._loads_of(held))

    def _before(self, path: str) -> list[str]:
        """The conftests above the test file *path*: imported before it, in every worker."""
        folders = {os.path.dirname(init) for init in _above(path)}
        return [
            name
            for name, file in self._modules.items()
            if os.path.basename(file) == "conftest.py" and os.path.dirname(file) in folders
        ]

    def _begun(self, path: str, seed: Iterable[str]) -> set[str]:
        """The modules started before the file *path* is: those of *seed* with what they
        start (:meth:`_start`), and the packages it is in or is (which may be half imported)."""
        started: set[str] = set()
        reaching = self._reaching(path)
        for module in seed:
            self._start(module, reaching, started)
        parts = [part for part in (self._package(path) or "").split(".") if part]
        started.update(".".join(parts[: n + 1]) for n in range(len(parts)))
        return started

    def _order(self, path: str, shape: Mapping[str, str], seed: Iterable[str]) -> list[str] | None:
        """The modules of the project that importing the file *path* of *shape* is first to
        start, in order, when those of *seed* are imported before it."""
        asked = self._asked(path, shape)
        if asked is None:
            return None
        reaching = self._reaching(path)
        started = self._begun(path, seed)
        found: list[str] = []
        for held in asked:
            for module in self._loads_of(held):
                if module in self._modules and module not in started:
                    found.append(module)
                self._start(module, reaching, started)
        return found

    @staticmethod
    def _placed(
        shape: Mapping[str, str], asked: Sequence[_Asked], moved: Collection[str] | None
    ) -> Iterator[tuple[int, _Asked, bool]]:
        """Each import at the top of a file, with where it is: after how many of the other
        things the file does when imported, and whether it is one of *moved* (the keys that
        are new, or gone).  Without *moved* (a test file, whose tests may be in any order):
        after how many things that run something (:func:`_acts`), and every import as
        moved."""
        slot = 0
        imports = iter(asked)
        for entry in shape.get("order", "").split("\n"):
            if entry.startswith("import "):
                fresh = moved is None or entry in moved
                yield slot, next(imports), fresh
                if not fresh:
                    slot += 1
            elif moved is None:
                slot += _acts(entry)
            elif entry and entry.lstrip("!") not in moved:
                slot += 1

    def _elsewhere(self, present: Collection[str]) -> Mapping[str, int]:
        """How many of the test files *present* load each module, as the record has them."""
        if self._counts is None:
            counts: dict[str, int] = {}
            for name in present:
                path = self._path(name)
                for module in (
                    _loads(self._shape(path), self._modules) if path in self._shapes else ()
                ):
                    counts[module] = counts.get(module, 0) + 1
            self._counts = counts
        return self._counts

    def _early(
        self,
        path: str,
        was: Mapping[str, str],
        now: Mapping[str, str],
        moved: Collection[str] | None,
        seed: Iterable[str] = (),
    ) -> str | None:
        """A module of the project that the imports at the top of the file *path* start now
        where they did not, or in another order: what it does when imported, it now does
        before something it used to follow.  An import of a module that is started by then
        does nothing but give a name.  *moved*, *seed*: :meth:`_placed`, :meth:`_order`."""

        def doing(shape: Mapping[str, str]) -> list[str]:
            entries = shape.get("order", "").split("\n")
            return [entry for entry in entries if _acts(entry) or entry[:7] == "import "]

        if doing(was) == doing(now):
            return None
        old, new = self._asked(path, was), self._asked(path, now)
        if old is None or new is None:
            return "a module that cannot be told"
        there: dict[int, set[str]] = {}
        for slot, held, fresh in self._placed(was, old, moved):
            if fresh:
                there.setdefault(slot, set()).update(self._loads_of(held))
        seed = list(seed)
        reaching = self._reaching(path)
        started = self._begun(path, seed)
        for slot, held, fresh in self._placed(now, new, moved):
            for module in self._loads_of(held):
                if (
                    fresh
                    and module in self._modules
                    and module not in started
                    and module not in there.get(slot, ())
                ):
                    return module
                self._start(module, reaching, started)
        before, after = self._order(path, was, seed), self._order(path, now, seed)
        if before != after:
            return next((m for m in after or () if m not in (before or ())), "a module it had")
        return None

    def _seen(self) -> set[tuple[str, str]]:
        """What the files a run imported whole take from a module by name at their top, as
        they were: ``(module, name)``.  It worked there."""
        if not self._took:
            for file in set(self._modules.values()):
                for _, _, binds in self._edges(file) if file in self._shapes else ():
                    self._took.update((module, name) for _, module, name in binds if name)
        return self._took

    def _outside(self, module: str, name: str) -> bool:
        """Is taking *name* from *module* (with no name: importing it), which is not the
        project's, sure to work?  When a run left it imported, and a file imported whole
        takes that name; or when it is Python's own and this process, the workers' Python,
        can import it."""
        parts = module.split(".")
        if all(".".join(parts[: n + 1]) in self._loaded for n in range(len(parts))) and (
            not name or (module, name) in self._seen() or f"{module}.{name}" in self._loaded
        ):
            return True
        top = parts[0]
        if top not in sys.stdlib_module_names or top in _LOUD or top in self._modules:
            return False
        for folder in self._searched:  # what the project has by that name is found first
            if _is(os.path.join(folder, top + ".py")) or _is(
                os.path.join(folder, top, "__init__.py")
            ):
                return False
        try:
            with warnings.catch_warnings(record=True) as warned:
                warnings.simplefilter("always")
                held = importlib.import_module(module)
                if name and not hasattr(held, name):
                    _ = importlib.import_module(f"{module}.{name}")
        except Exception:  # noqa: BLE001 - whatever importing it raises here, it raises there
            return False
        return not warned

    def _bring(
        self, path: str, was: Mapping[str, str], now: Mapping[str, str], moved: Collection[str]
    ) -> list[tuple[str, str, str]] | str:
        """What the imports at the top of the file *path* bind that they did not: ``(name,
        module, what of it)``.  Or why they are not sure to do what they did and no more:

        - an import that is gone gave a name, or loaded a module, that no import in its
          place does;
        - a module of the project is started where it was not (:meth:`_early`);
        - a new name is not sure to be found: in a module of the project that does not bind
          it at its top, or that can be half imported by then (:meth:`_reaching`); in any
          other, :meth:`_outside`.

        ponytail: a module the project has and no run imported is never sure; by finding it
        as the import system would, if that turns out to be common."""
        old, new = self._asked(path, was), self._asked(path, now)
        if old is None or new is None:
            return "an import of a module that cannot be told"
        gone: dict[int, list[_Asked]] = {}
        for slot, held, fresh in self._placed(was, old, moved):
            if fresh:
                gone.setdefault(slot, []).append(held)
        coming: dict[int, list[_Asked]] = {}
        for slot, held, fresh in self._placed(now, new, moved):
            if fresh:
                coming.setdefault(slot, []).append(held)
        for slot, lost in gone.items():
            kept = {bind for _, _, binds in coming.get(slot, ()) for bind in binds}
            loads = {m for held in coming.get(slot, ()) for m in self._loads_of(held)}
            for held in lost:
                if not (set(held[2]) <= kept and set(self._loads_of(held)) <= loads):
                    return f"`{held[0][7:]}`, which is gone"
        if (module := self._early(path, was, now, moved)) is not None:
            return f"an import of {module}, which nothing imported there"
        tops = {name.partition(".")[0] for name in self._modules}
        reaching = self._reaching(path)
        brought: list[tuple[str, str, str]] = []
        for slot, more in coming.items():
            had = {bind for _, _, binds in gone.get(slot, ()) for bind in binds}
            for key, modules, binds in more:
                statement = f"`{key[7:]}`"
                for module in modules:  # each is imported, whatever name the statement gives
                    if module not in self._modules and (
                        module.partition(".")[0] in tops or not self._outside(module, "")
                    ):
                        return f"{statement}, which is not sure to work"
                for bind in binds:
                    if bind in had:
                        continue
                    _, module, name = bind
                    brought.append(bind)
                    if module == "__future__":
                        return f"{statement}, which says how the file is compiled"
                    if name == "*":
                        return f"{statement}, which brings every name"
                    if module in self._modules:
                        file = self._modules[module]
                        inner = f"{module}.{name}"
                        if not name or (inner in self._modules and not self._gives(module, name)):
                            continue  # a module that is started by then (`_early`)
                        held_now = self._now(file)
                        if held_now is None or name not in _bindings(held_now[1]):
                            return f"{statement}: {module} does not define {name} at its top"
                        if file in reaching:
                            return f"{statement}: {module} may be half imported by then"
                    elif module.partition(".")[0] in tops or not self._outside(module, name):
                        return f"{statement}, which is not sure to work"
        return brought

    def _narrow(
        self, path: str, was: Mapping[str, str], now: Mapping[str, str]
    ) -> dict[str, str] | str:
        """The names the file *path* gives differently now, when that is all that differs in
        what importing it does: each ``new``, ``gone``, ``changed`` (another header, another
        value), ``described`` (another docstring) or ``used`` (a class whose methods, or the
        values it gives names, are not what they were: whoever holds one of it can tell).  A method by its qualified name; a
        new import also as its key.  Else what it is that could not be told so.

        A name is seen by the code that names it and by whoever looks names up as it runs
        (:meth:`_named`, :data:`_NAMES`), so only the tests that do can tell.  Not narrowed,
        because Python or a library finds them without either: a module's ``__dunder__``; a
        method that says how names are found (:data:`_FINDERS`); a method of a class whose
        making runs code (a base's hook, a metaclass, a decorator); a class's bases; a
        conftest; a module with a ``__getattr__``.  Nor what may stop the file importing: a
        header not sure to be evaluated (``unsure``), an import not sure to work
        (:meth:`_works`)."""
        if os.path.basename(path) == "conftest.py":
            return "a conftest is every test's"
        if _UNKNOWN in was:
            return "it was edited while the tests ran"
        keys = {key for key in was.keys() | now.keys() if was.get(key) != now.get(key)}
        keys -= {"code", "order", "unsure"}
        if not keys:
            return "what it runs when imported"
        if "lazily" in was or "lazily" in now:
            # ponytail: any use of a name can be what loads its module; by following the
            # names lazy imports give, if such files come to be edited often.
            return "its lazy imports"

        def told(key: str) -> bool:
            """Is the docstring all that differs under *key*, of a class?"""
            kind, _, name = key.partition(" ")
            return (
                (kind in ("class", "type") or (kind == "marked" and f"fields {name}" in now))
                and key in was
                and key in now
                and was[key].partition(".")[0] == now[key].partition(".")[0]
            )

        for key in sorted(keys):
            kind, _, name = key.partition(" ")
            if key == "stmts" or kind == "bound":
                return "what it runs when imported"
            if key == "coding":
                return "its encoding"
            if kind == "fields":
                return (
                    f"{name}, a class Python looks through as it is made (a dataclass, a named"
                    + " tuple, one with __slots__): its fields, or its __dunder__ methods"
                )
            if told(key):
                continue
            if key == "warns":
                return "what Python warns of when compiling it"
            if key == "unbound":
                return "a name it deletes"
            if kind in ("marked", "decorated"):
                return f"{name}, under a decorator"
            if kind == "evaluated":
                return f"{name}, whose header calls something"
            if kind == "type":
                return f"{name}, a class with bases whose making can run code"
        if any(key.endswith(" __getattr__") for key in (*was, *now)):
            return "the module has a __getattr__"
        unsure = set(now.get("unsure", "").split()) - set(was.get("unsure", "").split())
        unsure = {held.partition(":")[0] for held in unsure}  # with something else to evaluate
        loaded = self._loaded | self._modules.keys()
        brought = set[str]()
        moved = {key for key in keys if key not in was or key not in now}

        def rest(shape: Mapping[str, str]) -> list[str]:
            return [entry for entry in shape.get("order", "").split("\n") if entry not in moved]

        if rest(was) != rest(now):
            return "the order of what it defines, or a name it defines twice"

        def plainly(owner: str) -> bool:
            """Is every class *owner* is, and is in, made by nobody's code, then and now?
            By its bases being Python's own, or by what the run saw of it (under a decorator
            of Python's own, `dataclass`, too: that is ``marked``)."""
            while owner:
                kinds = (f"class {owner}", f"type {owner}", f"marked {owner}")
                held = next((was[key].partition(".")[0] for key in kinds if key in was), None)
                if held is None or held != next(
                    (now[key].partition(".")[0] for key in kinds if key in now), None
                ):
                    return False  # another header (the docstring aside)
                if (path, owner) not in self._plain:
                    # (Also where its header says it is: a value in it can be handed the
                    # class as that is made, `email = Field()` with a `__set_name__`.)
                    return False
                owner = owner.rpartition(".")[0]
            return True

        names: dict[str, str] = {}
        if any(key.startswith("import ") for key in keys):
            coming = self._bring(path, was, now, moved)
            if isinstance(coming, str):
                return coming
            for given, module, what in coming:
                whole = (f"{module}.{what}" if what else module).split(".")
                brought.add(given)
                # What it loads can now be found on the package it is in, by anyone.
                parts = {
                    part
                    for index, part in enumerate(whole)
                    if ".".join(whole[: index + 1]) not in loaded
                }
                if any(n.startswith("pytest") for n in (given, *parts)):
                    return f"an import of {given}, which the runner may look for"
                names.update(dict.fromkeys((given, *parts), "new"))
        for key in keys:
            kind, _, name = key.partition(" ")
            how = "new" if key not in was else "gone" if key not in now else "changed"
            if key == "doc":
                # Read as `module.__doc__`, or looked up (`inspect.getdoc`): by that name.
                names["__doc__"] = "changed"
                continue
            if told(key):
                # Whoever holds the class can read it (`help`, `inspect.getdoc`); nothing
                # reads it as the class is made, where that is nobody's code.
                if "." in name or not plainly(name):
                    return f"the docstring of the class {name}, whose making can run code"
                _ = names.setdefault(name, "used")
                continue
            if kind == "import":
                if how == "new":
                    names[key] = "new"  # `_named`: the names it takes are its own to take
                continue
            top, _, _ = name.partition(".")
            owner, _, last = name.rpartition(".")
            dunder = last[:2] == "__" == last[-2:]
            if kind == "class" and how == "changed":
                return f"the class {name} itself"
            if how != "gone" and name in unsure:
                return f"{name}, whose header is not sure to be evaluated"
            if last.startswith("pytest"):
                return f"{name}, which the runner may look for"
            if how == "changed" and kind == "def":
                signed = was[key].partition(".")[0] != now[key].partition(".")[0]
                how = "changed" if signed else "described"
            if not owner:
                if dunder:
                    return f"{name}, which Python looks for"
                names[name] = how
            elif f"class {top}" in moved and f"class {owner}" in moved:
                continue  # a member of a class that is new, or gone: found through the class
            elif kind == "class":
                return f"the class {name}, in a class"
            elif not plainly(owner):
                return f"{name}, of a class whose making can run code"
            elif last in _FINDERS:
                return f"{name}, which says how names are found"
            else:
                if kind == "def":  # (a value is named where the class gives it: its own)
                    names[name] = how
                # Another method, another way to call one, another docstring, another value
                # under a name: whoever holds one of the class can tell (Python itself, for a `__dunder__`; a caller that
                # is not the project's, which finds its methods unseen and reads what they
                # say; one that failed on the signature it had).
                if kind == "const" and how != "changed" and f"fields {owner}" in now:
                    # A field more or less of a dataclass: a dataclass made of this one
                    # (a class with it among its bases) may no longer take its own.
                    names[top] = "made"
                else:
                    _ = names.setdefault(top, "used")
        if any(how == "new" and hasattr(builtins, name) for name, how in names.items()):
            return "a name that is one of Python's own"
        if brought & _bindings(was):
            return "an import of a name it had"
        return names

    def _named(
        self,
        narrowed: Mapping[str, Mapping[str, str]],
        ran: Collection[str] = (),
        homes: set[str] | None = None,
    ) -> tuple[str | None, set[int]]:
        """Who names the names of *narrowed* (:meth:`_narrow`, per file)?  Why everything runs,
        when code that runs as a file is imported does, or a function every test shares; else
        the entries of the functions that do, which the tests that call them are held to.

        By the name alone, in every recorded file: as a bare name in the file that defines it
        and in those that import it (from any module, under any alias), as an attribute
        (``module.name``) or inside a string (``getattr(module, "name")``,
        ``patch("package.module.name")``) anywhere.  A function whose header changed, also
        by having run it.  A class that is ``used``: also every class with it among its
        bases, and so on; an annotation does not use it.  *homes* takes the files such classes
        are in: a test class is made by the runner, which names nothing."""
        trees: dict[str, ast.Module] = {}
        imports: dict[str, list[ast.ImportFrom]] = {}
        found: dict[str, dict[str, set[tuple[str | None, bool]]]] = {}
        eager: dict[str, bool] = {}
        for path in self._shapes:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    trees[path] = tree = ast.parse(Path(path).read_bytes())
            except (OSError, SyntaxError, ValueError, RecursionError):
                return f"{os.path.basename(path)} is gone or cannot be parsed", set()
            imports[path] = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
            found[path] = _mentions(tree)
            eager[path] = _eager(tree)
        renamed = [
            (alias.name, alias.asname)
            for nodes in imports.values()
            for node in nodes
            for alias in node.names
            if alias.asname is not None
        ]
        by_name: dict[tuple[str, str], list[int]] = {}
        for (path, name, _), number in self._entries.items():
            by_name.setdefault((path, name), []).append(number)
        naming: set[int] = set()
        shared = "runs while importing, in a shared fixture, under a cache or in a test that left"
        shared += " something for the tests after it"
        todo = [
            (home, name, how)
            for home, names in narrowed.items()
            for name, how in names.items()
            if " " not in name  # an import that is new, by its key: `_narrow`
        ]
        done = set(todo)
        mine = {self._path(file): file for file in self._files}
        while todo:
            home, name, how = todo.pop()
            what = f"{name} in {os.path.basename(home)}"
            made = how == "made"
            if made:
                how = "used"
            if how == "used" and homes is not None:
                homes.add(home)
            if how in ("changed", "described"):
                # Whoever ran it ran it under the header it had: its defaults.
                numbers = by_name.get((home, name), [])
                if not self._shared.isdisjoint(numbers):
                    return f"{what} changed, and it {shared}", set()
                naming.update(numbers)
            method = "." in name
            known = {name.rpartition(".")[2]}
            grew = not method  # `from a import f as g`, and `g` from there as `h`
            while grew:
                grew = False
                for old, new in renamed:
                    if old in known and new not in known:
                        known.add(new)
                        grew = True
            for path, tree in trees.items():
                where = os.path.basename(path)
                shape = self._now(path)
                # An import that is new itself: in a file narrowed, or in a test file that
                # runs whole (*ran*), where taking the name is that file's own business.
                fresh = [
                    node
                    for node in tree.body
                    if isinstance(node, ast.ImportFrom)
                    and (
                        (key := f"import {ast.unparse(node)}") in narrowed.get(path, ())
                        or (path in ran and key not in self._shape(path))
                    )
                ]
                if any(
                    _from(node, home) for node in imports[path] for a in node.names if a.name == "*"
                ):
                    return f"{what} changed outside its body, and {where} imports all of it", set()
                brought = {
                    alias.asname or alias.name
                    for node in imports[path]
                    for alias in node.names
                    if alias.name in known
                }
                for node in imports[path] if not method and path != home else ():
                    # Taken by name, it is a name of this file as well: for `*`, and for
                    # whoever looks names up here.
                    for alias in node.names if _from(node, home) else ():
                        again = (path, alias.asname or alias.name, how)
                        if alias.name in known and again not in done:
                            done.add(again)
                            todo.append(again)
                            naming.update(by_name.get((path, _NAMES), ()))
                            if how != "used" or not any(
                                f"{kind} {alias.name}" in self._shape(home)
                                for kind in ("class", "marked")
                            ):
                                # (Still a class: no fixture or hook the runner would find
                                # listing what the file holds.)
                                naming.update(by_name.get((path, _LISTED), ()))
                if how in ("new", "gone") and any(
                    alias.name in known and _from(node, home)
                    for node in imports[path]
                    if node not in fresh
                    for alias in node.names
                ):
                    return f"{what} is {how}, and {where} imports it by name", set()
                for word in known:
                    for region, bare in found[path].get(word, ()):
                        if bare and (
                            (path != home or region is not None)
                            if method
                            else (path != home and word not in brought)
                        ):
                            continue  # a name of its own
                        if region is not None and region.startswith(_NOTE):
                            # Not evaluated until someone asks the function for it: whoever
                            # has the function can, as with its docstring (and can make one
                            # of the class it names).
                            asked = region[len(_NOTE) + 1 :]
                            if asked and (not eager[path] or how == "used"):
                                again = (path, asked, "described")
                                if again not in done:
                                    done.add(again)
                                    todo.append(again)
                                continue
                            region = None
                        if how == "used" and region is not None and region.startswith(_BASES):
                            under = region[len(_BASES) :]
                            if made:
                                return (
                                    f"{what} has other fields, and {under} in {where} is made"
                                    + " of it"
                                ), set()
                            if path not in mine and (
                                shape is None
                                or f"decorated {under}" in shape[1]
                                or f"fields {under}" in shape[1]
                                or (path, under) not in self._plain
                            ):
                                # What making it does (a base's `__init_subclass__`, a
                                # decorator that files it under `cls.kind`) reads the value.
                                return (
                                    f"{what} changed outside its body, and making {under} in"
                                    + f" {where}, a class of it, can run code"
                                ), set()
                            below = (path, under.partition(".")[0], how)
                            if below not in done:
                                done.add(below)
                                todo.append(below)
                            continue
                        if (
                            (region is None or region.startswith(_BASES))
                            and homes is not None
                            and (file := mine.get(path)) is not None
                            and not self._imported(path, file)
                        ):
                            # Where a test file runs as it is imported: its own business.
                            homes.add(path)
                            continue
                        if region is None or region.startswith(_BASES):
                            return (
                                f"{what} changed outside its body, and {where} names it"
                                + " where it runs as the file is imported"
                            ), set()
                        numbers = by_name.get((path, region), [])
                        if not numbers and (shape is None or f"decorated {region}" in shape[1]):
                            return (
                                f"{what} changed outside its body, and {region} in {where}, which"
                                + " names it, is under a decorator, and no test calls it"
                            ), set()
                        if not self._shared.isdisjoint(numbers):
                            return (
                                f"{what} changed outside its body, and {region} in {where}, which"
                                + f" names it, {shared}"
                            ), set()
                        naming.update(numbers)
        return None, naming

    def select(self, files: Iterable[str]) -> tuple[list[str], list[str]] | str:
        """``--affected``: the test files to run ``(those that changed, those whose tests call
        what changed)``, or why everything runs.
        *files*: every test file there is now, rootdir-relative."""
        if not self.complete:
            return self._unusable
        present = set(files)
        if self._files and not present:
            return "no test file is left"
        if {os.path.dirname(n) for n in present} != {os.path.dirname(n) for n in self._files}:
            # Its directory is where a test file's imports look first.
            return "a directory holds its first test file, or lost its last"
        whole: set[str] = set()
        every = "what it runs when imported is every test's"
        self._narrowed = {}
        self._counts = None
        #: A test file's classes are not what they were: whoever lists classes can tell.
        classed = False
        for name in present:
            path = self._path(name)
            if name in self._files and isinstance(held := self._shapes.get(path), str):
                seen = self._see(path)
                if seen is not None and seen[1] == held:
                    continue  # as it was
            now = self._now(path)
            if name not in self._files:
                # Its names are its own; what else it does when imported, a full run's tests see.
                if now is not None and _beyond(now[1]):
                    return f"{name} is new, and {every}"
                if any(os.path.basename(name) == os.path.basename(old) for old in self._files):
                    return f"{name} is new, and shares its name with another test file"
                classed = classed or (now is not None and "classes" in now[1])
                if now is not None and (module := self._sooner({}, now[1])) is not None:
                    return f"{name} is new, and imports {module} before any test, as none did"
                if (
                    now is not None
                    and (module := self._early(path, {}, now[1], None, self._before(path)))
                    is not None
                ):
                    return (
                        f"{name} is new, and may be the first to import {module}: what that"
                        + " does when imported is every test's"
                    )
                whole.add(name)
            elif path in self._shapes:
                was = self._shape(path)
                if now is None or now[1] != was:
                    # The test files that import it see what it defines: they run with it.
                    users = self._users(path, name)
                    if users is None or not users <= present:
                        return f"{name} changed, and other files use it"
                    if now is not None and not _local(
                        was,
                        now[1],
                        self._modules,
                        self._loaded | self._modules.keys(),
                        lambda: self._elsewhere(present),
                    ):
                        return f"{name} changed outside what it defines, and {every}"
                    if now is not None and (module := self._sooner(was, now[1])) is not None:
                        return f"{name} now imports {module} before any test, as none did"
                    if (
                        now is not None
                        and (module := self._early(path, was, now[1], None, self._before(path)))
                        is not None
                    ):
                        return (
                            f"{name} now imports {module} where it did not: what that does"
                            + " when imported is every test's"
                        )
                    whole.add(name)
                    whole |= users
                    classed = classed or now is None or now[1].get("classes") != was.get("classes")
            elif stamp(path) != self._files[name]:
                return f"{name} changed, and the recorded run did not import it"
        for name in self._files.keys() - present:
            path = self._path(name)
            if self._imported(path, name):
                return f"{name} is gone, and other files use it"
            if _beyond(self._shape(path)):
                return f"{name} is gone, and what it ran when imported was every test's"
            classed = classed or "classes" in self._shape(path)
            kept: set[str] = set()
            for other in present:
                kept |= _loads(self._shape(self._path(other)), self._modules)
            if _loads(self._shape(path), self._modules) - kept:
                return f"{name} is gone, and it imported what no other test file does"
        tests = {self._path(name) for name in self._files}
        narrowed: dict[str, dict[str, str]] = {}
        for path, held in self._shapes.items():
            if path in tests:
                continue
            before = self._parsed.get(path)
            seen = self._see(path)
            if seen is not None and seen[1] == held:
                continue  # as it was
            now = None if seen is None else self._at(seen[1])
            if now is None:
                return f"{os.path.basename(path)} is gone or cannot be parsed"
            shape = self._shape(path)
            if now[1] != shape:
                names = self._narrow(path, shape, now[1])
                if isinstance(names, str):
                    return f"{os.path.basename(path)} changed outside its functions: {names}"
                if (module := self._sooner(shape, now[1])) is not None:
                    where = os.path.basename(path)
                    return f"{where} now imports {module} before any test, as none did"
                narrowed[path] = names
                self._narrowed[path] = now[1]
            # Under a decorator of the project's, the function a test calls may be another
            # made from this one's source (compiled, wrapped by a tool): no call of it is seen.
            then = None if before is None else self._at(before[1])
            was = now[0] if then is None else then[0]
            for key in shape if was != now[0] else ():
                name = key.partition(" ")[2]
                called = any(e[0] == path and e[1] == name for e in self._entries)
                if (
                    key.startswith("decorated ")
                    and was.get(name) != now[0].get(name)
                    and not called
                ):
                    where = os.path.basename(path)
                    return f"{name} in {where} changed, under a decorator, and no test calls it"
        tests = {self._path(name) for name in present | self._files.keys()}
        for directory, was in self._searched.items():
            if _importable(directory, tests) != was:
                return f"{os.path.basename(directory)} gained or lost something an import can find"
        stale = self._stale(self._shapes.keys() | set(_ALWAYS))
        homes: set[str] = set()
        if narrowed:
            said: set[str] = set()
            for file in self.settings:
                told = _said(file) if os.path.basename(file) == "pyproject.toml" else None
                with contextlib.suppress(OSError):
                    said.update(_WORD.findall(told or Path(file).read_text("utf-8", "replace")))
            for path, names in narrowed.items():
                for name in names:
                    if " " not in name and name.rpartition(".")[2] in said:
                        where = os.path.basename(path)
                        return f"{name} in {where} changed, and the configuration names it"
            # The names that changed: whoever names them.
            problem, naming = self._named(narrowed, {self._path(name) for name in whole}, homes)
            if problem is not None:
                return problem
            stale |= naming
        if narrowed or classed:
            # ... and whoever looked names up where this could not see the object
            # (`Base.__subclasses__()` finds a class of a test file too).
            stale |= {number for entry, number in self._entries.items() if entry[0] == _NAMES}
        # What a test file defines is found by the runner as it collects: the file's business.
        own = {
            number
            for (path, name, _), number in self._entries.items()
            if name.startswith(_NAMES) and path in tests
        }
        if blamed := (self._shared & stale) - own:
            path, name, _ = next(e for e, number in self._entries.items() if number in blamed)
            if path == _PROCESS and name == _ASKS:
                return (
                    "a function that asks about files is handed to another (`map`, `filter`)"
                    + " while importing, or by a fixture shared between test files"
                )
            if path == _PROCESS:
                return (
                    "a program that may run the project's code is started while importing,"
                    + " or by a fixture shared between test files"
                )
            where = os.path.basename(path)
            if _NAMES in (path, name.partition(" ")[0]):
                what = where if path != _NAMES else "a file"
                return (
                    f"{what} changed outside its functions, and names are looked up in it"
                    + " while importing or by a fixture shared between test files"
                )
            if name == _OPENED:
                return (
                    f"{where} changed, and it is read while importing or by a fixture shared"
                    + " between test files"
                )
            return (
                f"{name} in {where} changed, and it runs while importing, under a cache or in"
                + " a fixture shared between test files"
            )
        # A test that ran a file's own code itself (`importlib.reload`, an import of its own)
        # was handed everything the file defines.
        again = {
            number
            for (path, name, _), number in self._entries.items()
            if name == "<module>" and path in narrowed
        }
        # A function that reads the line code is at, with no call that shows it: every edit
        # above it moves that line.  ponytail: its tests run every time; by which files they
        # read lines of, if a suite has many.
        liners: dict[str, list[str]] = {}
        for path, (_, version, _) in self._parsed.items():
            # Parsed only where the text names such an attribute at all.
            if self._sources.get(version, (False,))[0] and (parsed := self._at(version)):
                liners[path] = parsed[2].get(_LINES, "").split()
        again |= {
            number
            for (path, name, _), number in self._entries.items()
            if name in liners.get(path, ())
        }
        failed = {test.partition("::")[0] for test in self._failed}
        ids = [
            file
            for file in dict.fromkeys([*self._tests, *sorted(self._always | failed)])
            if file not in whole
            and (
                # a test in no Python test file (a `.md` block): only its file knows
                (file not in self._files and os.path.exists(self._path(file)))
                or (
                    file in present
                    and (
                        file in self._always
                        or file in failed
                        or not stale.isdisjoint(called := self._tests.get(file, ()))
                        or not again.isdisjoint(called)
                        or self._path(file) in homes
                    )
                )
            )
        ]
        # ponytail: half by count; by recorded seconds if one slow file ever dominates
        if (len(ids) + len(whole)) * 2 > len(present):
            return f"{len(ids) + len(whole)} of {len(present)} test files call what changed"
        return sorted(whole), ids


def statuses(report: Mapping[str, object]) -> dict[str, str]:
    """Each test's status in a ``--report-json`` document."""
    tests = cast("list[dict[str, object]]", report.get("tests", []))
    return {
        str(test["id"]): "error" if test.get("teardown_error") else str(test.get("status"))
        for test in tests
    }
