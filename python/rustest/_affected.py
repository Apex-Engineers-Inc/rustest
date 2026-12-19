"""Which tests ran which functions: ``--affected``, and what ``--watch`` runs first.

A worker (:func:`start`, :func:`begin`, :func:`write`) records the functions each test called,
by ``sys.monitoring``: one callback per function per test, whatever the number of calls.  The
parent (:class:`Record`) keeps, per test, the *text* of each of those functions as it was when
the test last ran, and compares it with the files as they are now.

``--affected`` skips a test only if it passed with the functions it calls exactly as they are
now.  A change beside the function bodies that only gives names another meaning (a new function,
class, constant or import; a signature, a default, a docstring; a method of a class made by
nobody's code) is pinned on the tests that can tell (:meth:`Record._narrow`,
:meth:`Record._named`): those that ran code naming the name, bare, as an attribute or in a
string, and those that looked names up as they ran (:data:`_NAMES`: ``getattr``, ``dir``,
``vars``, ``eval``; text, a format template or pickled data not written in the code finds
names anywhere).  Nothing there is taken on trust: a new header must be sure to evaluate, a
new import sure to work and to start no module of the project where none started
(:meth:`Record._bring`, :meth:`Record._early`), by the names the workers imported files under.

What cannot be pinned on single tests runs everything (:meth:`Record.select`): a change to
what a file runs when imported, to a class's bases, to a function or its annotations under a
decorator that is not the runner's, to anything beside the bodies of a file with lazy
imports, or to the order of a file's definitions and imports; to a function called while
importing, by a fixture wider than one test (its teardown too), under a cache
(``@cache``, ``@cached_property``, ``lru_cache(...)(f)``: the tests after the first get the
value without the call) or by a test that *left something behind* (:func:`_settle`: an object
that outlives it, a module's globals, the environment, the working directory, ``sys.path``,
the loggers were not at its end what they were at its start, and the tests after it use what
it left); to a function
under a decorator of the project's that no test was seen to call (the decorator may run a copy
of it); a module that came or went where an import looks; a config file, the installed
packages, ``PYTHONPATH``, Python or rustest.  A test file's own tests and imports are its own
business (:func:`_local`); whatever else it does when imported is every test's, and so is a
directory's first test file or its last.

Always run: a test that failed; one that calls a function reading where code is with no
call to show it (``co_firstlineno``, ``tb_lineno``, ``f_lineno``); one that starts a process or another interpreter, or runs while
one started earlier lives (the code that runs there is not seen); one that draws on chance
(Hypothesis, the ``random`` module's own generator unless the test seeds it first: what it
called once is not what it calls next); one that reads a file another test wrote, or one
written since the run began by something not seen (a child process, another worker's test).
A run of some tests takes with it every test that left something behind, in the order a run
of everything takes them: another may pass, or fail, only after them.

A file a test opened through Python counts like a function it called, by its content, in the
project or outside it (not in an installed package, nor one the run made itself); so does a
directory it listed, by its names; a path it asked about through ``pathlib`` or
``genericpath``, by whether it is there; and where the functions it called start, for a test
that looked at line numbers (a traceback, ``inspect``, a log record's caller, recorded
warnings, a frame of the project's handed out by ``sys._getframe``).

A run of some tests that does what no run of everything had seen is followed by everything
(:meth:`Record.update`): it loaded a module for the first time, wrote a file other tests read,
a test left something changed that it had not before, or, where tests leave something
behind, a test's result is not what it was (a test that fails, or passes, among fewer tests
than before may do so for want of them: only everything says).

A bug in here costs the record and never the run (:func:`_fail`).

Not seen: environment variables set outside the run; files read by C code without ``open``, or
only looked for with ``os.stat`` (``os.path.exists`` where that is compiled, as on Windows);
a line number read off a frame while importing; a name read straight out of a namespace
(``module.__dict__``, a frame's ``f_globals``) or looked up by compiled code of another
package; a module imported by a name put together at run time; a test that passes only because of which other test files share its worker; a
test whose calls differ from run to run by themselves (hash order, the time, ``uuid4``,
``secrets``, ``os.urandom``, a ``random.Random()`` of its own); what a thread that outlives its
test runs later (recorded as the later test's); edits inside installed packages, a project
linked into ``site-packages`` among them; an edit to a ``.py`` file that keeps its size and
its time; whether something from before the run is in the system's temporary directory, and
what a folder there lists (another run's folders come and go: what a file there holds is
gone by).

Like ``--lf``, ``-k`` and ``-n``, it takes a test's result not to depend on the tests that ran
before it.  What it sees a test leave behind is a net under that, not a proof.  Out of the
net's reach: what a test leaves in another package's or the standard library's own modules and
classes (a registry there, a class attribute set on one of its classes), in C (the process's
``umask``), under a ``__dunder__`` name of the project's own,
in a logger of a class of the project's, more than three levels down in what an object holds,
below the first level of a container once 2,048 items have been looked at, in a container of
more than 65,536 items, or below the first level of an object that no module, class or wide
fixture holds (one a call was made on is followed, by what it holds itself).

It costs speed, never an answer, where: a project takes ``sys.monitoring``'s tool ids 3 and 4
for itself (nothing is recorded; a test that asks for id 4 while the recorder holds it fails);
a process is started while importing or by a wide fixture, or a test that starts one also
leaves something behind (everything runs, every time); most tests leave something behind (a
counter they all bump, a global one of Python's iterators sits in) and one test always runs
(they all come along: everything).  Each says so.  It is a selection, and says what it did
not run.

``--watch`` uses the same record only to *order* its work (:meth:`Record.calling`): everything
runs after the tests named here pass.  Where a test leaves something behind it names none:
one that fails there may fail for want of the tests before it.
"""

from __future__ import annotations

import _thread
import _random
import abc
import array
import ast
import builtins
import contextlib
import contextvars
import copy
import functools
import gc
import glob
import importlib.machinery
import importlib.util
from importlib.machinery import ModuleSpec
import io
import itertools
import marshal
import os
import random
import re
import stat as stat_module
import sys
import sysconfig
import tempfile
import time
import tokenize
import warnings
import weakref
from collections import deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from hashlib import blake2b
from pathlib import Path
from types import (
    CodeType,
    FunctionType,
    GeneratorType,
    GetSetDescriptorType,
    MemberDescriptorType,
    ModuleType,
)
import typing
from typing import Any, Final, Generic, cast

#: The directory each worker of a recorded run writes its part into.
ENV: Final = "RUSTEST_AFFECTED_RECORD"
#: The path recorded for a test that starts a process, or runs while one started earlier
#: lives: the code that runs there is not seen, so the test always runs.
_PROCESS: Final = "<process>"
#: The path recorded for a test that looked at line numbers (a traceback, ``inspect``, a log
#: record's caller): where the functions it called start counts for it too.
_LINES: Final = "<lines>"
#: The path recorded for a test that read a file another test of its process wrote.
_LEFT: Final = "<left>"
#: ``shutil``'s place, for the copies that open nothing Python sees.  Never recorded.
_COPIED: Final = "<copied>"
#: The name recorded, in place of a function's, for a path only asked about (is it there, is
#: it a directory), with the answer; and the place of the standard library's functions that ask.
_PROBED: Final = "<exists>"
#: The functions of the standard library that mean one of these, by qualified name.
_CALLS: Final = frozenset(
    {"Popen.__init__", "Popen.__del__", "BaseProcess.start", "Logger.findCaller", "create"}
    | {"getlines", "lazycache", "copy2", "exists", "isfile", "isdir"}
    | {
        f"{kind}.{name}"
        for kind in ("Path", "PathBase")
        for name in ("exists", "is_file", "is_dir")
    }
    | {"getsize", "getmtime", "getctime", "Path.copy"}
    | {"WarningsRecorder.__enter__", "catch_warnings.__init__", "TracebackEntry.lineno"}
)
#: Those of them that read what the file is, not only whether it is there.
_SIZED: Final = frozenset({"getsize", "getmtime", "getctime"})
#: The audit events that start a process, or an interpreter no recording reaches.
_STARTED: Final = frozenset(
    {"os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.startfile", "subprocess.Popen"}
    | {"_winapi.CreateProcess", "cpython.PyInterpreterState_New"}
)
#: The audit events that put a file or a directory at their second argument, from their first.
_MOVED: Final = ("os.rename", "os.link", "os.symlink", "shutil.copyfile")
_AUDITED: Final = _STARTED | {
    "open",
    "os.listdir",
    "os.scandir",
    "sqlite3.connect",
    "shutil.copytree",
    "sys._getframe",
    "os.mkdir",
    *_MOVED,
}
#: Directories that are a tool's, whose files are nobody's data; and the names that come and
#: go in a directory without the project's doing.
_TOOLS: Final = frozenset(
    {".git", ".hg", ".svn", ".tox", ".nox", ".venv", "__pycache__", ".eggs", ".hypothesis"}
    | {".rustest_cache", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
)
_UNLISTED: Final = _TOOLS | {"node_modules", ".coverage", ".idea", ".vscode", ".DS_Store"}
#: The path recorded for a test that draws on chance: Hypothesis ran, or ``random``'s own
#: generator moved on.  What such a test called this time says little about the next.
_CHANCE: Final = "<chance>"
#: ``random.py``: its ``seed`` is watched (:func:`_seeding`).
_DICE: Final = "<dice>"
#: The paths that are never what they were: a test that has one always runs.
_ALWAYS: Final = (_PROCESS, _CHANCE, _LEFT)
#: The name recorded, in place of a function's, for a file opened as data.
_OPENED: Final = "<opened>"
#: The name recorded, in place of a function's, for a module of the project in which a name was
#: looked up as the code ran (``getattr``, ``hasattr``, ``dir``, ``vars``); followed by a
#: class's name, for one looked up on that class or an object of it.  As a path: a lookup
#: whose object is not known (``map(getattr, ...)``, ``attrgetter``): any module, any class.
_NAMES: Final = "<names>"

# --------------------------------------------------------------------------------------
# in a worker
# --------------------------------------------------------------------------------------

# The operating system as it was when this module was imported.  A test may replace these (a
# fake file system, a guard against blocking calls in an event loop), and the record is not
# the test's business.
_abspath, _normcase, _fsdecode = os.path.abspath, os.path.normcase, os.fsdecode
_listdir, _stat, _getframe = os.listdir, os.stat, sys._getframe
_getcwd, _now = os.getcwd, time.time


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
_tests: dict[str, set[int]] = {}
#: The files under the rootdir that something opened for writing; and every file written, with
#: the test that did (empty: an import or a wide fixture did).
_wrote: set[str] = set()
#: The databases connected to, each with its stamp then: one that is no longer so was written.
_bases_then: dict[str, tuple[int, int]] = {}
_writer: dict[str, str] = {}
#: Every directory made, likewise: what is in one is not from before the run.
_dirs: dict[str, str] = {}
#: The processes started so far (weak references), and the ids of those let go of while still
#: running: alive, their code runs unseen.
_children: list[weakref.ref[Any]] = []
_orphans: set[int] = set()
_own: dict[str, str] = {}
#: The modules first imported after collection: by a test, or by a wide fixture.
_lazy: set[str] = set()
#: Where this worker's part goes (:data:`ENV`, which is taken out of the environment: a
#: process a test starts is not part of this run).
_directory = ""
#: What each file was when it was first seen running: `(mtime_ns, size)`.
_stamps: dict[str, tuple[int, int]] = {}
#: The name each of the project's files began under as a module ("" for more than one file).
_began: dict[str, str] = {}
#: Called outside any one test: while importing and collecting, and by fixtures wider than one.
_loading: set[int] = set()
_shared: set[int] = set()
_current: set[int] = _loading
#: Did the current test start something whose result outlives it: a module's import, or a call
#: under a caching decorator (:data:`_keeps`)?
_keeping = False
#: The functions under a decorator that keeps their result, by `(path, qualified name)`.
_keeps: set[tuple[str, str]] = set()
#: By thread, the frames known to be under no cache and no import since the thread's last
#: cached function started (which is when a frame at the same address could come under one).
_free: dict[int, set[int]] = {}
#: The ``sys.monitoring`` tool id while recording, else ``None``.
_tool: int | None = None
#: The tests of this process in the order they began, and those that *left something behind*:
#: an object that outlives them, a project module's globals or the interpreter's own state was
#: not at their end what it was at their start (:func:`_settle`).  A later test may get what
#: such a test set up without calling what made it (an application building itself at its first
#: request, an instance kept on its class, a module's lazily set global), so everything such a
#: test called is recorded as shared.
_ran: list[str] = []
_left: dict[str, set[str]] = {}
_test: str | None = None
#: Objects from before the current test, by ``id``, each with a reference (weak when the object
#: allows one) and its :func:`_look` when last looked at.  ``_roots`` are looked at after every
#: test: the objects in the project modules' globals, the classes defined there, the functions
#: that hold something (a closure, a default that can change), the values of wide fixtures.
#: ``_old`` is whatever else a call got as its first argument in an earlier test, fixture or
#: import and is still alive: looked at after the tests that call something on it (``_met``),
#: and holding ``len(_ran)`` as of that look.
_roots: dict[int, list[Any]] = {}
_old: dict[int, list[Any]] = {}
_met: set[int] = set()
#: The first arguments first met since the last :func:`_settle`: a weak reference, and
#: :func:`_look` then if the object is from before (:func:`_meet`), else ``None``.
_fresh: dict[int, tuple[weakref.ref[Any], int | None]] = {}
#: ``_fresh`` and ``_met`` of the tests whose wide fixtures are being set up (:func:`shared`).
_waiting: list[tuple[dict[int, tuple[weakref.ref[Any], int | None]], set[int]]] = []
#: The project's modules, as of ``len(sys.modules)``, and each one's globals as last looked at
#: (under the empty name: the interpreter's own state, :func:`_interpreter`).
_modules: list[tuple[str, dict[str, Any]]] = []
_imported = 0
_globals: dict[str, dict[str, int]] = {}
#: The modules whose globals' objects are roots already.
_rooted: set[str] = set()
#: Per module, the modules its globals name (:func:`_binds`).
_bound: dict[str, dict[str, int]] = {}
#: Every code object seen to start, by ``id``: itself (its ``id`` stays its own), the names
#: it can get at something by (:func:`_reach`), and whether it is the runner's own or Python's
#: (:func:`_inner`).
#: ponytail: kept for the run; a suite that compiles code without end holds it all.
_codes: dict[int, tuple[CodeType, frozenset[str], bool]] = {}
#: Since the last :func:`_record`: the code objects that started; the objects a call looked a
#: name up on (``getattr(thing, name)``: no name to go by), with their classes and, for
#: ``globals()``, the globals; whether text was run as code, which can name anything.
_starts: set[int] = set()
_asked: set[int] = set()
_everywhere = False
#: Since the last :func:`_record`: did code start that is not the runner's own or Python's?
_outside = False
#: Per root and per module's globals, by ``id``, as of its last look: how many names it holds
#: (one more is a new name), or what a function is made of.
_sizes: dict[int, Any] = {}
#: The last look at everything: how many tests had begun, when it ended, the seconds it took.
_whole: list[float] = [0, 0.0, 0.0]
#: ``names``: an experiment, see :func:`_roots_changed`.
_LOOK: Final = os.environ.get("RUSTEST_AFFECTED_LOOK", "")
#: The variables Python gives a method (for ``super()``) and a class's ``__annotate__`` (the
#: names of its body): the class is looked at on its own, not once for each of them.
_CLASS: Final = frozenset({"__class__", "__classdict__"})
#: The names a function's defaults are reached by (``memo.__defaults__[0].clear()``).
_MADE: Final = frozenset({"__defaults__", "__kwdefaults__"})
#: In a tuple: a library that freezes time swaps the clock in every module that names it.
_TIME: Final = (time.perf_counter,)
#: Counts the switches of what is recorded into (:func:`_record`).
_epoch = 0
#: How a type's instances are followed as first arguments: 0 not at all, 1 or 2 followed, 2
#: when a Python ``__init__`` makes them, which is then always seen.
_kinds: dict[type, int] = {}
#: Per class, the numbers of where a name looked up on it, or on an object of it, can be found:
#: it and the classes it comes from, those of the project (:data:`_NAMES`).
_spaces: dict[type, tuple[int, ...]] = {}
_odd = 0
#: The traceback of the first thing that went wrong while recording, or empty.
_broken = ""
#: ``random``'s generator as the last test found it (:func:`_drew`).
_dice: object = None
#: ``random.seed(a)`` was called before anything was drawn (:func:`_seeding`).
_seeded = False
_KEEPING: Final = re.compile(rb"@[^\n]*(cache|memo|lru)", re.IGNORECASE)
#: Where things are, once :func:`start` has run: the rootdir, this package, the standard
#: library and the temporary directory (each with its separator), and where packages install.
_here = _stdlib = _temporary = _top = ""
_library: tuple[str, ...] = ()
_prefixes: tuple[str, ...] = ()
_SITE: Final = tuple(os.sep + name + os.sep for name in ("site-packages", "dist-packages"))

#: Values compared by what they are, and those compared by what they hold.
_FLAT: Final = frozenset({int, float, bool, complex, str, bytes, type(None)})
_HELD: Final = (dict, list, set, frozenset, tuple, deque)
#: How deep :func:`_shape` looks into what a value holds, and how many items in all per look.
_DEPTH: Final = 3
_ROOM: Final = 2048
#: The largest container still compared item by item, one level down, once the room is used.
_WIDE: Final = 1 << 16


#: Per type, how :func:`_shape` reads a value: the container it is, a function that answers its
#: state (kept where no attribute shows it), or ``None`` for identity.
def _buffer(kind: Any) -> Callable[[Any], Any]:
    """How an ``io.StringIO`` or ``io.BytesIO`` is read: by *kind*'s own methods."""
    closed, tell, read = kind.closed.__get__, kind.tell, kind.getvalue
    return lambda value: id(value) if closed(value) else (tell(value), hash(read(value)))


#: By the type's own methods: a subclass's may run the project's code (and drain a buffer).
_how: dict[type, Any] = {
    **{kind: kind for kind in _HELD},
    bytearray: lambda value: hash(bytes(memoryview(value))),
    itertools.count: itertools.count.__repr__,
    array.array: lambda value: hash(array.array.tobytes(value)),
    # the generator underneath: `SystemRandom` has none to speak of, and is what it was
    random.Random: lambda value: hash(_random.Random.getstate(value)),
    io.StringIO: _buffer(io.StringIO),
    io.BytesIO: _buffer(io.BytesIO),
}
_bases: dict[type, Any] = {}
#: Per type, how its instances' own attributes are reached, or ``None`` (:func:`_held`).
_dicts: dict[type, Any] = {}
_class_dict: Final = type.__dict__["__dict__"].__get__
_mro: Final = type.__dict__["__mro__"].__get__
_qualname: Final = type.__dict__["__qualname__"].__get__


#: What an abstract class was given by ``register()``, which it keeps in C.
_registry: Any = getattr(sys.modules.get("_abc"), "_get_dump", None)


_kept: weakref.WeakSet[Any] = weakref.WeakSet()


def _keep(cached: Any) -> int:
    """*cached* is a ``functools`` cache: what runs under the function it wraps, later tests
    get without running it (:data:`_keeps`), however the cache was put on.  Answers its
    :func:`_shape`, which is nothing: how full it is says nothing more."""
    if cached in _kept:
        return 0
    _kept.add(cached)
    wrapped = getattr(cached, "__wrapped__", None)
    if isinstance(wrapped, type):
        wrapped = getattr(wrapped, "__init__", None)
    code = getattr(wrapped, "__code__", None)
    if code is not None:
        _keeps.add((_real(code.co_filename), code.co_qualname))
        if _test is not None and cached.cache_info().currsize:
            _leave([_test], [f"the cache of {code.co_qualname}"])  # filled before it was seen
    return 0


_how[type(functools.lru_cache(lambda: 0))] = _keep


def _number(key: tuple[str, str, str]) -> int:
    """*key*'s number in this worker's part.  Threads record too."""
    number = _numbers.get(key)
    if number is None:
        with _lock:
            number = _numbers.setdefault(key, len(_numbers))
    return number


def _unread(value: object) -> Any:
    """One of Python's own iterators (``zip``, ``itertools.cycle``): how far along it is cannot
    be read (but for the few that say how much is left), so it is equal to nothing: a gap that
    costs speed."""
    global _odd
    try:
        return (id(value), type(value).__length_hint__(value))  # ty: ignore[missing-attribute]
    except Exception:  # noqa: BLE001
        _odd += 1
        return -_odd


def _base(kind: type) -> Any:
    """:data:`_how` for *kind* or the nearest class it comes from: a subclass of a container is
    read as that container, by the container's own methods (the subclass's may run the
    project's code)."""
    try:
        return _bases[kind]
    except KeyError:
        pass
    except TypeError:  # a class that cannot be hashed
        return None
    found = next((_how[base] for base in _mro(kind) if base in _how), None)
    if (
        found is None
        and kind.__module__ in ("builtins", "itertools")  # not a cursor, a reader, a file
        and getattr(kind, "__next__", None) is not None
    ):
        found = _unread
    _bases[kind] = found
    return found


_flags: Final = type.__dict__["__flags__"].__get__


def _slots(members: list[tuple[str, Any]], thing: object) -> dict[str, Any]:
    held: dict[str, Any] = {}
    for name, read in members:
        with contextlib.suppress(AttributeError):  # not set
            held[name] = read(thing)
    return held


def _held(thing: object) -> Any:
    """*thing*'s own attributes, as its ``__dict__`` is in memory, or ``None``: never by asking
    the object (a lazy module, a proxy, a mock would run code to answer)."""
    kind = type(thing)
    try:
        get = _dicts[kind]
    except KeyError:
        get = None
        logger = getattr(sys.modules.get("logging"), "Logger", None)
        if logger is None or not issubclass(kind, logger):  # fills a cache as it logs
            for klass in _mro(kind):
                slot = _class_dict(klass).get("__dict__")
                if slot is not None:
                    if type(slot) in (GetSetDescriptorType, MemberDescriptorType):
                        get = slot.__get__
                    break
            else:
                # No `__dict__`: the slots of the project's classes (another package's, or
                # Python's `pathlib.Path`, fill theirs as they are used).
                members = [
                    (name, slot.__get__)
                    for klass in _mro(kind)
                    if _flags(klass) & (1 << 9)  # Py_TPFLAGS_HEAPTYPE
                    and (_own.get(_file(sys.modules.get(klass.__module__))) or "<")[:1] not in "<?"
                    for name, slot in _class_dict(klass).items()
                    if type(slot) is MemberDescriptorType
                ]
                if members:
                    get = functools.partial(_slots, members)
        _dicts[kind] = get
    except TypeError:
        return None
    if get is None:
        return None
    try:
        held = get(thing)
    except Exception:  # noqa: BLE001 - none yet
        return None
    return held if type(held) is dict else None


def _shape(value: Any, depth: int, room: list[int]) -> Any:
    """What *value* is, to compare with what it is later: a number or a string by its value, a
    container by what it holds *depth* levels down, anything else by identity; or, when
    ``room[1]``, an object by what it holds too.

    ponytail: *room* items per look; a container past that, or deeper, goes by its size."""
    kind = type(value)
    if kind in _FLAT:
        return hash(value)
    if kind is FunctionType:
        # What it holds as attributes (`count.calls = 0`), and in its closure.
        held = value.__dict__
        cells = value.__closure__ if room[1] else None  # as deep as objects are looked into
        made = (id(value), id(value.__code__), id(value.__defaults__), id(value.__kwdefaults__))
        if depth <= 0 or not (held or cells):
            return made
        inside: list[object] = []
        for name, cell in zip(value.__code__.co_freevars, cells or (), strict=False):
            if name not in _CLASS:
                with contextlib.suppress(ValueError):  # not filled yet
                    inside.append(cell.cell_contents)
        return (
            made,
            _shape(held, depth - 1, room),
            *[_shape(item, depth - 1, room) for item in inside],
        )
    if kind is GeneratorType:  # where it stands is in its frame
        frame = value.gi_frame
        if frame is None or depth <= 0:
            return (id(value), frame is None)
        local = [
            (name, _shape(item, depth - 1, room)) for name, item in dict(frame.f_locals).items()
        ]
        # `yield from`: where it stands is in the one it yields from
        return (id(value), frame.f_lasti, _shape(value.gi_yieldfrom, depth - 1, room), *local)
    if kind is contextvars.ContextVar:
        try:
            now = value.get()  # its own default, when it has one
        except LookupError:
            now = None
        return (id(value), _shape(now, depth - 1, room))
    how = _base(kind)
    if how is None:
        if depth <= 0 or not room[1] or issubclass(kind, ModuleType):
            return id(value)
        if issubclass(kind, type):
            # A class kept in a container or on an object (one in a module's globals is
            # looked at on its own, as a root): what it holds, not Python's own entries.
            if depth >= _DEPTH:
                return id(value)
            own = [
                (name, _shape(item, depth - 1, room))
                for name, item in list(_class_dict(value).items())
                if not (name[:2] == "__" == name[-2:])
            ]
            return (id(value), *own)
        held = _held(value)
        if held is None:
            return (id(value), id(kind))
        if "__objclass__" in held:
            # An enum's member: its class is looked at on its own, not once for every member
            # of every enum (and all its members with it).
            held = {name: item for name, item in held.items() if name != "__objclass__"}
        return (id(value), id(kind), _shape(held, depth, room))
    if how not in _HELD:
        return how(value)
    size = how.__len__(value)
    room[0] -= size
    if depth <= 0:
        return (id(value), size)
    if room[0] < 0:
        if size > _WIDE:
            return (id(value), size)
        depth = 1  # ponytail: its items by what they are, nothing below them
    if how is dict:
        return tuple(
            [(_shape(k, 0, room), _shape(v, depth - 1, room)) for k, v in dict.items(value)]
        )
    if how is set or how is frozenset:
        return frozenset([_shape(item, 0, room) for item in how.__iter__(value)])
    return tuple([_shape(item, depth - 1, room) for item in how.__iter__(value)])


def _binds(held: Mapping[str, Any]) -> dict[str, int]:
    """The modules a module's globals name.  One of them naming another module than it did is
    a change (``serializer = pickle``); a new one is an import, recorded by what it runs."""
    return {
        name: id(value) for name, value in list(held.items()) if issubclass(type(value), ModuleType)
    }


def _prints(held: Mapping[str, Any], modules: bool = True, deep: bool = True) -> dict[str, int]:
    """What *held* (an object's attributes, a module's globals) is, by name: each value's
    :func:`_shape`, with :data:`_ROOM` each.  Not what the interpreter keeps under a
    ``__dunder__`` name (seen warnings, ``copy``'s ``__slotnames__``).  *modules*: the
    modules among them count (for a module's globals, :func:`_binds` says)."""
    global _odd
    try:
        return {
            name: hash(_shape(value, _DEPTH, [_ROOM, deep]))
            for name, value in list(held.items())
            if (modules or not issubclass(type(value), ModuleType))
            and not (name[:2] == "__" == name[-2:])
        }
    except Exception:  # noqa: BLE001 - changing under another thread, a `__len__` that raises
        _odd += 1  # equal to nothing
        return {"": -_odd}


def _print(held: Mapping[str, Any], modules: bool = True, deep: bool = True) -> int:
    """:func:`_prints` as one value."""
    return hash(tuple(_prints(held, modules, deep).items()))


def _attributes(thing: object) -> Mapping[str, Any]:
    """What *thing* holds that can change under it."""
    if type(thing) is FunctionType:
        function = thing
        cells: list[object] = []
        for name, cell in zip(function.__code__.co_freevars, function.__closure__ or ()):
            if name not in _CLASS:
                with contextlib.suppress(ValueError):  # not filled yet
                    cells.append(cell.cell_contents)
        return {
            "cells": cells,
            "defaults": function.__defaults__,
            "kwdefaults": function.__kwdefaults__,
            "attributes": function.__dict__,
        }
    if _base(type(thing)) is not None:
        return {"": thing}
    own: Any = _class_dict(thing) if issubclass(type(thing), type) else _held(thing)
    if own is None:  # `__slots__`, or a `__dict__` that is not one
        held: dict[str, object] = {}
        for klass in _mro(type(thing)):
            if not klass.__flags__ & 1 << 9:  # not a class in Python: its members are copies
                continue
            if klass.__module__.partition(".")[0] in sys.stdlib_module_names:
                continue  # Python's own: what it keeps there is its business (a path's parts)
            for name, slot in _class_dict(klass).items():
                if type(slot) is MemberDescriptorType and name != "__dict__":
                    with contextlib.suppress(Exception):
                        held[name] = slot.__get__(thing)
        return held
    if "_abc_impl" in own and _registry is not None:
        with contextlib.suppress(Exception):
            return {**own, "": len(_registry(thing)[0])}
    return own


def _look(thing: object, deep: bool = False) -> Any:
    """:func:`_print` of what *thing* holds, and its class; equal to nothing when it cannot be
    looked at.  *deep*: into the objects it holds too (a root; an object followed as a first
    argument is not: what it holds is followed on its own), and name by name, for
    :func:`_glance` to look at some of it."""
    global _odd
    try:
        if deep:
            return (id(type(thing)), _prints(_attributes(thing), True, True))
        return hash((id(type(thing)), _print(_attributes(thing), True, deep)))
    except Exception:  # noqa: BLE001 - a proxy to something gone, a `__dict__` that raises
        _odd += 1
        return -_odd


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


def _forget(ident: int) -> None:
    _ = _roots.pop(ident, None)
    _ = _sizes.pop(ident, None)
    _ = _old.pop(ident, None)
    _ = _fresh.pop(ident, None)


def _watch(thing: object) -> weakref.ref[Any]:
    ident = id(thing)
    return weakref.ref(thing, lambda _ref: _forget(ident))


def _itself(thing: object) -> object:
    return thing


def _called(thing: object) -> str:
    """A name for *thing* that the next run gives it too: its class, or itself if it is one."""
    try:
        kind: Any = thing if issubclass(type(thing), type) else type(thing)
        return f"{kind.__module__}.{kind.__qualname__}"
    except Exception:  # noqa: BLE001
        return "?"


def _leave(tests: Iterable[str], what: Iterable[str]) -> None:
    """*tests* left *what* changed for the tests after them."""
    for test in tests:
        _left.setdefault(test, set()).update(what)


def _one_of(tests: Iterable[str], thing: object) -> None:
    """One of *tests* changed *thing*, and nothing looked in between: each may have (a name
    under ``?``, which is no test's for sure)."""
    _leave(tests, ["?" + _called(thing)])


def _kind(path: str) -> str:
    """Whether *path* is there, and as what."""
    try:
        mode = _stat(path).st_mode
    except (OSError, ValueError):
        return "-"
    return "d" if stat_module.S_ISDIR(mode) else "f"


def _differs(known: list[Any]) -> bool:
    """Is the object of *known* no longer what it was when last looked at?  Looks."""
    thing = known[0]()
    if thing is None:
        return False
    was, known[1] = known[1], _look(thing, len(known) == 2)  # a root
    return bool(was != known[1])


def _holds(thing: object) -> Mapping[str, Any]:
    """:func:`_attributes`, but for what an abstract class was given: that is a copy of all
    the class holds, and :func:`_glance` asks for it only when something registered."""
    if _base(type(thing)) is None:
        own: Any = _class_dict(thing) if issubclass(type(thing), type) else _held(thing)
        if own is not None:
            return own
    return _attributes(thing)


def _sized(ident: int, thing: object) -> None:
    """Note, at a look at all of the root *thing*, what tells a name more from none."""
    try:
        if type(thing) is FunctionType:  # what it is made of, and how many attributes
            code, defaults, keywords = thing.__code__, thing.__defaults__, thing.__kwdefaults__
            given = (*(defaults or ()), *(keywords or {}).values())
            _sizes[ident] = (
                *(code, defaults, keywords, len(thing.__dict__)),
                frozenset(code.co_freevars) - _CLASS,
                any(type(item) not in _FLAT for item in given),
            )
        else:
            _sizes[ident] = len(_holds(thing))
    except Exception:  # noqa: BLE001 - cannot be looked at: every look is at all of it
        _ = _sizes.pop(ident, None)


def _again(ident: int, known: list[Any]) -> bool:
    """:func:`_differs` for a root: looks at all of it."""
    changed = _differs(known)
    thing = known[0]()
    if thing is not None:
        _sized(ident, thing)
    return changed


def _inner(name: str) -> bool:
    """Is the file *name* the runner's own or the standard library's, and not the project's?"""
    name = _normcase(name)
    if "site-packages" in name or name.startswith(_normcase(_top)):
        return False
    return name.startswith((_normcase(_here), _stdlib)) or name[:8] == "<frozen "


def _reach(code: CodeType) -> frozenset[str]:
    """The names *code* can get at something by: the globals and attributes it names, the
    variables it shares with the functions around it, and the names it spells in a string
    (``getattr(module, "LIMIT")``, ``patch("package.module.LIMIT")``)."""
    names = {*code.co_names, *code.co_freevars, *code.co_cellvars}
    for const in code.co_consts:
        if type(const) is str and len(const) <= 128 and _DOTTED.match(const):
            names.update(const.split("."))
    return frozenset(names)


def _glance(ident: int, known: list[Any], names: set[str]) -> bool:
    """Is the root of *known* no longer what it was, as far as code that gets at things by
    *names* can have changed it?  Looks at that much of it: what it holds under one of them,
    all of it if it holds a name more, a call looked a name up on it, or it is a container
    (reached as an argument, by no name).  A function: all of it if it ran, else its
    variables, attributes or defaults where one of them is named.

    ponytail: what is changed with no name to go by and no call that asks (compiled code of
    another package, ``thing.__dict__[name]`` with a name not written there, an object held
    under another name four levels down) waits for the next look at everything, and is then
    one of the tests' since the last one."""
    thing = known[0]()
    if thing is None:
        return False
    was = known[1]
    size = _sizes.get(ident)
    if type(was) is not tuple or size is None or ident in _asked or was[0] != id(type(thing)):
        return _again(ident, known)
    try:
        parts = cast("dict[str, int]", was[1])
        if type(thing) is FunctionType:
            code, defaults, keywords, count, free, mutable = size
            if (
                code is not thing.__code__
                or defaults is not thing.__defaults__
                or keywords is not thing.__kwdefaults__
                or len(thing.__dict__) != count
                or id(code) in _starts
            ):
                return _again(ident, known)
            keys: set[str] = set()
            if not names.isdisjoint(free):
                keys.add("cells")
            if not names.isdisjoint(thing.__dict__):
                keys.add("attributes")
            if mutable and not names.isdisjoint(_MADE):
                keys.update(("defaults", "kwdefaults"))
            held = _attributes(thing) if keys else {}
        else:
            held = _holds(thing)
            if len(held) != size:
                return _again(ident, known)
            keys = names.intersection(parts)
            if "" in parts:
                if not issubclass(type(thing), type):
                    keys.add("")  # a container itself
                elif "register" in names:  # what an abstract class was given
                    return _again(ident, known)
        if not keys:
            return False
        now = {key: hash(_shape(held[key], _DEPTH, [_ROOM, True])) for key in keys}
        if all(parts[key] == value for key, value in now.items()):
            return False
    except Exception:  # noqa: BLE001 - a name gone, changing under another thread
        return _again(ident, known)
    known[1] = (was[0], {**parts, **now})
    return True


def _some(
    name: str, held: dict[str, Any], names: set[str]
) -> tuple[dict[str, int], dict[str, int]] | None:
    """The prints and the binds of the module *name*, looked at again under *names* only;
    ``None``: all of it has to be looked at (a name more or gone, a call that asked it)."""
    was, bound = _globals.get(name), _bound.get(name)
    if was is None or bound is None or "" in was or id(held) in _asked:
        return None
    if len(held) != _sizes.get(id(held)):
        return None
    keys, rebinds = names.intersection(was), names.intersection(bound)
    if not keys and not rebinds:
        return was, bound
    now, binds = dict(was), dict(bound)
    try:
        for key in keys:
            value = held[key]
            if issubclass(type(value), ModuleType):
                return None
            now[key] = hash(_shape(value, _DEPTH, [_ROOM, True]))
        for key in rebinds:
            value = held[key]
            if not issubclass(type(value), ModuleType):
                return None
            binds[key] = id(value)
    except Exception:  # noqa: BLE001 - a name gone, changing under another thread
        return None
    return now, binds


def _meet(thing: object, from_before: bool) -> None:
    """*thing* is a call's first argument, not met since the last :func:`_settle`.

    *from_before*: this call is not the Python constructor making it, so the object is taken
    as made before recording saw this test (one made in the test without a constructor in
    Python, and changed there, counts as left behind: that costs speed only)."""
    ident = id(thing)
    known = _old.get(ident)
    if known is None:
        _fresh[ident] = (_watch(thing), _look(thing) if from_before else None)
        return
    _met.add(ident)
    if _differs(known):  # changed by tests that called nothing on it: any of them since
        _one_of(_ran[known[2] :], thing)


def _root(value: object, wide: bool) -> None:
    """Look at *value* after every test from now on: it outlives them.  *wide*: a wide
    fixture's value, else one in a module's globals or a class (where a container is looked
    at with its holder)."""
    kind = type(value)
    if wide and issubclass(kind, type):
        _class(cast("type", value))
    if id(value) in _roots or kind in _FLAT or issubclass(kind, (ModuleType, type)):
        return
    if kind is FunctionType:
        function = cast("FunctionType", value)
        mutable = any(_base(type(d)) is not None for d in function.__defaults__ or ())
        closed = not _CLASS.issuperset(function.__code__.co_freevars)
        if not closed and function.__kwdefaults__ is None and not mutable:
            return  # holds nothing but attributes: looked at with what holds it (`_shape`)
    elif not wide and _base(kind) is not None:
        return
    logger = getattr(sys.modules.get("logging"), "Logger", None)
    if logger is not None and issubclass(kind, logger):
        return  # fills a cache as it logs; what matters of it: `_interpreter`
    if not wide and not _flags(kind) & (1 << 9) and _held(value) is None:
        return  # not a class in Python, and no attributes: a descriptor, compiled code's own
    try:
        reference: Any = _watch(value)
    except TypeError:  # no weak reference to a dict, or to an object with `__slots__`
        reference = functools.partial(_itself, value)
    _roots[id(value)] = [reference, _look(value, True)]
    _sized(id(value), value)
    _ = _old.pop(id(value), None)


@_guarded
def root(value: object) -> None:
    """*value* is a wide fixture's: from before every test that uses it."""
    _root(value, True)


def _class(klass: type) -> None:
    """Root *klass*, the classes defined inside it and the functions in it that hold something."""
    if id(klass) in _roots:
        return
    try:
        _roots[id(klass)] = [_watch(klass), _look(klass, True)]
    except TypeError:
        return
    _sized(id(klass), klass)
    for value in list(_class_dict(klass).values()):
        if type(value) in (staticmethod, classmethod):
            value = value.__func__
        if issubclass(type(value), type):
            if value.__qualname__.startswith(klass.__qualname__ + "."):
                _class(value)
        else:
            _root(value, False)


def _file(module: object) -> str:
    file = (_held(module) or {}).get("__file__")
    return file if type(file) is str else ""


def _spec(module: object) -> object:
    return (_held(module) or {}).get("__spec__")


def _take(name: str, held: Mapping[str, Any]) -> None:
    """Root what the module *name* holds in its globals *held*, and the classes it defines."""
    _rooted.add(name)
    for key, value in list(held.items()):
        if issubclass(type(value), type):
            if _class_dict(value).get("__module__") == name:
                _class(value)
        elif key not in ("__spec__", "__loader__"):  # the import system's: it finishes them later
            _root(value, False)


def _interpreter() -> dict[str, Any]:
    """The interpreter's own state that project code changes for the tests after it, read like
    a module's globals: the environment, the working directory, the arguments, where imports
    look, the modules made by hand, the builtins, the hooks and limits, the warning filters,
    the loggers that are not as new (and their handlers), what abstract classes were given.

    ponytail: this list.  What another package or the rest of the standard library keeps
    in its own modules and classes is not seen."""
    made = [
        (name, id(module)) for name, module in list(sys.modules.items()) if _spec(module) is None
    ]
    held: dict[str, Any] = {
        "environ": getattr(os.environ, "_data", None),
        "path": sys.path,
        "meta_path": sys.meta_path,
        "path_hooks": sys.path_hooks,
        "builtins": vars(builtins),
        "made": hash(frozenset(made)),
        "filters": getattr(sys.modules.get("warnings"), "filters", None),
        "argv": sys.argv,
        "limits": (
            sys.getrecursionlimit(),
            gc.isenabled(),
            gc.get_threshold(),
            sys.get_int_max_str_digits(),
        ),
        "hooks": (sys.excepthook, sys.displayhook, sys.gettrace(), sys.getprofile()),
        "zone": time.tzname,
    }
    with contextlib.suppress(OSError):
        held["cwd"] = _getcwd()
    loaded = sys.modules.get
    if (module := loaded("socket")) is not None:
        held["timeout"] = module.getdefaulttimeout()
    if (module := loaded("_locale")) is not None:
        held["locale"] = module.setlocale(module.LC_ALL)
    if (module := loaded("signal")) is not None:
        held["signals"] = (module.getsignal(module.SIGINT), module.getsignal(module.SIGTERM))
    if (module := loaded("decimal")) is not None:
        context = module.getcontext()
        held["decimal"] = (
            *(context.prec, context.rounding, context.Emin, context.Emax, context.clamp),
            *sorted(sign.__name__ for sign, on in context.traps.items() if on),
        )
    if _registry is not None and (module := loaded("_collections_abc")) is not None:
        held["registered"] = [
            len(_registry(value)[0])
            for value in list(vars(module).values())
            if type(value) is abc.ABCMeta
        ]
    root_logger = getattr(sys.modules.get("logging"), "root", None)
    if root_logger is not None:
        held["levels"] = getattr(sys.modules.get("logging"), "_levelToName", None)
        held["disable"] = root_logger.manager.disable
        for name, logger in [("", root_logger), *list(root_logger.manager.loggerDict.items())]:
            handlers = getattr(logger, "handlers", None)
            level = getattr(logger, "level", 0)
            off = getattr(logger, "disabled", False) or not getattr(logger, "propagate", True)
            if handlers or level or off or getattr(logger, "filters", None):
                held["log " + name] = (handlers, level, off, getattr(logger, "filters", None))
    return held


def _roots_changed(everything: bool = False, between: bool = False) -> set[str]:
    """The roots, project modules' globals and interpreter's state that are no longer what
    they were, by a name the next run gives them too.

    ponytail: every one after every test, which is most of what recording costs where there
    are thousands of classes (0.3 to 0.8 s a test with 7,900 roots).  The upgrade is the
    same look made faster (:func:`_shape` in compiled code), not a narrower one:
    ``RUSTEST_AFFECTED_LOOK=names`` tries that (after each test only what the code that ran
    reaches by a name, :func:`_glance`, and everything every 64 tests, pinned on all of
    them; between tests nothing where the runner's own code ran alone) and a review found
    what it misses: an object reached by a name bound earlier (``add = REGISTRY.append``,
    a cached accessor), keyword names, the rest of a test after ``getfixturevalue``.  It is
    there to measure with, and is not documented for users."""
    if _LOOK != "names":
        return _passed(None)
    names: set[str] = set()
    for ident in list(_starts):
        names.update(_codes.get(ident, (None, ()))[1])
    for ident in list(_asked):  # a name looked up on a class is found on its bases
        known = _roots.get(ident)
        thing = known[0]() if known is not None else None
        if thing is not None and issubclass(type(thing), type):
            _asked.update(map(id, _mro(thing)))
    loaded = sys.modules
    _asked.update(id(held) for name, held in _modules if id(loaded.get(name)) in _asked)
    clock = _TIME[0]
    due = everything or _everywhere or len(_ran) - _whole[0] >= 64
    changed = _passed(names, not between or _outside or bool(_asked))
    if due:
        began = clock()
        since = _ran[int(_whole[0]) :]
        more = _passed(None) - changed
        if since in ([], [_test]):
            changed |= more  # looked at before this test, or before what ran since no test
        elif more:
            _leave(since, ["?" + what for what in more])
        _whole[:] = [len(_ran), clock(), clock() - began]
    return changed


def _passed(names: set[str] | None, roots: bool = True) -> set[str]:
    """What :func:`_roots_changed` finds changed, looking at what *names* reach (``None``: at
    everything).  *roots*: at the roots too, not at the modules and the interpreter alone."""
    global _imported
    changed: set[str] = set()
    for ident, known in list(_roots.items()) if roots else ():
        if _again(ident, known) if names is None else _glance(ident, known, names):
            changed.add(_called(known[0]()))
        if type(known[0]) is functools.partial and sys.getrefcount(known[0].args[0]) <= 2:
            del _roots[ident]  # held here alone: its fixture is over
            _ = _sizes.pop(ident, None)
    if _imported != len(sys.modules):
        _imported = len(sys.modules)
        _modules[:] = [
            (name, held)
            for name, module in list(sys.modules.items())
            if (_own.get(_file(module)) or "<")[:1] != "<" and (held := _held(module)) is not None
        ]
    for name, held in [("", _interpreter()), *_modules]:
        some = _some(name, held, names) if name and names is not None else None
        if some is None:
            now = _prints(held, False)
            binds = _binds(held) if name else {}
            _sizes[id(held)] = len(held)
        else:
            now, binds = some
        named = _bound.get(name, binds)
        rebound = [key for key, to in binds.items() if named.get(key, to) != to]
        was = _globals.get(name)
        if was != now or rebound:
            # A module first seen while a test runs is that test's doing, like a global it
            # set (one imported under the recording is first seen as its import ends).
            if was is not None or _test is not None:
                label = f"module {name}" if name else "the interpreter's state"
                before = was or {}
                keys = [k for k in now.keys() | before.keys() if now.get(k) != before.get(k)]
                if was is None:
                    changed.add(label)
                else:  # which of its globals: another test leaving another is another matter
                    changed.update(f"{label}: {key}" for key in [*keys, *rebound])
            _globals[name] = now
            _rooted.discard(name)
        _bound[name] = binds
        if name and name not in _rooted:
            _take(name, held)
    return changed


def _settle(everything: bool = False, between: bool = False) -> None:
    """The end of a test, or of an import or a wide fixture's setup (:data:`_test` is ``None``):
    did it change an object that outlives it?  Then it left something behind."""
    changed = _roots_changed(everything, between)
    met = list(_met)  # another thread's call may add to it
    for ident in met:
        known = _old.get(ident)
        if known is not None:
            if _differs(known):
                changed.add(_called(known[0]()))
            known[2] = len(_ran)
    _met.difference_update(met)
    for ident, (ref, was) in list(_fresh.items()):
        thing = ref()
        if thing is not None and ident not in _roots:
            now = _look(thing)
            if was is not None and now != was:
                changed.add(_called(thing))
            _old[ident] = [ref, now, len(_ran)]
    _fresh.clear()
    if changed and _test is not None:
        _leave([_test], changed)


def state(path: str) -> str:
    """What the file or directory *path* is, cheaply: a file's time and size, a directory's
    entries (its own time moves when a cache directory appears in it)."""
    try:
        names = _listdir(path)
    except OSError:
        return repr(stamp(path))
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
    try:
        kept = importlib.util.cache_from_source(path)
        for name in glob.glob(glob.escape(kept[:-4]) + "*.pyc"):  # and the `-O` ones
            os.unlink(name)
    except (OSError, ValueError, NotImplementedError):
        pass


def _alive(pid: int) -> bool:
    """Is the process *pid* still running?  One not yet waited for counts."""
    try:
        if sys.platform == "win32":
            import _winapi

            handle = _winapi.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            try:
                return _winapi.GetExitCodeProcess(handle) == 259  # STILL_ACTIVE
            finally:
                _winapi.CloseHandle(handle)
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return sys.platform != "win32"  # there: no such process; elsewhere: someone else's
    return True


def _installed(path: str) -> bool:
    """Is *path* Python's own or an installed package's, and so not compared file by file?
    Under the rootdir, only where this interpreter installs (a tree named ``site-packages``
    among a packaging tool's test data is the project's)."""
    if path.startswith(_library):
        return True
    if not any(site in path for site in _SITE):
        return False
    return not path.startswith(_top) or path.startswith(_prefixes)


def _find_keepers(path: str) -> None:
    """Note the functions of *path* under a decorator named like a cache (:data:`_keeps`).

    ponytail: by the decorator's name; one under another name is seen only by what it leaves
    behind (:func:`_settle`).
    """
    try:
        source = Path(path).read_bytes()
        if not _KEEPING.search(source):
            return  # nearly every file: no parse
        tree = ast.parse(source)
    except (OSError, SyntaxError, ValueError, RecursionError):
        return

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + child.name
                if any(
                    _KEEPING.search(b"@" + ast.unparse(d).encode()) for d in child.decorator_list
                ):
                    _keeps.add((path, name))
                walk(child, name + ".<locals>.")
            elif isinstance(child, ast.ClassDef):
                walk(child, prefix + child.name + ".")
            else:
                walk(child, prefix)

    walk(tree, "")


def start(rootdir: str) -> bool:
    """Start recording; ``False`` when the process has no ``sys.monitoring`` tool id to spare."""
    _ = os.environ.pop("RUSTEST_AFFECTED_POOL", None)  # the engine's, not the tests' children's
    global _here, _stdlib, _temporary, _library, _directory, _top, _prefixes
    _directory = os.environ.pop(ENV, "") or _directory
    monitoring = sys.monitoring
    ours = globals()
    own = _here = _real(os.path.dirname(__file__)) + os.sep
    # Not the interpreter's prefix: a project can live in it (a virtual environment made in
    # the project's directory, an image that installs into `/usr`).
    prefixes = {_real(p) + os.sep for p in (sys.prefix, sys.base_prefix)}
    _prefixes = tuple(prefixes)
    library = _library = tuple(
        {
            _real(sysconfig.get_path(name)) + os.sep
            for name in ("stdlib", "platstdlib", "purelib", "platlib")
        }
        - prefixes
        | {own}
    )
    root = _top = _real(rootdir) + os.sep
    began = _now()
    temporary = _temporary = _normcase(os.path.realpath(tempfile.gettempdir())) + os.sep
    stdlib = _stdlib = _normcase(os.path.dirname(os.__file__)) + os.sep
    devices = ("\\\\.\\",) if sys.platform == "win32" else ("/proc/", "/sys/", "/dev/")
    marks = {
        stdlib + "random.py": _DICE,
        stdlib + "subprocess.py": _PROCESS,
        os.path.join(stdlib, "multiprocessing", "process.py"): _PROCESS,
        stdlib + "linecache.py": _LINES,
        os.path.join(stdlib, "logging", "__init__.py"): _LINES,
        stdlib + "shutil.py": _COPIED,
        stdlib + "genericpath.py": _PROBED,
        stdlib + "warnings.py": _LINES,
        stdlib + "_py_warnings.py": _LINES,
        own + "_warnings.py": _LINES,
        own + "_code.py": _LINES,
        os.path.join(stdlib, "concurrent", "interpreters", "__init__.py"): _PROCESS,
    }
    # The standard library starts a process to ask the system something: no code of the project.
    probes = tuple(
        stdlib + name for name in ("platform.py", "uuid.py", "_osx_support.py", "ctypes")
    )

    # Hypothesis's engine, which draws; its plugin asks the rest of it about every test.
    engine = os.path.join("hypothesis", "internal", "conjecture", "")

    def chance(path: str) -> bool:
        return any(site + engine in path for site in _SITE)

    def plain(path: str) -> bool:
        """Could *path* be somebody's data: not Python's, an installed package's or a tool's?"""
        if path.startswith(library) or path.startswith(devices) or path.endswith(".pyc"):
            return False
        if (path + os.sep).startswith(root):
            return _TOOLS.isdisjoint(path[len(root) :].split(os.sep))
        return not _installed(path)

    # The standard library's modules that are frozen into some Pythons, by what they mean.
    frozen = {"<frozen genericpath>": _PROBED, "<frozen linecache>": _LINES}

    def testing() -> bool:
        """Is it a test that runs now, and not an import or a wide fixture?"""
        return _current is not _loading and _current is not _shared

    def unseen(path: str, asked: bool) -> bool:
        """Was *path* written since this run began (made, when it is only *asked* about)?
        Then by something not seen, when no test is known to have (a child process, a
        database, another worker's test)."""
        try:
            found = _stat(path)
        except (OSError, ValueError):
            return False
        born = cast("float | None", getattr(found, "st_birthtime", None))
        if born is None:  # its entry changed: made, written, a copy that keeps the time
            if asked and stat_module.S_ISDIR(found.st_mode):
                return False  # ponytail: whenever something came or went in it
            born = found.st_ctime
        return max(born, 0 if asked else found.st_mtime) >= began

    def note(path: str, name: str, *known: str | None) -> None:
        """What runs now goes by *path*: by what it holds (*name* is ``_OPENED``), or by
        whether it is there.  *known*: who made it, when that was asked before this."""
        writer = known[0] if known else made(path)
        test = testing()
        if test and writer == _test:
            return  # its own: what it holds is what the test ran
        value = state(path) if name is _OPENED else _kind(path)
        # Not known to be written here (in a directory a fixture made is not by the fixture;
        # that the directory is there is).
        ours = path in _writer or (name is _PROBED and path in _dirs)
        unknown = writer is None or (writer == "" and not ours)
        if unknown and value != "-" and unseen(path, name is _PROBED):
            writer = "?"
        if writer is not None:
            if test and writer:
                _current.add(_number((_LEFT, "", "")))  # what another test left there
            if not (path + os.sep).startswith(root):
                return  # made by this run: nothing from before it to compare with
        elif path.startswith(temporary) and not (path + os.sep).startswith(root):
            if name is _PROBED or _is(path, stat_module.S_ISDIR):
                # From before the run, in the system's temporary directory: what is there
                # changes by itself (another run's folders, which a fixture sweeps).  What
                # a file there holds is still gone by.
                return
        number = _number((path, name, value))
        _current.add(number)
        if _keeping and _current is not _loading and kept(1):
            _loading.add(number)  # read once, for every test that uses what was made of it

    def wrote(target: object, folder: bool = False) -> None:
        """*target* is made by what runs now, by a route no ``open`` shows."""
        if isinstance(target, (str, bytes, os.PathLike)):
            path = _real(_fsdecode(target))
            (_dirs if folder else _writer)[path] = (_test or "") if testing() else ""
            if not folder and (path + os.sep).startswith(root) and plain(path):
                _wrote.add(path)

    def made(path: str) -> str | None:
        """The test that wrote *path* or made a directory above it, in this process; empty
        for an import or a wide fixture; ``None`` when it is from before the run."""
        maker = _writer.get(path)
        while maker is None:
            maker = _dirs.get(path)
            parent = os.path.dirname(path)
            if parent == path:
                break
            path = parent
        return maker

    def place(name: str, frame: Any) -> str:
        if name.startswith("<"):
            return frozen.get(name, "")
        path = _real(name)
        if path in marks:
            return marks[path]
        if path.startswith(stdlib + "pathlib"):
            return _PROBED
        if chance(path):
            return _CHANCE
        if _installed(path):
            return ""
        if path.startswith(temporary) and not path.startswith(root) and "pytest-of-" in path:
            return ""  # written by a test
        whole = not path.endswith(".py")
        loaded = frame.f_globals.get("__file__")
        if isinstance(loaded, str) and loaded.endswith(".pyc"):
            # A module without its source: the file it was loaded from, whatever file its
            # code names.
            path, whole = _real(loaded), True
        if not _is(path):
            # A module without its source (a `.pyc` alone): the file it was loaded from.
            path, whole = _real(str(frame.f_globals.get("__file__") or name)), True
            if not _is(path) or _installed(path):
                return ""
        if whole:
            # A template's code, a script without a suffix: no functions to compare (and the
            # interpreter may never open the file again), so the whole file counts.
            return f"?{_number((path, _OPENED, state(path)))}"
        _stamps[path] = stamp(path)
        _find_keepers(path)
        return path

    def kind(of: type) -> int:
        """How instances of *of* are followed (:data:`_kinds`)."""
        if issubclass(of, ModuleType) or of.__weakrefoffset__ == 0:
            return 0
        file = _file(sys.modules.get(of.__module__))
        path = _real(file) if file else stdlib
        if path.startswith(own) or f"{os.sep}_pytest{os.sep}" in path:
            return 0
        if path.startswith(stdlib) and not any(site in path for site in _SITE):
            # The standard library changes its own objects in code no project function is
            # called from (a logger's handlers and level cache): followed only as roots.
            return 0
        return 2 if isinstance(getattr(of, "__init__", None), FunctionType) else 1

    def reading(frame: Any) -> bool:
        """Is it the project's own code that called ``linecache`` (not a traceback being
        written, not ``inspect``)?"""
        back = frame.f_back
        while back is not None and _own.get(back.f_code.co_filename) is _LINES:
            back = back.f_back
        called = _own.get(back.f_code.co_filename, "") if back is not None else ""
        return bool(called) and called[:1] not in "<?"

    def source(target: object, whole: bool = False) -> None:
        """*target* is read by what runs now, by a route no ``open`` shows.  *whole*: with
        all that is under it."""
        if isinstance(target, (str, bytes, os.PathLike)):
            path = _real(_fsdecode(target))
            if not plain(path):
                return
            if whole and _is(path, stat_module.S_ISDIR):
                tree(path)
            else:
                note(path, _PROBED if _kind(path) == "-" else _OPENED)

    def probe(target: object) -> None:
        """What runs now asks whether *target* is there."""
        if isinstance(target, (str, bytes, os.PathLike)):
            path = _real(_fsdecode(target))
            if plain(path):
                note(path, _PROBED)

    def tree(top: str) -> None:
        """Every file and directory under *top* is read by what runs now.

        ponytail: the first 10,000."""
        todo, seen = [top], 0
        while todo and seen < 10_000:
            path = todo.pop()
            note(path, _OPENED)
            seen += 1
            if _is(path, stat_module.S_ISDIR):
                with contextlib.suppress(OSError):
                    todo.extend(os.path.join(path, name) for name in _listdir(path))

    inspect_py = stdlib + "inspect.py"

    def inspecting(frame: Any) -> bool:
        """Is it ``inspect`` asking for a file's lines (``getsource`` of a function that may
        never have run), on the project's behalf, and not a traceback being written?"""
        asked = False
        while frame is not None and _normcase(frame.f_code.co_filename) == inspect_py:
            asked, frame = True, frame.f_back
        if not asked or frame is None:
            return False
        name = _normcase(frame.f_code.co_filename)
        return not name.startswith(own) and f"{os.sep}_pytest{os.sep}" not in name

    def probing(frame: Any) -> bool:
        """Is it the standard library asking the system something (``platform``, ``uuid``,
        ``ctypes.util``), and not the project, that starts a process here?"""
        while frame is not None:
            if _normcase(frame.f_code.co_filename).startswith(probes):
                return True
            frame = frame.f_back
        return False

    def started(code: CodeType, _offset: int) -> Any:
        try:
            # A thread still in here when the recording moves on must not turn the event off
            # for whoever is recorded next.
            epoch = _epoch
            ident = id(code)
            if ident not in _starts:  # what it can reach by a name: `_glance`
                known = _codes.get(ident)
                if known is None:
                    known = _codes[ident] = (code, _reach(code), _inner(code.co_filename))
                _starts.add(ident)
                if not known[2]:
                    global _outside
                    _outside = True
            name = code.co_filename
            path = _own.get(name)
            if path is None:
                frame = _getframe(1)
                path = _own[name] = place(name, frame)
                if code.co_name == "<module>" and path in _stamps:
                    # Under which name: a test can take it out of `sys.modules` again.
                    began = frame.f_globals.get("__name__")
                    if type(began) is str:
                        _began[began] = path if _began.get(began, path) == path else ""
            making = code.co_argcount and code.co_name == "__init__"
            if code.co_argcount:
                first = _getframe(1).f_locals.get(code.co_varnames[0])
                try:
                    follow = _kinds.get(type(first))
                except TypeError:  # a class that cannot be hashed
                    follow = 0
                if follow is None:
                    follow = _kinds[type(first)] = kind(type(first))
                if follow and not (id(first) in _roots or id(first) in _met or id(first) in _fresh):
                    _meet(first, follow == 1 or not making)
            if path[:1] == "<":  # a marker
                name = code.co_qualname
                if path is _DICE:
                    if name == "Random.seed":
                        _seeding(_getframe(1).f_locals)
                        return None  # every seeding is seen
                    return monitoring.DISABLE
                if path is _CHANCE:
                    if _current is not _loading and _current is not _shared:
                        _current.add(_number((path, "", "")))
                    return monitoring.DISABLE if epoch == _epoch else None
                if name not in _CALLS:
                    return monitoring.DISABLE
                frame = _getframe(1)
                if path is _PROBED:
                    asked = frame.f_locals.get(code.co_varnames[0]) if code.co_argcount else None
                    if machinery(False):  # the runner looks for every test file
                        pass
                    elif name == "Path.copy":  # may open nothing Python sees
                        source(asked, True)
                        wrote(
                            frame.f_locals.get("target"),
                            _is(_real(str(asked)), stat_module.S_ISDIR),
                        )
                    else:
                        (source if name in _SIZED else probe)(asked)
                elif path is _COPIED:
                    src, dst = frame.f_locals.get("src"), frame.f_locals.get("dst")
                    source(src)
                    if isinstance(src, (str, os.PathLike)) and isinstance(dst, (str, os.PathLike)):
                        to = _fsdecode(dst)
                        if _is(_real(to), stat_module.S_ISDIR):
                            to = os.path.join(to, os.path.basename(_fsdecode(src)))
                        wrote(to)
                elif path is _LINES:
                    if name == "catch_warnings.__init__":
                        # Recorded warnings carry their lines.  Not the runner's own records.
                        back = frame.f_back
                        mute = back is None or _normcase(back.f_code.co_filename).startswith(own)
                        if mute or not frame.f_locals.get("record"):
                            return None
                    elif name != "Logger.findCaller" and (
                        inspecting(frame.f_back) or (name == "getlines" and reading(frame))
                    ):
                        source(frame.f_locals.get("filename"))
                    _current.add(_number((path, "", "")))
                elif name == "Popen.__del__":
                    process = frame.f_locals.get("self")
                    if getattr(process, "returncode", 0) is None:
                        _orphans.add(int(getattr(process, "pid", 0)))
                elif not probing(frame):
                    # While it lives, the tests after this one run its code unseen (a pool, a
                    # server).  Started while importing or by a wide fixture: every test's.
                    with contextlib.suppress(TypeError):
                        _children.append(weakref.ref(frame.f_locals.get("self")))
                    _current.add(_number((path, "", "")))
                return None  # every one of these calls is seen
            if path[:1] == "?":
                _current.add(int(path[1:]))
            elif path:
                global _keeping
                name = code.co_qualname
                number = _number((path, name, ""))
                _current.add(number)
                if _current is _loading:
                    pass
                elif name == "<module>" or (path, name) in _keeps:
                    _free.pop(_thread.get_ident(), None)  # what it calls is under it
                    _loading.add(number)
                    if name == "<module>":
                        _lazy.add(path)
                        if _tool is not None:  # looked at as its import ends: `returned`
                            monitoring.set_local_events(_tool, code, events.PY_RETURN)
                    if not _keeping:
                        # Once a test: turning them on stops every thread, and a suite of
                        # cached properties starts thousands of these.
                        _keeping = True
                        _free.clear()
                        monitoring.restart_events()  # what the test called before may run again for it
                    return None  # every start of one is seen: `_free` is right by it
                elif _keeping and number not in _loading:
                    # ponytail: a call seen every time from here to the test's end (3 µs:
                    # a loop of 300,000 calls takes a second).  Turning the event off
                    # needs it back on at the next cached call, which stops every thread.
                    free = _free.setdefault(_thread.get_ident(), set())
                    back = id(_getframe(1).f_back)
                    if back in free or not kept():
                        free.add(back)  # the caller is under none: no walk for its next call
                        return None  # may yet run under one of them: seen until it does
                    _loading.add(number)  # later tests use the result without calling this
            if making or epoch != _epoch:
                return None  # every object's making is seen
            return monitoring.DISABLE
        except Exception:  # noqa: BLE001 - never the test's problem
            _fail()
            return monitoring.DISABLE

    def returned(code: CodeType, _offset: int, _value: object) -> Any:
        """A module imported by a test has run: what it is now is what the test is held to
        (importing it is not changing it)."""
        try:
            held = _getframe(1).f_globals
            name = held.get("__name__")
            if code.co_name == "<module>" and isinstance(name, str) and name not in _globals:
                _globals[name] = _prints(held, False)
                _bound[name] = _binds(held)
                _take(name, held)
        except Exception:  # noqa: BLE001
            _fail()
        return monitoring.DISABLE

    builtin = type(len)
    slots = (type(object.__getattribute__), type(object().__getattribute__))
    looking = frozenset({getattr, hasattr, dir, vars, setattr, delattr, globals, locals})
    asking_all = ("__getattribute__", "__getattr__", "__setattr__", "__delattr__", "__dir__")
    getters: tuple[object, ...] = ()
    with contextlib.suppress(Exception):
        import operator

        # ... and what finds every object there is, whatever names it
        getters = (operator.attrgetter, operator.methodcaller, gc.get_objects, gc.get_referrers)
    unpickler: type | None = None
    loads: object = None
    mine: list[bytes] = []  # the project's modules by their first names, as pickled data has them
    counted = [0]
    with contextlib.suppress(Exception):
        import _pickle

        # ... and what makes objects of the classes its data names
        getters = (*getters, _pickle.load)
        unpickler = _pickle.Unpickler
        loads = _pickle.loads
    running = (eval, exec)
    formats = (str.format, str.format_map)
    # The standard library's own that run text the project hands them.
    texts = tuple(stdlib + name for name in ("doctest.py", "timeit.py", "code.py"))
    missing = monitoring.MISSING
    this = started.__code__.co_filename
    runner = this[: -len("_affected.py")] + "_worker.py"
    proxies = (weakref.ProxyType, weakref.CallableProxyType)
    modules: dict[str, tuple[int, ...]] = {}
    anywhere = (_NAMES, "", "")

    def space(thing: object) -> tuple[int, ...]:
        """Where a name looked up on *thing* can be found (:data:`_spaces`)."""
        kind = type(thing)
        if issubclass(kind, ModuleType):
            file = _file(thing)
            numbers = modules.get(file)
            if numbers is None:
                path = _real(file) if file else ""
                if path not in _stamps:
                    return ()
                numbers = modules[file] = (_number((path, _NAMES, "")),)
            return numbers
        if not issubclass(kind, type):
            if kind is super or kind in proxies:
                return (_number(anywhere),)  # stands for another object, which is not seen
            thing = kind
        klass = cast("type", thing)
        try:
            return _spaces[klass]
        except KeyError:
            pass
        except TypeError:  # a class that cannot be hashed
            return (_number(anywhere),)
        found: list[int] = []
        for base in _mro(klass):
            if _flags(base) & (1 << 9):  # made in Python
                home = _class_dict(base).get("__module__")
                file = _file(sys.modules.get(home)) if type(home) is str else ""
                path = _real(file) if file else ""
                if path in _stamps:
                    # one made inside a function: in what that function does
                    outer, inside, _ = _qualname(base).partition(".<locals>")
                    found.append(_number((path, outer if inside else f"{_NAMES} {outer}", "")))
        _spaces[klass] = numbers = tuple(found)
        return numbers

    def called(code: CodeType, _offset: int, target: object, first: object) -> Any:
        """A call is about to be made: of something that looks a name up?  Then whoever runs
        is held to the names there are where it looks (:data:`_NAMES`), not only to the
        functions it reaches."""
        try:
            epoch = _epoch
            kind = type(target)
            if kind is builtin and target in looking:
                if code.co_filename == this:
                    return monitoring.DISABLE  # the recorder, looking for the record
                if code.co_filename == runner and target is not dir and target is not vars:
                    # The runner asking what it found whether it is a fixture, a test, marked:
                    # names no project function has (`_narrow`).  Where it lists what a file
                    # or a class holds (a conftest, a plugin, a test class and its bases), it
                    # looks for the project's names like anyone.
                    return monitoring.DISABLE
                if first is missing:
                    # `globals()` anywhere; `vars()`, `dir()`, `locals()` where a module or
                    # a class is being made (in a function: its own variables)
                    names = code.co_names
                    whole = code.co_name == "<module>" or target is globals
                    if whole:
                        _asked.add(id(_getframe(1).f_globals))
                        path = _own.get(code.co_filename, "")
                        if path and path[:1] not in "<?":
                            _current.add(_number((path, _NAMES, "")))
                        return None
                    if "__qualname__" in names and "__module__" in names:
                        _current.add(_number(anywhere))
                        return None
                    return monitoring.DISABLE  # a function's own variables
                _current.update(space(first))
                _asked.add(id(first))
                _asked.add(id(type(first)))
                return None
            if kind is builtin and target in running:
                global _everywhere
                _everywhere = True  # for the look after the test: `_roots_changed`
                # Text run as code finds the names of the module it is run in, which is the
                # caller's unless it says otherwise (`vars(module)`: seen above).
                path = _own.get(code.co_filename, "")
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
                return monitoring.DISABLE if epoch == _epoch else None
            if kind in slots and getattr(target, "__name__", "") in asking_all:
                owner = getattr(target, "__self__", missing)
                asked = first if owner is missing else owner
                _current.update(space(asked))
                _asked.add(id(asked))
                _asked.add(id(type(asked)))
                return None
            if target is loads and type(first) in (bytes, bytearray):
                # Data names a class by its module: none of the project's, none looked up.
                if counted[0] != len(_began):
                    counted[0] = len(_began)
                    mine[:] = {name.partition(".")[0].encode() for name in list(_began)}
                if any(name in cast(bytes, first) for name in mine):
                    _current.add(_number(anywhere))
                return None
            if (
                target is loads
                or any(target is getter for getter in getters)
                or (type(first) is builtin and first in looking)
                or getattr(target, "__name__", "") == "__subclasses__"  # finds a new class
                or (unpickler is not None and type(getattr(target, "__self__", None)) is unpickler)
            ):
                _current.add(_number(anywhere))  # looks later, where this cannot see
                _everywhere = True
                return None
            if getattr(target, "__name__", "") in ("format", "format_map"):
                # A template that is not written there (read from a file, put together) can
                # name what any object it is given has: `"{cfg.LIMIT}".format(cfg=module)`.
                template = first if any(target is f for f in formats) else None
                if template is None and kind is builtin:
                    template = getattr(target, "__self__", None)
                if type(template) is str:
                    if template in code.co_consts:
                        return monitoring.DISABLE if epoch == _epoch else None
                    if _FIELD.search(template):
                        _current.add(_number(anywhere))
                    return None  # the next one through here may be another
            return monitoring.DISABLE if epoch == _epoch else None
        except Exception:  # noqa: BLE001 - never the test's problem
            _fail()
            return monitoring.DISABLE

    def thrown(code: CodeType, _offset: int, _exception: BaseException) -> None:
        """An exception thrown into a generator made earlier (``close()`` too): its code runs."""
        try:
            path = _own.get(code.co_filename) or ""
            if path[:1] == "?":
                _current.add(int(path[1:]))
            elif path and path[:1] != "<":
                _current.add(_number((path, code.co_qualname, "")))
        except Exception:  # noqa: BLE001
            _fail()

    def kept(depth: int = 2) -> bool:
        """Is the code starting now called by a module being imported, or under a cache?"""
        frame = _getframe(depth)
        while frame is not None:
            code = frame.f_code
            path = _own.get(code.co_filename, "")
            if path and (code.co_qualname == "<module>" or (path, code.co_qualname) in _keeps):
                return True
            frame = frame.f_back
        return False

    finders = ("pkgutil.py", os.path.join("importlib", "metadata"))

    def machinery(listing: bool) -> bool:
        """Is it the import system, a test runner or a traceback reading this, and not the
        project?  By who asked, through the standard library's own file helpers.  *listing*:
        a directory is looked into, not a file read."""
        frame: Any = _getframe(2)
        while frame is not None:
            name = _normcase(frame.f_code.co_filename)
            if name.startswith((own, "<frozen linecache>")):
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
                helper = name[len(stdlib) :]
                if helper == "linecache.py" or (listing and helper.startswith(finders)):
                    return True  # `linecache`: recorded where it is asked, in `started`
            elif not name.startswith("<frozen "):
                # Hypothesis reads sources to choose its examples: `_CHANCE`
                return f"{os.sep}_pytest{os.sep}" in name or chance(name)
            frame = frame.f_back
        return False

    asking: set[int] = set()

    def audited(event: str, args: tuple[Any, ...]) -> None:
        if _tool is None or event not in _AUDITED:
            return
        try:
            mine = _current is not _loading and _current is not _shared
            if event == "sys._getframe":
                # A test is handed a frame of the project's: its line number can be read off
                # it, so where the functions the test calls start counts for the test.
                # ponytail: not while importing (every class of some libraries asks there).
                if not mine:
                    return
                path = _own.get(args[0].f_code.co_filename, "")
                me = _thread.get_ident()
                if not path or path[:1] in "<?" or me in asking:
                    return
                asking.add(me)
                try:
                    asker = _getframe(1).f_globals
                finally:
                    asking.discard(me)
                runner = str(asker.get("__name__")).partition(".")[0]
                if asker is not ours and runner not in ("rustest", "_pytest", "pytest"):
                    _current.add(_number((_LINES, "", "")))
                return
            if event in _STARTED:
                if not probing(_getframe(1)):
                    _current.add(_number((_PROCESS, "", "")))
                return
            target = args[0] if args and args[0] is not None else "."
            if not isinstance(target, (str, bytes, os.PathLike)):
                return
            if event != "open" and _getframe(1).f_code is state.__code__:
                return  # this module looking, for the record
            if event in _MOVED:
                origin = args[0]
                if event == "os.symlink" and isinstance(args[1], (str, bytes, os.PathLike)):
                    origin = os.path.join(os.path.dirname(_fsdecode(args[1])), _fsdecode(origin))
                folder = _is(_real(_fsdecode(origin)), stat_module.S_ISDIR)
                source(origin, True)
                wrote(args[1], folder)
                return
            text = _fsdecode(target)
            if event == "sqlite3.connect":
                if text[:5] == "file:":
                    text = text[5:].partition("?")[0]
                if not text or text[:1] == ":":
                    return  # in memory
            path = _real(text)
            if event == "sqlite3.connect":
                _ = _bases_then.setdefault(path, stamp(path))
            if event == "os.mkdir":
                if _kind(path) == "-":  # asked before it is made: `exist_ok` asks for those there
                    _dirs[path] = (_test or "") if mine else ""
                return
            writer = made(path)
            under = (path + os.sep).startswith(root)
            if event == "open":
                mode, flags = args[1], args[2] if len(args) > 2 else 0
                if isinstance(mode, str):
                    writes = any(c in mode for c in "wax+")
                    reads = "r" in mode or ("a" in mode and "+" in mode)
                else:
                    access = flags & (os.O_WRONLY | os.O_RDWR)
                    writes = bool(access or flags & (os.O_CREAT | os.O_TRUNC | os.O_APPEND))
                    reads = access != os.O_WRONLY and not flags & (os.O_TRUNC | os.O_EXCL)
                if writes:
                    _writer[path] = (_test or "") if mine else ""
                    if under and plain(path):
                        _wrote.add(path)  # whoever reads it reads what a test left
                if not reads:
                    return
            if not plain(path):
                # Nobody's data, but for a tool's file another test wrote (the cache fixture).
                if under and mine and writer not in (None, "", _test) and not path.endswith(".pyc"):
                    _current.add(_number((_LEFT, "", "")))
                return
            if mine and writer == _test:
                return  # its own file: what it holds is what the test ran
            sought = event != "shutil.copytree" and (event != "open" or path.endswith(".py"))
            if sought and machinery(event != "open"):
                return  # imported, which is recorded by what it runs; or looked for, not read
            if event == "shutil.copytree":
                wrote(args[1], True)
                tree(path)
            else:
                note(path, _OPENED, writer)
        except Exception:  # noqa: BLE001 - never the test's problem
            _fail()

    events = monitoring.events
    for tool in (4, 3):
        try:
            monitoring.use_tool_id(tool, "rustest affected")
        except ValueError:
            continue
        # PY_RESUME, PY_THROW: a generator made by one test, or a fixture, and advanced,
        # closed or thrown into by another
        for event in (events.PY_START, events.PY_RESUME):
            _ = monitoring.register_callback(tool, event, started)
        _ = monitoring.register_callback(tool, events.PY_THROW, thrown)
        _ = monitoring.register_callback(tool, events.PY_RETURN, returned)
        _ = monitoring.register_callback(tool, events.CALL, called)
        monitoring.set_events(
            tool, events.PY_START | events.PY_RESUME | events.PY_THROW | events.CALL
        )
        sys.addaudithook(audited)
        global _tool
        _tool = tool
        return True
    return False


def _record(calls: set[int]) -> set[int]:
    """Record into *calls* from here on; answers where the recording went until now."""
    global _current, _keeping, _epoch, _everywhere, _outside
    before, _current, _keeping = _current, calls, False
    _epoch += 1
    _starts.clear()
    _asked.clear()
    _everywhere = _outside = False
    sys.monitoring.restart_events()
    return before


@_guarded
def switch(calls: set[int]) -> set[int]:
    """The end of a wide fixture's setup: record into *calls* again, which :func:`shared`
    answered.  What the setup made is from before the test, for :func:`_settle`."""
    global _fresh, _met, _test
    test, _test = _test, None
    _settle()
    _test = test
    if _waiting:
        _fresh, _met = _waiting.pop()
    return _record(calls)


def _seeding(local: Mapping[str, Any]) -> None:
    """``random.seed(a)`` is starting: with a seed, and nothing drawn since the last test
    ended, what the test draws from here is the same every time."""
    global _seeded
    inst: Any = getattr(sys.modules.get("random"), "_inst", None)
    if local.get("self") is inst and local.get("a") is not None:
        _seeded = _random.Random.getstate(inst) == _dice


def _drew() -> None:
    """Note on the test that just ended whether it moved ``random``'s own generator on."""
    global _dice, _seeded
    inst: Any = getattr(sys.modules.get("random"), "_inst", None)
    dice = None
    if inst is not None:
        dice = _random.Random.getstate(inst)
    if _current is not _loading and _current is not _shared:
        if dice != _dice and not _seeded:
            _current.add(_number((_CHANCE, "", "")))
        _seeded = False  # the test's, or the setup's before it
    _dice = dice


@_guarded
def begin(test_id: str) -> None:
    """What runs from here on is *test_id*'s."""
    global _test
    _drew()
    _settle(False, True)  # between tests
    _test = test_id
    _ran.append(test_id)
    _ = _record(_tests.setdefault(test_id, set()))
    _orphans.intersection_update([pid for pid in list(_orphans) if _alive(pid)])
    running = bool(_orphans)
    for child in list(_children):
        process = child()
        if process is not None and getattr(process, "returncode", None) is None:
            running = running or getattr(process, "exitcode", None) is None
    if running:
        _current.add(_number((_PROCESS, "", "")))


@_guarded
def end() -> None:
    """The current test is over: what runs until the next begins is no one test's."""
    global _test
    _drew()
    _settle()
    _test = None
    _ = _record(_loading)


@_guarded
def shared() -> set[int]:
    """What runs from here on is every test's: a wide fixture's setup or teardown.  Undone by
    :func:`switch` with the answer."""
    global _fresh, _met
    changed = _roots_changed()
    if changed and _test is not None:  # by the test so far, not by the setup
        _leave([_test], changed)
    _waiting.append((_fresh, _met))
    _fresh, _met = {}, set[int]()
    return _record(_shared)


def write(directory: str = "") -> None:
    """This worker's part of the record; recording ends here, before the interpreter starts
    taking this module apart under the callbacks.  A ``.failed`` file in its place when
    recording broke: the run is then no record of anything (:meth:`Record.update`)."""
    global _tool
    directory = directory or _directory
    try:
        _drew()
        if _tool is not None:
            events = sys.monitoring.events
            sys.monitoring.set_events(_tool, 0)
            for event in (
                *(events.PY_START, events.PY_RESUME, events.PY_THROW, events.PY_RETURN),
                events.CALL,
            ):
                _ = sys.monitoring.register_callback(_tool, event, None)
            sys.monitoring.free_tool_id(_tool)
            _tool = None
        _settle(True)
        for known in list(_old.values()):  # changed by tests that called nothing on it since
            if _differs(known):
                _one_of(_ran[known[2] :], known[0]())
        _roots.clear()  # and with them the weak references' callbacks
        _old.clear()
        names = list(_numbers)
        tests = {test: list(numbers) for test, numbers in list(_tests.items())}
        own = (*_ALWAYS, _LINES)  # the test's own business, whatever it left
        behind = {n for test in _left for n in tests[test] if names[n][0] not in own}
        shared = list(_loading | _shared | behind)
        # Where an import looked: something new there can be what the next one finds.
        searched = sorted(
            path
            for path in {_real(str(name)) for name in list(sys.path_importer_cache)}
            if _is(path, stat_module.S_ISDIR)
            and not _installed(path + os.sep)
            and not (path + os.sep).startswith((_stdlib, _here))
            and not (
                path.startswith(_temporary)
                and "pytest-of-" in path
                and not (path + os.sep).startswith(_top)
            )
        )
        left = {test: sorted(what) for test, what in _left.items()}
        _wrote.update(
            path
            for path, then in _bases_then.items()
            if stamp(path) != then and path.startswith(_top)
        )
        quiet = [path for path in _wrote if _writer.get(path) == ""]  # by no test
        # The project's classes whose making ran nobody's code: no metaclass but Python's, no
        # `__init_subclass__` above them.  What their methods are, only their users can tell.
        plain: dict[tuple[str, str], bool] = {}
        todo: list[type] = [object]
        met = {id(object)}
        homes: dict[str, str] = {}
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
            if module is None or (path and not _installed(path) and not path.startswith(own)):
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
                tests,
                shared,
                dict(_stamps),
                list(_wrote),
                searched,
                left,
                sorted(_lazy),
                quiet,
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
_FORMAT: Final = 8
#: The body, or the shape, of something edited while the run was using it: equal to nothing.
_UNKNOWN: Final = "?"
_SUFFIXES: Final = tuple(importlib.machinery.all_suffixes())
#: The shape's keys that are a test file's own business: no other file's tests see them change.
_OWN: Final = ("def ", "marked ", "class ", "import ", "order", "unsure", "doc", "warns", "unbound")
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
_FIELD: Final = re.compile(r"\{[^{}!:]*\.")
#: A string that can be the name of a module.
_DOTTED: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*\Z")
#: What a file does when imported besides giving names, in its ``order``.
_ACTS: Final = ("decorated ", "evaluated ", "type ")
#: The keys of a shape that are no name's: what importing the file does, as a whole.
_WHOLE: Final = frozenset(
    {"coding", "order", "code", "stmts", "unsure", "doc", "warns", "unbound", "lazily"}
)
#: The modules of Python's own that do something to be seen when they are imported.
_LOUD: Final = frozenset({"antigravity", "this", "idlelib", "test", "turtledemo", "__hello__"})


class Unrecorded(Exception):
    """A run could not be recorded; the message says why."""


def _importable(directory: str, tests: Collection[str]) -> str:
    """What an import can find in *directory*, the test files in *tests* aside: a new name can
    be what the next import finds in place of an older one, or of an ``ImportError``."""
    try:
        names = _listdir(directory)
    except OSError:
        return ""
    found = [
        name
        for name in names
        if name not in _UNLISTED
        and os.path.join(directory, name) not in tests
        and (name.endswith(_SUFFIXES) or _is(os.path.join(directory, name), stat_module.S_ISDIR))
    ]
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

    The bodies hold, beside each function's, ``<names>`` and ``<names> C``: what can be found
    by name in the module and in each class (:data:`_NAMES`)."""
    with warnings.catch_warnings(record=True) as warned:
        warnings.simplefilter("always")
        tree = ast.parse(source)
        # What `ast.parse` takes and Python does not: an `await` outside a function, an
        # argument named twice, a `__future__` import below the first statement.
        _ = compile(tree, "<affected>", "exec", dont_inherit=True)
    text = source.decode("utf-8", "surrogateescape").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    bodies: dict[str, str] = {}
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
            elif not prefix:
                name = _constant(node)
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

    def walk(body: list[ast.stmt], prefix: str, owner: str = "") -> None:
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
                roots = {decorator.partition(".")[0] for decorator in decorators}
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
                    chain(key, _dump(head))
                else:
                    told = _dump(head.body[0]) if documented else ""
                    head.body = nothing
                    signed, _, noted = shape.get(key, ".").partition(".")
                    shape[key] = (
                        _digest(signed + "\0" + _dump(head)) + "." + _digest(noted + "\0" + told)
                    )
                order.append(("!" if name in twice else "") + key)
                if isinstance(node, ast.ClassDef):
                    walk(code, name + ".", key)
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
            if isinstance(node, ast.AnnAssign) and eager and not annotated(node.annotation):
                given = None
            if given is not None and prefix:
                chain(owner, statement)  # what the class is
            elif given is not None:
                chain(f"const {given}", statement)
                order.append(("!" if given in twice else "") + f"const {given}")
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
    # What a name can be looked up in, by what looking finds: every definition under it.
    spaces: dict[str, list[str]] = {_NAMES: []}
    for key, value in shape.items():
        kind, _, name = key.partition(" ")
        if key in _WHOLE:
            continue
        spaces[_NAMES].append(f"{key}\0{value}")  # a class found there is found as it is
        owner, _, _ = name.rpartition(".")
        while owner and kind != "import":
            spaces.setdefault(f"{_NAMES} {owner}", []).append(f"{key}\0{value}")
            owner = owner.rpartition(".")[0]
        if kind in ("class", "type", "marked", "decorated") and name not in bodies:
            spaces.setdefault(f"{_NAMES} {name}", []).append(f"{key}\0{value}")
    for space, held in spaces.items():
        bodies[space] = _digest("\n".join(held))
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
    """Does importing a test file of *shape* do more than define its tests?"""
    return any(not key.startswith(_OWN) and key != "coding" for key in shape)


def _local(old: Mapping[str, str], new: Mapping[str, str], mine: Collection[str] = ()) -> bool:
    """Do *old* and *new*, one test file's shapes, differ only in what is the file's own: its
    tests and classes, and imports that load nothing less than before?  With what else it
    runs when imported in the order it was.  (A module they load that no run has loaded yet
    is seen after the run: :meth:`Record.update`; one loaded later in the run before:
    :meth:`Record._sooner`.)  *mine*: :func:`_loads`."""

    def rest(shape: Mapping[str, str]) -> dict[str, str]:
        return {key: value for key, value in shape.items() if not key.startswith(_OWN)}

    def run(shape: Mapping[str, str]) -> list[str]:
        return [entry for entry in shape.get("order", "").split("\n") if _acts(entry)]

    return (
        rest(old) == rest(new) and run(old) == run(new) and _loads(old, mine) <= _loads(new, mine)
    )


def _tests_only(old: Mapping[str, str], new: Mapping[str, str], leaving: Collection[str]) -> bool:
    """Do *old* and *new*, one test file's shapes, differ only by tests that are not among
    *leaving* (those that left something behind when they ran), and by imports?  Then what
    its other tests do, and leave, is what it was.

    ponytail: a helper or a fixture beside the tests counts as a change to all of them; by
    who calls it, if adding one with a test turns out to be common."""
    for key in old.keys() | new.keys():
        if old.get(key) == new.get(key) or key in ("order", "unsure"):
            continue
        kind, _, name = key.partition(" ")
        if kind == "import":
            continue
        owner, _, last = name.rpartition(".")
        held = f"class {owner}"
        if (
            kind in ("def", "marked")
            and last.startswith("test")
            and name not in leaving
            and (not owner or (held in old and old[held] == new.get(held)))
        ):
            continue
        return False
    return True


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

    def documented(body: list[ast.stmt]) -> bool:
        first = body[0] if body else None
        return (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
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
    """Per test, the functions it called and their text when it last ran."""

    def __init__(self, rootdir: str, file: str | None = None, environment: object = None) -> None:
        """*file*: where it is kept between runs.  *environment*: what makes all of it worthless
        when it differs (Python, rustest, installed packages, config files)."""
        self._rootdir = rootdir
        self._file = file
        #: The configuration files (:func:`settings`): a name one of them gives is used.
        self.settings: list[str] = []
        self._environment = repr((_FORMAT, environment))
        self._parsed: dict[str, tuple[tuple[int, int], Parsed]] = {}
        #: What a run of some tests left changed that no run of everything had: that run of
        #: everything, which follows, takes it as known.
        self._owed: set[str] = set()
        self._clear()
        self._unusable = "there is no record of a complete run yet"
        if file is None:
            return
        try:
            saved = marshal.loads(Path(file).read_bytes())
            if saved[0] == self._environment:
                _, entries, tests, shared, self._shapes, self._parsed, always, self._files = saved[
                    :8
                ]
                self._written = set(saved[8])
                self._searched = dict(saved[9])
                self._leaves, self._lazy = set(saved[10]), set(saved[11])
                self._setters = {test: set(what) for test, what in saved[12].items()}
                self._failed = set(saved[13])
                self._plain = {(path, name) for path, name in saved[14]}
                self._modules, self._loaded = dict(saved[15]), set(saved[16])
                self._entries = {entry: number for number, entry in enumerate(entries)}
                self._tests = {test: set(numbers) for test, numbers in tests.items()}
                self._shared, self._always = set(shared), set(always)
                self.complete = True
            else:
                self._unusable = (
                    "a module was added or removed, or the configuration, the installed packages,"
                    + " Python or rustest changed"
                )
        except (OSError, ValueError, EOFError, TypeError, IndexError):
            self._clear()  # none yet, or cut short: everything runs

    def _clear(self) -> None:
        #: Did a run of everything fill it?  Until one does, a test missing here may just not
        #: have run, so nothing can be skipped.
        self.complete = False
        self._entries: dict[_Entry, int] = {}
        self._tests: dict[str, set[int]] = {}
        self._shared: set[int] = set()
        self._shapes: dict[str, dict[str, str]] = {}
        #: Tests that run whatever changed: did not pass last time, or could not be recorded.
        self._always: set[str] = set()
        #: Every test file there was (rootdir-relative), imported or not, and its stamp.
        self._files: dict[str, tuple[int, int]] = {}
        #: The files a test opened for writing: a test that reads one reads what a test left.
        self._written: set[str] = set()
        #: The directories an import looked in, each with its :func:`_importable`.
        self._searched: dict[str, str] = {}
        #: What tests left changed for the tests after them, by name (``_called`` in a worker).
        self._leaves: set[str] = set()
        #: The modules first imported after collection, by a test or a wide fixture.
        self._lazy: set[str] = set()
        #: The tests that left something, and what (under ``?``: they or a test near them): a
        #: test after them may pass, or fail, only then.
        self._setters: dict[str, set[str]] = {}
        #: The tests that failed when they last ran.
        self._failed: set[str] = set()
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
        #: The tests of the last :meth:`select` that call what changed.
        self._calling: set[str] = set()
        #: The files whose names changed and nothing else, for the last :meth:`select`: each
        #: with its shape now, which is the files' once the tests that see those names ran.
        self._narrowed: dict[str, dict[str, str]] = {}

    def __len__(self) -> int:
        return len(self._tests)

    def _path(self, name: str) -> str:
        return os.path.normcase(os.path.abspath(os.path.join(self._rootdir, name)))

    def _now(self, path: str) -> Parsed | None:
        """*path* as it is on disk, or ``None`` when it cannot be read or parsed."""
        now = stamp(path)
        held = self._parsed.get(path)
        if held is None or held[0] != now:
            if held is not None:
                _uncache(path)
            try:
                held = (now, parse(Path(path).read_bytes()))
            except (OSError, SyntaxError, ValueError, RecursionError):
                return None
            self._parsed[path] = held
        return held[1]

    def update(
        self,
        directory: str,
        statuses: Mapping[str, str],
        whole: Collection[str] | None,
        files: Iterable[str] | None = None,
    ) -> str | None:
        """Take in a run: what its workers wrote into *directory*, and each test's status.
        *whole*: the test files (rootdir-relative) it ran whole, ``None`` for everything.
        *files*: every test file there is, when that is known.

        Answers why a run of only some tests was not enough, when it was not: it did something
        the tests it left out would have seen.  :class:`Unrecorded` when a worker's part is
        missing: half a run is a record of nothing, and the record stays as it was."""
        for failed in Path(directory).glob("*.failed"):
            raise Unrecorded(failed.read_text(encoding="utf-8").strip().rpartition("\n")[2])
        try:
            parts = [marshal.loads(p.read_bytes()) for p in Path(directory).glob("*.bin")]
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
        left = {what for part in parts for found in part[6].values() for what in found}
        leaving: dict[str, set[str]] = {}
        for part in parts:
            for test, found in part[6].items():
                leaving.setdefault(test, set()).update(found)
        quiet = {path for part in parts for path in part[8]}
        lazy = {path for part in parts for path in part[7]}
        searched = {directory for part in parts for directory in part[5]}
        gone = {path for part in parts for path in part[3] if not _is(path)}
        wrote = {path for part in parts for path in part[4]}
        if whole is None:
            self._clear()
            self.complete = True
            self._files = {name: stamp(self._path(name)) for name in files}
            self._leaves, self._owed = left | self._owed, set()
        else:
            tests = {self._path(name) for name in [*self._files, *whole]}
            for part in parts:
                for path in part[3].keys() - gone - self._shapes.keys() - tests:
                    return f"{os.path.basename(path)} ran, which no run of everything had loaded"
            for (path, name, _), number in self._entries.items():
                if (
                    name == _OPENED
                    and path in wrote - self._written
                    and any(number in c and t not in statuses for t, c in self._tests.items())
                ):
                    return f"a test wrote {os.path.basename(path)}, which other tests read"
            # By a test that calls nothing that changed, it is chance (Hypothesis fills its
            # own caches by what it draws), not something an edit did.  Else: what it left
            # for sure, and had not; what it or a test near it left, and no test had.
            unseen = {n for entry, n in self._entries.items() if entry[0] in (_PROCESS, _LEFT)}
            for test, found in sorted(leaving.items()):
                if not (
                    test in self._calling
                    or test not in self._tests
                    or test.partition("::")[0] in whole
                    or not unseen.isdisjoint(self._tests[test])
                ):
                    continue
                known = self._setters.get(test, set())
                new = {w for w in found if w not in (self._leaves if w[:1] == "?" else known)}
                if new:
                    # A test of a run of everything may leave it so too, and nothing depend on
                    # it: known once that run has been made.
                    self._owed = new
                    what = min(new).lstrip("?")
                    return f"{test} left {what} changed for the tests after it, as it had not"
            # Where tests are seen to leave something behind, a test that fails, or passes,
            # among fewer of them may do so for want of the others: everything says.
            # ponytail: whatever was left; by what the test touches, once speed is the question
            for test, status in statuses.items() if self._setters or leaving else ():
                if (status in ("failed", "error")) != (test in self._failed):
                    how = "passes" if test in self._failed else "fails"
                    return f"{test} {how}, as it did not: by itself, or by the tests before it"
            for test in [t for t in self._tests if t.partition("::")[0] in whole]:
                del self._tests[test]
                self._always.discard(test)
                self._failed.discard(test)
                _ = self._setters.pop(test, None)
            for name in whole:
                _ = self._shapes.pop(self._path(name), None)  # taken anew below
                self._files[name] = stamp(self._path(name))
            for path, shape in self._narrowed.items():
                now = self._now(path)
                if now is not None and now[1] == shape:
                    self._shapes[path] = shape
        self._narrowed = {}
        self._reach, self._names, self._edge, self._took = {}, {}, {}, set()
        self._plain |= {(path, name) for part in parts for path, name in part[9]}
        for part in parts:
            for name, path in part[10].items():
                if self._modules.setdefault(name, path) != path:
                    self._modules[name] = ""
            self._loaded.update(part[11])
        self._written |= wrote - quiet
        self._leaves |= left
        for test in statuses.keys() - leaving.keys():
            _ = self._setters.pop(test, None)
        for test, found in leaving.items():
            # ponytail: what it ever left since everything ran, not what it left last
            self._setters[test] = found | (
                set() if whole is None else self._setters.get(test, set())
            )
        self._lazy |= lazy
        for folder in searched - self._searched.keys():
            self._searched[folder] = _importable(folder, present)
        edited = {
            path
            for part in parts
            for path, seen in part[3].items()
            if path not in gone and (self._now(path) is None or self._parsed[path][0] != seen)
        }
        recorded: set[str] = set()
        leaning: set[str] = set()
        for part in parts:
            names, tests, shared, stamps = part[:4]
            for path in stamps.keys() - gone:  # gone: a module a test wrote, and removed
                if path in edited:
                    self._shapes[path] = {_UNKNOWN: ""}
                else:
                    _ = self._shapes.setdefault(path, self._parsed[path][1][1])
            numbers: list[int] = []
            placed: dict[int, int] = {}  # where each function starts, as an entry of its own
            reads: set[int] = set()
            for index, (path, qualname, opened) in enumerate(names):
                name = qualname.partition(".<locals>")[0]
                if name == _PROBED:
                    body = opened
                elif name == _OPENED:
                    # What the run itself wrote is what the next run starts from.
                    known = state(path) == opened or path in wrote
                    body = content(path) if known else _UNKNOWN
                    if path in self._written:
                        reads.add(index)
                elif path in gone or path == _LINES:
                    body = ""
                elif path[:1] == "<" or path in edited:
                    body = _UNKNOWN
                else:  # "": a class body, a lambda: part of the shape
                    body = self._parsed[path][1][0].get(name, "")
                    if (at := self._parsed[path][1][2].get(name)) is not None:
                        placed[index] = self._entries.setdefault(
                            (path, name, at), len(self._entries)
                        )
                numbers.append(self._entries.setdefault((path, name, body), len(self._entries)))
            self._shared |= {numbers[n] for n in shared}
            lines = next((n for n, (path, _, _) in enumerate(names) if path == _LINES), None)
            if lines in shared:
                self._shared |= {placed[n] for n in shared if n in placed}
            for test, called in tests.items():
                self._tests[test] = {numbers[n] for n in called}
                if lines in called:
                    self._tests[test] |= {placed[n] for n in called if n in placed}
                if not reads.isdisjoint(called):
                    leaning.add(test)
                recorded.add(test)
        for test, status in statuses.items():
            _ = self._tests.setdefault(test, set())
            if (
                status in ("failed", "error")
                or test in leaning
                or (test not in recorded and status != "skipped")
            ):
                self._always.add(test)
            else:
                self._always.discard(test)
            if status in ("failed", "error"):
                self._failed.add(test)
            else:
                self._failed.discard(test)
        return None

    def ordered(self, whole: Collection[str], ids: Collection[str]) -> list[str]:
        """*whole* (test files) and *ids*, in the order a run of everything takes them: a test
        may go by what the one before it left.  The files as the walk meets them (a
        directory's entries by name), a file's tests as they last ran."""
        wanted = set(ids)
        files: dict[str, list[str]] = {name: [name] for name in whole}
        for test in self._tests:
            file = test.partition("::")[0]
            if test in wanted and file not in whole:
                files.setdefault(file, []).append(test)
        return [
            target for file in sorted(files, key=lambda f: f.split("/")) for target in files[file]
        ]

    def failing(self, statuses: Mapping[str, str]) -> None:
        """A run cut short showed these failing: they run until they pass."""
        failed = {test for test, status in statuses.items() if status in ("failed", "error")}
        self._always |= failed
        self._failed |= failed

    def save(self) -> str | None:
        """Keep it for the next run; answers why it could not, which costs that run its speed."""
        if self._file is None or not self.complete:
            return None
        used = sorted(set().union(self._shared, *self._tests.values()))
        entries = list(self._entries)
        number = {old: new for new, old in enumerate(used)}
        data = marshal.dumps(
            (
                self._environment,
                [entries[n] for n in used],
                {test: [number[n] for n in called] for test, called in self._tests.items()},
                [number[n] for n in self._shared],
                self._shapes,
                {path: held for path, held in self._parsed.items() if path in self._shapes},
                list(self._always),
                self._files,
                list(self._written),
                self._searched,
                list(self._leaves),
                list(self._lazy),
                {test: sorted(what) for test, what in self._setters.items()},
                list(self._failed),
                sorted(self._plain),
                self._modules,
                sorted(self._loaded),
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
        for (path, name, body), number in self._entries.items():
            if name == _PROBED:
                same = _kind(path) == body
            elif name == _OPENED:
                same = content(path) == body
            elif path not in paths or body == "":
                continue
            else:
                now = self._now(path)
                same = now is not None and now[2 if body[:1] == "@" else 0].get(name) == body
            if not same:
                stale.add(number)
        return stale

    def calling(self, changed: Iterable[str]) -> list[str]:
        """``--watch``'s guess: the tests that called a function edited in *changed*.  Empty when
        none is known, or when they are most of the suite: no point in running them first."""
        if self._setters:
            return []  # ponytail: with them, in order, once `--watch` checks as `--affected` does
        stale = self._stale({os.path.normcase(os.path.abspath(path)) for path in changed})
        found = [test for test, called in self._tests.items() if not stale.isdisjoint(called)]
        # ponytail: half by count; by recorded seconds if one slow test ever dominates
        return found if len(found) * 2 <= len(self._tests) else []

    def _imported(self, path: str, name: str) -> bool:
        """Does another recorded file import the test file *path* (*name*), by any spelling
        and anywhere in it, or a test of another file call into it?"""
        stem = os.path.normcase(os.path.splitext(os.path.basename(path))[0])
        if any(
            stem in map(os.path.normcase, held[1][3])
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
                if stem in map(os.path.normcase, held[1][3]):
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
            self._edge[file] = self._asked(file, self._shapes.get(file, {})) or []
        return self._edge[file]

    def _gives(self, module: str, name: str) -> bool:
        """Does the project's *module* bind *name* at its top itself, other than by importing
        its own module of that name?  Then ``from module import name`` is that, and loads
        nothing."""
        file = self._modules.get(module)
        if file is None:
            return False  # a package of folders alone: nothing but its modules
        shape = self._shapes.get(file)
        if shape is None:
            return True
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
        value), ``described`` (another docstring) or ``used`` (a class whose methods are not
        what they were: whoever holds one of it can tell).  A method by its qualified name; a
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
        for key in sorted(keys):
            kind, _, name = key.partition(" ")
            if key == "stmts":
                return "what it runs when imported"
            if key == "coding":
                return "its encoding"
            if key == "doc":
                return "its docstring"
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

        doubted = {held.partition(":")[0] for held in now.get("unsure", "").split()}

        def plainly(owner: str) -> bool:
            """Is every class *owner* is, and is in, made by nobody's code, then and now?
            By its bases being Python's own, or by what the run saw of it."""
            while owner:
                held = was.get(f"class {owner}", was.get(f"type {owner}"))
                if held is None or held != now.get(f"class {owner}", now.get(f"type {owner}")):
                    return False
                if (f"class {owner}" not in now or owner in doubted) and (
                    (path, owner) not in self._plain
                ):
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
            elif kind != "def":
                return f"the class {name}, in a class"
            elif not plainly(owner):
                return f"{name}, a method of a class whose making can run code"
            elif last in _FINDERS:
                return f"{name}, which says how names are found"
            else:
                names[name] = how
                if how != "described":
                    # Another method, or another way to call one: whoever holds one of the
                    # class can tell (Python itself, for a `__dunder__`; a caller that is
                    # not the project's; one that failed on the signature it had).
                    names[top] = "used"
        if any(how == "new" and hasattr(builtins, name) for name, how in names.items()):
            return "a name that is one of Python's own"
        if brought & _bindings(was):
            return "an import of a name it had"
        return names

    def _named(
        self, narrowed: Mapping[str, Mapping[str, str]], ran: Collection[str] = ()
    ) -> tuple[str | None, set[int]]:
        """Who names the names of *narrowed* (:meth:`_narrow`, per file)?  Why everything runs,
        when code that runs as a file is imported does, or a function every test shares; else
        the entries of the functions that do, which the tests that call them are held to.

        By the name alone, in every recorded file: as a bare name in the file that defines it
        and in those that import it (from any module, under any alias), as an attribute
        (``module.name``) or inside a string (``getattr(module, "name")``,
        ``patch("package.module.name")``) anywhere.  A function whose header changed, also
        by having run it.  A class that is ``used``: also every class with it among its
        bases, and so on; an annotation does not use it."""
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
        while todo:
            home, name, how = todo.pop()
            what = f"{name} in {os.path.basename(home)}"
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
                        or (path in ran and key not in self._shapes.get(path, {}))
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
                            below = (path, region[len(_BASES) :].partition(".")[0], "used")
                            if below not in done:
                                done.add(below)
                                todo.append(below)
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
        """``--affected``: ``(test files to run whole, node ids)``, or why everything runs.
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
        for name in present:
            path = self._path(name)
            now = self._now(path)
            if name not in self._files:
                # Its tests are its own; what else it does when imported, a full run's tests see.
                if now is not None and _beyond(now[1]):
                    return f"{name} is new, and {every}"
                if any(os.path.basename(name) == os.path.basename(old) for old in self._files):
                    return f"{name} is new, and shares its name with another test file"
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
                was = self._shapes[path]
                if now is None or now[1] != was:
                    # The test files that import it see what it defines: they run with it.
                    users = self._users(path, name)
                    if users is None or not users <= present:
                        return f"{name} changed, and other files use it"
                    if now is not None and not _local(was, now[1], self._modules):
                        return f"{name} changed outside its tests, and {every}"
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
                    leaving = {
                        test.partition("::")[2].partition("[")[0].replace("::", ".")
                        for test in self._setters
                        if test.partition("::")[0] == name
                    }
                    if leaving and (now is None or not _tests_only(was, now[1], leaving)):
                        return (
                            f"{name} changed around its tests, and one of them leaves"
                            + " something behind for the tests after it"
                        )
                    whole.add(name)
                    whole |= users
            elif stamp(path) != self._files[name]:
                return f"{name} changed, and the recorded run did not import it"
        for name in self._files.keys() - present:
            path = self._path(name)
            if self._imported(path, name):
                return f"{name} is gone, and other files use it"
            if _beyond(self._shapes.get(path, {})):
                return f"{name} is gone, and what it ran when imported was every test's"
            kept: set[str] = set()
            for other in present:
                kept |= _loads(self._shapes.get(self._path(other), {}), self._modules)
            if _loads(self._shapes.get(path, {}), self._modules) - kept:
                return f"{name} is gone, and it imported what no other test file does"
        tests = {self._path(name) for name in self._files}
        narrowed: dict[str, dict[str, str]] = {}
        for path, shape in self._shapes.items():
            if path in tests:
                continue
            before = self._parsed.get(path)
            now = self._now(path)
            if now is None:
                return f"{os.path.basename(path)} is gone or cannot be parsed"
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
            was = now[0] if before is None else before[1][0]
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
            # The names that changed: whoever names them, and whoever looked names up where
            # this could not see the object.
            problem, naming = self._named(narrowed, {self._path(name) for name in whole})
            if problem is not None:
                return problem
            stale |= naming
            stale |= {number for entry, number in self._entries.items() if entry[0] == _NAMES}
        # What a test file defines is found by the runner as it collects: the file's business.
        own = {
            number
            for (path, name, _), number in self._entries.items()
            if name.startswith(_NAMES) and path in tests
        }
        if blamed := (self._shared & stale) - own:
            path, name, _ = next(e for e, number in self._entries.items() if number in blamed)
            if path == _PROCESS:
                return "a process is started while importing, or by a shared fixture"
            where = os.path.basename(path)
            if _NAMES in (path, name.partition(" ")[0]):
                what = where if path != _NAMES else "a file"
                return (
                    f"{what} changed outside its functions, and names are looked up in it"
                    + " while importing or by a shared fixture"
                )
            if name == _PROBED:
                return f"{where} came or went, and importing or a shared fixture looks for it"
            if name == _OPENED:
                return f"{where} changed, and it is read while importing or by a shared fixture"
            return (
                f"{name} in {where} changed, and it runs while importing, in a shared fixture,"
                + " under a cache or in a test that left something for the tests after it"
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
        again |= {
            number
            for (path, name, _), number in self._entries.items()
            if path in self._parsed and name in self._parsed[path][1][2].get(_LINES, "").split()
        }
        ids = [
            test
            for test, called in self._tests.items()
            if (file := test.partition("::")[0]) not in whole
            and (
                # a test in no Python test file (a `.md` block): only its file knows
                (file not in self._files and os.path.exists(self._path(file)))
                or (
                    file in present
                    and (
                        test in self._always
                        or not stale.isdisjoint(called)
                        or not again.isdisjoint(called)
                    )
                )
            )
        ]
        unseen = {n for entry, n in self._entries.items() if entry[0] in (_PROCESS, _LEFT)}
        for test, found in self._setters.items():
            sure = sorted(what for what in found if what[:1] != "?")
            if (
                sure
                and test.partition("::")[0] in present
                and not unseen.isdisjoint(self._tests.get(test, ()))
            ):
                return (
                    f"{test} starts a process or reads what another test wrote, and leaves"
                    + f" {sure[0]} changed for the tests after it"
                )
        edited = stale - {n for entry, n in self._entries.items() if entry[0] in _ALWAYS}
        self._calling = {t for t, called in self._tests.items() if not edited.isdisjoint(called)}
        asked = len(ids)
        # A test may pass, or fail, only after one that left something behind: those run too.
        if ids or whole:
            rest = present - whole
            more = {test for test in self._setters if test.partition("::")[0] in rest}
            more.update(ids)
            ids = [test for test in self._tests if test in more]
        if asked * 2 > len(self._tests):
            return f"{asked} of {len(self._tests)} tests call what changed"
        if len(ids) * 2 > len(self._tests):
            # ponytail: every test that left anything; a counter most tests bump could be told
            # from a flag one test sets, by how many leave it, once speed is the question.
            return (
                f"{len(ids)} of {len(self._tests)} tests would run: {len(ids) - asked} leave"
                + " something behind for the tests after them, and run with any other"
            )
        return sorted(whole), ids


def statuses(report: Mapping[str, object]) -> dict[str, str]:
    """Each test's status in a ``--report-json`` document."""
    tests = cast("list[dict[str, object]]", report.get("tests", []))
    return {
        str(test["id"]): "error" if test.get("teardown_error") else str(test.get("status"))
        for test in tests
    }
