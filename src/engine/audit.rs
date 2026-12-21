//! `--affected`'s audit hook and its call callback, filtered before Python is called.
//!
//! Python tells every audit hook of every `id()`, attribute set and `compile`: hundreds of
//! thousands of events in a large suite, of which the recorder wants the few that open a
//! file or start a program. A hook written in Python costs a call for each; this one
//! compares the event's name here and calls the recorder only for those it asked for.
//!
//! A C-level hook is the process's, for good: it cannot be removed, and every interpreter
//! calls it. So it does nothing outside the interpreter that installed it, and nothing once
//! the recorder has taken its callback back.

use pyo3::exceptions::PyRuntimeError;
use pyo3::ffi;
use pyo3::prelude::*;
use std::collections::HashSet;
use std::ffi::{c_char, c_int, c_void, CStr};
use std::sync::atomic::{AtomicPtr, Ordering};
use std::sync::{OnceLock, RwLock};

type Hook = unsafe extern "C" fn(*const c_char, *mut ffi::PyObject, *mut c_void) -> c_int;

// `PySys_AddAuditHook` is not in pyo3-ffi (CPython's API since 3.8, outside the limited API).
#[cfg(not(windows))]
extern "C" {
    fn PySys_AddAuditHook(hook: Hook, user_data: *mut c_void) -> c_int;
}

/// On Windows pyo3 imports from the Python DLL only the functions it declares itself, by
/// name, so this one is looked up in the DLL as it is loaded (`sys.dllhandle`).
#[cfg(windows)]
#[allow(non_snake_case)]
unsafe fn PySys_AddAuditHook(hook: Hook, user_data: *mut c_void) -> c_int {
    use windows_sys::Win32::System::LibraryLoader::GetProcAddress;
    let py = Python::assume_attached();
    let found = py
        .import("sys")
        .and_then(|sys| sys.getattr("dllhandle"))
        .and_then(|handle| handle.extract::<isize>())
        .ok()
        .and_then(|handle| GetProcAddress(handle as _, c"PySys_AddAuditHook".as_ptr().cast()));
    match found {
        Some(function) => {
            let add: unsafe extern "C" fn(Hook, *mut c_void) -> c_int =
                std::mem::transmute(function);
            add(hook, user_data)
        }
        None => {
            PyRuntimeError::new_err("PySys_AddAuditHook is not in the Python DLL").restore(py);
            -1
        }
    }
}

/// The event names asked for, and the interpreter that asked: set once, by the first call.
static WATCHED: OnceLock<(Vec<Vec<u8>>, usize)> = OnceLock::new();
/// The recorder's callback, or null. Its reference is never given back: a thread may be
/// inside the hook with the pointer when it is replaced.
static CALLBACK: AtomicPtr<ffi::PyObject> = AtomicPtr::new(std::ptr::null_mut());

unsafe extern "C" fn hook(
    event: *const c_char,
    args: *mut ffi::PyObject,
    _user_data: *mut c_void,
) -> c_int {
    let callback = CALLBACK.load(Ordering::Acquire);
    if callback.is_null() {
        return 0;
    }
    let Some((watched, interpreter)) = WATCHED.get() else {
        return 0;
    };
    let name = CStr::from_ptr(event).to_bytes();
    if !watched.iter().any(|wanted| wanted.as_slice() == name)
        || ffi::PyInterpreterState_Get() as usize != *interpreter
    {
        return 0;
    }
    let text = ffi::PyUnicode_FromStringAndSize(event, name.len() as ffi::Py_ssize_t);
    if text.is_null() {
        ffi::PyErr_Clear();
        return 0;
    }
    let result = ffi::PyObject_CallFunctionObjArgs(
        callback,
        text,
        args,
        std::ptr::null_mut::<ffi::PyObject>(),
    );
    ffi::Py_DECREF(text);
    if result.is_null() {
        ffi::PyErr_Clear(); // the recorder's trouble is never the audited code's
    } else {
        ffi::Py_DECREF(result);
    }
    0
}

/// Call `callback(event, args)` for the audit events named in `names`, and for no other;
/// `None` ends it. The names are those of the first call in the process.
#[pyfunction]
#[pyo3(name = "audit_filter", signature = (callback, names=Vec::new()))]
pub fn py_audit_filter(
    py: Python<'_>,
    callback: Option<Py<PyAny>>,
    names: Vec<String>,
) -> PyResult<()> {
    let Some(callback) = callback else {
        CALLBACK.store(std::ptr::null_mut(), Ordering::Release);
        return Ok(());
    };
    let mut installed = Ok(());
    WATCHED.get_or_init(|| {
        // SAFETY: the interpreter is initialized and this thread is attached (`py`).
        if unsafe { PySys_AddAuditHook(hook, std::ptr::null_mut()) } != 0 {
            installed = Err(PyErr::take(py)
                .unwrap_or_else(|| PyRuntimeError::new_err("the audit hook was refused")));
        }
        let interpreter = unsafe { ffi::PyInterpreterState_Get() } as usize;
        (
            names.into_iter().map(String::into_bytes).collect(),
            interpreter,
        )
    });
    installed?;
    CALLBACK.store(callback.into_ptr(), Ordering::Release);
    Ok(())
}

/// What the recorder said of the calls it is told of, by address: set once, by the first
/// call. Their references are never given back.
struct Calls {
    /// What looks a name up (`getattr`, `object.__setattr__`, ...).
    lookups: Vec<usize>,
    /// `sys.monitoring.MISSING`: a call with no argument.
    missing: usize,
    /// What the recorder wants to hear of whenever it is called (`eval`, `os.stat`, ...).
    special: Vec<usize>,
    /// The types of callable it wants to hear of always (a `functools` cache).
    kinds: Vec<usize>,
    /// The types of callable, beside a builtin, it wants to hear of by name (a method
    /// descriptor, a slot wrapper).
    named: Vec<usize>,
    /// Those names (`format`, `__subclasses__`, `__getattribute__`, ...).
    names: Vec<String>,
    /// Those of them that look a name up on what they are bound to, or are handed first
    /// (`__getattribute__`, `__setattr__`): nothing to hear of unless that is a module,
    /// wherever the call is.
    finders: Vec<String>,
    /// What it answers for a place that is to be asked every time.
    live: usize,
}

static CALLS: OnceLock<Calls> = OnceLock::new();
/// The places (code, offset) the recorder asked to be asked about every time. A code object
/// that is gone may leave its address to another: that one's places are then asked every
/// time too, which costs a little and changes no answer.
static LIVE: RwLock<Option<HashSet<(usize, isize)>>> = RwLock::new(None);
/// The recorder's callback for a call that is about to be made, or null.
static CALLED: AtomicPtr<ffi::PyObject> = AtomicPtr::new(std::ptr::null_mut());

/// Is the `__name__` of `target`, a callable of Python's own (asking runs no code), one of
/// `names`? `None` where it has none to read.
unsafe fn is_named(target: *mut ffi::PyObject, names: &[String]) -> Option<bool> {
    if ffi::PyCFunction_Check(target) != 0 {
        // A builtin's `__name__` is made anew from its definition at every asking: read
        // there, where a call through a variable (`match = pattern.match`) is asked about
        // a million times.
        let definition = (*target.cast::<ffi::PyCFunctionObject>()).m_ml;
        if !definition.is_null() && !(*definition).ml_name.is_null() {
            let said = std::ffi::CStr::from_ptr((*definition).ml_name).to_bytes();
            return Some(names.iter().any(|known| known.as_bytes() == said));
        }
    }
    let name = ffi::PyObject_GetAttrString(target, c"__name__".as_ptr());
    if name.is_null() {
        ffi::PyErr_Clear();
        return None;
    }
    let mut size: ffi::Py_ssize_t = 0;
    let text = ffi::PyUnicode_AsUTF8AndSize(name, &mut size);
    let found = if text.is_null() {
        ffi::PyErr_Clear();
        None
    } else {
        let bytes = std::slice::from_raw_parts(text.cast::<u8>(), size as usize);
        Some(names.iter().any(|known| known.as_bytes() == bytes))
    };
    ffi::Py_DECREF(name);
    found
}

/// Is a call of `target` with `first` nothing the recorder keeps, whatever the place? The
/// recorder's own first questions (`called` in `_affected.py`), asked here: a function, a
/// method, a class or an object that is called; a builtin, a method descriptor or a slot
/// wrapper that is none of `special` and has none of `names`; and handed none of `special`,
/// none of `kinds` and no builtin of such a name.
unsafe fn dull(calls: &Calls, target: *mut ffi::PyObject, first: *mut ffi::PyObject) -> bool {
    // Handed on (`map(getattr, ...)`, `map(read, names)` of a cache, `map(template.format, ...)`).
    if calls.special.contains(&(first as usize))
        || calls.kinds.contains(&(ffi::Py_TYPE(first) as usize))
        || (ffi::PyCFunction_Check(first) != 0 && is_named(first, &calls.names) != Some(false))
    {
        return false;
    }
    if ffi::PyFunction_Check(target) != 0 {
        return true;
    }
    if calls.special.contains(&(target as usize)) {
        return false;
    }
    let kind = ffi::Py_TYPE(target) as usize;
    if calls.kinds.contains(&kind) {
        return false;
    }
    if ffi::PyCFunction_Check(target) == 0 && !calls.named.contains(&kind) {
        return true;
    }
    is_named(target, &calls.names) == Some(false)
}

/// Does `target`, one of `finders` (`x.__getattribute__`, `object.__setattr__`), look at a
/// module: what it is bound to, or handed first?
unsafe fn in_module(target: *mut ffi::PyObject, first: *mut ffi::PyObject) -> bool {
    let owner = ffi::PyObject_GetAttrString(target, c"__self__".as_ptr());
    if owner.is_null() {
        ffi::PyErr_Clear();
        return ffi::PyModule_Check(first) != 0;
    }
    let module = ffi::PyModule_Check(owner) != 0;
    ffi::Py_DECREF(owner);
    module
}

/// `sys.monitoring`'s `CALL` callback: `(code, offset, callable, first argument)`.
///
/// Most of what the recorder is told of is nothing it keeps, at a place it still has to be
/// asked about every time: a name looked up on an object (the next thing looked at there
/// may be a module), a call through a variable (the next thing called may be `getattr`).
/// Those are answered here.
unsafe extern "C" fn called(
    _module: *mut ffi::PyObject,
    args: *mut *mut ffi::PyObject,
    count: ffi::Py_ssize_t,
) -> *mut ffi::PyObject {
    let calls = if count == 4 { CALLS.get() } else { None };
    let (mut place, mut known) = ((0, 0), false);
    if let Some(calls) = calls {
        let (target, first) = (*args.add(2), *args.add(3));
        if first as usize != calls.missing
            && calls.lookups.contains(&(target as usize))
            && ffi::PyModule_Check(first) == 0
        {
            return ffi::Py_NewRef(ffi::Py_None());
        }
        // ... or one looked up by a slot of Python's own, on what is no module.
        if calls.named.contains(&(ffi::Py_TYPE(target) as usize))
            && is_named(target, &calls.finders) == Some(true)
            && !in_module(target, first)
        {
            return ffi::Py_NewRef(ffi::Py_None());
        }
        place = (*args as usize, ffi::PyLong_AsSsize_t(*args.add(1)));
        known = LIVE
            .read()
            .is_ok_and(|live| live.as_ref().is_some_and(|live| live.contains(&place)));
        if known && dull(calls, target, first) {
            return ffi::Py_NewRef(ffi::Py_None());
        }
    }
    let callback = CALLED.load(Ordering::Acquire);
    if callback.is_null() {
        return ffi::Py_NewRef(ffi::Py_None());
    }
    let answer = ffi::PyObject_Vectorcall(callback, args, count as usize, std::ptr::null_mut());
    if let Some(calls) = calls {
        if answer as usize == calls.live {
            if !known {
                if let Ok(mut live) = LIVE.write() {
                    live.get_or_insert_with(HashSet::new).insert(place);
                }
            }
            ffi::Py_DECREF(answer);
            return ffi::Py_NewRef(ffi::Py_None());
        }
    }
    answer
}

/// The function to register for `sys.monitoring`'s `CALL` event in place of `callback`.
/// It answers `None` itself for a call of one of `lookups` whose first argument is no module
/// (and is not `missing`); and, at a place where `callback` once answered `live`, for a call
/// of what is plainly nothing to it ([`dull`]: by `special`, `kinds`, `named`, `names` and
/// `finders`). It asks `callback` about every other call. `None` ends it.
#[pyfunction]
#[pyo3(
    name = "call_filter",
    signature = (
        callback, lookups=Vec::new(), missing=None, special=Vec::new(), kinds=Vec::new(),
        live=None, named=Vec::new(), names=Vec::new(), finders=Vec::new()
    )
)]
#[allow(clippy::too_many_arguments)]
pub fn py_call_filter(
    py: Python<'_>,
    callback: Option<Py<PyAny>>,
    lookups: Vec<Py<PyAny>>,
    missing: Option<Py<PyAny>>,
    special: Vec<Py<PyAny>>,
    kinds: Vec<Py<PyAny>>,
    live: Option<Py<PyAny>>,
    named: Vec<Py<PyAny>>,
    names: Vec<String>,
    finders: Vec<String>,
) -> PyResult<Option<Py<PyAny>>> {
    static DEFINITION: OnceLock<usize> = OnceLock::new();
    let Some(callback) = callback else {
        CALLED.store(std::ptr::null_mut(), Ordering::Release);
        return Ok(None);
    };
    let held = |objects: Vec<Py<PyAny>>| -> Vec<usize> {
        objects.into_iter().map(|o| o.into_ptr() as usize).collect()
    };
    let one = |object: Option<Py<PyAny>>| object.map_or(0, |o| o.into_ptr() as usize);
    CALLS.get_or_init(|| Calls {
        lookups: held(lookups),
        missing: one(missing),
        special: held(special),
        kinds: held(kinds),
        named: held(named),
        names,
        finders,
        live: one(live),
    });
    CALLED.store(callback.into_ptr(), Ordering::Release);
    let definition = *DEFINITION.get_or_init(|| {
        Box::into_raw(Box::new(ffi::PyMethodDef {
            ml_name: c"called".as_ptr(),
            ml_meth: ffi::PyMethodDefPointer {
                PyCFunctionFast: called,
            },
            ml_flags: ffi::METH_FASTCALL,
            ml_doc: std::ptr::null(),
        })) as usize
    });
    // SAFETY: the definition lives for the process; this thread is attached (`py`).
    let function = unsafe {
        ffi::PyCFunction_NewEx(
            definition as *mut ffi::PyMethodDef,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
        )
    };
    unsafe { Bound::from_owned_ptr_or_err(py, function) }.map(|f| Some(f.unbind()))
}
