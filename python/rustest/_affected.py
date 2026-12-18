"""Which tests ran which functions: ``--affected``, and what ``--watch`` runs first.

A worker (:func:`start`, :func:`begin`, :func:`write`) records the functions each test called,
by ``sys.monitoring``: one callback per function per test, whatever the number of calls.  The
parent (:class:`Record`) keeps, per test, the *text* of each of those functions as it was when
the test last ran, and compares it with the files as they are now.

``--affected`` skips a test only if it passed with the functions it calls exactly as they are
now.  What cannot be pinned on single tests runs everything (:meth:`Record.select`): a change to
module- or class-level code, or to the order of a file's definitions and imports; to a function
called while importing, by a fixture wider than one test (its teardown too), under a cache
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

Always run: a test that failed; one that starts a process or another interpreter, or runs while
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
a line number read off a frame while importing, off a code object, or off a traceback by hand
(``tb_lineno``); a test that passes only because of which other test files share its worker; a
test whose calls differ from run to run by themselves (hash order, the time, ``uuid4``,
``secrets``, ``os.urandom``, a ``random.Random()`` of its own); what a thread that outlives its
test runs later (recorded as the later test's); edits inside installed packages, a project
linked into ``site-packages`` among them; an edit to a ``.py`` file that keeps its size and
its time.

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
from collections.abc import Callable, Collection, Iterable, Mapping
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
from typing import Any, Final, cast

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
#: Called outside any one test: while importing and collecting, and by fixtures wider than one.
_loading: set[int] = set()
_shared: set[int] = set()
_current: set[int] = _loading
#: Did the current test start something whose result outlives it: a module's import, or a call
#: under a caching decorator (:data:`_keeps`)?
_keeping = False
#: The functions under a decorator that keeps their result, by `(path, qualified name)`.
_keeps: set[tuple[str, str]] = set()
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
#: Counts the switches of what is recorded into (:func:`_record`).
_epoch = 0
#: How a type's instances are followed as first arguments: 0 not at all, 1 or 2 followed, 2
#: when a Python ``__init__`` makes them, which is then always seen.
_kinds: dict[type, int] = {}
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
            if name != "__class__":  # `super()`'s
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
        for cell in function.__closure__ or ():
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


def _look(thing: object, deep: bool = False) -> int:
    """:func:`_print` of what *thing* holds, and its class; equal to nothing when it cannot be
    looked at.  *deep*: into the objects it holds too (a root; an object followed as a first
    argument is not: what it holds is followed on its own)."""
    global _odd
    try:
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
        if function.__closure__ is None and function.__kwdefaults__ is None and not mutable:
            return  # holds nothing but attributes: looked at with what holds it (`_shape`)
    elif not wide and _base(kind) is not None:
        return
    logger = getattr(sys.modules.get("logging"), "Logger", None)
    if logger is not None and issubclass(kind, logger):
        return  # fills a cache as it logs; what matters of it: `_interpreter`
    try:
        reference: Any = _watch(value)
    except TypeError:  # no weak reference to a dict, or to an object with `__slots__`
        reference = functools.partial(_itself, value)
    _roots[id(value)] = [reference, _look(value, True)]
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


def _roots_changed() -> set[str]:
    """The roots, project modules' globals and interpreter's state that are no longer what
    they were, by a name the next run gives them too.  Looks at them all.

    ponytail: every one after every test.  If that shows up in a profile, look only at the
    modules and classes whose code ran, and take the cost of a global set from elsewhere."""
    global _imported
    changed: set[str] = set()
    for ident, known in list(_roots.items()):
        if _differs(known):
            changed.add(_called(known[0]()))
        if type(known[0]) is functools.partial and sys.getrefcount(known[0].args[0]) <= 2:
            del _roots[ident]  # held here alone: its fixture is over
    if _imported != len(sys.modules):
        _imported = len(sys.modules)
        _modules[:] = [
            (name, held)
            for name, module in list(sys.modules.items())
            if (_own.get(_file(module)) or "<")[:1] != "<" and (held := _held(module)) is not None
        ]
    for name, held in [("", _interpreter()), *_modules]:
        now = _prints(held, False)
        binds = _binds(held) if name else {}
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
                # which of its globals: another test leaving another is another matter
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


def _settle() -> None:
    """The end of a test, or of an import or a wide fixture's setup (:data:`_test` is ``None``):
    did it change an object that outlives it?  Then it left something behind."""
    changed = _roots_changed()
    for ident in _met:
        known = _old.get(ident)
        if known is not None:
            if _differs(known):
                changed.add(_called(known[0]()))
            known[2] = len(_ran)
    _met.clear()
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
        # Not known to be written here (in a directory a fixture made is not by the fixture).
        unknown = writer is None or (writer == "" and path not in _writer)
        if unknown and value != "-" and unseen(path, name is _PROBED):
            writer = "?"
        if writer is not None:
            if test and writer:
                _current.add(_number((_LEFT, "", "")))  # what another test left there
            if not (path + os.sep).startswith(root):
                return  # made by this run: nothing from before it to compare with
        _current.add(_number((path, name, value)))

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
            name = code.co_filename
            path = _own.get(name)
            if path is None:
                path = _own[name] = place(name, _getframe(1))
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
                    _keeping = True
                    _loading.add(number)
                    if name == "<module>":
                        _lazy.add(path)
                        if _tool is not None:  # looked at as its import ends: `returned`
                            monitoring.set_local_events(_tool, code, events.PY_RETURN)
                    monitoring.restart_events()  # what the test called before may run again for it
                elif _keeping and number not in _loading and kept():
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

    def kept() -> bool:
        """Is the code starting now called by a module being imported, or under a cache?"""
        frame = _getframe(2)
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
        monitoring.set_events(tool, events.PY_START | events.PY_RESUME | events.PY_THROW)
        sys.addaudithook(audited)
        global _tool
        _tool = tool
        return True
    return False


def _record(calls: set[int]) -> set[int]:
    """Record into *calls* from here on; answers where the recording went until now."""
    global _current, _keeping, _epoch
    before, _current, _keeping = _current, calls, False
    _epoch += 1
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
    _settle()
    _test = test_id
    _ran.append(test_id)
    _ = _record(_tests.setdefault(test_id, set()))
    _orphans.intersection_update([pid for pid in _orphans if _alive(pid)])
    running = bool(_orphans)
    for child in _children:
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
            for event in (events.PY_START, events.PY_RESUME, events.PY_THROW, events.PY_RETURN):
                _ = sys.monitoring.register_callback(_tool, event, None)
            sys.monitoring.free_tool_id(_tool)
            _tool = None
        _settle()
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
_Entry = tuple[str, str, str]  # path, qualified name, body digest
_FORMAT: Final = 5
#: The body, or the shape, of something edited while the run was using it: equal to nothing.
_UNKNOWN: Final = "?"
_SUFFIXES: Final = tuple(importlib.machinery.all_suffixes())
#: The shape's keys that are a test file's own business: no other file's tests see them change.
_OWN: Final = ("def ", "marked ", "class ", "import ", "order")
#: Where a decorator comes from that does nothing to the project when it is applied.
_TAME: Final = sys.stdlib_module_names | {"pytest", "rustest"}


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


def parse(source: bytes) -> Parsed:
    """*source* as :data:`Parsed`.  Comments and blank lines between statements do not count.

    The shape's keys: ``def f`` and ``class C`` hold the header with its docstring, which a
    decorator can read (``marked f`` when every decorator is Python's, pytest's or rustest's
    own, ``decorated f`` with any other, which can do anything when the file is imported;
    ``type C`` a class with bases that are not a test case's, whose making can run their code);
    ``import <statement>`` a module-level import, valued with the names a test file could be
    imported under, ``|``, the modules it can load; ``coding`` the source encoding; ``order``
    the definitions and imports in order (a table filled by decorators, ``__subclasses__()``,
    a name used before the import that binds it); ``code`` everything else, in order."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tree = ast.parse(source)
    text = source.decode("utf-8", "surrogateescape").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    bodies: dict[str, str] = {}
    shape = {"coding": tokenize.detect_encoding(io.BytesIO(source).readline)[0]}
    places: dict[str, str] = {}
    order: list[str] = []
    stems: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            stems.update(alias.name.rpartition(".")[2] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            stems.update(alias.name for alias in node.names)
            stems.add((node.module or "").rpartition(".")[2])
    bound: dict[str, str] = {}  # a name the module imports, and the package it is from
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

    def tame(root: str) -> bool:
        return bound.get(root, "builtins" if hasattr(builtins, root) else "") in _TAME

    def text_of(first: int, last: int) -> str:
        return "\n".join(lines[first - 1 : last])

    def walk(body: list[ast.stmt], prefix: str) -> None:
        after = ""  # the definition or import a statement follows: moved past one, it changed
        for node in body:
            end = node.end_lineno or node.lineno
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                after = name = prefix + node.name
                order.append(name)
                first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                code = node.body
                if ast.get_docstring(node, clean=False) is not None:
                    header, code = code[0].end_lineno or node.lineno, code[1:]
                else:
                    decorators = getattr(code[0], "decorator_list", [])
                    header = min([code[0].lineno, *(d.lineno for d in decorators)]) - 1
                    # The comments and blank lines under the header are the body's; a line
                    # that looks like one further up may be inside a string.
                    while header >= first and lines[header - 1].strip()[:1] in ("", "#"):
                        header -= 1
                roots = {ast.unparse(d).partition(".")[0] for d in node.decorator_list}
                kind = "def"
                if isinstance(node, ast.ClassDef):
                    bases = [ast.unparse(base) for base in node.bases]
                    plain = all(b.endswith("TestCase") for b in bases) and not node.keywords
                    kind = "class" if plain else "type"
                if not all(tame(root) for root in roots):
                    kind = "decorated"
                elif roots and kind != "type":
                    kind = "marked"
                # What the `def` line says, however it is laid out: `def f(x=1): return x`
                # has no line of its own for it.
                head = copy.copy(node)
                nothing: list[ast.stmt] = [ast.Pass()]
                head.body, head.decorator_list = nothing, []
                key = f"{kind} {name}"
                shape[key] = _digest(
                    "\0".join([shape.get(key, ""), text_of(first, header), ast.unparse(head)])
                )
                if isinstance(node, ast.ClassDef):
                    walk(code, name + ".")
                else:
                    # `def f(): return 1` has no line of its own for the body: the whole counts
                    rest = text_of(min(header + 1, code[0].lineno) if code else end + 1, end)
                    bodies[name] = _digest(bodies.get(name, "") + rest)
                    places[name] = places.get(name, "") + f"@{first}"
                continue
            statement = text_of(node.lineno, end)
            if not prefix and isinstance(node, (ast.Import, ast.ImportFrom)):
                base = ""
                if isinstance(node, ast.ImportFrom):
                    base = "." * node.level + (node.module or "")
                dot = "." if base.strip(".") else ""
                modules = [base + dot + alias.name for alias in node.names]
                if base:
                    modules.append(base)
                names = sorted({module.rpartition(".")[2] for module in modules})
                after = imported = f"import {' '.join(statement.split())}"
                order.append(imported)
                shape[imported] = " ".join(names) + "|" + " ".join(sorted(modules))
                continue
            shape["code"] = _digest("\0".join([shape.get("code", ""), after, statement]))

    walk(tree.body, "")
    shape["order"] = _digest("\0".join(order))
    return bodies, shape, places, sorted(stems - {""})


def _loads(shape: Mapping[str, str]) -> set[str]:
    """The modules the imports of *shape* can load, Python's own top-level ones aside (taking
    ``import xml.dom.minidom`` away can cost another file its ``xml.dom``)."""
    return {
        module
        for key, value in shape.items()
        if key.startswith("import ")
        for module in value.partition("|")[2].split()
        if "." in module or module not in sys.stdlib_module_names
    }


def _beyond(shape: Mapping[str, str]) -> bool:
    """Does importing a test file of *shape* do more than define its tests?"""
    return any(not key.startswith(_OWN) and key != "coding" for key in shape)


def _local(old: Mapping[str, str], new: Mapping[str, str]) -> bool:
    """Do *old* and *new*, one test file's shapes, differ only in what is the file's own: its
    tests and classes, and imports that load nothing less than before?  (A module they load
    that no run has loaded yet is seen after the run: :meth:`Record.update`; one loaded later
    in the run before: :meth:`Record._sooner`.)"""

    def rest(shape: Mapping[str, str]) -> dict[str, str]:
        return {key: value for key, value in shape.items() if not key.startswith(_OWN)}

    return rest(old) == rest(new) and _loads(old) <= _loads(new)


class Record:
    """Per test, the functions it called and their text when it last ran."""

    def __init__(self, rootdir: str, file: str | None = None, environment: object = None) -> None:
        """*file*: where it is kept between runs.  *environment*: what makes all of it worthless
        when it differs (Python, rustest, installed packages, config files)."""
        self._rootdir = rootdir
        self._file = file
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
        #: The tests of the last :meth:`select` that call what changed.
        self._calling: set[str] = set()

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
        for module in sorted(_loads(new) - _loads(old)):
            tail = os.path.normcase(module.strip(".").replace(".", os.sep))
            ends = (f"{os.sep}{tail}.py", f"{os.sep}{tail}{os.sep}__init__.py")
            if tail and any(path.endswith(ends) for path in self._lazy):
                return module
        return None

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
                whole.add(name)
            elif path in self._shapes:
                was = self._shapes[path]
                if now is None or now[1] != was:
                    if self._imported(path, name):
                        return f"{name} changed, and other files use it"
                    if now is not None and not _local(was, now[1]):
                        return f"{name} changed outside its tests, and {every}"
                    if now is not None and (module := self._sooner(was, now[1])) is not None:
                        return f"{name} now imports {module} before any test, as none did"
                    if any(test.partition("::")[0] == name for test in self._setters):
                        return (
                            f"{name} changed around its tests, and one of them leaves"
                            + " something behind for the tests after it"
                        )
                    whole.add(name)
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
                kept |= _loads(self._shapes.get(self._path(other), {}))
            if _loads(self._shapes.get(path, {})) - kept:
                return f"{name} is gone, and it imported what no other test file does"
        tests = {self._path(name) for name in self._files}
        for path, shape in self._shapes.items():
            if path in tests:
                continue
            before = self._parsed.get(path)
            now = self._now(path)
            if now is None:
                return f"{os.path.basename(path)} is gone or cannot be parsed"
            if now[1] != shape:
                return f"{os.path.basename(path)} changed outside its functions"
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
        if blamed := self._shared & stale:
            path, name, _ = next(e for e, number in self._entries.items() if number in blamed)
            if path == _PROCESS:
                return "a process is started while importing, or by a shared fixture"
            where = os.path.basename(path)
            if name == _PROBED:
                return f"{where} came or went, and importing or a shared fixture looks for it"
            if name == _OPENED:
                return f"{where} changed, and it is read while importing or by a shared fixture"
            return (
                f"{name} in {where} changed, and it runs while importing, in a shared fixture,"
                + " under a cache or in a test that left something for the tests after it"
            )
        ids = [
            test
            for test, called in self._tests.items()
            if (file := test.partition("::")[0]) not in whole
            and (
                # a test in no Python test file (a `.md` block): only its file knows
                (file not in self._files and os.path.exists(self._path(file)))
                or (file in present and (test in self._always or not stale.isdisjoint(called)))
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
