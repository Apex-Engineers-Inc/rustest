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
use std::ffi::{c_char, c_int, c_void, CStr};
use std::sync::atomic::{AtomicPtr, Ordering};
use std::sync::OnceLock;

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

/// What looks a name up (`getattr`, `object.__setattr__`, ...) and `sys.monitoring.MISSING`,
/// by address: set once, by the first call. Their references are never given back.
static LOOKUPS: OnceLock<(Vec<usize>, usize)> = OnceLock::new();
/// The recorder's callback for a call that is about to be made, or null.
static CALLED: AtomicPtr<ffi::PyObject> = AtomicPtr::new(std::ptr::null_mut());

/// `sys.monitoring`'s `CALL` callback: `(code, offset, callable, first argument)`.
///
/// A name looked up on an object or a class is nothing the recorder keeps, yet the place
/// has to be asked every time: the next thing looked at there may be a module. That is most
/// of the calls it is told of (every `getattr` there is), so they are answered here.
unsafe extern "C" fn called(
    _module: *mut ffi::PyObject,
    args: *mut *mut ffi::PyObject,
    count: ffi::Py_ssize_t,
) -> *mut ffi::PyObject {
    if count == 4 {
        if let Some((lookups, missing)) = LOOKUPS.get() {
            let (target, first) = (*args.add(2), *args.add(3));
            if first as usize != *missing
                && lookups.contains(&(target as usize))
                && ffi::PyModule_Check(first) == 0
            {
                return ffi::Py_NewRef(ffi::Py_None());
            }
        }
    }
    let callback = CALLED.load(Ordering::Acquire);
    if callback.is_null() {
        return ffi::Py_NewRef(ffi::Py_None());
    }
    ffi::PyObject_Vectorcall(callback, args, count as usize, std::ptr::null_mut())
}

/// The function to register for `sys.monitoring`'s `CALL` event in place of `callback`: it
/// answers `None` for a call of one of `lookups` whose first argument is no module (and is
/// not `missing`), and asks `callback` for every other. `None` ends it.
#[pyfunction]
#[pyo3(name = "call_filter", signature = (callback, lookups=Vec::new(), missing=None))]
pub fn py_call_filter(
    py: Python<'_>,
    callback: Option<Py<PyAny>>,
    lookups: Vec<Py<PyAny>>,
    missing: Option<Py<PyAny>>,
) -> PyResult<Option<Py<PyAny>>> {
    static DEFINITION: OnceLock<usize> = OnceLock::new();
    let Some(callback) = callback else {
        CALLED.store(std::ptr::null_mut(), Ordering::Release);
        return Ok(None);
    };
    LOOKUPS.get_or_init(|| {
        (
            lookups.into_iter().map(|o| o.into_ptr() as usize).collect(),
            missing.map_or(0, |o| o.into_ptr() as usize),
        )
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
