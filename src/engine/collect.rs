//! The collection orchestrator: walk files, drive a pool of spawn workers, assemble the manifest.
//!
//! [`collect`] is the whole of collection seen from outside: it resolves config,
//! decides which files pytest would look at, hands each one to a Python worker process
//! (`python -m rustest._worker`, [`crate::engine::protocol`]), and returns a
//! [`CollectionManifest`].  No live Python object crosses the boundary — that is the
//! organising rule of the engine, and it is what makes the pool possible at all.
//!
//! **pytest is the oracle for the walk.**  Every traversal rule below cites the installed
//! pytest source (`.venv/Lib/site-packages/_pytest/`, pytest 8.4.2) it ports.  The walk
//! deliberately reads **no `.gitignore`** — that is a v1-ism; pytest prunes with
//! `norecursedirs` plus two hard-coded rules (`__pycache__`, virtualenv roots) and nothing
//! else.
//!
//! # Three properties this module owns
//!
//! **Determinism.**  The walk is name-sorted (`_pytest/pathlib.py::scandir`) and the
//! manifest is assembled by *dispatch index*, never in completion order, so the output is
//! byte-identical whichever worker answers first and however many workers there are.
//!
//! **Same-name routing.**  Files that import under one module name ([`import_names`]) are
//! routed to one worker.  Two `test_dup.py` files in different non-package directories must
//! land on the *same* interpreter, because that is the only way the second import hits
//! Python's module cache and reproduces pytest's `import file mismatch` collection error
//! (`_pytest/python.py::importtestmodule`).  Round-robin would put them in different
//! processes, where both import cleanly and the manifest silently disagrees with pytest.
//! Two `test_dup.py` files each inside a package import as `a.test_dup` and `b.test_dup`,
//! clash nowhere, and spread across the pool like any other pair.
//!
//! **Loud on drift.**  The protocol is internal — orchestrator and worker ship in the same
//! wheel — so any deviation is a bug, and a bug must fail the run rather than half-work:
//!
//! * an undecodable line is fatal, and the error **quotes the raw line** (the op name is
//!   the only clue to what a skewed peer was saying);
//! * a `collected` carrying both `tests` and `error` — the one malformed shape serde
//!   cannot reject, documented in [`crate::engine::protocol`] — is treated exactly like a
//!   decode error;
//! * a response naming a file other than the one requested is fatal (accepting it would
//!   attribute one file's tests to another);
//! * EOF mid-protocol names the file that was in flight and surfaces the worker's stderr.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::Receiver;
use std::sync::{Arc, Mutex, PoisonError};

use pyo3::prelude::{PyAnyMethods, Python};

use crate::engine::config::{
    absolutepath, fnmatch, matches_file_pattern, normpath, resolve_config, ConfigError,
    ResolvedConfig,
};
use crate::engine::execute::{
    others_files, select_around_hooks, settle, Modified, RunError, Selected, TestOutcome,
    TestStatus, SESSION_EXIT_EXIT, SHUTDOWN_TEARDOWN_EXIT,
};
use crate::engine::manifest::{
    CollectedTest, CollectionErrorEntry, CollectionManifest, MANIFEST_SCHEMA_VERSION,
};
#[cfg(test)]
use crate::engine::manifest_cache::ManifestCache;
use crate::engine::nodeid::{name_parts, split_collection_argument, walk_names};
use crate::engine::protocol::{
    AddedMark, ConftestWire, ControllerInit, CoverageWire, LateTeardown, RecordedWarning,
    SessionFacts, WorkerRequest, WorkerResponse, PROTOCOL_VERSION,
};
use crate::engine::selection::{select_mask, SelectionError};
use crate::engine::static_collect::{rewrite_plan, static_pass_cached, CacheMode};
use crate::engine::to_posix;

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

/// Everything that can abort a collection run.
///
/// Note what is *not* here: a file that fails to import.  That is data — it becomes a
/// [`CollectionErrorEntry`] in the manifest — because one unimportable file must not lose
/// the whole run, exactly as under pytest.  Every variant below is instead a failure of
/// the orchestration itself.
#[derive(Debug)]
pub enum CollectError {
    /// Config resolution failed (pytest raises `UsageError` for these).
    Config(ConfigError),
    /// A CLI path argument does not exist.  Mirrors
    /// `_pytest/main.py::resolve_collection_argument`'s `UsageError`; carries the argument
    /// as typed, `::` parts included, because that is what pytest prints.
    ArgNotFound(PathBuf),
    /// pytest's other node-id `UsageError`s, each message verbatim: a directory argument with
    /// `::` parts, and `Session.perform_collect`'s `not found: ...` / `found no collectors
    /// for ...` — several at once, one per failing argument, as pytest raises them.
    Usage(Vec<String>),
    /// A CLI path argument exists but nothing can collect it — pytest's
    /// `_pytest/main.py::perform_collect` `found no collectors for {arg}` `UsageError`
    /// (exit 4).  See [`initial_file_target`] for which suffixes reach it.
    NoCollectors(PathBuf),
    /// The worker process could not be started at all.
    Spawn { program: String, message: String },
    /// An I/O failure on a live worker's pipes.
    Io {
        worker: usize,
        context: String,
        message: String,
    },
    /// `init` was not answered with a matching `ready`.
    Handshake {
        worker: usize,
        detail: String,
        stderr: String,
    },
    /// A decodable-but-wrong or undecodable response; carries the raw line.
    Protocol {
        worker: usize,
        path: PathBuf,
        detail: String,
        line: String,
    },
    /// The execute-phase twin of [`CollectError::Protocol`].  A separate variant rather
    /// than a reused one because the unit in flight is a **test id**, not a file, and an
    /// error that says "while collecting tests/test_a.py::test_one" would send a reader to
    /// the wrong phase of the run.
    ExecuteProtocol {
        worker: usize,
        id: String,
        detail: String,
        line: String,
    },
    /// EOF (or a broken pipe) mid-execute, naming the test in flight.
    ExecuteWorkerDied {
        worker: usize,
        id: String,
        status: String,
        stderr: String,
    },
    /// EOF (or a broken pipe) mid-protocol, naming the file in flight.
    WorkerDied {
        worker: usize,
        path: PathBuf,
        status: String,
        stderr: String,
    },
    /// `shutdown` was not answered with `bye`, or the process exited non-zero.
    Shutdown {
        worker: usize,
        detail: String,
        stderr: String,
    },
    /// A test called `pytest.exit()`: the **session** is over by request, not broken.
    ///
    /// Carried as a `CollectError` variant so it travels the same channel every other
    /// mid-execute outcome does, and intercepted by [`crate::engine::execute::worker_life`]
    /// before it can be reported as a failure — the results already produced are kept, which
    /// is what pytest does (probed: `1 passed`, exit 2, the exiting test unreported).
    SessionExit {
        worker: usize,
        id: String,
        stderr: String,
    },
    /// A `pytest_configure` or `pytest_sessionstart` called `pytest.exit()` (a conftest that
    /// refuses to run unless something is set): the session ends before it starts, as
    /// pytest's `wrap_session` ends it -- `stderr` carries the worker's `Exit: <reason>`, and
    /// the run exits with `returncode` (else 2).  Nothing to hand to pytest.
    Exited {
        worker: usize,
        returncode: Option<i32>,
        stderr: String,
    },
    /// A dispatch thread panicked — a bug in this module, never a worker's doing.
    WorkerPanicked { worker: usize },
    /// Unreachable by construction, loud rather than silent: a dispatched file that no
    /// worker returned a result for would otherwise vanish from the manifest.
    MissingResponse { path: PathBuf },
    /// The execute-phase twin: a selected test no worker answered for.  Unreachable by
    /// construction too, and loud for the same reason — a silently missing test is a
    /// shorter report that still exits 0.
    MissingResult { id: String },
    /// Not a failure: worker 0's native hooks named a reason the session must go to pytest,
    /// found at `init` and acted on before any other worker ran them ([`spawn_pool`]).
    HandOff(Vec<String>),
    /// A malformed `-k`/`-m` expression.
    ///
    /// Collection owns this now because selection *runs* here: `-k` is applied to the static
    /// (and cached) half of the manifest **before** a worker is spawned, so the expression has
    /// to be compiled before there is a manifest to hand back to the caller.  pytest agrees
    /// on the classification — `_pytest/mark/__init__.py::_parse_expression` raises
    /// `UsageError` — and [`crate::engine::py::collect_error_to_py`] maps it to exit 4.
    Selection(SelectionError),
}

impl std::fmt::Display for CollectError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            CollectError::Config(err) => write!(f, "{err}"),
            CollectError::ArgNotFound(path) => {
                write!(f, "file or directory not found: {}", path.display())
            }
            CollectError::NoCollectors(path) => {
                write!(f, "found no collectors for {}", path.display())
            }
            // The caller prints one `ERROR: ` prefix; pytest gives every message its own,
            // separated by the blank line `tw.line(f"ERROR: {msg}\n")` leaves.
            CollectError::Usage(messages) => write!(f, "{}", messages.join("\n\nERROR: ")),
            CollectError::Spawn { program, message } => write!(
                f,
                "could not spawn the collection worker `{program}`: {message}"
            ),
            CollectError::Io {
                worker,
                context,
                message,
            } => write!(f, "worker {worker}: I/O failure while {context}: {message}"),
            CollectError::Handshake {
                worker,
                detail,
                stderr,
            } => write!(
                f,
                "worker {worker} failed the protocol handshake: {detail}{}",
                stderr_block(stderr)
            ),
            CollectError::Protocol {
                worker,
                path,
                detail,
                line,
            } => write!(
                f,
                "worker {worker} sent an invalid response while collecting {}: {detail}\n  raw line: {line}",
                path.display()
            ),
            CollectError::ExecuteProtocol {
                worker,
                id,
                detail,
                line,
            } => write!(
                f,
                "worker {worker} sent an invalid response while running {id}: {detail}\n  raw line: {line}"
            ),
            CollectError::ExecuteWorkerDied {
                worker,
                id,
                status,
                stderr,
            } => write!(
                f,
                // The worker buffers results for up to LIVE_FLUSH_SECONDS, and a hard death
                // loses the buffer: `id` is the first test with no result, which may have
                // passed. Naming it as *the* crash blamed passing tests.
                // ponytail: no rerun of the lost tests on a fresh worker; add crash recovery
                // (as xdist replaces a worker) if suites that abort the process turn up often.
                "worker {worker} died at or shortly after {id} (the first test with no \
                 result received; the crash may be in one of the next few): {status}{}",
                stderr_block(stderr)
            ),
            CollectError::WorkerDied {
                worker,
                path,
                status,
                stderr,
            } => write!(
                f,
                "worker {worker} died while collecting {}: {status}{}",
                path.display(),
                stderr_block(stderr)
            ),
            CollectError::Shutdown {
                worker,
                detail,
                stderr,
            } => write!(
                f,
                "worker {worker} did not shut down cleanly: {detail}{}",
                stderr_block(stderr)
            ),
            CollectError::SessionExit { worker, id, stderr } => write!(
                f,
                "worker {worker} ended the session from {id} (pytest.exit){}",
                stderr_block(stderr)
            ),
            CollectError::Exited { worker, stderr, .. } => write!(
                f,
                "worker {worker} ended the session before it started (pytest.exit){}",
                stderr_block(stderr)
            ),
            CollectError::WorkerPanicked { worker } => {
                write!(f, "the dispatch thread for worker {worker} panicked")
            }
            CollectError::MissingResponse { path } => {
                write!(f, "no worker returned a result for {}", path.display())
            }
            CollectError::MissingResult { id } => {
                write!(f, "no worker returned a result for the test {id}")
            }
            CollectError::Selection(err) => write!(f, "{err}"),
            CollectError::HandOff(reasons) => write!(f, "handed to pytest: {}", reasons.join(", ")),
        }
    }
}

impl std::error::Error for CollectError {}

/// Render a worker's captured stderr as an indented block, or nothing when it is empty.
fn stderr_block(stderr: &str) -> String {
    if stderr.is_empty() {
        return String::new();
    }
    let indented: Vec<String> = stderr.lines().map(|line| format!("  | {line}")).collect();
    format!("\n  worker stderr:\n{}", indented.join("\n"))
}

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/// How to start one worker process.
///
/// Production always uses [`WorkerLauncher::module`]; the constructor exists as a named
/// seam so tests can drive the orchestrator with a scripted stand-in worker without
/// mutating process-global environment state.
#[derive(Debug, Clone)]
pub struct WorkerLauncher {
    program: String,
    args: Vec<String>,
    /// Extra environment for the child, layered over the parent's.
    ///
    /// The one thing that travels this way rather than on the wire is **capture**
    /// ([`Self::without_capture`]).  It is spawn configuration, constant for a worker's whole
    /// life and identical for every worker in the pool — exactly like `program` and `args` —
    /// so putting it here keeps [`crate::engine::protocol::PROTOCOL_VERSION`] where it is.  A
    /// per-message option would have to be re-sent with every request it cannot vary across.
    envs: Vec<(String, String)>,
    /// The `pytest_*` hooks the pool's workers reported on `collected`, deduped and sorted.
    ///
    /// Shared with every [`Worker`] the launcher spawns, so a run's hooks are collected
    /// across the pool without threading a return value through both phases. A launcher is
    /// built per run, so nothing leaks between runs.
    hooks: Arc<Mutex<BTreeSet<String>>>,
    /// Set when any worker's `ready` says a `pytest_collection_modifyitems` is registered
    /// (protocol v13): the barrier then runs [`Worker::modify_items`] on every worker.
    modify_items: Arc<AtomicBool>,
    /// What any worker said about controller-side and session-end hooks (v18).
    session_hooks: Arc<SessionHooks>,
}

/// Whether the session has a hook only a controller sees whole, and one that runs at the
/// session's end (v18), as the workers report them on `ready`, `collected` and
/// `conftests_imported`.
#[derive(Debug, Default)]
pub(crate) struct SessionHooks {
    controller: AtomicBool,
    session_end: AtomicBool,
    workerinput: AtomicBool,
}

impl SessionHooks {
    fn note(&self, controller: bool, session_end: bool, workerinput: bool) {
        for (flag, seen) in [
            (&self.controller, controller),
            (&self.session_end, session_end),
            (&self.workerinput, workerinput),
        ] {
            if seen {
                flag.store(true, Ordering::SeqCst);
            }
        }
    }
}

/// The session's end as a worker or the controller reported it (v18): `pytest_terminal_summary`'s
/// recorded output, the exit status a hook set, whether a session-end hook raised, and the
/// return code of a `pytest.exit()` from a test.
#[derive(Debug, Default)]
pub(crate) struct SessionEndReport {
    pub(crate) summary: Vec<serde_json::Value>,
    pub(crate) exit_override: Option<i32>,
    pub(crate) end_error: bool,
    pub(crate) aborted: bool,
    pub(crate) returncode: Option<i32>,
}

/// The hand-off reason for `--collect-only` on a session with a session-end hook (v18): pytest
/// runs `pytest_sessionfinish` / `pytest_terminal_summary` / `pytest_unconfigure` at the end of
/// a collection too, and rustest's collection runs them only at the end of a run.
pub const SESSION_END_IN_COLLECT_ONLY: &str = "rustest's hook runtime: pytest_sessionfinish, pytest_terminal_summary or pytest_unconfigure runs at the end of --collect-only too, and rustest runs them only at the end of a run";

/// The hand-off reason when two workers' `pytest_collection_modifyitems` disagree.
pub const MODIFY_ITEMS_DISAGREE: &str =
    "rustest's hook runtime: pytest_collection_modifyitems gave different answers in two workers";

/// Set in a worker's environment by [`WorkerLauncher::without_capture`]; read by
/// `python/rustest/_worker.py`.  Mirrored there and **must be renamed in the same
/// commit**.
pub const CAPTURE_ENV: &str = "RUSTEST_CAPTURE";

/// `"1"` in a worker's environment under [`WorkerLauncher::without_fallback`], `"0"` otherwise;
/// read by `python/rustest/_hookshim.py` (`NO_FALLBACK_ENV`). Rename both together. Always
/// set, so a rustest run inside a test never inherits the outer run's value.
pub const NO_FALLBACK_ENV: &str = "RUSTEST_NO_PYTEST_FALLBACK";

/// The "a rustest run is in progress" flag, set for every worker.
///
/// Real suites branch on it — rustest's own `tests/integration/*` skip themselves under it,
/// and `tests/test_conftest_nested/*` *enable* themselves with it.  The worker is where user
/// code runs, so the worker process is where it has to be set.
pub const RUNNING_ENV: &str = "RUSTEST_RUNNING";

/// Where a worker keeps its bytecode bundle (`python/rustest/_boot.py::ENV`; rename both
/// together): the run's cache directory, unset when nothing may be cached.
const BYTECODE_ENV: &str = "RUSTEST_BYTECODE_DIR";

/// What `multiprocessing` sets to start a virtual environment's interpreter directly
/// (`Lib/multiprocessing/popen_spawn_win32.py`); see [`WorkerLauncher::module`].
const VENV_LAUNCHER_ENV: &str = "__PYVENV_LAUNCHER__";

/// The interpreter behind a Windows virtual environment's `python.exe`, when `python` is this
/// process's own and is one: `sys._base_executable`.
fn base_interpreter(python: &str) -> Option<String> {
    if !cfg!(windows) {
        return None;
    }
    Python::attach(|py| {
        let sys = py.import("sys").ok()?;
        let own: String = sys.getattr("executable").ok()?.extract().ok()?;
        let base: String = sys.getattr("_base_executable").ok()?.extract().ok()?;
        (own == python && base != own && Path::new(&base).is_file()).then_some(base)
    })
}

impl WorkerLauncher {
    /// `python_executable -m rustest._boot` — the real worker.
    ///
    /// On Windows a virtual environment's `python.exe` is a stub that starts the real
    /// interpreter and waits for it: two processes per worker, ~85 ms of it the stub's. The
    /// real one is started directly, told which environment it belongs to the way the stub
    /// tells it, as `multiprocessing` starts its own children.
    pub fn module(python_executable: &str) -> Self {
        let mut envs = vec![
            (RUNNING_ENV.to_string(), "1".to_string()),
            (NO_FALLBACK_ENV.to_string(), "0".to_string()),
        ];
        let program = match base_interpreter(python_executable) {
            Some(base) => {
                envs.push((VENV_LAUNCHER_ENV.to_string(), python_executable.to_string()));
                base
            }
            None => python_executable.to_string(),
        };
        Self {
            program,
            args: vec!["-m".to_string(), "rustest._boot".to_string()],
            envs,
            hooks: Arc::default(),
            modify_items: Arc::default(),
            session_hooks: Arc::default(),
        }
    }

    /// Ask the worker not to redirect a test's `sys.stdout`/`sys.stderr` — `-s` / `--no-capture`.
    ///
    /// The worker's stdout is the protocol channel, so "not captured" cannot mean "goes to
    /// this process's stdout": `main` has already rebound `sys.stdout` to stderr before any
    /// test module is imported.  What `-s` switches off is the *second* redirect, the
    /// per-test `_Capture`, so output flows to the worker's stderr and reaches the user
    /// through `RunReport::worker_stderr` — live-ordered within a worker, interleaved across
    /// a pool.  Documented divergence from pytest, which writes straight to the terminal.
    pub fn without_capture(mut self) -> Self {
        self.envs.push((CAPTURE_ENV.to_string(), "no".to_string()));
        self
    }

    /// `--no-pytest-fallback`: a `pytest_configure`, `pytest_sessionstart` or
    /// `pytest_collection_modifyitems` that raises ends the session as pytest's INTERNALERROR
    /// (exit 3), where with fallback it is a reason to hand the session to pytest (#159).
    /// Pushed after `module`'s `"0"`, which it overrides: `Command::envs` applies in order.
    pub fn without_fallback(mut self) -> Self {
        self.envs
            .push((NO_FALLBACK_ENV.to_string(), "1".to_string()));
        self
    }

    /// A stand-in worker: an arbitrary program and argv, so a test can drive the
    /// orchestrator with a script that mis-speaks the protocol on purpose.
    ///
    /// An argument rather than an environment variable: `std::env::set_var` is
    /// process-global and cargo runs tests on parallel threads, so an env-var switch would
    /// be a data race between tests.  The seam exercises exactly the code path production
    /// uses.
    #[cfg(test)]
    pub(crate) fn scripted(program: &str, args: Vec<String>) -> Self {
        Self {
            program: program.to_string(),
            args,
            envs: Vec::new(),
            hooks: Arc::default(),
            modify_items: Arc::default(),
            session_hooks: Arc::default(),
        }
    }

    /// The session needs a controller process under the xdist model (v18): a hook only a
    /// controller sees whole is registered, or a hook asked `config.workerinput` (so what a
    /// controller registers may differ from what the workers did).
    pub(crate) fn controller_hooks(&self) -> bool {
        let hooks = &self.session_hooks;
        hooks.controller.load(Ordering::SeqCst) || hooks.workerinput.load(Ordering::SeqCst)
    }

    /// The session needs one process without the xdist model (v18): a hook that runs at the
    /// session's end, or a `config.workerinput` question, which only a single process answers
    /// the way the project has always seen it answered.
    pub(crate) fn single_process_hooks(&self) -> bool {
        let hooks = &self.session_hooks;
        hooks.session_end.load(Ordering::SeqCst) || hooks.workerinput.load(Ordering::SeqCst)
    }

    /// A hook that runs at the session's end is registered somewhere (v18).
    pub(crate) fn session_end_hooks(&self) -> bool {
        self.session_hooks.session_end.load(Ordering::SeqCst)
    }

    /// The hooks the pool found that only pytest can honour: every one but
    /// [`SKIPPABLE_HOOKS`], in the same labelled, sorted form as the stderr note.
    ///
    /// Complete at the collection barrier: a worker reports the hooks a file brought in on
    /// that file's `collected` line, before it answers the barrier.
    pub(crate) fn hooks_needing_pytest(&self) -> Vec<String> {
        let seen = self.hooks.lock().unwrap_or_else(PoisonError::into_inner);
        seen.iter()
            .filter(|label| {
                let name = label.rsplit("::").next().unwrap_or(label);
                !SKIPPABLE_HOOKS.contains(&name)
            })
            .cloned()
            .collect()
    }

    /// Add hand-off reasons found outside a `collected` line (the barrier's own), so the
    /// stderr note names them on a run that may not hand off.
    pub(crate) fn note_hooks(&self, reasons: &[String]) {
        if let Ok(mut seen) = self.hooks.lock() {
            seen.extend(reasons.iter().cloned());
        }
    }

    /// Whether the session has a `pytest_collection_modifyitems` for the barrier to run.
    pub(crate) fn modifies_items(&self) -> bool {
        self.modify_items.load(Ordering::SeqCst)
    }

    /// Say once, on stderr, which `pytest_*` hooks the pool found and did not run.
    ///
    /// Call after the pool has shut down. A warning, never an error: nothing about the
    /// run's outcome or stdout depends on it.
    pub(crate) fn warn_unrun_hooks(&self) {
        let Ok(seen) = self.hooks.lock() else { return };
        if let Some(line) = unrun_hooks_note(&seen) {
            eprintln!("{line}");
        }
    }

    /// What a worker's environment has over this process's: *identity* (its place in the
    /// pool), where to keep its bytecode, and the launcher's own. `None` removes a variable.
    pub(crate) fn environment(
        &self,
        identity: &[(&'static str, Option<String>)],
        cache_dir: Option<&Path>,
    ) -> Vec<(String, Option<String>)> {
        let bytecode = cache_dir.map(|dir| dir.to_string_lossy().into_owned());
        identity
            .iter()
            .map(|(key, value)| ((*key).to_string(), value.clone()))
            .chain([(BYTECODE_ENV.to_string(), bytecode)])
            .chain(
                self.envs
                    .iter()
                    .map(|(key, value)| (key.clone(), Some(value.clone()))),
            )
            .collect()
    }

    pub(crate) fn describe(&self) -> String {
        std::iter::once(self.program.clone())
            .chain(self.args.iter().cloned())
            .collect::<Vec<_>>()
            .join(" ")
    }
}

/// Everything that varies between one collection and another, apart from the paths.
///
/// A struct rather than eight positional arguments because the last four are all "which
/// engine behaviour do you want" knobs and a call site reading
/// `collect(dir, args, exe, 8, true, Auto, Auto, None, None)` says nothing about which `true`
/// is which.
#[derive(Debug, Clone, Default)]
pub struct CollectOptions {
    /// Collect python fences out of a `.md` file **named as an argument**.
    ///
    /// `None` means the CLI said nothing, so `[tool.rustest] codeblocks` or the pytest
    /// ini spelling decides, and the built-in default is **off**.  Off is pytest's
    /// answer: pytest collects no markdown at all, so a project that has not asked for
    /// this feature sees pytest's collection exactly.
    ///
    /// It has never applied to a *directory walk*: pytest collects no markdown, so
    /// walking one in meant `rustest tests/` found tests `pytest tests/` never sees.
    pub codeblocks: Option<bool>,
    pub tier: TierMode,
    pub cache: CacheMode,
    /// What the CLI tells the hook runtime (protocol v13), passed onto `init` unread.
    pub hook_context: Option<serde_json::Value>,
    /// `--strict-markers` / `--strict`, onto `init` (protocol v14).
    pub strict_markers: bool,
    /// See `RunOptions::conftest_args`.
    pub conftest_args: Vec<PathBuf>,
    /// The raw `-k` expression.
    pub keyword: Option<String>,
    /// The raw `-m` expression.
    pub mark: Option<String>,
    /// Compute the assertion-rewrite plan ([`crate::engine::static_collect::rewrite_plan`]).
    ///
    /// **Off by default**, and the default is the interesting half: only a *run* imports the
    /// modules, so only a run can benefit from rewritten assertions. `--collect-only`
    /// would pay a read and a parse per file for a plan it then throws away, on the one
    /// surface whose entire point is latency.
    pub assert_rewrite: bool,
    /// `--cov`: forwarded verbatim onto every worker's `init` line, or `None`.
    ///
    /// Verbatim is the whole contract. The sources are already absolute and already resolved
    /// (a bare `--cov` became the rootdir on the Python side, where the report is rendered and
    /// therefore where the same list has to be known anyway); re-deriving or re-validating
    /// them here would be a second implementation of a rule whose only other implementation
    /// lives next to coverage.py's own `source` handling.
    ///
    /// `--collect-only` never sets it: collect-only imports nothing in the sense that
    /// matters — it does import modules, but it runs no test and reports no coverage, so
    /// measuring would cost every worker a `sys.monitoring` registration for data nothing
    /// reads.
    pub coverage: Option<CoverageWire>,
    /// Hand the session to pytest when a conftest or `pytest_plugins` module defines a hook
    /// only pytest can honour (anything but [`SKIPPABLE_HOOKS`]): the manifest then carries
    /// those hooks in `pytest_fallback` and nothing else. Off means today's behaviour, which
    /// collects anyway and names the hooks in a stderr note.
    pub pytest_fallback: bool,
}

/// Collect `args` (or `testpaths`, or `invocation_dir`) into a [`CollectionManifest`].
///
/// `python_executable` is the interpreter the workers run under — `sys.executable` in
/// production, resolved by the caller so this module never guesses. `workers` is the pool
/// size; it is clamped to at least one and to at most the number of files found, so an
/// empty tree spawns no process at all.
pub fn collect(
    invocation_dir: &Path,
    args: &[PathBuf],
    python_executable: &str,
    workers: usize,
    options: &CollectOptions,
) -> Result<CollectionManifest, CollectError> {
    collect_with_launcher(
        invocation_dir,
        args,
        &if options.pytest_fallback {
            WorkerLauncher::module(python_executable)
        } else {
            WorkerLauncher::module(python_executable).without_fallback()
        },
        workers,
        options,
    )
}

/// Which collection tiers a run is allowed to use.
///
/// [`TierMode::DynamicOnly`] is not a fallback, it is the **control leg of the differential**:
/// Tier D is the oracle, so "collect this tree twice, once with Tier S enabled and once
/// without, and diff the manifests" is the only test that can catch a static answer that is
/// subtly wrong.  It is also what the *run* path always uses -- see [`plan`].
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum TierMode {
    /// Tier S answers what it can; everything else goes to a worker.
    #[default]
    Auto,
    /// Every file goes to a worker.
    DynamicOnly,
}

impl TierMode {
    /// Parse the wire spelling used by the `collect` boundary and the
    /// `RUSTEST_COLLECT_TIER` escape hatch.  An unknown value is **not** an error: this is
    /// a debug knob, and a typo must not turn a user's run into a usage error.  Anything but
    /// the dynamic spellings means the default.
    pub fn from_wire(value: &str) -> Self {
        match value {
            "d" | "dynamic" => TierMode::DynamicOnly,
            _ => TierMode::Auto,
        }
    }
}

/// One file's worth of worker output.
pub(crate) struct FileOutcome {
    pub(crate) tests: Vec<CollectedTest>,
    pub(crate) error: Option<CollectionErrorEntry>,
    /// The file was skipped at module level (`pytest.skip(allow_module_level=True)` /
    /// `importorskip`). Mutually exclusive with both other fields; contributes one
    /// `skipped` to the tally and no ids.
    pub(crate) skipped: Option<String>,
    /// Warnings recorded while the file was collected; a run reports them, a collection
    /// does not.
    pub(crate) warnings: Vec<RecordedWarning>,
}

/// What one `pytest_collection_modifyitems` stage did ([`Worker::modify_items`]).
#[derive(Debug, Clone, PartialEq)]
pub(crate) struct ItemEffects {
    pub(crate) order: Vec<String>,
    pub(crate) deselected: Vec<String>,
    pub(crate) vanished: Vec<String>,
    pub(crate) marks: Vec<AddedMark>,
    /// Non-empty: hand the session to pytest, and use nothing else here.
    pub(crate) reasons: Vec<String>,
}

/// The `modify_items` request line every worker is sent, serialised once (records can be
/// thousands): `commit` says the previous stage was accepted.
pub(crate) fn modify_items_line(stage: u8, tests: &[CollectedTest], commit: bool) -> String {
    let records = tests
        .iter()
        .map(|test| test.record.clone().unwrap_or(serde_json::Value::Null))
        .collect();
    let mut line = serde_json::to_string(&WorkerRequest::ModifyItems {
        stage,
        records,
        commit,
    })
    .expect("a WorkerRequest always serializes");
    line.push('\n');
    line
}

/// Everything a run needs before a single process is spawned: the files, the pool size,
/// which worker owns which file, and the handshake payload.
///
/// Extracted so [`crate::engine::execute`] drives the *same* walk, the *same* routing and the
/// *same* `init` as collection does.  A second copy of this in the execute path would be
/// free to drift, and the one property that must not drift is the file→worker mapping:
/// execution dispatches each test to the worker that collected its file, which is only
/// sound while both halves compute it identically.
#[derive(Debug)]
pub(crate) struct Dispatch {
    pub(crate) rootdir: String,
    /// Per target, in walk order: `Some(tests)` when Tier S answered, `None` when the file is
    /// a worker's job.  Also the tier-attribution surface the differential asserts on.
    pub(crate) static_tests: Vec<Option<Vec<CollectedTest>>>,
    /// What the arguments selected, in argument order; [`assemble`] emits tests by it.
    pub(crate) entries: Vec<Entry>,
    /// The manifest cache this run used, when one was enabled.
    ///
    /// `#[cfg(test)]`: production has no use for it — the pass has already read and written
    /// everything by the time it returns — but its [`crate::engine::manifest_cache::CacheStats`]
    /// are the instrument for the claim that a warm collection *parses nothing*, and that
    /// claim has to be checkable through the same `collect` entry point a user calls.
    #[cfg(test)]
    pub(crate) cache: Option<ManifestCache>,
    /// The same rootdir as a native path.  Carried rather than rebuilt from the posix
    /// string, because anything that writes *next to* the rootdir — the last-failed cache —
    /// needs a path the platform's own APIs accept.
    pub(crate) rootdir_path: PathBuf,
    /// `ResolvedConfig::cache_dir`: where the last-failed store is read and written.
    pub(crate) cache_dir: PathBuf,
    pub(crate) targets: Vec<PathBuf>,
    /// Per target: the module name it imports under ([`import_names`]). Files that share one
    /// share a worker ([`route`]).
    pub(crate) names: Vec<String>,
    /// Per target, in walk order: the Tier S manifest cache key for a file whose assertions
    /// may be rewritten, or `None`.
    ///
    /// Empty (rather than all-`None`) when the caller did not ask for a plan, which is every
    /// path except a run — `--collect-only` imports nothing, so there is nothing to
    /// rewrite and nothing to pay for computing.  [`Dispatch::assert_key`] reads it, and
    /// treats short and empty the same way, so a caller cannot get a *wrong* key by
    /// forgetting to fill it — only no key.
    pub(crate) assert_keys: Vec<Option<String>>,
    /// Per worker, in walk order: `(target index, path)`.  The target index is what puts
    /// the manifest back into walk order however the pool interleaves.
    pub(crate) assignments: Vec<Vec<(usize, PathBuf)>>,
    /// Per target: its expected cost in microseconds ([`file_weights`]), what [`route`] packs
    /// by.
    pub(crate) weights: Vec<u64>,
    /// The record of each test's own time (test id -> microseconds,
    /// `cache::read_own_durations`): what a file's split is decided and its slices cut by
    /// ([`Dispatch::split_costly_files`], [`cut_slices`]).
    pub(crate) durations: BTreeMap<String, u64>,
    /// Per target: the file was named as an argument (a path or a node id), pytest's
    /// `Session.isinitpath`. `--lf` never filters such a file's tests at collection.
    pub(crate) initpath: Vec<bool>,
    /// The hook runtime's non-initial conftests, in walk order, each with the first target
    /// index the walk reaches after it ([`session_conftests`]). Empty without the runtime.
    pub(crate) late_conftests: LateConftests,
    init: WorkerRequest,
    /// Worker processes beyond the pool in xdist's count (`PYTEST_XDIST_WORKER_COUNT`, the
    /// controller's `tx`): 1 when a handed pytest process will be one more worker (B-lite under
    /// the xdist model), so every process sees the session as `pytest -n N+1`.
    pub(crate) extra_workers: usize,
}

impl Dispatch {
    /// Where this run's workers keep their bytecode; `None` under `-p no:cacheprovider`.
    fn bytecode_dir(&self) -> Option<&Path> {
        let WorkerRequest::Init { hook_context, .. } = &self.init else {
            return None;
        };
        (!crate::engine::cache::cache_provider_off(hook_context.as_ref()))
            .then_some(self.cache_dir.as_path())
    }

    /// Leave out the targets `collect` marks false, as pytest's `--lf` leaves files out of
    /// collection (`LFPluginCollSkipfiles`: a passed report with no items): answered with no
    /// tests, so no worker imports them, and the rest re-routed over a pool sized for them.
    pub(crate) fn skip_targets(&mut self, collect: &[bool], workers: usize) {
        for (index, keep) in collect.iter().enumerate() {
            if !keep {
                self.static_tests[index] = Some(Vec::new());
            }
        }
        let dynamic: Vec<usize> = (0..self.targets.len())
            .filter(|index| self.static_tests[*index].is_none())
            .collect();
        let pool_size = if dynamic.is_empty() {
            0
        } else {
            workers.clamp(1, dynamic.len())
        };
        self.assignments = route(
            &self.targets,
            &self.names,
            &dynamic,
            pool_size,
            &self.weights,
            &BTreeMap::new(),
        );
    }

    /// Within-file splitting under `-n`, where `pytest -n N` (`--dist load`) also runs a file's
    /// tests in several workers (here in contiguous slices, fixed before the run): a file whose recorded cost alone exceeds the pool's fair share
    /// (`total / workers`) is collected by up to `workers` workers, and each runs one contiguous
    /// slice of its tests ([`cut_slices`], at the barrier). Every other file stays whole. Only a
    /// file the duration record knows is split, and only one whose import name no other file
    /// shares (such files share an interpreter, [`route`]), and into no more slices than carry
    /// [`MIN_SLICE_US`] of recorded tests each. The pool may grow to `workers` for it.
    ///
    /// Which files split, and onto which workers, is fixed here, before any worker is spawned
    /// (it decides what each one imports); the slices are cut at the barrier, over what was
    /// selected. Both are pure functions of the tree, the record and the pool size.
    pub(crate) fn split_costly_files(&mut self, workers: usize) {
        let dynamic: Vec<usize> = (0..self.targets.len())
            .filter(|index| self.static_tests[*index].is_none())
            .collect();
        if workers < 2 || dynamic.is_empty() {
            return;
        }
        // Weighed by each test's own time (the record the cut uses too): its total less the
        // class-, module-, package- and session-scoped setup it ran. That setup lands on the
        // first test of every slice, so a total would grow with the split and move the next
        // plan. A file without that record weighs its total, and splits only on a first run.
        let mut recorded: HashMap<&str, (usize, u64)> = HashMap::new();
        for (id, micros) in &self.durations {
            let entry = recorded
                .entry(crate::engine::cache::file_of(id))
                .or_default();
            entry.0 += 1;
            entry.1 = entry.1.saturating_add(*micros);
        }
        let relative = self.relative_targets();
        let weigh = |index: usize| {
            recorded
                .get(relative[index].as_str())
                .map_or(self.weights[index], |(_, micros)| {
                    micros.saturating_add(FILE_IMPORT_US)
                })
        };
        let mut shared: HashMap<&str, usize> = HashMap::new();
        for index in &dynamic {
            *shared.entry(self.names[*index].as_str()).or_default() += 1;
        }
        let total = dynamic
            .iter()
            .fold(0u64, |sum, index| sum.saturating_add(weigh(*index)));
        let share = total / workers as u64;
        let mut slices = BTreeMap::new();
        // A first run has no record at all, and is the run a CI job without a cached
        // `.rustest_cache` always makes. A file that is then more than one worker's share of
        // the suite by size is split evenly by test count, as `pytest -n` would spread it.
        // ponytail: size is a weak stand-in for time; steal work from a busy worker at run
        // time if first runs still lose to xdist on files that are slow but small.
        let cold = self.durations.is_empty();
        // With no record a weight is the file's size plus the fixed import term; the share is
        // taken over the sizes alone, or many small files would hide the one large one.
        let bytes = |index: usize| self.weights[index].saturating_sub(FILE_IMPORT_WEIGHT);
        let byte_share = dynamic.iter().map(|index| bytes(*index)).sum::<u64>() / workers as u64;
        for &index in &dynamic {
            let Some(&(tests, _)) = recorded.get(relative[index].as_str()) else {
                let size = bytes(index);
                if cold
                    && byte_share > 0
                    && size > byte_share
                    && size >= COLD_SPLIT_MIN_BYTES
                    && shared[self.names[index].as_str()] == 1
                {
                    let count = (size.div_ceil(byte_share) as usize).min(workers);
                    slices.insert(index, (count, self.weights[index] / count as u64));
                }
                continue;
            };
            let weight = weigh(index);
            if share == 0 || weight <= share || shared[self.names[index].as_str()] > 1 {
                continue;
            }
            let tested = weight.saturating_sub(FILE_IMPORT_US);
            let count = (weight.div_ceil(share) as usize)
                .min(workers)
                .min(tests)
                .min((tested / MIN_SLICE_US) as usize);
            if count > 1 {
                slices.insert(
                    index,
                    (
                        count,
                        (tested / count as u64).saturating_add(FILE_IMPORT_US),
                    ),
                );
            }
        }
        if slices.is_empty() {
            return;
        }
        let items = dynamic.len() + slices.values().map(|(count, _)| count - 1).sum::<usize>();
        self.assignments = route(
            &self.targets,
            &self.names,
            &dynamic,
            workers.min(items),
            &self.weights,
            &slices,
        );
    }

    /// The targets more than one worker collects (split by [`Dispatch::split_costly_files`]),
    /// each with its workers in ascending order: slice *j* runs on the *j*-th.
    pub(crate) fn split_targets(&self) -> BTreeMap<usize, Vec<usize>> {
        let mut holders: BTreeMap<usize, Vec<usize>> = BTreeMap::new();
        for (worker, files) in self.assignments.iter().enumerate() {
            for (target, _) in files {
                holders.entry(*target).or_default().push(worker);
            }
        }
        holders.retain(|_, workers| workers.len() > 1);
        holders
    }

    /// The targets of node-id arguments (`test_m.py::test_a`), in argument order.
    pub(crate) fn named_targets(&self) -> Vec<usize> {
        self.entries
            .iter()
            .filter(|entry| !entry.names.is_empty())
            .map(|entry| entry.target)
            .collect()
    }

    /// Each target rootdir-relative and posix, the form a node id's file part takes.
    pub(crate) fn relative_targets(&self) -> Vec<String> {
        self.targets
            .iter()
            .map(|target| to_posix(target.strip_prefix(&self.rootdir_path).unwrap_or(target)))
            .collect()
    }
}

/// Resolve config, walk, and route — the whole pre-spawn half of a run, Tier D only.
///
/// **The run path is Tier D only, and that is not a stopgap.**  A worker answers
/// `ExecuteTest` out of the `ExecutionPlan` table `collect_file` filled *while importing the
/// module*; a file Tier S answered was never imported anywhere, so no worker holds a plan for
/// its tests and every one of them would come back `unknown test`.  Tier S therefore belongs
/// to [`collect`] — the `--collect-only` surface, and from Task 2 the manifest cache — and
/// [`crate::engine::execute`] keeps calling this.
#[allow(clippy::too_many_arguments)]
pub(crate) fn plan(
    invocation_dir: &Path,
    args: &[PathBuf],
    workers: usize,
    codeblocks: Option<bool>,
    assert_rewrite: bool,
    coverage: Option<CoverageWire>,
    hook_context: Option<serde_json::Value>,
    strict_markers: bool,
    conftest_args: Vec<PathBuf>,
) -> Result<Dispatch, CollectError> {
    plan_with_options(
        invocation_dir,
        args,
        workers,
        &CollectOptions {
            // `codeblocks` is the run path's own tri-state (`RunOptions::codeblocks`),
            // forwarded verbatim: `None` means the CLI said nothing, so `plan_with_options`
            // falls back to `[tool.rustest] codeblocks` exactly as `--collect-only` does.
            codeblocks,
            coverage,
            tier: TierMode::DynamicOnly,
            // Belt and braces: `TierMode::DynamicOnly` never reaches the static pass, so the
            // cache is unreachable from the run path anyway.  Saying so explicitly is what
            // makes "a Tier D result is never cached" readable at the call site rather than
            // inferable from two files away.
            cache: CacheMode::Off,
            // The one thing a run needs from the static tier: which files may have their
            // assertions rewritten, and under which key.  Not a collection answer — the
            // manifest still comes from the workers — so it does not weaken the
            // `DynamicOnly` rule above; see `static_collect::rewrite_plan`.
            assert_rewrite,
            hook_context,
            strict_markers,
            conftest_args,
            ..CollectOptions::default()
        },
    )
}

/// [`plan`], with the tier, cache and selection choices made by the caller.
pub(crate) fn plan_with_options(
    invocation_dir: &Path,
    args: &[PathBuf],
    workers: usize,
    options: &CollectOptions,
) -> Result<Dispatch, CollectError> {
    // `os.getcwd()` — what pytest's `invocation_params.dir` always is — is absolute and
    // free of `.`/`..`; normalising here gives everything below the same guarantee.
    let invocation_dir = normpath(invocation_dir);
    let mut config = resolve_config(&invocation_dir, args).map_err(CollectError::Config)?;
    // `-o cache_dir=PATH`, which the CLI carries in `hook_context` (the ini's own value is
    // already in `config`).
    if let Some(cache_dir) = options
        .hook_context
        .as_ref()
        .and_then(|context| context.get("cache_dir"))
        .and_then(serde_json::Value::as_str)
    {
        config.cache_dir =
            crate::engine::config::resolve_cache_dir(&config.rootdir, Some(cache_dir.to_string()));
    }
    // `options.codeblocks` is the CLI's opinion, if it has one; `config.codeblocks` is
    // `[tool.rustest] codeblocks` or the pytest ini spelling; `false` is the built-in
    // default, pytest's own answer.  Resolved here — after the one config resolution this
    // function does, before the walk decides what a markdown argument means.
    let codeblocks = options.codeblocks.or(config.codeblocks).unwrap_or(false);
    let ignore = Ignore::from_context(options.hook_context.as_ref(), &invocation_dir);
    let (targets, entries, walked_conftests, hypothesis_dir) =
        discover_targets(&config, &invocation_dir, args, codeblocks, &ignore)?;
    let (conftests, late_conftests, hook_runtime) = session_conftests(
        &config,
        &invocation_dir,
        args,
        &options.conftest_args,
        &walked_conftests,
    )?;
    let rootdir = to_posix(&config.rootdir);
    let named: Vec<PathBuf> = initial_paths(&invocation_dir, args, &config)?
        .into_iter()
        .map(|argument| argument.path)
        .filter(|path| path.is_file())
        .collect();
    let initpath = targets
        .iter()
        .map(|target| named.contains(target))
        .collect();

    // The Tier S pass, before a single process is spawned.  It is pure computation over files
    // already on disk (plus the manifest cache), so it parallelises and shares nothing.
    // `--strict-markers` makes an unregistered mark a collection error, which only an import
    // (the worker's mark registry) can raise; Tier S would list the tests.
    // pytest 9's strictness keys, only when the CLI found pytest 9 or later installed.
    let pytest9 = options
        .hook_context
        .as_ref()
        .and_then(|context| context.get("pytest9"))
        .and_then(serde_json::Value::as_bool)
        .unwrap_or(false);
    let strict_markers = options.strict_markers || (pytest9 && config.strict_markers);
    let (scanned, _cache) = match options.tier {
        TierMode::DynamicOnly => (targets.iter().map(|_| None).collect::<Vec<_>>(), None),
        TierMode::Auto if strict_markers => {
            (targets.iter().map(|_| None).collect::<Vec<_>>(), None)
        }
        TierMode::Auto => {
            let pass = static_pass_cached(&targets, &config.rootdir, &config, options.cache);
            (pass.outcomes.into_iter().map(Some).collect(), pass.cache)
        }
    };
    // `Err` carries the refusal *reason*, which nothing downstream consumes: the manifest is
    // identical either way, and a file that fell back to a worker is not a diagnostic a user
    // asked for.  It is asserted on directly in the tests, which call `static_pass` themselves
    // — carrying it through `Dispatch` unread would be a field the compiler cannot check.
    // `-k`/`-m` are **not** applied here: node-id arguments select first and the
    // expressions filter what they selected (`collect_with_launcher`).  Nothing is lost by
    // waiting — a file Tier S answered spawns no worker whatever the expression says, and a
    // file Tier D owns must be imported anyway, because `-k` never hides an import error.
    let static_tests: Vec<Option<Vec<CollectedTest>>> = scanned
        .into_iter()
        .map(|outcome| outcome.and_then(Result::ok))
        .collect();

    // Only the files Tier S could **not** answer reach a worker.  Same-stem files are always
    // dynamic together (Tier S refuses a shared stem outright), so the property the routing
    // keeps — one interpreter per import name, which is what reproduces pytest's `import file
    // mismatch` — survives the filtering.
    let dynamic: Vec<usize> = (0..targets.len())
        .filter(|index| static_tests[*index].is_none())
        .collect();

    // More workers than files would spawn interpreters with nothing to do; fewer than one
    // could not collect at all.  A fully-static tree gets an empty pool and spawns nothing —
    // which is the whole point of the tier.
    let pool_size = if dynamic.is_empty() {
        0
    } else {
        workers.clamp(1, dynamic.len())
    };

    // The dispatch index recorded here is what puts the manifest back into walk order
    // afterwards, whichever tier produced each file's tests.
    let durations = if crate::engine::cache::cache_provider_off(options.hook_context.as_ref()) {
        BTreeMap::new()
    } else {
        crate::engine::cache::read_durations(&config.cache_dir)
    };
    let weights = file_weights(&targets, &config.rootdir, &durations);
    let names = import_names(&targets);
    let assignments = route(
        &targets,
        &names,
        &dynamic,
        pool_size,
        &weights,
        &BTreeMap::new(),
    );
    let durations = if crate::engine::cache::cache_provider_off(options.hook_context.as_ref()) {
        BTreeMap::new()
    } else {
        crate::engine::cache::read_own_durations(&config.cache_dir)
    };

    // Over `targets` rather than the dynamic subset, so the vector stays indexed by target
    // like every other per-file vector here.
    let assert_keys = if options.assert_rewrite {
        rewrite_plan(&targets, &config.rootdir, &config)
    } else {
        Vec::new()
    };

    let init = WorkerRequest::Init {
        protocol_version: PROTOCOL_VERSION,
        rootdir: rootdir.clone(),
        // Already normalised above, before config was resolved: a `.`/`..` segment would
        // otherwise reach the worker verbatim, and an invocation-relative path would
        // resolve differently there than here.
        invocation_dir: to_posix(&invocation_dir),
        python_files: config.python_files.clone(),
        python_classes: config.python_classes.clone(),
        python_functions: config.python_functions.clone(),
        // Already validated by `resolve_config`, which exits 4 before a worker is spawned;
        // passed through verbatim so there is exactly one implementation of the rules.
        asyncio_mode: config.asyncio_mode.clone(),
        asyncio_default_fixture_loop_scope: config.asyncio_default_fixture_loop_scope.clone(),
        asyncio_default_test_loop_scope: config.asyncio_default_test_loop_scope.clone(),
        // Already absolute (`type="paths"`); rendered posix like every other path on the
        // wire. Empty for the overwhelming majority of projects, and then omitted entirely.
        pythonpath: config
            .pythonpath
            .iter()
            .map(|path| to_posix(path))
            .collect(),
        // Cloned rather than moved because `options` is borrowed; `None` here is what makes a
        // run without `--cov` register no monitoring tool in any worker.
        coverage: options.coverage.clone(),
        filterwarnings: config.filterwarnings.clone(),
        xfail_strict: config.xfail_strict_for(pytest9),
        markers: config.markers.clone(),
        strict_markers,
        conftests,
        hook_runtime,
        hypothesis_dir: hypothesis_dir.as_deref().map(to_posix),
        cache_dir: to_posix(&config.cache_dir),
        hook_context: options.hook_context.clone(),
        controller: None,
    };

    Ok(Dispatch {
        rootdir,
        static_tests,
        entries,
        #[cfg(test)]
        cache: _cache,
        rootdir_path: config.rootdir.clone(),
        cache_dir: config.cache_dir.clone(),
        targets,
        names,
        assert_keys,
        assignments,
        weights,
        durations,
        initpath,
        late_conftests,
        init,
        extra_workers: 0,
    })
}

/// The session's controller process (v18): a worker that collects nothing, configured as
/// xdist's controller is for a pool of `workers`, without xdist's worker identity. Its own
/// hand-off reasons (from `configure`) come back as the `ready` reasons.
pub(crate) fn start_controller(
    dispatch: &Dispatch,
    launcher: &WorkerLauncher,
    workers: usize,
) -> Result<Worker, CollectError> {
    let mut worker = Worker::spawn(
        workers,
        launcher,
        &xdist_identity(0, 1),
        dispatch.bytecode_dir(),
    )?;
    let mut init = dispatch.init.clone();
    if let WorkerRequest::Init {
        controller,
        coverage,
        ..
    } = &mut init
    {
        *controller = Some(ControllerInit { workers });
        *coverage = None; // xdist's controller measures nothing
    }
    if let Err(err) = worker.send(&init) {
        return Err(worker.handshake_error(format!("could not send init: {err}")));
    }
    Ok(worker)
}

/// Boot worker 0 alone, without xdist's worker identity, and wait for its `ready` (v18): the
/// probe the one-worker rule takes when a cheap scan says the initial conftests may need one
/// process ([`initial_conftests_may_need_one_process`]). When they do, this worker is the pool.
pub(crate) fn spawn_probe(
    dispatch: &Dispatch,
    launcher: &WorkerLauncher,
) -> Result<(Worker, Vec<String>), CollectError> {
    let mut worker = Worker::spawn(0, launcher, &xdist_identity(0, 1), dispatch.bytecode_dir())?;
    if let Err(err) = worker.send(&dispatch.init) {
        return Err(worker.handshake_error(format!("could not send init: {err}")));
    }
    let reasons = worker.await_ready()?;
    Ok((worker, reasons))
}

/// A cheap text scan of the initial conftests for what makes a session need one process
/// without the xdist model (v18): a session-end hook or a `workerinput` question. A miss (a
/// hook from a `pytest_plugins` module, a late conftest) is caught at the barrier, which
/// replans on one worker after the pool unconfigures; a false hit costs one extra
/// configure/unconfigure in a probe process that is then discarded.
pub(crate) fn initial_conftests_may_need_one_process(dispatch: &Dispatch) -> bool {
    const NEEDLES: [&[u8]; 4] = [
        b"pytest_sessionfinish",
        b"pytest_terminal_summary",
        b"pytest_unconfigure",
        b"workerinput",
    ];
    let WorkerRequest::Init {
        conftests,
        hook_runtime: true,
        ..
    } = &dispatch.init
    else {
        return false;
    };
    conftests
        .iter()
        .filter(|conftest| conftest.initial)
        .any(|conftest| {
            std::fs::read(&conftest.path).map_or(true, |source| {
                NEEDLES
                    .iter()
                    .any(|needle| source.windows(needle.len()).any(|window| window == *needle))
            })
        })
}

/// Spawn and handshake the whole pool up front, so a bad interpreter or a version skew is
/// reported before any file is collected.  A failure here drops the workers already
/// started, and `Worker::drop` kills them.
///
/// **Three phases, not one loop, and that is the single largest speed property of a run.**
/// A worker's first ~0.7 s is CPython booting and importing `rustest` — work the parent
/// cannot help with and every worker does identically.  Interleaving `spawn` with a
/// blocking `handshake` serialised all of it: worker *k+1*'s `CreateProcess` was not
/// issued until worker *k* had finished booting, so pool startup cost N x per-worker
/// startup on **every** run (measured at 0.63-0.75 s per worker on every suite and worker
/// count in the Phase 4b Task 1 profile — 74% of the whole run on sqlparse `-n 8`).
/// Issuing all N spawns first lets the N interpreters boot concurrently; sending all N
/// `init`s before reading any `ready` does the same for [`handle_init`]'s work
/// (`_assertion_rewrite`'s hook, `pythonpath`, the coverage tool).
///
/// **The semantics the one-loop version had are preserved exactly**, and they are the
/// reason this function exists at all: every spawn and every handshake still completes
/// before the first `collect_file` is sent, so a bad interpreter or a version skew is
/// still reported before any file is collected, and the *first* failing worker — in index
/// order — is still the one whose error the user sees.  Only the overlap changed.
///
/// [`handle_init`]: python/rustest/_worker.py
///
/// **With the hook runtime on** (`init` carries conftests), worker 0 answers `init` alone
/// first: its `pytest_configure` and `pytest_sessionstart` run once before any other worker's,
/// so a session that must go to pytest (worker 0 named a reason, and `pytest_fallback`) is
/// [`CollectError::HandOff`] before the hooks' side effects (a directory made, a file written)
/// are repeated N times; the other interpreters keep booting meanwhile. A later worker whose
/// hooks then fail where worker 0's did not is pytest's configure error (exit 3): a hand-off
/// would run those hooks a further time.
///
/// `first` is a worker 0 already booted ([`spawn_probe`]), used as is.
///
/// Once worker 0 has answered (its hooks are known), `early` may name reasons the whole session
/// is pytest's before any other worker configures, and with `controller` (the xdist model) a
/// session that needs a controller starts it then, so its boot overlaps the rest of the pool's
/// and collection; the caller awaits its `ready` ([`Worker::ready`]) before any test runs.
pub(crate) fn spawn_pool(
    dispatch: &Dispatch,
    launcher: &WorkerLauncher,
    pytest_fallback: bool,
    first: Option<Worker>,
    early: &dyn Fn(&WorkerLauncher) -> Option<Vec<String>>,
    controller: bool,
) -> Result<(Vec<Worker>, Option<Worker>), CollectError> {
    // Phase 1 — every `CreateProcess`, back to back.  `?` drops the vector, and
    // `Worker::drop` kills whatever had already started.
    let mut pool: Vec<Worker> = Vec::with_capacity(dispatch.assignments.len());
    let booted = first.is_some();
    if let Some(worker) = first {
        pool.push(worker);
    }
    for index in pool.len()..dispatch.assignments.len() {
        pool.push(Worker::spawn(
            index,
            launcher,
            &xdist_identity(index, dispatch.assignments.len() + dispatch.extra_workers),
            dispatch.bytecode_dir(),
        )?);
    }
    let hooks_run = matches!(
        &dispatch.init,
        WorkerRequest::Init {
            hook_runtime: true,
            ..
        }
    );
    let first = usize::from(hooks_run || booted);
    if hooks_run && !booted {
        let worker = &mut pool[0];
        if let Err(err) = worker.send(&dispatch.init) {
            return Err(worker.handshake_error(format!("could not send init: {err}")));
        }
        if !worker.await_ready()?.is_empty() && pytest_fallback {
            // Worker 0 configured: it unconfigures. The rest never got `init`.
            pool.swap_remove(0).quit();
            return Err(CollectError::HandOff(launcher.hooks_needing_pytest()));
        }
    }
    if hooks_run || booted {
        if let Some(reasons) = early(launcher) {
            pool.swap_remove(0).quit();
            return Err(CollectError::HandOff(reasons));
        }
    }
    let started = if controller && pool.len() > 1 && launcher.controller_hooks() {
        Some(start_controller(
            dispatch,
            launcher,
            pool.len() + dispatch.extra_workers,
        )?)
    } else {
        None
    };

    // Phase 2 — every `init` on the wire.  A worker still booting has not read its pipe
    // yet; the write lands in the pipe buffer and the worker picks it up when it gets
    // there, so this loop does not wait for anybody.
    for worker in &mut pool[first..] {
        if let Err(err) = worker.send(&dispatch.init) {
            return Err(worker.handshake_error(format!("could not send init: {err}")));
        }
    }

    // Phase 3 — collect the `ready` lines, in index order, so the diagnosis a user gets
    // for a broken pool is the same one the serial loop gave.
    let clean = launcher.hooks_needing_pytest().is_empty();
    for worker in &mut pool[first..] {
        let reasons = worker.await_ready()?;
        if hooks_run && clean && !reasons.is_empty() {
            let detail = format!(
                "{}; worker 0 ran the same hooks without it (rustest runs pytest_configure once \
                 per worker process, as pytest-xdist does)",
                reasons.join("; ")
            );
            return Err(worker.handshake_error(detail));
        }
    }
    crate::engine::prestart::discard(); // more were started than this pool needed
    Ok((pool, started))
}

/// Per-target outcomes put into argument order ([`Dispatch::entries`]), split into tests and
/// errors.
///
/// `origin[i]` is the **target index** the i-th test came from, which the execute half
/// needs in order to route a test back to the worker that collected its file.  Collection
/// discards it.
pub(crate) struct Assembled {
    pub(crate) tests: Vec<CollectedTest>,
    pub(crate) errors: Vec<CollectionErrorEntry>,
    pub(crate) origin: Vec<usize>,
    /// How many targets answered "module-level skip" — a count, because that is all pytest
    /// exposes for it (no ids).
    pub(crate) module_skipped: usize,
}

/// Put per-target outcomes into argument order ([`Dispatch::entries`], resolved by
/// [`select_node_ids`]); errors and module-level skips count once per target.
///
/// `last_failed` is the `--lf` set, passed only when `--lf` is on and the set is non-empty:
/// it can make a node-id argument miss.
pub(crate) fn assemble(
    dispatch: &Dispatch,
    outcomes: Vec<(usize, FileOutcome)>,
    last_failed: Option<&HashSet<String>>,
) -> Result<Assembled, CollectError> {
    let targets = &dispatch.targets;
    // Reassemble by dispatch index — NOT in completion order.  Tier S's answers seed the
    // slots and the workers' fill the holes; a target can never have both, because `plan`
    // only assigns the ones Tier S left `None`.
    let mut slots: Vec<Option<FileOutcome>> = dispatch
        .static_tests
        .iter()
        .map(|tests| {
            tests.as_ref().map(|tests| FileOutcome {
                tests: tests.clone(),
                // Tier S never produces a collection error: a file it cannot parse, or one
                // whose import could fail, is refused as dynamic and the worker reports the
                // error with pytest's own wording.
                error: None,
                // ...and for the same reason it never produces a module-level skip: the
                // skip is raised *by running* the module, which Tier S does not do. A file
                // whose top level calls anything is refused as dynamic long before this.
                skipped: None,
                warnings: Vec::new(),
            })
        })
        .collect();
    for (index, outcome) in outcomes {
        slots[index] = Some(outcome);
    }
    let mut slots = targets
        .iter()
        .zip(slots)
        .map(|(path, slot)| {
            slot.ok_or_else(|| CollectError::MissingResponse { path: path.clone() })
        })
        .collect::<Result<Vec<FileOutcome>, CollectError>>()?;
    let picks = select_node_ids(dispatch, &slots, last_failed)?;

    // A whole-module target is emitted once, as one contiguous run starting at index 0, so
    // its tests are moved; only a target narrowed by `::` names is cloned from.
    let mut whole = vec![false; targets.len()];
    for entry in dispatch
        .entries
        .iter()
        .filter(|entry| entry.names.is_empty())
    {
        whole[entry.target] = true;
    }
    let mut tests = Vec::with_capacity(picks.len());
    for &(target, index) in &picks {
        if !whole[target] {
            tests.push(slots[target].tests[index].clone());
        } else if index == 0 {
            tests.append(&mut slots[target].tests);
        }
    }
    let origin = picks.iter().map(|(target, _)| *target).collect();
    let module_skipped = slots.iter().filter(|slot| slot.skipped.is_some()).count();
    let errors = slots.into_iter().filter_map(|slot| slot.error).collect();

    Ok(Assembled {
        tests,
        errors,
        origin,
        module_skipped,
    })
}

/// Collapse per-worker results, keeping the **first** failure in worker order so the
/// reported error is deterministic however the pool interleaves.
pub(crate) fn join_pool<T>(
    results: Vec<Result<Vec<T>, CollectError>>,
) -> Result<Vec<T>, CollectError> {
    let mut merged = Vec::new();
    let mut failure: Option<CollectError> = None;
    for result in results {
        match result {
            Ok(items) => merged.extend(items),
            Err(err) => failure = failure.or(Some(err)),
        }
    }
    match failure {
        Some(err) => Err(err),
        None => Ok(merged),
    }
}

fn collect_with_launcher(
    invocation_dir: &Path,
    args: &[PathBuf],
    launcher: &WorkerLauncher,
    workers: usize,
    options: &CollectOptions,
) -> Result<CollectionManifest, CollectError> {
    // Compile the expressions before anything else, so a malformed `-k` costs a usage error
    // rather than a pool spawn; pytest's `UsageError` does not wait for a test to exist
    // either (`_pytest/mark/__init__.py::_parse_expression` runs from
    // `pytest_collection_modifyitems`, which is called for every session).
    let _ = select_mask(&[], options.keyword.as_deref(), options.mark.as_deref())
        .map_err(CollectError::Selection)?;

    let mut dispatch = plan_with_options(invocation_dir, args, workers, options)?;
    // Tier S answered every file, but only a worker importing the conftests can find a
    // `pytest_collection_modifyitems` in them (#161): one worker, with no files of its own.
    let hook_runtime = matches!(
        &dispatch.init,
        WorkerRequest::Init {
            hook_runtime: true,
            ..
        }
    );
    if hook_runtime && dispatch.assignments.is_empty() {
        dispatch.assignments.push(Vec::new());
    }

    let pool = match spawn_pool(
        &dispatch,
        launcher,
        options.pytest_fallback,
        None,
        &|_| None,
        false,
    )
    .map(|(pool, _)| pool)
    {
        Err(CollectError::HandOff(reasons)) => {
            return Ok(CollectionManifest {
                schema_version: MANIFEST_SCHEMA_VERSION,
                rootdir: dispatch.rootdir,
                tests: Vec::new(),
                errors: Vec::new(),
                deselected: 0,
                module_skipped: 0,
                pytest_fallback: reasons,
            })
        }
        pool => pool?,
    };

    let results = std::thread::scope(|scope| {
        let handles: Vec<_> = pool
            .into_iter()
            .zip(dispatch.assignments.iter().cloned())
            .map(|(worker, files)| {
                let keys = &dispatch.assert_keys;
                let late = &dispatch.late_conftests;
                scope.spawn(move || run_worker(worker, files, keys, late))
            })
            .collect();
        handles
            .into_iter()
            .enumerate()
            .map(|(index, handle)| {
                handle
                    .join()
                    .unwrap_or(Err(CollectError::WorkerPanicked { worker: index }))
            })
            .collect::<Vec<_>>()
    });

    // Each worker stays up past its files, for `pytest_collection_modifyitems` (#161).
    let mut alive = Vec::new();
    let results = results
        .into_iter()
        .map(|result| {
            result.map(|(outcomes, worker)| {
                alive.push(worker);
                outcomes
            })
        })
        .collect();
    let handed = |reasons: Vec<String>| CollectionManifest {
        schema_version: MANIFEST_SCHEMA_VERSION,
        rootdir: dispatch.rootdir.clone(),
        tests: Vec::new(),
        errors: Vec::new(),
        deselected: 0,
        module_skipped: 0,
        pytest_fallback: reasons,
    };

    // Node ids select inside `assemble`, then `-k`/`-m` filter what they selected — pytest's
    // order, which is why `test_m.py::test_a -k test_b` is `1 deselected`, not 7.
    let outcomes = match join_pool(results) {
        Ok(outcomes) => outcomes,
        Err(err) => {
            quit_all(&mut alive);
            return Err(err);
        }
    };
    // The pool's collection failures win (above); past them, a hook only pytest can run means
    // nothing rustest collected is the answer, so none of it is offered.
    // A `workerinput` check too: the plugin it guards is registered in pytest's one process,
    // and its session-end hooks with it.
    let refusals = launcher
        .single_process_hooks()
        .then(|| SESSION_END_IN_COLLECT_ONLY.to_string())
        .into_iter()
        // A test file that uses `pytester`: only pytest collects it (B-lite runs such files
        // in a run, not in a listing).
        .chain(
            outcomes
                .iter()
                .filter_map(|(_, outcome)| outcome.error.as_ref())
                .find(|error| {
                    error
                        .message
                        .contains(crate::engine::execute::PYTESTER_MARK)
                })
                .map(|_| {
                    "rustest could not import pytester: pytest's in-process test runner".to_string()
                }),
        )
        .collect::<Vec<_>>();
    if !options.pytest_fallback {
        launcher.note_hooks(refusals.as_slice());
    }
    if options.pytest_fallback {
        let hooks: Vec<String> = launcher
            .hooks_needing_pytest()
            .into_iter()
            .chain(refusals)
            .chain(crate::engine::manifest::plugin_handoff(
                outcomes.iter().flat_map(|(_, outcome)| &outcome.tests),
                true,
            ))
            .collect();
        if !hooks.is_empty() {
            quit_all(&mut alive);
            return Ok(handed(hooks));
        }
    }
    // Tier S lists a file without importing it, so its tests carry no record for the hook to
    // see: collect again with every file imported, as a run does (#161).
    // ponytail: such a tree is collected twice (its conftests configure twice); route it to
    // Tier D up front if that shows.
    let static_answered = dispatch
        .static_tests
        .iter()
        .flatten()
        .any(|tests| !tests.is_empty());
    if launcher.modifies_items() && static_answered {
        quit_all(&mut alive);
        let options = CollectOptions {
            tier: TierMode::DynamicOnly,
            ..options.clone()
        };
        return collect_with_launcher(invocation_dir, args, launcher, workers, &options);
    }
    let selected = assemble(&dispatch, outcomes, None).and_then(|mut assembled| {
        let selected = select_in_workers(&mut alive, &mut assembled, &dispatch, launcher, options);
        selected.map(|selected| (assembled, selected))
    });
    let shutdown = if matches!(&selected, Ok((_, Selected::Kept(..)))) {
        on_each(&mut alive, |_, worker| worker.shutdown()).map(|_| ())
    } else {
        quit_all(&mut alive);
        Ok(())
    };
    drop(alive);
    if !matches!(&selected, Ok((_, Selected::HandOff(_)))) {
        launcher.warn_unrun_hooks();
    }
    let (mut assembled, selected) = selected?;
    shutdown?;
    let (surviving, deselected) = match selected {
        Selected::Kept(surviving, deselected) => (surviving, deselected),
        Selected::HandOff(reasons) => return Ok(handed(reasons)),
    };
    assembled.tests = surviving
        .iter()
        .map(|&index| assembled.tests[index].clone())
        .collect();
    let needs = if options.pytest_fallback {
        crate::engine::manifest::plugin_handoff(&assembled.tests, false)
    } else {
        Vec::new()
    };
    let native = needs.is_empty();
    Ok(CollectionManifest {
        schema_version: MANIFEST_SCHEMA_VERSION,
        rootdir: dispatch.rootdir,
        tests: if native { assembled.tests } else { Vec::new() },
        errors: if native { assembled.errors } else { Vec::new() },
        deselected: if native { deselected } else { 0 },
        module_skipped: if native { assembled.module_skipped } else { 0 },
        pytest_fallback: needs,
    })
}

/// `pytest_collection_modifyitems` and `-k`/`-m` over a listing, as a run applies them at its
/// barrier ([`select_around_hooks`]): with several workers each imports every collected
/// module first, and each stage runs in every worker and must get one answer.
fn select_in_workers(
    workers: &mut [Worker],
    assembled: &mut Assembled,
    dispatch: &Dispatch,
    launcher: &WorkerLauncher,
    options: &CollectOptions,
) -> Result<Selected, CollectError> {
    let modifies = launcher.modifies_items();
    if modifies && workers.len() > 1 {
        on_each(workers, |index, worker| {
            others_files(&dispatch.assignments, index)
                .iter()
                .try_for_each(|path| worker.collect_one(path, None).map(|_| ()))
        })?;
    }
    let mut accepted = false;
    let mut modify = |stage: u8, tests: &[CollectedTest]| -> Result<Modified, RunError> {
        if !modifies {
            return Ok(Modified::Unchanged);
        }
        let line = modify_items_line(stage, tests, accepted);
        let answers = on_each(workers, |_, worker| worker.modify_items(&line))?;
        let modified = settle(answers, launcher, options.pytest_fallback);
        accepted = matches!(modified, Modified::Effects(_));
        Ok(modified)
    };
    let prefixes = crate::engine::selection::deselect_prefixes(options.hook_context.as_ref());
    select_around_hooks(
        assembled,
        options.keyword.as_deref(),
        options.mark.as_deref(),
        &prefixes,
        &mut modify,
    )
    .map_err(|err| match err {
        RunError::Collect(err) => err,
        RunError::Selection(err) => CollectError::Selection(err),
    })
}

/// [`Worker::quit`] for a whole pool, at once.
fn quit_all(workers: &mut [Worker]) {
    let _ = on_each(workers, |_, worker| {
        let _ = worker.shutdown_and_reap();
        Ok(())
    });
}

/// `task` on every worker at once; the first failure in worker order.
fn on_each<T: Send>(
    workers: &mut [Worker],
    task: impl Fn(usize, &mut Worker) -> Result<T, CollectError> + Sync,
) -> Result<Vec<T>, CollectError> {
    std::thread::scope(|scope| {
        let task = &task;
        let handles: Vec<_> = workers
            .iter_mut()
            .enumerate()
            .map(|(index, worker)| scope.spawn(move || task(index, worker)))
            .collect();
        handles
            .into_iter()
            .enumerate()
            .map(|(worker, handle)| {
                handle
                    .join()
                    .unwrap_or(Err(CollectError::WorkerPanicked { worker }))
            })
            .collect()
    })
}

// ---------------------------------------------------------------------------
// The walk — `_pytest/main.py`, `_pytest/python.py`, `_pytest/pathlib.py`
// ---------------------------------------------------------------------------

/// Resolve config and produce the files to collect, in walk order.
///
/// Test-only.  Production ([`plan_with_options`]) resolves config and calls
/// [`discover_targets`] itself, with the tri-state `codeblocks` decision made in between —
/// see that function for why the two steps are split.  This composes the same two steps
/// for tests that only care about an already-decided `codeblocks: bool`.
#[cfg(test)]
fn discover(
    invocation_dir: &Path,
    args: &[PathBuf],
    codeblocks: bool,
) -> Result<(ResolvedConfig, Vec<PathBuf>), CollectError> {
    // `os.getcwd()` — what pytest's `invocation_params.dir` always is — is absolute and
    // free of `.`/`..`; normalising here gives callers the same guarantee for free.
    let invocation_dir = normpath(invocation_dir);
    let config = resolve_config(&invocation_dir, args).map_err(CollectError::Config)?;
    let (targets, _, _, _) = discover_targets(
        &config,
        &invocation_dir,
        args,
        codeblocks,
        &Ignore::default(),
    )?;
    Ok((config, targets))
}

/// The target half of [`discover`]: resolve the roots against an already-resolved config,
/// then run `Session.collect` over a [`NodeCache`] and `genitems` over what it yielded.
///
/// Split out from `discover` so [`plan_with_options`] can resolve config exactly once,
/// decide the tri-state `codeblocks` value from CLI-or-config, and only then walk — a
/// second config resolution here would risk drifting from the one that decision was made
/// against.
///
/// Returns one target per **module object** and the [`Entry`] list in argument order.  Every
/// node-id argument into one module object shares its target, so a file named by K ids is
/// collected once; a file reached twice as *different* objects (`a.py a.py`) is two targets,
/// as pytest collects it twice.  The name half of the walk needs the collected tests and
/// happens in [`select_node_ids`].
fn discover_targets(
    config: &ResolvedConfig,
    invocation_dir: &Path,
    args: &[PathBuf],
    codeblocks: bool,
    ignore: &Ignore,
) -> Result<Discovered, CollectError> {
    let args = initial_paths(invocation_dir, args, config)?;
    // `Config._decide_confcutdir`: the ini file's directory, else the rootdir.
    let confcutdir = config
        .config_file
        .as_ref()
        .and_then(|file| file.parent())
        .unwrap_or(&config.rootdir);
    let mut cache = NodeCache::default();

    // `Session.collect`: every argument, in order, before anything is expanded.
    let mut yielded = Vec::with_capacity(args.len());
    for arg in &args {
        // `paths`: the argument and every parent `_is_in_confcutdir` accepts, i.e. every
        // parent that is not a strict ancestor of confcutdir.
        let mut chain = vec![arg.path.as_path()];
        for parent in arg.path.ancestors().skip(1) {
            if confcutdir.ancestors().skip(1).any(|above| above == parent) {
                break;
            }
            chain.insert(0, parent);
        }
        let plain_file = arg.names.is_empty() && arg.path.is_file();
        let mut node = cache.top(chain[0]);
        for (index, path) in chain.iter().enumerate().skip(1) {
            node = cache.child(node, path, plain_file && index + 1 == chain.len());
        }
        if !arg.names.is_empty() {
            node_id_file(&arg.path, &arg.names, codeblocks)?;
            // The module is passed *through* on the way to its names.
            cache.nodes[node].collected = true;
        }
        yielded.push(node);
    }

    // `genitems`: a yielded collector already in the cache expands to nothing.
    let mut targets = Vec::new();
    let mut entries = Vec::new();
    let mut walked_conftests = Vec::new();
    let mut hypothesis_dir = None;
    let mut module_targets: HashMap<usize, usize> = HashMap::new();
    for (arg, node) in args.iter().zip(yielded) {
        if !arg.names.is_empty() {
            let target = *module_targets.entry(node).or_insert_with(|| {
                targets.push(arg.path.clone());
                targets.len() - 1
            });
            entries.push(Entry {
                target,
                names: arg.names.clone(),
                arg: format!("{}::{}", arg.path.display(), arg.names.join("::")),
            });
            continue;
        }
        if std::mem::replace(&mut cache.nodes[node].collected, true) {
            continue;
        }
        let mut files = Vec::new();
        if arg.path.is_dir() {
            let from = walked_conftests.len();
            walk(
                &arg.path,
                config,
                ignore,
                &mut files,
                &mut walked_conftests,
                &mut hypothesis_dir,
            );
            for (_, at) in &mut walked_conftests[from..] {
                *at += targets.len();
            }
        } else if initial_file_target(&arg.path, codeblocks)? {
            files.push(arg.path.clone());
        }
        for file in files {
            entries.push(Entry {
                target: targets.len(),
                names: Vec::new(),
                arg: String::new(),
            });
            targets.push(file);
        }
    }
    Ok((targets, entries, walked_conftests, hypothesis_dir))
}

/// The session's conftests in pytest's registration order, for `init` (protocol v13) -- or
/// none, when none of them may define a hook and the worker's lazy import is pytest's answer.
///
/// First the **initial** ones, `PytestPluginManager._set_initial_conftests`: for each argument
/// (node-id suffix dropped), its directory's chain from `confcutdir` down, then the chain of
/// every `test*` subdirectory of a directory argument (`_try_load_conftest`; sorted here, where
/// `Path.glob` follows the directory listing). Then every directory the walk entered, in walk
/// order. A file is listed once, at its first position. The second list is the non-initial
/// ones with the index of the first target the walk reaches after each: pytest imports such a
/// conftest when its walk enters the directory, so a worker imports it before collecting that
/// target ([`Worker::import_late_conftests`]).
///
/// "May define a hook" is textual and generous: the file mentions `pytest_` at all (a hook,
/// `pytest_plugins`, an import of either). Over-approximating costs every worker importing
/// every conftest, which pytest-xdist does anyway; missing one would leave a hook the runtime
/// never registered, which the worker's lazy import still reports and hands off.
fn session_conftests(
    config: &ResolvedConfig,
    invocation_dir: &Path,
    args: &[PathBuf],
    first_pass: &[PathBuf],
    walked: &[(PathBuf, usize)],
) -> Result<(Vec<ConftestWire>, LateConftests, bool), CollectError> {
    let confcutdir = config
        .config_file
        .as_ref()
        .and_then(|file| file.parent())
        .unwrap_or(&config.rootdir);
    let chain = |directory: &Path| -> Vec<PathBuf> {
        let mut found: Vec<PathBuf> = directory
            .ancestors()
            .take_while(|parent| !confcutdir.ancestors().skip(1).any(|above| above == *parent))
            .map(|parent| parent.join("conftest.py"))
            .filter(|conftest| conftest.is_file())
            .collect();
        found.reverse();
        found
    };
    // `_set_initial_conftests` over pytest's first-pass positionals when the CLI sent them (a
    // conftest option's value word among them): `::` dropped, a word that is no path skipped,
    // and none left means the invocation directory, with no `testpaths`.
    let paths: Vec<PathBuf> = if first_pass.is_empty() {
        initial_paths(invocation_dir, args, config)?
            .into_iter()
            .map(|arg| arg.path)
            .collect()
    } else {
        let found: Vec<PathBuf> = first_pass
            .iter()
            .map(|word| {
                let word = word.to_string_lossy();
                normpath(&invocation_dir.join(word.split("::").next().unwrap_or_default()))
            })
            .filter(|path| path.exists())
            .collect();
        if found.is_empty() {
            vec![invocation_dir.to_path_buf()]
        } else {
            found
        }
    };
    let mut initial: Vec<PathBuf> = Vec::new();
    for path in paths {
        let anchor = if path.is_dir() {
            path.clone()
        } else {
            path.parent()
                .map_or_else(|| path.clone(), Path::to_path_buf)
        };
        initial.extend(chain(&anchor));
        if path.is_dir() {
            let mut subdirs: Vec<PathBuf> = std::fs::read_dir(&path)
                .into_iter()
                .flatten()
                .flatten()
                .filter(|entry| is_test_glob(&entry.file_name().to_string_lossy()))
                .map(|entry| entry.path())
                .filter(|path| path.is_dir())
                .collect();
            // `Path.glob` lists in directory order: NTFS's is case-insensitive.
            if cfg!(windows) {
                subdirs.sort_by_key(|path| path.to_string_lossy().to_lowercase());
            } else {
                subdirs.sort();
            }
            for subdir in subdirs {
                initial.extend(chain(&subdir));
            }
        }
    }
    let mut seen: HashSet<PathBuf> = HashSet::new();
    let mut ordered = Vec::new();
    let mut late = Vec::new();
    for (path, at) in initial
        .into_iter()
        .map(|path| (path, None))
        .chain(walked.iter().map(|(path, at)| (path.clone(), Some(*at))))
    {
        if seen.insert(path.clone()) {
            ordered.push(ConftestWire {
                path: to_posix(&path),
                initial: at.is_none(),
            });
            if let Some(at) = at {
                late.push((at, path));
            }
        }
    }
    let may_define_hooks = seen.iter().any(|path| {
        std::fs::read(path).map_or(true, |source| {
            source
                .windows(b"pytest_".len())
                .any(|window| window == b"pytest_")
        })
    });
    Ok(if may_define_hooks {
        (ordered, late, true)
    } else {
        ordered.retain(|conftest| conftest.initial);
        (ordered, Vec::new(), false)
    })
}

/// pytest's `anchor.glob("test*")` match, which is case-insensitive on Windows.
fn is_test_glob(name: &str) -> bool {
    if cfg!(windows) {
        name.to_lowercase().starts_with("test")
    } else {
        name.starts_with("test")
    }
}

/// The hook runtime's non-initial conftests, each after the index of the first target the walk
/// reaches after it ([`session_conftests`]).
pub(crate) type LateConftests = Vec<(usize, PathBuf)>;

/// What the walk found: the targets, the argument entries, the conftests of every directory
/// it entered, in walk order, each with the index of the next target after it, and the first
/// `.hypothesis` directory it reached unpruned ([`walk`]).
type Discovered = (
    Vec<PathBuf>,
    Vec<Entry>,
    Vec<(PathBuf, usize)>,
    Option<PathBuf>,
);

/// One resolved command-line argument: `_pytest/main.py::CollectionArgument`.
struct CollectionArgument {
    /// Absolute and normalised (`absolutepath`).
    path: PathBuf,
    /// The `::` selection parts; empty for a plain path.
    names: Vec<String>,
}

/// One thing the arguments selected: a target, whole or narrowed by `::` names.
#[derive(Debug, Clone)]
pub(crate) struct Entry {
    target: usize,
    /// Empty for a whole module.
    names: Vec<String>,
    /// pytest's report form, `"::".join((str(argpath), *names))`; empty for a whole module.
    arg: String,
}

/// The objects of pytest's collection cache, reduced to the one question that decides which
/// tests an argument list yields: **is this node the same object as that one, and has it been
/// collected?**
///
/// pytest has no deduplication rule as such.  `Session.collect` walks every argument down
/// from its top directory, *collecting* each node it passes through (`_collect_one_node`,
/// cached), and yields the node the argument names; only then does `genitems` expand what
/// was yielded — and it expands a collector **only if it is not already in the cache**.  So
/// a collector some other argument passed *through* yields nothing.  The cache's one hole
/// (`Session.collect` l. 908-913, *"files given directly multiple times on the command line
/// should not be deduplicated"*) is a plain file argument, which re-collects its directory
/// with `handle_dupes=False` and so hands out fresh objects for everything in it.
///
/// **Probed** on pytest 8.4.2 (`--collect-only -q`, tree = `test_a.py` with `one two`,
/// `pkg/test_b.py` with `three`, and `test_m.py`/`sub/test_n.py` for the node ids):
///
/// | arguments | pytest collects |
/// |---|---|
/// | `test_a.py test_a.py` (or `./test_a.py`) | `one two one two` |
/// | `pkg pkg/test_b.py`, `pkg/test_b.py pkg`, `pkg pkg` | `three` |
/// | `. .` | `three one two` |
/// | `. test_a.py`, `test_a.py .` | `one two` |
/// | `. pkg`, `pkg .` | `three` |
/// | `test_m.py::test_a .` | `test_a` |
/// | `test_m.py test_m.py::test_a` | `test_a` |
/// | `test_m.py::test_a test_m.py` | `test_a`, then all of `test_m.py` |
/// | `sub test_m.py sub/test_n.py::test_a` | all of `sub`, all of `test_m.py`, `test_a` (11) |
///
/// The `.`-plus-something rows silently drop tests the user named by `.`; that is pytest's
/// answer, and the one rustest gives.
#[derive(Default)]
struct NodeCache {
    nodes: Vec<CacheNode>,
    /// `Session._collect_path`'s `path_cache`: one object per top path.
    tops: HashMap<PathBuf, usize>,
}

#[derive(Default)]
struct CacheNode {
    collected: bool,
    children: HashMap<PathBuf, usize>,
}

impl NodeCache {
    fn node(&mut self) -> usize {
        self.nodes.push(CacheNode::default());
        self.nodes.len() - 1
    }

    fn top(&mut self, path: &Path) -> usize {
        if let Some(node) = self.tops.get(path) {
            return *node;
        }
        let node = self.node();
        self.tops.insert(path.to_path_buf(), node);
        node
    }

    /// Collect `parent` (fresh when `recollect`, else from the cache) and return its child
    /// at `path`.
    fn child(&mut self, parent: usize, path: &Path, recollect: bool) -> usize {
        if recollect || !self.nodes[parent].collected {
            self.nodes[parent].children.clear();
            self.nodes[parent].collected = true;
        }
        if let Some(child) = self.nodes[parent].children.get(path) {
            return *child;
        }
        let child = self.node();
        self.nodes[parent]
            .children
            .insert(path.to_path_buf(), child);
        child
    }
}

/// A node-id argument's file must be one a collector claims, or the directory has no child
/// matching it and pytest reports `not found` against the directory (probed: `<Dir name>`,
/// and `<DoctestTextfile notes.txt>` for the doctest suffixes, which *are* claimed and then
/// hold no names).  Raised on its own, ahead of any other argument's `not found`, where pytest
/// would list them together.
fn node_id_file(path: &Path, names: &[String], codeblocks: bool) -> Result<(), CollectError> {
    if is_python_source(path) || (codeblocks && is_markdown(path)) {
        return Ok(());
    }
    let name = |path: &Path| path.file_name().map(|n| n.to_string_lossy().into_owned());
    let collector = match path.extension().and_then(|ext| ext.to_str()) {
        Some("txt" | "rst") => format!("DoctestTextfile {}", name(path).unwrap_or_default()),
        _ => {
            let dir = path.parent().unwrap_or(path);
            let kind = if dir.join("__init__.py").is_file() {
                "Package"
            } else {
                "Dir"
            };
            format!("{kind} {}", name(dir).unwrap_or_default())
        }
    };
    Err(CollectError::Usage(vec![format!(
        "not found: {}::{}\n(no match in any of [<{collector}>])",
        path.display(),
        names.join("::")
    )]))
}

/// Resolve the [`Entry`] list against the collected outcomes: which `(target, test index)`
/// pairs run, in order.  The name half of `Session.collect`, `genitems`, and the
/// duplicate-item drop.
///
/// * **Names.** Each entry's parts are matched with [`walk_names`] against its target's
///   tests.  A miss is pytest's `not found: <arg>\n(no match in any of [...])`, or `found no
///   collectors for <arg>` when nothing was even blamed (too many parts, or a file that
///   failed to import or skipped itself at module level).  Every miss is reported together,
///   in argument order, as pytest does.
/// * **Expansion.** A matched class expands to all its tests — unless some argument passed
///   *through* it (`TestC TestC::test_one` runs one test) or an earlier one already
///   expanded it.  A target is one module object, so it is the key, like everything in the
///   cache.
/// * **Duplicates.** A test reached by name is the cached item object, so reaching it again
///   is the same object, and pytest's `reorder_items` (`dict.fromkeys(items)`) keeps the
///   first.  A test reached by expansion is a fresh object and is never dropped.
/// * **`--lf`.** `LFPluginCollSkipfiles`: once a module whose direct children include a
///   last-failed test has been collected, every later module outside the last-failed files
///   collects as empty — so a node id into one *misses*.  Probed: `--lf test_m.py::test_b
///   sub/test_n.py::test_a` exits 4; in the other order it runs.
fn select_node_ids(
    dispatch: &Dispatch,
    slots: &[FileOutcome],
    last_failed: Option<&HashSet<String>>,
) -> Result<Vec<(usize, usize)>, CollectError> {
    let lf_files: HashSet<&str> = last_failed
        .into_iter()
        .flatten()
        .map(|id| id.split("::").next().unwrap_or(""))
        .collect();
    let mut lf_skipping = false;
    let mut empty_modules: HashMap<usize, bool> = HashMap::new();
    let mut names_of: HashMap<usize, Vec<Vec<String>>> = HashMap::new();
    let mut collected: HashSet<(usize, Vec<String>)> = HashSet::new();
    let mut walks = Vec::with_capacity(dispatch.entries.len());
    let mut errors = Vec::new();

    // Pass 1, every argument before any expansion — exactly as `Session.collect` runs to
    // completion before `genitems` starts.
    for entry in &dispatch.entries {
        let outcome = &slots[entry.target];
        if entry.names.is_empty() {
            walks.push(None);
            continue;
        }
        if outcome.error.is_some() || outcome.skipped.is_some() {
            errors.push(format!("found no collectors for {}", entry.arg));
            continue;
        }
        let names = names_of
            .entry(entry.target)
            .or_insert_with(|| outcome.tests.iter().map(names_below_file).collect());
        let empty = *empty_modules.entry(entry.target).or_insert_with(|| {
            let file = dispatch.targets[entry.target]
                .strip_prefix(&dispatch.rootdir_path)
                .map(to_posix)
                .unwrap_or_default();
            if lf_skipping && !lf_files.contains(file.as_str()) {
                return true;
            }
            lf_skipping |= lf_files.contains(file.as_str())
                && outcome.tests.iter().zip(names.iter()).any(|(test, names)| {
                    names.len() == 1 && last_failed.is_some_and(|lf| lf.contains(&test.id))
                });
            false
        });
        let walk = walk_names(if empty { &[] } else { names }, &entry.names);
        if walk.matched.is_empty() {
            errors.push(match walk.unmatched.as_slice() {
                [] => format!("found no collectors for {}", entry.arg),
                unmatched => {
                    let file = dispatch.targets[entry.target]
                        .file_name()
                        .unwrap_or_default();
                    let reprs: Vec<String> = unmatched
                        .iter()
                        .map(|node| match node.last() {
                            None => format!("<Module {}>", file.to_string_lossy()),
                            Some(class) => format!("<Class {class}>"),
                        })
                        .collect();
                    format!(
                        "not found: {}\n(no match in any of [{}])",
                        entry.arg,
                        reprs.join(", ")
                    )
                }
            });
        }
        collected.extend(walk.collected.into_iter().map(|node| (entry.target, node)));
        walks.push(Some(walk.matched));
    }
    if !errors.is_empty() {
        return Err(CollectError::Usage(errors));
    }

    // Pass 2, `genitems` and the duplicate drop.
    // Several items can share one name (`CollectedTest::nth`): pytest's walk matches them all.
    let mut items_of: HashMap<usize, HashMap<&[String], Vec<usize>>> = HashMap::new();
    let mut seen_items: HashSet<(usize, usize)> = HashSet::new();
    let mut picks = Vec::new();
    for (entry, matched) in dispatch.entries.iter().zip(walks) {
        let target = entry.target;
        let Some(matched) = matched else {
            picks.extend((0..slots[target].tests.len()).map(|index| (target, index)));
            continue;
        };
        let names = &names_of[&target];
        let items = items_of.entry(target).or_insert_with(|| {
            let mut items: HashMap<&[String], Vec<usize>> = HashMap::with_capacity(names.len());
            for (index, names) in names.iter().enumerate() {
                items.entry(names.as_slice()).or_default().push(index);
            }
            items
        });
        // A node matched by name is an item or a class, never both, so an argument's items can be
        // put back in source order: ones that share a name need not be next to each other.
        let mut named: Vec<usize> = matched
            .iter()
            .filter_map(|node| items.get(node.as_slice()))
            .flatten()
            .copied()
            .collect();
        named.sort_unstable();
        named.retain(|&item| seen_items.insert((target, item)));
        picks.extend(named.into_iter().map(|item| (target, item)));
        for node in matched {
            if items.contains_key(node.as_slice()) {
                continue;
            }
            if collected.insert((target, node.clone())) {
                picks.extend(
                    (0..names.len())
                        .filter(|index| names[*index].starts_with(&node))
                        .map(|index| (target, index)),
                );
            }
        }
    }
    Ok(picks)
}

/// A collected test's name path below its file: its id with the file part
/// ([`CollectedTest::path`]) removed, split by [`name_parts`].
fn names_below_file(test: &CollectedTest) -> Vec<String> {
    let rest = test
        .id
        .strip_prefix(test.path.as_str())
        .and_then(|rest| rest.strip_prefix("::"))
        .unwrap_or(&test.id);
    name_parts(rest)
}

/// What to do with an initial path that is a **file**, and the one place pytest's exit-4
/// `found no collectors` is decided.
///
/// An initial path skips the `python_files` filter entirely:
/// `_pytest/python.py::pytest_collect_file` only consults `path_matches_patterns` when
/// `not parent.session.isinitpath(file_path)`.  The `.py` suffix test is *outside* that
/// guard, so it still applies — which leaves the question of what happens to everything
/// else.  **Probed** (pytest 8.4.2, file named on the command line, no other args):
///
/// | argument | pytest exit | why |
/// |---|---|---|
/// | `notes.py` | 0 / 5 | collected as a Module |
/// | `notes.txt` | **5** | `_pytest/doctest.py::_is_doctest` — `path.suffix in (".txt", ".rst") and parent.session.isinitpath(path)` — collects a `DoctestTextfile`, which finds no doctests |
/// | `notes.rst` | **5** | same branch |
/// | `notes.dat`, `notes.md` | **4** | no collector claims it; `perform_collect` raises `UsageError("found no collectors for ...")` |
///
/// The `.txt`/`.rst` row is the one that would be got wrong by intuition: those are *not*
/// usage errors, because pytest's doctest tier claims them unconditionally for an initial
/// path (the `--doctest-glob` default of `test*.txt` governs only files found by *walking*).
/// the engine has no doctest tier, so it produces no tests for them — the same observable answer,
/// reached a different way, and recorded here rather than left to coincidence.
///
/// Returns `Ok(true)` when the file is a collection target, `Ok(false)` when it is
/// legitimately empty, and the usage error otherwise.
///
/// `.md` is rustest's own row and the only departure from the table: pytest answers **4**
/// for `notes.md`, rustest collects its python fences (see [`is_markdown`]).  With
/// `--no-codeblocks` the pytest answer is restored exactly.
fn initial_file_target(path: &Path, codeblocks: bool) -> Result<bool, CollectError> {
    if is_python_source(path) {
        return Ok(true);
    }
    if codeblocks && is_markdown(path) {
        return Ok(true);
    }
    let suffix = path.extension().and_then(|ext| ext.to_str()).unwrap_or("");
    if suffix == "txt" || suffix == "rst" {
        return Ok(false);
    }
    Err(CollectError::NoCollectors(path.to_path_buf()))
}

/// The roots of the walk: CLI args, else `testpaths`, else the invocation dir.
///
/// Port of `_pytest/config/__init__.py::Config._decide_args`, with argument parsing from
/// `_pytest/main.py::resolve_collection_argument` (`::` selection parts split off) and
/// `_pytest/config/findpaths.py::get_dirs_from_args` (option-looking args dropped).
///
/// One scope limit, 1b.2 territory: `testpaths` entries are treated as plain paths; pytest
/// additionally expands them as recursive globs (`glob.iglob(path, recursive=True)`).
fn initial_paths(
    invocation_dir: &Path,
    args: &[PathBuf],
    config: &ResolvedConfig,
) -> Result<Vec<CollectionArgument>, CollectError> {
    let mut roots = Vec::new();
    for arg in args {
        let raw = arg.to_string_lossy();
        if raw.starts_with('-') {
            continue;
        }
        let (file_part, names) = split_collection_argument(&raw);
        let path = absolutepath(invocation_dir, Path::new(file_part));
        if !path.exists() {
            return Err(CollectError::ArgNotFound(PathBuf::from(raw.as_ref())));
        }
        if !names.is_empty() && path.is_dir() {
            return Err(CollectError::Usage(vec![format!(
                "directory argument cannot contain :: selection parts: {raw}"
            )]));
        }
        roots.push(CollectionArgument { path, names });
    }
    if !roots.is_empty() {
        return Ok(roots);
    }

    // `_decide_args`: testpaths are consulted only when the invocation dir *is* the
    // rootdir, so `cd subdir && pytest` never silently re-runs the whole suite.
    let mut paths = Vec::new();
    if invocation_dir == config.rootdir {
        for testpath in &config.testpaths {
            let path = absolutepath(invocation_dir, Path::new(testpath));
            if path.exists() {
                paths.push(path);
            }
        }
    }
    if paths.is_empty() {
        // The `if not result:` fallback: collect from the invocation dir.
        paths.push(invocation_dir.to_path_buf());
    }
    Ok(paths
        .into_iter()
        .map(|path| CollectionArgument {
            path,
            names: Vec::new(),
        })
        .collect())
}

/// Depth-first, name-sorted traversal.
///
/// Source: `_pytest/main.py::Dir.collect` — `for direntry in scandir(self.path)` over
/// `_pytest/pathlib.py::scandir`, whose default `sort_key` is `entry.name`; directories
/// and files are visited in one interleaved sorted pass, and `Session.genitems` recurses
/// into each yielded collector immediately.  So a subdirectory is descended at the
/// position its *name* sorts to — not before all files, not after them.
///
/// The sort key is `(name != "__init__.py", name)`, which is `_pytest/python.py::Package.collect`'s
/// key ("always collect `__init__.py` first").  Applying it unconditionally is equivalent:
/// a directory holding an `__init__.py` *is* a Package, and in any other directory the
/// first tuple element is constant.
fn walk(
    dir: &Path,
    config: &ResolvedConfig,
    ignore: &Ignore,
    out: &mut Vec<PathBuf>,
    conftests: &mut Vec<(PathBuf, usize)>,
    hypothesis_dir: &mut Option<PathBuf>,
) {
    // `scandir` returns `[]` for a directory that cannot be opened, rather than raising.
    let Ok(reader) = std::fs::read_dir(dir) else {
        return;
    };
    // `Dir.collect` loads the directory's conftest before collecting anything in it, so a
    // directory with no test file still contributes one (protocol v13's `conftests`).
    let conftest = dir.join("conftest.py");
    if conftest.is_file() {
        conftests.push((conftest, out.len()));
    }
    let mut entries: Vec<(bool, String, PathBuf, Option<std::fs::FileType>)> = reader
        .flatten()
        .map(|entry| {
            let name = entry.file_name().to_string_lossy().into_owned();
            // The directory enumeration already carries each entry's type on both platforms
            // this runs on, so `file_type()` is free where `is_dir()`/`is_file()` are a
            // `stat` apiece.  On a 500-file tree that is 1 000 syscalls, and on Windows —
            // where every one is intercepted by whatever scanner is installed — it was the
            // single largest term in a warm collection (see the Phase 2 Task 2 report).
            (
                name != "__init__.py",
                name,
                entry.path(),
                entry.file_type().ok(),
            )
        })
        .collect();
    // Python compares `str` by code point, which for UTF-8 is byte order — Rust's `Ord`
    // for `String` agrees.  The file type is not part of the key and never reached, because
    // no two entries in one directory share a name.
    entries.sort_by(|left, right| (&left.0, &left.1).cmp(&(&right.0, &right.1)));

    for (_, name, path, file_type) in entries {
        // `is_dir`/`is_file` follow symlinks, matching `os.DirEntry.is_dir()`'s default;
        // `DirEntry::file_type` does **not**, so a symlink falls back to the following call.
        if is_dir(&path, file_type) {
            if should_prune(&name, &path, config) || ignore.matches(&path) {
                continue;
            }
            // hypothesis's plugin warns of a `.hypothesis` directory `norecursedirs` does
            // not prune, and skips it: the worker hands that to pytest when it emulates the
            // plugin, and walks it like pytest does when hypothesis is not installed.
            if name == ".hypothesis" && hypothesis_dir.is_none() {
                *hypothesis_dir = Some(path.clone());
            }
            walk(&path, config, ignore, out, conftests, hypothesis_dir);
        } else if is_file(&path, file_type)
            && is_python_source(&path)
            && matches_python_files(&path, config)
            && !ignore.matches(&path)
        {
            // **No `.md` here, deliberately.** A markdown file is collected only when it is
            // named as an *argument* (`initial_file_target`), never when a directory walk
            // happens to pass over it. pytest walks the same tree and collects no markdown
            // at all, so a repo with python fences in its docs got extra tests under
            // flagless rustest and nowhere else -- measured on a real suite, whose docs
            // directory contributed ids pytest never sees, some failing because documentation
            // snippets do not import what they reference.
            // Testing the docs is still one command away (`rustest README.md docs/`), which
            // is how this repo tests its own; it just is not something `rustest tests/`
            // does behind the user's back.
            out.push(path);
        }
    }
}

/// `path.is_dir()` — answered from the directory entry when that is the same answer.
///
/// `DirEntry::file_type` is the type of the entry *itself*, so it disagrees with `Path::is_dir`
/// for exactly one case: a symlink, which `Path::is_dir` follows.  That case falls through to
/// the real call, so this is `is_dir` with the syscall removed rather than a different
/// predicate.  An entry whose type could not be read falls through too.
pub(crate) fn is_dir(path: &Path, file_type: Option<std::fs::FileType>) -> bool {
    match file_type {
        Some(file_type) if !file_type.is_symlink() => file_type.is_dir(),
        _ => path.is_dir(),
    }
}

/// The twin of [`is_dir`] for `path.is_file()`.
pub(crate) fn is_file(path: &Path, file_type: Option<std::fs::FileType>) -> bool {
    match file_type {
        Some(file_type) if !file_type.is_symlink() => file_type.is_file(),
        _ => path.is_file(),
    }
}

/// `--ignore PATH` and `--ignore-glob PATTERN`, which the CLI carries in `hook_context`
/// (`_pytest/main.py::pytest_ignore_collect`): both are made absolute against the invocation
/// directory; a path is ignored when it equals one, or `fnmatch`es a glob as a whole string.
///
/// ponytail: applied to what the walk reaches, not to a path named on the command line
/// (`rustest a.py --ignore=a.py`), and an `--ignore` path is compared case-sensitively on
/// Windows too.
#[derive(Default)]
struct Ignore {
    paths: Vec<PathBuf>,
    globs: Vec<String>,
}

impl Ignore {
    fn from_context(context: Option<&serde_json::Value>, invocation_dir: &Path) -> Self {
        let absolute = |key: &str| -> Vec<PathBuf> {
            context
                .and_then(|context| context.get(key))
                .and_then(serde_json::Value::as_array)
                .into_iter()
                .flatten()
                .filter_map(serde_json::Value::as_str)
                .map(|raw| absolutepath(invocation_dir, Path::new(raw)))
                .collect()
        };
        Ignore {
            paths: absolute("ignore"),
            globs: absolute("ignore_glob")
                .iter()
                .map(|glob| glob.to_string_lossy().into_owned())
                .collect(),
        }
    }

    fn matches(&self, path: &Path) -> bool {
        self.paths.iter().any(|ignored| ignored == path)
            || (!self.globs.is_empty() && {
                let text = path.to_string_lossy();
                self.globs.iter().any(|glob| fnmatch(&text, glob))
            })
    }
}

/// pytest's directory-level ignore rules, in `_pytest/main.py::pytest_ignore_collect` order.
///
/// The initial-path exemption (`Dir.collect` skips this hook for an initial path) is
/// structural here: the walk starts *at* each root, so a root is never tested — which is
/// what makes `rustest build/` collect a directory that `norecursedirs` would otherwise
/// prune.
fn should_prune(name: &str, path: &Path, config: &ResolvedConfig) -> bool {
    // `if collection_path.name == "__pycache__": return True`
    if name == "__pycache__" {
        return true;
    }
    // `if not allow_in_venv and _in_venv(collection_path): return True` — pytest never
    // descends into a virtualenv unless `--collect-in-virtualenv` is given (not a rustest flag
    // yet), however the environment is named.
    if is_virtualenv(path) {
        return true;
    }
    // `if any(fnmatch_ex(pat, collection_path) for pat in norecursepatterns)`
    config
        .norecursedirs
        .iter()
        .any(|pattern| fnmatch_ex(pattern, path))
}

/// `_pytest/main.py::_in_venv` — a virtualenv root carries `pyvenv.cfg` (PEP 405), or
/// `conda-meta/history` for conda environments that predate it.
fn is_virtualenv(path: &Path) -> bool {
    path.join("pyvenv.cfg").is_file() || path.join("conda-meta").join("history").is_file()
}

/// `if file_path.suffix == ".py"` in `_pytest/python.py::pytest_collect_file`.  Python's
/// `.suffix` is case-sensitive, so `.PY` is not a Python file even on Windows.
fn is_python_source(path: &Path) -> bool {
    path.extension().is_some_and(|ext| ext == "py")
}

/// A markdown file, i.e. a **code-block** target.
///
/// This is the one place rustest collects something pytest would not: rustest has tested the
/// python fences in `.md` files, and the project's own docs suite depends on it.
///
/// Kept as a *separate* predicate rather than folded into `python_files` because the two
/// answer different questions: `python_files` is pytest's ini-configurable pattern list and
/// must stay a faithful port, while this is a rustest extension governed by
/// `--no-codeblocks`.  A `.md` file is never matched against `python_files`, so a project
/// setting `python_files = *` does not suddenly acquire two collectors for the same file.
fn is_markdown(path: &Path) -> bool {
    path.extension().is_some_and(|ext| ext == "md")
}

/// `_pytest/python.py::path_matches_patterns` over the config's `python_files`.
fn matches_python_files(path: &Path, config: &ResolvedConfig) -> bool {
    config
        .python_files
        .iter()
        .any(|pattern| fnmatch_ex(pattern, path))
}

/// Port of `_pytest/pathlib.py::fnmatch_ex`, the matcher pytest uses for both
/// `python_files` and `norecursedirs`.
///
/// A separator-free pattern matches the **basename**; a pattern containing a separator
/// matches the **whole path**, and is anchored with a leading `*<sep>` when the path is
/// absolute and the pattern is not.  The Windows branch that rewrites posix separators in
/// the pattern is subsumed by [`matches_file_pattern`], whose `fnmatch` applies
/// `os.path.normcase` — which on Windows already rewrites `/` to `\` in both operands.
fn fnmatch_ex(pattern: &str, path: &Path) -> bool {
    let has_separator =
        pattern.contains(std::path::MAIN_SEPARATOR) || (cfg!(windows) && pattern.contains('/'));

    if !has_separator {
        let name = path
            .file_name()
            .map(|name| name.to_string_lossy().into_owned())
            .unwrap_or_default();
        return matches_file_pattern(&name, &[pattern.to_string()]);
    }

    let anchored = if path.is_absolute() && !is_absolute_pattern(pattern) {
        format!("*{}{pattern}", std::path::MAIN_SEPARATOR)
    } else {
        pattern.to_string()
    };
    matches_file_pattern(&path.to_string_lossy(), &[anchored])
}

/// `os.path.isabs` for the pattern side of [`fnmatch_ex`].
///
/// `Path::is_absolute` on Windows requires a prefix (`C:\`, `\\server\share`), so it needs
/// help for the one shape `ntpath.isabs` treats differently: a **single leading
/// separator**.  And CPython changed its mind about that shape mid-support-window, so this
/// is a version split, not a constant.  Probed directly (`ntpath.isabs`, Windows):
///
/// | pattern | 3.12.12 | 3.13.11 | 3.14.2 | `Path::is_absolute` |
/// |---|---|---|---|---|
/// | `\tests` | **True** | False | False | false |
/// | `/tests` | **True** | False | False | false |
/// | `\\srv\share` | True | True | True | true |
/// | `C:\tests`, `C:/tests` | True | True | True | true |
/// | `C:tests`, `tests/data` | False | False | False | false |
///
/// The 3.13 What's New records the change ("`os.path.isabs()` no longer considers a path
/// starting with exactly one (back)slash to be absolute" on Windows).
///
/// **We follow the 3.12 rule, because 3.12 is this project's floor** (`requires-python`),
/// so it is the oldest oracle a user can hold us to.
///
/// What that costs is *almost* nothing, and the "almost" is worth stating exactly, because
/// it is not obvious.  Under the 3.13+ rule such a pattern is relative, so [`fnmatch_ex`]
/// anchors it: `\tests\data` becomes `*` + `\` + `\tests\data` = `*\\tests\data`, whose
/// **doubled** separator no drive-letter path contains anywhere — so both rules end up
/// matching nothing and agree by accident.  They part company only where a path really does
/// contain a doubled separator: a UNC path, at position 0.  So the whole observable
/// divergence is a `norecursedirs`/`python_files` entry written with exactly one leading
/// separator *whose first segment is a UNC server name* (`\srv\share\...` against
/// `\\srv\share\...`), which the 3.13+ rule matches and we do not.  Pinned by
/// `a_single_leading_separator_pattern_follows_the_312_isabs_rule`, and flagged for the
/// final review as the module's one known pytest divergence.
fn is_absolute_pattern(pattern: &str) -> bool {
    if cfg!(windows) && (pattern.starts_with('/') || pattern.starts_with('\\')) {
        return true;
    }
    Path::new(pattern).is_absolute()
}

// ---------------------------------------------------------------------------
// Routing
// ---------------------------------------------------------------------------

/// FNV-1a, 64-bit.  Chosen over `DefaultHasher` because its output is specified rather
/// than "unspecified and subject to change", which keeps the file→worker mapping stable
/// across toolchain upgrades and therefore reproducible when debugging a collision report.
fn fnv1a(bytes: &[u8]) -> u64 {
    let mut hash: u64 = 0xcbf2_9ce4_8422_2325;
    for byte in bytes {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    hash
}

/// A worker for the import name `name`, by hash: the **tie-break** inside [`route`], not the
/// router itself. A hash is a fine way to break a tie between two equal-weight groups and a
/// poor way to balance a pool, because `hash % workers` is not a permutation and its
/// collisions are what left two of Pynite's sixteen workers with no files at all.
fn worker_for(name: &str, workers: usize) -> usize {
    (fnv1a(name.as_bytes()) % workers.max(1) as u64) as usize
}

/// The module name each target imports under in pytest's default `prepend` import mode: the
/// port of `_worker.py::resolve_module_identity`, which is what the worker really imports by.
/// A file whose directory has no `__init__.py` imports under its bare stem (`test_a`); a file
/// in a package chain under its dotted name from the top of the chain (`tests.unit.test_a`).
/// Two test files clash in `sys.modules`, and so must share an interpreter ([`route`]), only
/// when these names are equal. (Two roots that each hold a package of one name, `a/tests/` and
/// `b/tests/`, clash on the package instead: pytest fails the second root's files with
/// `ModuleNotFoundError` unless their dotted names are equal too. That was never grouped for,
/// and is not now.)
///
/// A directory counts as a package only with an ASCII identifier for a name, which is
/// stricter than Python's `str.isidentifier`: the walk can stop below where the worker's
/// does, never above. The name is then a suffix of the worker's, so two files the worker
/// names alike are named alike here too, and the cost of the difference is only that files
/// under such a directory may share a worker they did not need to.
fn import_names(targets: &[PathBuf]) -> Vec<String> {
    // Per directory, as the worker memoizes it: a suite asks about the same few directories
    // for every file.
    let mut packages: HashMap<&Path, bool> = HashMap::new();
    targets
        .iter()
        .map(|path| {
            let stem = crate::engine::file_stem_lossy(path);
            // A package's own `__init__.py` imports as the package.
            let mut parts = Vec::new();
            if stem != "__init__" {
                parts.push(stem.clone());
            }
            let mut parent = path.parent();
            while let Some(dir) = parent {
                let name = dir
                    .file_name()
                    .map(|name| name.to_string_lossy().into_owned())
                    .unwrap_or_default();
                let named = name
                    .starts_with(|first: char| first.is_ascii_alphabetic() || first == '_')
                    && name
                        .chars()
                        .all(|each| each.is_ascii_alphanumeric() || each == '_');
                let package = *packages
                    .entry(dir)
                    .or_insert_with(|| named && dir.join("__init__.py").is_file());
                if !package {
                    break;
                }
                parts.push(name);
                parent = dir.parent();
            }
            if parts.is_empty() {
                return stem;
            }
            parts.reverse();
            parts.join(".")
        })
        .collect()
}

/// What a file is assumed to cost a worker beyond its own bytes: one module import.
///
/// Bin-packing on raw file size alone would put ten one-line files on one worker and a
/// single 40 KB file on another and call that balanced, when the ten cost ten imports.
/// The Phase 4b profile measured the per-file term directly — 5 000 tests in 100 files ran
/// in 5.64 s and the same 5 000 in 500 files took 21.46 s, i.e. **~40 ms per file** — which
/// is real work no byte count sees.  Expressed in bytes-equivalent so the two terms add:
/// 8 KB is roughly the median test module in the conformance corpus, so a file's fixed cost
/// and its content cost are comparable at the median, and size only dominates for the
/// genuine outliers (jsonschema's 93.8%-of-tests mega-file) where it should.
const FILE_IMPORT_WEIGHT: u64 = 8 * 1024;

/// The smallest file a first run (no duration record) splits, in bytes: a small file's tests
/// are over before a second worker has imported it.
const COLD_SPLIT_MIN_BYTES: u64 = 2 * FILE_IMPORT_WEIGHT;

/// The module import a file costs a worker beyond its tests, in microseconds: the Phase 4b
/// profile's ~40 ms per file (see [`FILE_IMPORT_WEIGHT`]).
const FILE_IMPORT_US: u64 = 40_000;

/// The least recorded test time a split file's slice must carry, in microseconds. A slice costs
/// its worker one more import and its module fixtures; below half a second of tests that is a
/// noticeable share of what the split saves, and a suite of quick tests gains nothing from it.
const MIN_SLICE_US: u64 = 500_000;

/// Each target's expected cost in microseconds. A file the previous runs recorded
/// (`cache::read_durations`) weighs its tests' measured time plus one import; a file with no
/// record weighs its size plus [`FILE_IMPORT_WEIGHT`], scaled by what the recorded files cost
/// per such byte (unscaled when nothing is recorded, and then only the ratios matter).
/// Deterministic given the same record and tree. Saturating throughout: a record is
/// user-editable.
pub(crate) fn file_weights(
    targets: &[PathBuf],
    rootdir: &Path,
    durations: &BTreeMap<String, u64>,
) -> Vec<u64> {
    let mut per_file: HashMap<&str, u64> = HashMap::new();
    for (id, micros) in durations {
        let total = per_file
            .entry(crate::engine::cache::file_of(id))
            .or_default();
        *total = total.saturating_add(*micros);
    }
    let sizes: Vec<u64> = targets
        .iter()
        .map(|path| std::fs::metadata(path).map_or(0, |meta| meta.len()) + FILE_IMPORT_WEIGHT)
        .collect();
    let measured: Vec<Option<u64>> = targets
        .iter()
        .map(|path| {
            let key = to_posix(path.strip_prefix(rootdir).unwrap_or(path));
            per_file
                .get(key.as_str())
                .map(|micros| micros.saturating_add(FILE_IMPORT_US))
        })
        .collect();
    let (spent, bytes) = measured
        .iter()
        .zip(&sizes)
        .filter_map(|(cost, size)| cost.map(|cost| (cost, *size)))
        .fold((0u64, 0u64), |(us, by), (cost, size)| {
            (us.saturating_add(cost), by.saturating_add(size))
        });
    measured
        .iter()
        .zip(&sizes)
        .map(|(cost, size)| {
            cost.unwrap_or_else(|| {
                size.saturating_mul(spent)
                    .checked_div(bytes)
                    .unwrap_or(*size)
            })
        })
        .collect()
}

/// Assign every dynamic file to a worker, balancing the pool by estimated cost.
///
/// **Longest-processing-time-first bin packing**, which is the standard 4/3-approximation
/// for exactly this problem: sort the items heaviest-first and put each on whichever bin is
/// currently lightest.  It replaces `fnv1a(stem) % pool_size`, and the profile is unambiguous
/// about why — a static hash is not a permutation, so at Pynite's `-n 16` two workers were
/// handed no files at all while the top three held 67% of the pool's CPU, and each of those
/// two still cost a full interpreter startup to do nothing.
///
/// **The item is a name group, not a file.**  Files that import under one module name
/// (`names`, [`import_names`]) must share an interpreter — that is what reproduces pytest's
/// `import file mismatch`, and Tier S refuses a shared stem outright so same-stem files are
/// always dynamic together — so a group is indivisible here and is weighed as the sum of its
/// members.
///
/// **The weight is [`file_weights`]'**: the previous run's measured time when there is one,
/// file size plus [`FILE_IMPORT_WEIGHT`] otherwise. Size was the only signal before there
/// was a record, and it was wrong where it mattered most: Pillow's slowest files are not its
/// largest, and one worker drew 26 s of a 45 s suite.
///
/// **Deterministic**, and deliberately so: the same tree and the same record produce the
/// same plan, or a `-n 4` reproduction of a routing bug is not a reproduction (the record
/// moves with every run's timings: pass the same one, or `-p no:cacheprovider`).  Ties in
/// weight break on [`worker_for`]'s name hash and then on the name itself, neither of which
/// depends on walk order or filesystem timing.
///
/// **A split file** (`slices`: target -> slice count and each slice's weight,
/// [`Dispatch::split_costly_files`]) is that many items, no two on one worker: the file is then
/// in each of their lists.
fn route(
    targets: &[PathBuf],
    names: &[String],
    dynamic: &[usize],
    pool_size: usize,
    weights: &[u64],
    slices: &BTreeMap<usize, (usize, u64)>,
) -> Vec<Vec<(usize, PathBuf)>> {
    let mut assignments: Vec<Vec<(usize, PathBuf)>> = vec![Vec::new(); pool_size];
    if pool_size == 0 {
        return assignments;
    }

    // Group by import name, keeping each group's members in walk order so a worker still
    // collects its files in the order the tree presented them.
    let mut order: Vec<&String> = Vec::new();
    let mut groups: HashMap<&String, (u64, Vec<usize>)> = HashMap::new();
    for index in dynamic {
        let name = &names[*index];
        let weight = weights[*index];
        let entry = groups.entry(name).or_insert_with(|| {
            order.push(name);
            (0, Vec::new())
        });
        entry.0 = entry.0.saturating_add(weight);
        entry.1.push(*index);
    }

    // Heaviest first — the half of LPT that does the work.  A light group placed early can
    // be corrected by the groups after it; a heavy one placed last cannot.
    order.sort_by(|left, right| {
        let (left_weight, _) = &groups[left];
        let (right_weight, _) = &groups[right];
        right_weight
            .cmp(left_weight)
            .then_with(|| worker_for(left, pool_size).cmp(&worker_for(right, pool_size)))
            .then_with(|| left.cmp(right))
    });

    // A split file's slices, each weighed as its share of the tests plus one import, enter
    // the order where their weight puts them (stable: the group order above breaks ties).
    let mut items: Vec<(u64, &String)> = Vec::new();
    for &name in &order {
        let (weight, members) = &groups[name];
        match (
            members.as_slice(),
            members.first().and_then(|m| slices.get(m)),
        ) {
            ([_], Some(&(count, slice))) if count > 1 => {
                items.extend((0..count).map(|_| (slice, name)));
            }
            _ => items.push((*weight, name)),
        }
    }
    items.sort_by_key(|item| std::cmp::Reverse(item.0));

    let mut load = vec![0u64; pool_size];
    for (weight, name) in items {
        let (_, members) = &groups[name];
        // `min_by_key` returns the **first** minimum, so an empty pool fills 0, 1, 2 … and
        // the plan for N equal files on N workers is the identity rather than a scramble.
        // A slice skips a worker that already holds one of its file's.
        // ponytail: a linear scan of the worker's list per slice, O(files) per split slice;
        // a set per split target if a split of thousands of files ever shows in a profile.
        let split = slices.contains_key(&members[0]);
        let worker = (0..pool_size)
            .filter(|index| {
                !split
                    || !assignments[*index]
                        .iter()
                        .any(|(target, _)| *target == members[0])
            })
            .min_by_key(|index| load[*index])
            .unwrap_or_default();
        load[worker] = load[worker].saturating_add(weight);
        for member in members {
            assignments[worker].push((*member, targets[*member].clone()));
        }
    }

    // Walk order **inside** each worker, restored after the packing.
    //
    // Bin packing visits groups heaviest-first, so appending in that order would have a
    // worker import its files in size order — and import order is not a cosmetic property.
    // It decides what is already in `sys.modules` when the next module runs, which is
    // precisely the mechanism behind jsonschema's `test_import_cli` (see the Task 2 report
    // §8): a test whose outcome flips depending on whether an earlier file in the same
    // process imported `jsonschema.cli`.  Under the stem hash a worker's files were always a
    // *subsequence of the walk*, which is the closest a pool can get to pytest's single-
    // process order; sorting by target index here keeps that property, so the packing
    // changes **which** worker owns a file and nothing else.
    for files in &mut assignments {
        files.sort_by_key(|(index, _)| *index);
    }
    assignments
}

/// Cut a split file's selected tests, in their run order, into `count` contiguous slices of
/// about equal recorded cost: the slice of each test. A cut that would fall inside a class
/// moves to that class's nearer edge when that keeps the slice within a quarter of a slice's
/// cost of even; otherwise it stays (the class's fixtures then set up in both slices, as
/// `pytest -n` sets them up in every worker that runs one of its tests). A slice may be empty.
pub(crate) fn cut_slices(costs: &[u64], classes: &[Option<&str>], count: usize) -> Vec<usize> {
    let total: u64 = costs.iter().sum();
    let mut before = vec![0u64; costs.len() + 1]; // cost of the tests before each position
    for (index, cost) in costs.iter().enumerate() {
        before[index + 1] = before[index] + cost;
    }
    let inside = |at: usize| {
        at > 0 && at < costs.len() && classes[at].is_some() && classes[at - 1] == classes[at]
    };
    let tolerance = total / (4 * count.max(1) as u64);
    let mut cuts = vec![0usize];
    for slice in 1..count {
        let ideal = (total * slice as u64).div_ceil(count as u64);
        let mut at = before
            .partition_point(|&cost| cost < ideal)
            .min(costs.len());
        // The nearer boundary, so tests of near-equal cost are cut at the same place whichever
        // way the timing noise of the last run fell.
        if at > 0 && ideal - before[at - 1] < before[at] - ideal {
            at -= 1;
        }
        if inside(at) {
            let mut start = at;
            while inside(start) {
                start -= 1;
            }
            let mut end = at;
            while inside(end) {
                end += 1;
            }
            let near = if ideal - before[start] <= before[end] - ideal {
                start
            } else {
                end
            };
            if before[near].abs_diff(ideal) <= tolerance {
                at = near;
            }
        }
        cuts.push(at.max(*cuts.last().unwrap_or(&0)));
    }
    (0..costs.len())
        .map(|index| cuts.partition_point(|&cut| cut <= index) - 1)
        .collect()
}

// ---------------------------------------------------------------------------
// The pool
// ---------------------------------------------------------------------------

/// A Windows job object holding exactly one worker, configured to kill everything in it
/// when the last handle closes.
///
/// **This is the whole process-tree lifetime story, and it fixes two separate leaks.**
///
/// * `Child::kill` terminates the worker and *only* the worker. A test that started a
///   server, a reloader or a helper interpreter leaves that grandchild running: the Phase
///   4b profile found four of werkzeug's `live_apps/run.py` reloaders alive eleven hours
///   after the sweep that started them, burning ~0.2 cores apiece and quietly poisoning
///   every subsequent measurement. Closing a job with `KILL_ON_JOB_CLOSE` terminates every
///   process in it, and a process added to a job cannot escape it — the grandchildren are
///   in the job because their parent was.
/// * A killed, crashed or `Ctrl-C`'d orchestrator never runs [`Worker::drop`] at all. The
///   OS closes its handles regardless, so the job closes, so the pool dies with it. That
///   is issue #140, and it is a property of the handle rather than of any cleanup code
///   this crate could be trusted to reach.
///
/// Failure to create or assign is **not** fatal: the job is a containment improvement over
/// `kill`, not a prerequisite for running tests, and an environment that refuses it (an
/// outer job that forbids nesting, a sandbox) must still be able to run a suite.
#[cfg(windows)]
pub(crate) struct JobObject(std::os::windows::io::RawHandle);

/// Every open worker job's handle, so [`terminate_workers`] can end the pool from the thread
/// that waits on it: a worker stuck in a long C call never sees its own Ctrl-C.  A handle is
/// added by [`JobObject::adopt`] and removed by [`JobObject::close`] *under the lock, before
/// it is closed*, so nothing here is ever a closed (or reused) handle.
#[cfg(windows)]
static LIVE_JOBS: Mutex<Vec<usize>> = Mutex::new(Vec::new());

/// End every worker and everything it started, now: the run's answer to a Ctrl-C the workers
/// did not act on.  Each worker thread then reads EOF and ends as it would for a dead worker.
#[cfg(windows)]
pub(crate) fn terminate_workers() {
    use windows_sys::Win32::System::JobObjects::TerminateJobObject;
    let jobs = LIVE_JOBS
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    for &job in jobs.iter() {
        // SAFETY: the handle is open while it is in `LIVE_JOBS` (see the static's docs), and
        // the lock is held for the call.
        unsafe {
            TerminateJobObject(job as _, 2);
        }
    }
}

/// The stand-in elsewhere, as for [`JobObject`]: a terminal's Ctrl-\ ends the whole group.
#[cfg(not(windows))]
pub(crate) fn terminate_workers() {}

/// SAFETY: a Win32 `HANDLE` is a process-wide token, not a thread-affine resource, and
/// this one is owned exclusively by the [`Worker`] that holds it — which `execute` moves
/// into a scoped thread.  Only `Send` is claimed: the handle is never shared by reference.
#[cfg(windows)]
unsafe impl Send for JobObject {}

#[cfg(windows)]
impl JobObject {
    /// Put `child` in a fresh kill-on-close job. `None` if the OS refused at any step, in
    /// which case the worker is reaped the old way and nothing else changes.
    pub(crate) fn adopt(child: &Child) -> Option<Self> {
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::System::JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
            SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        };

        // SAFETY: every call below is a documented Win32 entry point given a handle this
        // function owns (or, for `child`, one that outlives the call). The
        // `JOBOBJECT_EXTENDED_LIMIT_INFORMATION` passed to `SetInformationJobObject` is
        // zeroed and sized by `size_of`, which is exactly the contract that API states.
        unsafe {
            let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if job.is_null() {
                return None;
            }
            let mut limits: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let set = SetInformationJobObject(
                job,
                JobObjectExtendedLimitInformation,
                std::ptr::from_mut(&mut limits).cast(),
                u32::try_from(std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>())
                    .unwrap_or(0),
            );
            // Without the limit the job would be an inert grouping that kills nothing, so
            // it is not worth keeping: drop back to plain `kill` rather than pretend.
            if set == 0 || AssignProcessToJobObject(job, child.as_raw_handle() as _) == 0 {
                windows_sys::Win32::Foundation::CloseHandle(job);
                return None;
            }
            LIVE_JOBS
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner)
                .push(job as usize);
            Some(Self(job as _))
        }
    }

    /// Close the handle, which is what terminates the job's processes.
    pub(crate) fn close(&mut self) {
        if !self.0.is_null() {
            let mut live = LIVE_JOBS
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner);
            live.retain(|&job| job != self.0 as usize);
            // SAFETY: the handle came from `CreateJobObjectW` above, is owned here, and is
            // nulled immediately so it can never be closed twice. It left `LIVE_JOBS` above,
            // under the lock still held, so `terminate_workers` cannot be using it.
            unsafe {
                windows_sys::Win32::Foundation::CloseHandle(self.0 as _);
            }
            self.0 = std::ptr::null_mut();
        }
    }
}

/// A stand-in on every other platform, so the call sites need no `cfg`.
///
/// Not an oversight and not a TODO: rustest's process-tree problem is a Windows one.
/// `Child::kill` is a `SIGKILL` to a process group leader nowhere, but the harness and the
/// conformance corpus that exposed both leaks run on Windows, and inventing a
/// `PR_SET_PDEATHSIG`/`setsid` design with no failing case to test it against would be
/// speculative plumbing.
#[cfg(not(windows))]
pub(crate) struct JobObject;

#[cfg(not(windows))]
impl JobObject {
    pub(crate) fn adopt(_child: &Child) -> Option<Self> {
        None
    }

    pub(crate) fn close(&mut self) {}
}

/// One worker process and its pipes.
pub(crate) struct Worker {
    index: usize,
    child: Child,
    stdin: ChildStdin,
    stdout: BufReader<ChildStdout>,
    stderr: Arc<Mutex<Vec<u8>>>,
    /// Disconnects when the stderr drain thread finishes; see [`Worker::diagnostics`].
    stderr_done: Receiver<()>,
    /// The job this worker (and anything it spawns) lives in; see [`JobObject`].
    job: Option<JobObject>,
    reaped: bool,
    /// The launcher's hook sink; see [`WorkerLauncher::hooks`].
    hooks: Arc<Mutex<BTreeSet<String>>>,
    /// See [`WorkerLauncher::modify_items`].
    modify_items: Arc<AtomicBool>,
    /// See [`WorkerLauncher::session_hooks`].
    session_hooks: Arc<SessionHooks>,
    /// The facts the next shutdown sends (`end_session`, v18).
    end_facts: Option<SessionFacts>,
    /// What `bye` carried: `pytest_terminal_summary`'s recorded output and the exit status a
    /// `pytest_sessionfinish` set (v18).
    session_end: SessionEndReport,
    /// What `bye` carried: the shutdown teardown's warnings (protocol v14).
    bye_warnings: Vec<RecordedWarning>,
    /// How many of [`Dispatch::late_conftests`] this worker has imported.
    late_done: usize,
    /// The next `execute_batch` tells the worker to apply the marks of the last
    /// `pytest_collection_modifyitems` stage, which the barrier accepted.
    pub(crate) commit_marks: bool,
    /// Teardown errors for tests already reported ([`LateTeardown`]), until taken.
    late_teardowns: Vec<LateTeardown>,
    /// Hand-off reasons a test's result carried (v17), until taken.
    handoff: Vec<String>,
    /// `asyncio_concurrency` (v19): tests overlapped, and `concurrent` tests that ran alone
    /// with why, until taken.
    overlapped: usize,
    serial: Vec<(String, String)>,
}

/// The environment a pytest-xdist worker has, for worker *index* of a pool of *size*
/// (`xdist/remote.py`: set before anything of the project is imported). A pool of one is
/// serial pytest, which has none of it: the variables are removed, in case the parent itself
/// runs under xdist.
fn xdist_identity(index: usize, size: usize) -> Vec<(&'static str, Option<String>)> {
    if size < 2 {
        return [
            "PYTEST_XDIST_WORKER",
            "PYTEST_XDIST_WORKER_COUNT",
            "PYTEST_XDIST_TESTRUNUID",
        ]
        .into_iter()
        .map(|key| (key, None))
        .collect();
    }
    vec![
        ("PYTEST_XDIST_WORKER", Some(format!("gw{index}"))),
        ("PYTEST_XDIST_WORKER_COUNT", Some(size.to_string())),
        ("PYTEST_XDIST_TESTRUNUID", Some(testrun_uid().to_string())),
    ]
}

/// The handed pytest process's xdist identity (B-lite under the xdist model): the worker after
/// the pool's, in the session's count and run, and whether a controller will replay its reports.
pub(crate) fn handed_worker(dispatch: &Dispatch, records: bool) -> (String, usize, String, bool) {
    let pool = dispatch.assignments.len();
    (
        format!("gw{pool}"),
        pool + dispatch.extra_workers,
        testrun_uid().to_string(),
        records,
    )
}

/// One id per session, 32 lowercase hex digits like xdist's `uuid.uuid4().hex`.
fn testrun_uid() -> &'static str {
    static UID: std::sync::OnceLock<String> = std::sync::OnceLock::new();
    UID.get_or_init(|| {
        use std::hash::{BuildHasher, Hasher};
        let mut out = String::new();
        for part in 0..2u64 {
            let mut hasher = std::collections::hash_map::RandomState::new().build_hasher();
            hasher.write_u64(part);
            hasher.write_u128(
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map_or(0, |elapsed| elapsed.as_nanos()),
            );
            hasher.write_u32(std::process::id());
            out.push_str(&format!("{:016x}", hasher.finish()));
        }
        out
    })
}

/// Start one worker process with `envs` over this process's environment.
pub(crate) fn spawn_process(
    launcher: &WorkerLauncher,
    envs: &[(String, Option<String>)],
) -> std::io::Result<Child> {
    let mut command = Command::new(&launcher.program);
    for (key, value) in envs {
        match value {
            Some(value) => command.env(key, value),
            None => command.env_remove(key),
        };
    }
    command
        .args(&launcher.args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
}

impl Worker {
    /// One started beforehand ([`crate::engine::prestart`]) when there is one, else a new one.
    fn spawn(
        index: usize,
        launcher: &WorkerLauncher,
        identity: &[(&'static str, Option<String>)],
        bytecode_dir: Option<&Path>,
    ) -> Result<Self, CollectError> {
        let envs = launcher.environment(identity, bytecode_dir);
        let (mut child, job, environ) = match crate::engine::prestart::take(launcher, &envs) {
            Some((child, job, line)) => (child, job, Some(line)),
            None => {
                let child = spawn_process(launcher, &envs).map_err(|err| CollectError::Spawn {
                    program: launcher.describe(),
                    message: err.to_string(),
                })?;
                // After `spawn` rather than before, because there is no portable way to create
                // a process suspended.  The window is the microseconds between `CreateProcess`
                // returning and this call, during which the child has not finished loading
                // CPython, let alone run a test that could spawn anything.
                let job = JobObject::adopt(&child);
                (child, job, None)
            }
        };

        let stdin = child.stdin.take().expect("stdin was piped");
        let stdout = BufReader::new(child.stdout.take().expect("stdout was piped"));
        let mut pipe = child.stderr.take().expect("stderr was piped");

        // stderr is drained on its own thread rather than left in the pipe.  The worker
        // rebinds `sys.stdout` to stderr before importing anything, so a test module that
        // prints at import time writes here; an undrained pipe would fill and deadlock the
        // worker mid-collection.  It is also what makes a crash diagnosable at all.
        //
        // The drain appends incrementally instead of `read_to_end`-ing, so a reader that
        // gives up early (below) still sees everything that arrived.
        let stderr = Arc::new(Mutex::new(Vec::new()));
        let sink = Arc::clone(&stderr);
        let (done, stderr_done) = std::sync::mpsc::channel::<()>();
        std::thread::spawn(move || {
            let mut chunk = [0u8; 4096];
            while let Ok(read) = pipe.read(&mut chunk) {
                if read == 0 {
                    break;
                }
                if let Ok(mut slot) = sink.lock() {
                    slot.extend_from_slice(&chunk[..read]);
                }
            }
            drop(done);
        });

        let mut worker = Self {
            index,
            child,
            stdin,
            stdout,
            stderr,
            stderr_done,
            job,
            reaped: false,
            hooks: Arc::clone(&launcher.hooks),
            modify_items: Arc::clone(&launcher.modify_items),
            session_hooks: Arc::clone(&launcher.session_hooks),
            session_end: SessionEndReport::default(),
            end_facts: None,
            bye_warnings: Vec::new(),
            late_done: 0,
            commit_marks: false,
            late_teardowns: Vec::new(),
            handoff: Vec::new(),
            overlapped: 0,
            serial: Vec::new(),
        };
        if let Some(Err(err)) = environ.map(|line| worker.send_line(&line)) {
            return Err(worker.handshake_error(format!("could not send environ: {err}")));
        }
        Ok(worker)
    }

    /// Write one request as a **single** `write_all`.
    ///
    /// `ChildStdin` is unbuffered — every `write_all` is a syscall — so the newline used to
    /// cost a second one on every message. On the execute path that is one extra syscall per
    /// *test*: at 5 000 tests, 5 000 avoidable trips through whatever filter driver Windows
    /// has installed. Appending to the serialised string and writing once puts identical
    /// bytes on the wire. Measured at Phase 2 Task 3.
    fn send(&mut self, request: &WorkerRequest) -> std::io::Result<()> {
        let mut line = serde_json::to_string(request).expect("a WorkerRequest always serializes");
        line.push('\n');
        self.send_line(&line)
    }

    /// Write one already-serialised request line (newline included): what a request sent to
    /// every worker unchanged is, so it is serialised once ([`modify_items_line`]).
    fn send_line(&mut self, line: &str) -> std::io::Result<()> {
        self.stdin.write_all(line.as_bytes())?;
        self.stdin.flush()
    }

    /// Read one protocol line, skipping blank ones.  `Ok(None)` is EOF — the worker is gone.
    fn receive(&mut self) -> std::io::Result<Option<String>> {
        let mut line = String::new();
        loop {
            line.clear();
            if self.stdout.read_line(&mut line)? == 0 {
                return Ok(None);
            }
            let trimmed = line.trim_end_matches(['\r', '\n']);
            if trimmed.trim().is_empty() {
                continue;
            }
            return Ok(Some(trimmed.to_string()));
        }
    }

    /// Reap the process (killing it first if it is somehow still alive) and return
    /// everything it wrote to stderr.
    ///
    /// Safe to call after EOF on stdout: the worker closes stdout only by exiting.
    ///
    /// The wait for the drain thread is **bounded**, and deliberately so.  The channel
    /// disconnects the instant the thread ends, so the normal path costs nothing; but a
    /// grandchild process that inherited the worker's stderr keeps the pipe open after the
    /// worker itself is gone, and joining outright would hang the orchestrator forever on
    /// the one path that exists to report a failure.  A truncated diagnostic beats a hung
    /// test run.
    ///
    /// The job is closed **before** that wait, not after, and the order is the point: the
    /// grandchildren holding the stderr pipe die with the job, so the drain thread reaches
    /// EOF on its own and the bounded wait stops being the thing that saves the run.  It
    /// is a fallback for the platforms and the environments with no job, not the design.
    fn diagnostics(&mut self) -> String {
        if !self.reaped {
            let _ = self.child.kill();
            let _ = self.child.wait();
            self.reaped = true;
        }
        self.reap_tree();
        let _ = self
            .stderr_done
            .recv_timeout(std::time::Duration::from_millis(500));
        self.stderr
            .lock()
            .map(|buffer| String::from_utf8_lossy(&buffer).trim_end().to_string())
            .unwrap_or_default()
    }

    /// Kill everything the worker started, by closing its job.
    ///
    /// Idempotent, and a no-op where there is no job.  Called from both reaping paths, so
    /// a worker that shut down cleanly leaves no more behind than one that was killed —
    /// which is the case that actually leaks, because a test's server or reloader outlives
    /// the *successful* run that started it.
    fn reap_tree(&mut self) {
        if let Some(job) = self.job.as_mut() {
            job.close();
        }
    }

    /// The receiving half of the handshake: read one `ready` and validate it.
    ///
    /// A `ready` declares the protocol the worker *speaks*, so a mismatch here is real skew
    /// and is fatal.  Separate from the `init` write because [`spawn_pool`] puts every
    /// worker's `init` on the wire before it waits for anybody's answer.
    /// Wait for the `ready` an `init` sent earlier answers; its hand-off reasons.
    pub(crate) fn ready(&mut self) -> Result<Vec<String>, CollectError> {
        self.await_ready()
    }

    fn await_ready(&mut self) -> Result<Vec<String>, CollectError> {
        let line = match self.receive() {
            Ok(Some(line)) => line,
            Ok(None) => {
                return Err(self.handshake_error("the worker exited before answering".to_string()))
            }
            Err(err) => return Err(self.handshake_error(format!("could not read ready: {err}"))),
        };
        let response: WorkerResponse = match serde_json::from_str(&line) {
            Ok(response) => response,
            Err(err) => {
                return Err(
                    self.handshake_error(format!("undecodable answer: {err}\n  raw line: {line}"))
                )
            }
        };
        match response {
            WorkerResponse::Ready {
                protocol_version,
                hooks,
                modify_items,
                controller,
                session_end,
                workerinput,
            } if protocol_version == PROTOCOL_VERSION => {
                self.session_hooks.note(controller, session_end, workerinput);
                if !hooks.is_empty() {
                    if let Ok(mut seen) = self.hooks.lock() {
                        seen.extend(hooks.iter().cloned());
                    }
                }
                if modify_items {
                    self.modify_items.store(true, Ordering::SeqCst);
                }
                Ok(hooks)
            }
            WorkerResponse::Ready {
                protocol_version, ..
            } => Err(self.handshake_error(format!(
                "the worker speaks protocol {protocol_version}, this build requires {PROTOCOL_VERSION}"
            ))),
            // `pytest.exit()` in `pytest_configure` / `pytest_sessionstart`; the worker exits
            // next, so its stderr (the `Exit: <reason>` banner) is complete once it is reaped.
            WorkerResponse::SessionExit { returncode, .. } => Err(self.exited(returncode)),
            other => Err(self.handshake_error(format!(
                "expected `ready`, got `{}`",
                response_op(&other)
            ))),
        }
    }

    /// The worker ended the session before any test ran and exits next: `pytest.exit()` in
    /// `pytest_configure` / `pytest_sessionstart`, or a session hook that raised under
    /// `--no-pytest-fallback` (exit 3). Its stderr is complete once it is reaped.
    fn exited(&mut self, returncode: Option<i32>) -> CollectError {
        if !self.reaped {
            let _ = self.child.wait();
            self.reaped = true;
        }
        CollectError::Exited {
            worker: self.index,
            returncode,
            stderr: self.diagnostics(),
        }
    }

    fn handshake_error(&mut self, detail: String) -> CollectError {
        let stderr = self.diagnostics();
        CollectError::Handshake {
            worker: self.index,
            detail,
            stderr,
        }
    }

    /// `collect_file` -> `collected`, validated on receipt.
    pub(crate) fn collect_one(
        &mut self,
        path: &Path,
        assert_key: Option<&str>,
    ) -> Result<FileOutcome, CollectError> {
        let posix = to_posix(path);
        let request = WorkerRequest::CollectFile {
            path: posix.clone(),
            assert_key: assert_key.map(str::to_string),
        };
        if let Err(err) = self.send(&request) {
            return Err(self.died(path, format!("could not send collect_file: {err}")));
        }

        let line = match self.receive() {
            Ok(Some(line)) => line,
            Ok(None) => return Err(self.died(path, "the worker exited without answering".into())),
            Err(err) => {
                return Err(CollectError::Io {
                    worker: self.index,
                    context: format!("reading the response for {}", path.display()),
                    message: err.to_string(),
                })
            }
        };

        let response: WorkerResponse = match serde_json::from_str(&line) {
            Ok(response) => response,
            Err(err) => {
                return Err(self.protocol(path, format!("undecodable response: {err}"), line))
            }
        };

        match response {
            WorkerResponse::Collected {
                path: echoed,
                tests,
                error,
                skipped,
                hooks,
                warnings,
                controller,
                session_end,
                workerinput,
            } => {
                self.session_hooks
                    .note(controller, session_end, workerinput);
                if echoed != posix {
                    return Err(self.protocol(
                        path,
                        format!("the response names `{echoed}`, not the requested file"),
                        line,
                    ));
                }
                // The malformed shapes serde cannot reject (see `protocol.rs`): treated
                // exactly like a decode error.  The three fields are exclusive by contract
                // and only by contract, so every pair is checked — a line carrying both
                // tests and a module-level skip would otherwise be absorbed as "tests", and
                // the tally would be silently one short.
                let present = usize::from(!tests.is_empty())
                    + usize::from(error.is_some())
                    + usize::from(skipped.is_some());
                if present > 1 {
                    return Err(self.protocol(
                        path,
                        "the response carries more than one of tests, error and skipped"
                            .to_string(),
                        line,
                    ));
                }
                if !hooks.is_empty() {
                    if let Ok(mut seen) = self.hooks.lock() {
                        seen.extend(hooks);
                    }
                }
                Ok(FileOutcome {
                    tests,
                    error,
                    skipped,
                    warnings,
                })
            }
            other => Err(self.protocol(
                path,
                format!("expected `collected`, got `{}`", response_op(&other)),
                line,
            )),
        }
    }

    /// `import_conftests` -> `conftests_imported`: import each directory's conftest chain and
    /// nothing else. Returns the labels the reply named, after adding them to the launcher's
    /// hook set exactly as a `collected` line's are.
    pub(crate) fn import_conftests(&mut self, dirs: &[&Path]) -> Result<Vec<String>, CollectError> {
        let Some(&first) = dirs.first() else {
            return Ok(Vec::new());
        };
        let request = WorkerRequest::ImportConftests {
            dirs: dirs.iter().map(|dir| to_posix(dir)).collect(),
        };
        if let Err(err) = self.send(&request) {
            return Err(self.died(first, format!("could not send import_conftests: {err}")));
        }
        let line = match self.receive() {
            Ok(Some(line)) => line,
            Ok(None) => return Err(self.died(first, "the worker exited without answering".into())),
            Err(err) => {
                return Err(CollectError::Io {
                    worker: self.index,
                    context: "reading the response to import_conftests".into(),
                    message: err.to_string(),
                })
            }
        };
        match serde_json::from_str(&line) {
            Ok(WorkerResponse::ConftestsImported {
                hooks,
                modify_items,
                controller,
                session_end,
                workerinput,
            }) => {
                self.session_hooks
                    .note(controller, session_end, workerinput);
                if let Ok(mut seen) = self.hooks.lock() {
                    seen.extend(hooks.iter().cloned());
                }
                if modify_items {
                    self.modify_items.store(true, Ordering::SeqCst);
                }
                Ok(hooks)
            }
            // A late conftest's replayed `pytest_configure` raised under `--no-pytest-fallback`.
            Ok(WorkerResponse::SessionExit { returncode, .. }) => Err(self.exited(returncode)),
            Ok(other) => Err(self.protocol(
                first,
                format!(
                    "expected `conftests_imported`, got `{}`",
                    response_op(&other)
                ),
                line,
            )),
            Err(err) => Err(self.protocol(first, format!("undecodable response: {err}"), line)),
        }
    }

    /// Import, in walk order, the non-initial conftests pytest has imported by the time its walk
    /// reaches target `upto` (`usize::MAX`: every one left), so registration order (and import
    /// side effects) are pytest's in every worker, whichever files it owns.
    pub(crate) fn import_late_conftests(
        &mut self,
        late: &[(usize, PathBuf)],
        upto: usize,
    ) -> Result<(), CollectError> {
        let due = late[self.late_done..]
            .iter()
            .take_while(|(at, _)| *at <= upto)
            .count();
        let dirs: Vec<&Path> = late[self.late_done..self.late_done + due]
            .iter()
            .filter_map(|(_, conftest)| conftest.parent())
            .collect();
        self.late_done += due;
        self.import_conftests(&dirs).map(|_| ())
    }

    /// `modify_items` -> `items_modified`: one `pytest_collection_modifyitems` stage over the
    /// whole collection (protocol v13). Hand-off reasons in the answer are returned, not
    /// raised; the caller decides.
    pub(crate) fn modify_items(&mut self, line: &str) -> Result<ItemEffects, CollectError> {
        let here = Path::new("<pytest_collection_modifyitems>");
        if let Err(err) = self.send_line(line) {
            return Err(self.died(here, format!("could not send modify_items: {err}")));
        }
        let line = match self.receive() {
            Ok(Some(line)) => line,
            Ok(None) => return Err(self.died(here, "the worker exited without answering".into())),
            Err(err) => {
                return Err(CollectError::Io {
                    worker: self.index,
                    context: "reading the response to modify_items".into(),
                    message: err.to_string(),
                })
            }
        };
        match serde_json::from_str(&line) {
            Ok(WorkerResponse::ItemsModified {
                order,
                deselected,
                vanished,
                marks,
                hooks,
            }) => Ok(ItemEffects {
                order,
                deselected,
                vanished,
                marks,
                reasons: hooks,
            }),
            // The hook raised under `--no-pytest-fallback`.
            Ok(WorkerResponse::SessionExit { returncode, .. }) => Err(self.exited(returncode)),
            Ok(other) => Err(self.protocol(
                here,
                format!("expected `items_modified`, got `{}`", response_op(&other)),
                line,
            )),
            Err(err) => Err(self.protocol(here, format!("undecodable response: {err}"), line)),
        }
    }

    fn protocol(&self, path: &Path, detail: String, line: String) -> CollectError {
        CollectError::Protocol {
            worker: self.index,
            path: path.to_path_buf(),
            detail,
            line,
        }
    }

    /// `execute_batch` -> N x `test_result` + `batch_done`, validated on receipt.
    ///
    /// Results are **appended to `out` as they arrive**, and the return value is only the
    /// worker's `stopped` flag. The out-parameter is not a style choice: a worker can die
    /// mid-batch on `pytest.exit()`, and pytest keeps every result it had already reported
    /// before the bail-out. Returning `Result<Vec<_>, _>` would drop exactly those results on
    /// the one path that must preserve them — pinned by
    /// `a_pytest_exit_stops_the_session_and_keeps_the_results_so_far`.
    ///
    /// Three per-result checks, each because the alternative is a *silently wrong report*
    /// rather than a loud failure:
    ///
    /// * the echoed `id` must be the one at this position — a worker answering out of order
    ///   would otherwise attribute one test's outcome to another. Name and position are both
    ///   checked, because they fail differently: a wrong name is a worker answering the wrong
    ///   test, while matching names in the wrong *order* would be a reordering the report
    ///   absorbs without trace;
    /// * the `status` must be one of the documented six. `src/engine/protocol.rs` leaves the
    ///   field an unvalidated `String` **on purpose** and says so: an enum would reject the
    ///   line inside serde with no test id in hand, so the check belongs here, where the
    ///   request that caused it and the worker's stderr are both available;
    /// * anything that is neither a `test_result` nor the terminator is drift by op.
    ///
    /// Three terminator checks close the batch:
    ///
    /// * `executed` must equal the number of results seen. This is the only place a *lost*
    ///   result is detectable at all — the stream still ends, the ids still line up, and the
    ///   missing test would simply be absent from the report;
    /// * a batch that ended without `stopped` must have executed every id. Anything else is a
    ///   worker that dropped work without saying so;
    /// * a batch may only report `stopped` when this request asked for it -- `-x` **or**
    ///   `--maxfail`. `stopped` is the
    ///   one field a worker can set that legitimately *shrinks* the report, and the
    ///   orchestrator acts on it by setting the pool-wide stop flag — so an unsolicited
    ///   `stopped` would truncate a run that never asked to stop, and every test after it
    ///   would be missing rather than reported.
    ///
    /// Errors name the batch's **first unanswered test** rather than the whole file: the
    /// results already received are attributed and correct, so the id a reader needs is the
    /// one the stream stalled on. When the batch is complete and the terminator itself is
    /// the problem, it falls back to the first id, which is the only one still in scope.
    ///
    /// `on_result` sees each outcome the moment it is accepted, with its position in `ids` --
    /// before the batch ends, which is what lets a run report progress per test.
    #[allow(clippy::too_many_arguments)] // each is one of the batch request's own fields
    pub(crate) fn execute_batch(
        &mut self,
        ids: &[String],
        nth: Vec<u32>,
        stop_on_failure: bool,
        max_fail: Option<usize>,
        stop_on_handoff: bool,
        shipped: Option<&Mutex<Vec<serde_json::Value>>>,
        session: Option<&SessionFacts>,
        out: &mut Vec<TestOutcome>,
        on_result: &mut dyn FnMut(usize, &TestOutcome),
    ) -> Result<bool, CollectError> {
        let first = ids.first().map(String::as_str).unwrap_or("<empty batch>");
        let base = out.len();
        let request = WorkerRequest::ExecuteBatch {
            ids: ids.to_vec(),
            nth,
            stop_on_failure,
            max_fail,
            commit_marks: std::mem::take(&mut self.commit_marks),
            stop_on_handoff,
            ship_reports: shipped.is_some(),
            session: session.cloned(),
        };
        if let Err(err) = self.send(&request) {
            return Err(self.execute_died(first, format!("could not send execute_batch: {err}")));
        }

        out.reserve(ids.len());
        loop {
            // The id this line is *about*, for diagnostics: the one we are still waiting for,
            // or the last one if the batch is complete and this is the terminator.
            let seen = out.len() - base;
            let expected = ids.get(seen).map(String::as_str).unwrap_or(first);

            let line = match self.receive() {
                Ok(Some(line)) => line,
                Ok(None) => {
                    return Err(self.execute_died(expected, "the worker exited mid-batch".into()))
                }
                Err(err) => {
                    return Err(CollectError::Io {
                        worker: self.index,
                        context: format!("reading a batch result for {expected}"),
                        message: err.to_string(),
                    })
                }
            };

            let response: WorkerResponse = match serde_json::from_str(&line) {
                Ok(response) => response,
                Err(err) => {
                    return Err(self.execute_protocol(
                        expected,
                        format!("undecodable response: {err}"),
                        line,
                    ))
                }
            };

            match response {
                WorkerResponse::TestResult {
                    id: echoed,
                    status,
                    duration_s,
                    own_s,
                    message,
                    stdout,
                    stderr,
                    warnings,
                    teardown_error,
                    previous_teardown,
                    handoff,
                    reports,
                } => {
                    // In the order results arrive across the pool, as xdist's controller
                    // receives them.
                    if let Some(shipped) = shipped {
                        shipped
                            .lock()
                            .unwrap_or_else(PoisonError::into_inner)
                            .extend(reports);
                    }
                    let Some(wanted) = ids.get(seen) else {
                        return Err(self.execute_protocol(
                            expected,
                            format!("a {}th result for a batch of {}", seen + 1, ids.len()),
                            line,
                        ));
                    };
                    if &echoed != wanted {
                        return Err(self.execute_protocol(
                            wanted,
                            format!("the response names `{echoed}`, not the test at this position"),
                            line,
                        ));
                    }
                    let Some(status) = TestStatus::parse(&status) else {
                        return Err(self.execute_protocol(
                            wanted,
                            format!("unknown status `{status}`"),
                            line,
                        ));
                    };
                    self.late_teardowns.extend(previous_teardown);
                    self.handoff.extend(handoff);
                    let outcome = TestOutcome {
                        id: echoed,
                        status,
                        duration_s,
                        own_s,
                        message,
                        stdout,
                        stderr,
                        warnings,
                        teardown_error,
                    };
                    on_result(seen, &outcome);
                    out.push(outcome);
                }
                WorkerResponse::SessionExit {
                    returncode,
                    summary,
                    exitstatus,
                    end_error,
                    aborted,
                } => {
                    // A test called `pytest.exit()`; the session's end ran. The worker exits
                    // next, which the read below turns into `CollectError::SessionExit`.
                    self.session_end = SessionEndReport {
                        summary,
                        exit_override: exitstatus,
                        end_error,
                        aborted,
                        returncode,
                    };
                }
                WorkerResponse::BatchDone {
                    executed,
                    stopped,
                    overlapped,
                    serial,
                } => {
                    self.overlapped += overlapped;
                    self.serial.extend(serial);
                    if executed != seen {
                        return Err(self.execute_protocol(
                            expected,
                            format!(
                                "the worker says it executed {executed} tests, {seen} results arrived"
                            ),
                            line,
                        ));
                    }
                    // `stopped` is only *believable* when this batch asked for it.  A worker
                    // that raises the flag on a run with no `-x` truncates the whole pool's
                    // report — `worker_life` sets the shared stop flag on it, and the main
                    // thread then treats every missing slot as expected rather than as the
                    // lost result it is.  So the one claim a batch can make that silently
                    // shrinks a green run is exactly the one that must be checked against
                    // what was asked, not taken on the worker's word.
                    // `--maxfail` is the second thing that legitimately stops a batch, and
                    // the check has to know about it or a `--maxfail=2` run is a protocol
                    // error instead of a short run.
                    // A hand-off is the third, when the session is going to pytest.
                    if stopped
                        && !stop_on_failure
                        && max_fail.is_none()
                        && !(stop_on_handoff && !self.handoff.is_empty())
                    {
                        return Err(self.execute_protocol(
                            expected,
                            "the batch reports stopping early, but neither `-x` nor `--maxfail` was in effect"
                                .to_string(),
                            line,
                        ));
                    }
                    if !stopped && seen != ids.len() {
                        return Err(self.execute_protocol(
                            expected,
                            format!(
                                "the batch ended after {seen} of {} tests without stopping early",
                                ids.len()
                            ),
                            line,
                        ));
                    }
                    return Ok(stopped);
                }
                other => {
                    return Err(self.execute_protocol(
                        expected,
                        format!(
                            "expected `test_result` or `batch_done`, got `{}`",
                            response_op(&other)
                        ),
                        line,
                    ))
                }
            }
        }
    }

    fn execute_protocol(&self, id: &str, detail: String, line: String) -> CollectError {
        CollectError::ExecuteProtocol {
            worker: self.index,
            id: id.to_string(),
            detail,
            line,
        }
    }

    fn execute_died(&mut self, id: &str, detail: String) -> CollectError {
        let (code, status) = match self.child.wait() {
            Ok(status) => {
                self.reaped = true;
                (status.code(), status.to_string())
            }
            Err(err) => (None, format!("could not wait for the process: {err}")),
        };
        let stderr = self.diagnostics();
        // `pytest.exit()` is the one way a worker legitimately stops mid-execute, and the
        // exit code is the whole signal — the same channel `SHUTDOWN_TEARDOWN_EXIT` uses, and
        // the reason this fix needs no new protocol op. Reporting it as `ExecuteWorkerDied`
        // would call a user's deliberate bail-out an orchestration failure (exit 3) and throw
        // away every result the worker had already produced.
        if code == Some(SESSION_EXIT_EXIT) {
            return CollectError::SessionExit {
                worker: self.index,
                id: id.to_string(),
                stderr,
            };
        }
        CollectError::ExecuteWorkerDied {
            worker: self.index,
            id: id.to_string(),
            status: format!("{detail} ({status})"),
            stderr,
        }
    }

    /// Build the "worker is gone" error for the file that was in flight.
    ///
    /// The `wait()` here is deliberately **unbounded**, unlike the stderr drain's bounded
    /// wait, and the asymmetry is the point: the exit status *is* the diagnosis here — the
    /// real worker exits 2 exactly on protocol drift and 0 otherwise (`_worker.py::main`)
    /// — so killing it after a timeout would replace the one informative byte with our own
    /// signal.  It is also safe against the real worker: this path is reached only from EOF
    /// on stdout or a broken stdin pipe, and EOF means every handle to the write end is
    /// closed, i.e. the child (and any process that inherited its stdout) is gone, so the
    /// wait returns immediately.  A stand-in that closed stdout while staying alive could
    /// block here; that shape is a bug in a worker, and hanging visibly on it beats
    /// reporting a killed-by-us status that hides the real one.
    fn died(&mut self, path: &Path, detail: String) -> CollectError {
        let status = match self.child.wait() {
            Ok(status) => {
                self.reaped = true;
                status.to_string()
            }
            Err(err) => format!("could not wait for the process: {err}"),
        };
        let stderr = self.diagnostics();
        CollectError::WorkerDied {
            worker: self.index,
            path: path.to_path_buf(),
            status: format!("{detail} ({status})"),
            stderr,
        }
    }

    /// `shutdown` -> `bye`, then reap.  Returns the process's exit status.
    ///
    /// Split out from [`Worker::shutdown`] because the *meaning* of a non-zero status
    /// differs between the two phases (see [`Worker::shutdown_run`]) while the handshake
    /// does not, and two copies of a handshake are two chances to drift.
    fn shutdown_and_reap(&mut self) -> Result<std::process::ExitStatus, CollectError> {
        let request = match self.end_facts.take() {
            Some(session) => WorkerRequest::EndSession { session },
            None => WorkerRequest::Shutdown,
        };
        if let Err(err) = self.send(&request) {
            return Err(self.shutdown_error(format!("could not send shutdown: {err}")));
        }
        let line = match self.receive() {
            Ok(Some(line)) => line,
            Ok(None) => {
                return Err(self.shutdown_error("the worker exited without answering".to_string()))
            }
            Err(err) => return Err(self.shutdown_error(format!("could not read bye: {err}"))),
        };
        match serde_json::from_str::<WorkerResponse>(&line) {
            Ok(WorkerResponse::Bye {
                warnings,
                teardown,
                handoff,
                summary,
                exitstatus,
                end_error,
                aborted,
            }) => {
                self.session_end.summary = summary;
                self.session_end.exit_override = exitstatus;
                self.session_end.end_error = end_error;
                self.session_end.aborted = aborted;
                self.bye_warnings = warnings;
                self.late_teardowns.extend(teardown);
                self.handoff.extend(handoff);
            }
            Ok(other) => {
                return Err(self.shutdown_error(format!(
                    "expected `bye`, got `{}`\n  raw line: {line}",
                    response_op(&other)
                )))
            }
            Err(err) => {
                return Err(
                    self.shutdown_error(format!("undecodable answer: {err}\n  raw line: {line}"))
                )
            }
        }

        let status = match self.child.wait() {
            Ok(status) => status,
            Err(err) => {
                return Err(self.shutdown_error(format!("could not wait for the process: {err}")))
            }
        };
        self.reaped = true;
        Ok(status)
    }

    /// `shutdown` -> `bye` -> exit 0.  Anything else is a failed run: during **collection**
    /// the worker opens no fixtures, so the only way it exits non-zero after answering is
    /// protocol drift, and swallowing that would turn a bug into a quietly short manifest.
    fn shutdown(&mut self) -> Result<(), CollectError> {
        let status = self.shutdown_and_reap()?;
        if status.success() {
            return Ok(());
        }
        Err(self.shutdown_error(format!("the worker exited with {status}")))
    }

    /// The **execute** phase's shutdown, where exit 3 is data rather than a fault.
    ///
    /// `_worker.py::SHUTDOWN_TEARDOWN_EXIT = 3` means: every response was written, `bye`
    /// was sent, and *then* a module- or session-scoped fixture teardown raised.  The
    /// stream is complete; a user's teardown is broken.  That is not orchestration drift
    /// (exit 2) and collapsing the two destroys the diagnosis — so this returns the failure
    /// instead of raising it, and the run reports it the way pytest reports a teardown
    /// error: as an **error, which makes the run exit 1** (probed: a `tearDownClass` that
    /// raises gives `1 passed, 1 error` and exit 1).
    ///
    /// It cannot be attributed to a test — the test that triggered it was already answered,
    /// correctly, because its body passed — so the worker's stderr, which carries the
    /// traceback, travels with it.
    /// With the session's facts (v18), `end_session` instead of `shutdown`, so the session-end
    /// hooks run.
    pub(crate) fn end_run(
        &mut self,
        facts: Option<SessionFacts>,
    ) -> Result<Option<String>, CollectError> {
        self.end_facts = facts;
        let status = self.shutdown_and_reap()?;
        if status.success() {
            return Ok(None);
        }
        if status.code() == Some(SHUTDOWN_TEARDOWN_EXIT) {
            let stderr = self.diagnostics();
            return Ok(Some(format!(
                "worker {}: a fixture teardown failed after the last test was reported{}",
                self.index,
                stderr_block(&stderr)
            )));
        }
        Err(self.shutdown_error(format!("the worker exited with {status}")))
    }

    /// Everything this worker wrote to stderr.  Not a failure signal: class- and
    /// module-scoped teardown output is drained at a boundary, outside the per-test capture
    /// window, so a *successful* run's stderr can carry legitimate user output (see the
    /// 1b.2 Task 3 divergence note).  The run surfaces it; it never grades it.
    /// `asyncio_concurrency`'s account so far (v19): tests overlapped, and each
    /// `concurrent` test that ran alone with why.
    pub(crate) fn take_overlap(&mut self) -> (usize, Vec<(String, String)>) {
        (
            std::mem::take(&mut self.overlapped),
            std::mem::take(&mut self.serial),
        )
    }

    /// The late teardown errors the worker sent since the last call.
    pub(crate) fn take_late_teardowns(&mut self) -> Vec<LateTeardown> {
        std::mem::take(&mut self.late_teardowns)
    }

    /// Why the session must go to pytest, found while this worker's tests ran (v17), since
    /// the last call.
    pub(crate) fn take_handoff(&mut self) -> Vec<String> {
        std::mem::take(&mut self.handoff)
    }

    /// `pytest_terminal_summary`'s recorded output and the exit status a hook set, from `bye`.
    pub(crate) fn take_session_end(&mut self) -> SessionEndReport {
        std::mem::take(&mut self.session_end)
    }

    /// Shut down without the session's end: `pytest_unconfigure` still runs in the worker, so
    /// what configured, unconfigures (a worker left at the barrier, a replan, a hand-off).
    /// Best effort: a worker that cannot answer is killed when dropped, as before.
    pub(crate) fn quit(mut self) {
        let _ = self.shutdown_and_reap();
    }

    /// Feed the controller the workers' phase reports (v18). No answer: a hook that raises
    /// ends the process, which the shutdown that follows reports.
    pub(crate) fn replay_reports(
        &mut self,
        reports: Vec<serde_json::Value>,
    ) -> Result<(), CollectError> {
        self.send(&WorkerRequest::ReplayReports { reports })
            .map_err(|err| self.shutdown_error(format!("could not send replay_reports: {err}")))
    }

    /// The warnings `bye` carried, which belong to the last test this worker ran.
    pub(crate) fn take_bye_warnings(&mut self) -> Vec<RecordedWarning> {
        std::mem::take(&mut self.bye_warnings)
    }

    pub(crate) fn take_stderr(&mut self) -> String {
        self.diagnostics()
    }

    fn shutdown_error(&mut self, detail: String) -> CollectError {
        let stderr = self.diagnostics();
        CollectError::Shutdown {
            worker: self.index,
            detail,
            stderr,
        }
    }
}

impl Drop for Worker {
    /// Never leave an orphan interpreter behind when a run aborts early — nor anything the
    /// worker's tests started.  The drain thread is left detached: it ends on its own when
    /// the pipe closes, and waiting for it here would reintroduce the hang
    /// [`Worker::diagnostics`] exists to avoid.
    fn drop(&mut self) {
        if !self.reaped {
            let _ = self.child.kill();
            let _ = self.child.wait();
            self.reaped = true;
        }
        self.reap_tree();
    }
}

/// The hooks a session may run without, because their only effect is on pytest's terminal
/// text: no item, no report, no session state, no exit status. Every other `pytest_*` name
/// -- including one this list has never heard of -- needs pytest when
/// [`CollectOptions::pytest_fallback`] is on. A false positive costs speed, never an answer.
///
/// `pytest_addoption` is **not** here: a declared option answers `getoption(name, default=x)`
/// and `getoption(name, skip=True)` with its declared default under pytest, and the engine,
/// which never sees the declaration, would answer `x` or skip the test.
/// `pytest_report_header` is here by convention -- a suite can write files from it -- which is
/// why a run that stays with rustest still names it in the stderr note.
/// (`pytest_terminal_summary` runs natively since protocol v18: the session's end.)
pub const SKIPPABLE_HOOKS: [&str; 3] = [
    "pytest_report_header",
    "pytest_report_collectionfinish",
    "pytest_assertrepr_compare",
];

/// How a worker labels a conftest -- or a module its `pytest_plugins` names -- that raised
/// while it was imported, on the same `collected.hooks` channel as a hook:
/// `rustest could not import tests/conftest.py: ModuleNotFoundError: ...`.
///
/// With [`CollectOptions::pytest_fallback`] on it is a reason to hand the session to pytest,
/// whose `_pytest` internals such a conftest usually needs; the file is still the ordinary
/// collection error otherwise, so the stderr note leaves these out.
pub const IMPORT_FAILURE_PREFIX: &str = "rustest could not import ";

/// How a worker labels what its native hook runtime refused (`rustest._hookwire.REASON_PREFIX`):
/// a whole reason naming the hook. The runtime runs nothing after its first refusal.
pub const HOOK_RUNTIME_PREFIX: &str = "rustest's hook runtime: ";

/// The import-failure label of a `filterwarnings` line or mark that does not parse (pytest's
/// usage error). Unlike a conftest it is no collection error, so the note names it.
const WARNING_FILTER_PREFIX: &str = "rustest could not import the warning filter ";

/// The stderr lines for the hooks a run found and did not run, or `None` when there were none:
/// the hooks rustest never runs, then what the hook runtime refused (after which it stopped),
/// then the warning filters it ignored.
fn unrun_hooks_note(hooks: &BTreeSet<String>) -> Option<String> {
    let filters = hooks
        .iter()
        .filter(|label| label.starts_with(WARNING_FILTER_PREFIX))
        .map(|label| format!("NOTE: {label}; it was ignored"));
    let (refused, hooks): (Vec<&str>, Vec<&str>) = hooks
        .iter()
        .map(String::as_str)
        .filter(|label| !label.starts_with(IMPORT_FAILURE_PREFIX))
        .partition(|label| label.starts_with(HOOK_RUNTIME_PREFIX));
    let mut lines = Vec::new();
    if !hooks.is_empty() {
        let (count, noun) = (hooks.len(), if hooks.len() == 1 { "hook" } else { "hooks" });
        let verb = if count == 1 { "is" } else { "are" };
        let list = hooks.join(", ");
        lines.push(format!(
            "NOTE: {count} pytest {noun} in conftest files {verb} not run (rustest has no plugin system): {list}"
        ));
    }
    lines.extend(refused.iter().map(|reason| {
        if *reason == MODIFY_ITEMS_DISAGREE {
            format!("NOTE: {reason}; its effects were not applied")
        } else {
            // the runtime stops at its first refusal, and the mark registry with it
            format!(
                "NOTE: {reason}; no conftest hook ran after it, and unregistered marks are not \
                 checked"
            )
        }
    }));
    lines.extend(filters);
    (!lines.is_empty()).then(|| lines.join("\n"))
}

/// The `op` a response would carry on the wire, for error messages.
fn response_op(response: &WorkerResponse) -> &'static str {
    match response {
        WorkerResponse::Ready { .. } => "ready",
        WorkerResponse::Collected { .. } => "collected",
        // Never sent during collection — a worker answering `collect_file` with one is
        // exactly the drift this function names in the error.
        WorkerResponse::TestResult { .. } => "test_result",
        WorkerResponse::BatchDone { .. } => "batch_done",
        WorkerResponse::Bye { .. } => "bye",
        WorkerResponse::SessionExit { .. } => "session_exit",
        WorkerResponse::ConftestsImported { .. } => "conftests_imported",
        WorkerResponse::ItemsModified { .. } => "items_modified",
    }
}

/// One worker's collection: its files in order, then every late conftest. The caller shuts it
/// down, after `pytest_collection_modifyitems`.
///
/// `assert_keys` is indexed by **target**, so the lookup is by the target index that travels
/// with each file rather than by position in `files` — a worker holds an arbitrary subset of
/// the walk, and indexing it by its own position would hand every worker the first N keys of
/// the tree.
fn run_worker(
    mut worker: Worker,
    files: Vec<(usize, PathBuf)>,
    assert_keys: &[Option<String>],
    late_conftests: &[(usize, PathBuf)],
) -> Result<(Vec<(usize, FileOutcome)>, Worker), CollectError> {
    let mut outcomes = Vec::with_capacity(files.len());
    for (index, path) in &files {
        worker.import_late_conftests(late_conftests, *index)?;
        let key = assert_keys.get(*index).and_then(Option::as_deref);
        outcomes.push((*index, worker.collect_one(path, key)?));
    }
    worker.import_late_conftests(late_conftests, usize::MAX)?;
    Ok((outcomes, worker))
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::TempDir;

    // The interpreter that runs the **real** worker in the end-to-end tests.  It lives in
    // `engine::mod` rather than here because `engine::py`'s tests need the same one.
    use crate::engine::test_python as worker_python;

    // --- fixtures ---------------------------------------------------------

    fn real_worker() -> WorkerLauncher {
        WorkerLauncher::module(&worker_python())
    }

    /// [`discover`] with code blocks **on**, which is the CLI default.  Every walk test below
    /// predates the `.md` tier and asserts on `.py` trees, so the flag is invisible to them;
    /// [`is_markdown`]'s own behaviour is pinned by the codeblock tests further down.
    fn discover_default(
        invocation_dir: &Path,
        args: &[PathBuf],
    ) -> Result<(ResolvedConfig, Vec<PathBuf>), CollectError> {
        discover(invocation_dir, args, true)
    }

    /// [`collect_with_launcher`] with code blocks on — same reasoning as [`discover_default`].
    fn collect_default(
        invocation_dir: &Path,
        args: &[PathBuf],
        launcher: &WorkerLauncher,
        workers: usize,
    ) -> Result<CollectionManifest, CollectError> {
        collect_with_launcher(
            invocation_dir,
            args,
            launcher,
            workers,
            &CollectOptions {
                codeblocks: Some(true),
                tier: TierMode::DynamicOnly,
                cache: CacheMode::Off,
                ..CollectOptions::default()
            },
        )
    }

    /// A stand-in worker: a `python -c` script speaking (or mis-speaking) the protocol.
    ///
    /// This is the seam the crash/drift tests need.  It is an argument rather than an
    /// environment variable on purpose: `std::env::set_var` is process-global, and cargo
    /// runs the test binary's tests on parallel threads, so an env-var switch would be a
    /// data race between tests (and is `unsafe` from edition 2024 onwards).  The seam
    /// exercises exactly the same `collect_with_launcher` path production uses.
    fn scripted_worker(script: &str) -> WorkerLauncher {
        // Every well-behaved stand-in below hard-codes [`READY`].  Left stale after a
        // protocol bump it would fail the *handshake* in each of them, so seven unrelated
        // tests would report version skew instead of the crash or drift they exist to pin.
        assert!(
            READY.contains(&format!(r#""protocol_version":{PROTOCOL_VERSION}"#)),
            "the scripted `ready` line is stale for protocol {PROTOCOL_VERSION}: {READY}"
        );
        WorkerLauncher::scripted(&worker_python(), vec!["-c".to_string(), script.to_string()])
    }

    const READY: &str = r#"sys.stdout.write('{"op":"ready","protocol_version":22}\n')"#;

    /// A well-behaved stand-in worker that collects nothing but **records itself**: one log
    /// file per process (named by pid, created at startup) listing the files it was asked
    /// for.  Counting the files in `log_dir` counts the interpreters actually spawned.
    fn counting_worker(log_dir: &Path) -> WorkerLauncher {
        let script = format!(
            "import json, os, sys\n\
             log = open('{dir}/w-%d.txt' % os.getpid(), 'w', encoding='utf-8')\n\
             while True:\n\
             \x20   line = sys.stdin.readline()\n\
             \x20   if not line:\n\
             \x20       break\n\
             \x20   message = json.loads(line)\n\
             \x20   if message['op'] == 'init':\n\
             \x20       {READY}\n\
             \x20   elif message['op'] == 'collect_file':\n\
             \x20       log.write(message['path'] + chr(10))\n\
             \x20       log.flush()\n\
             \x20       sys.stdout.write(json.dumps({{'op': 'collected', 'path': message['path']}}) + chr(10))\n\
             \x20   else:\n\
             \x20       sys.stdout.write('{{\"op\":\"bye\"}}' + chr(10))\n\
             \x20       sys.stdout.flush()\n\
             \x20       break\n\
             \x20   sys.stdout.flush()\n",
            dir = to_posix(log_dir)
        );
        scripted_worker(&script)
    }

    /// A well-behaved stand-in worker that **writes the `init` line it received** to *log*,
    /// so a test can assert on what the orchestrator actually put on the wire rather than on
    /// what it meant to.
    fn init_recording_worker(log: &Path) -> WorkerLauncher {
        let script = format!(
            "import json, sys\n\
             while True:\n\
             \x20   line = sys.stdin.readline()\n\
             \x20   if not line:\n\
             \x20       break\n\
             \x20   message = json.loads(line)\n\
             \x20   if message['op'] == 'init':\n\
             \x20       out = open('{log}', 'w', encoding='utf-8'); out.write(line); out.close()\n\
             \x20       {READY}\n\
             \x20   elif message['op'] == 'collect_file':\n\
             \x20       sys.stdout.write(json.dumps({{'op': 'collected', 'path': message['path']}}) + chr(10))\n\
             \x20   else:\n\
             \x20       sys.stdout.write('{{\"op\":\"bye\"}}' + chr(10))\n\
             \x20       sys.stdout.flush()\n\
             \x20       break\n\
             \x20   sys.stdout.flush()\n",
            log = to_posix(log)
        );
        scripted_worker(&script)
    }

    /// The phrase `std::process::ExitStatus` renders for a plain exit code.  Asserting on it
    /// rather than on a bare digit keeps the exit-status assertions from passing by
    /// coincidence — a temp path or a pid can contain any digit.
    fn exit_status_phrase(code: i32) -> String {
        if cfg!(windows) {
            format!("exit code: {code}")
        } else {
            format!("exit status: {code}")
        }
    }

    fn write_file(path: &Path, content: &str) {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).unwrap();
        }
        fs::write(path, content).unwrap();
    }

    /// Build a temp tree.  Every tree gets a `pytest.ini`, which pins rootdir to the temp
    /// directory instead of letting `resolve_config` walk out into whatever happens to
    /// live above the system temp directory.
    fn tree(files: &[(&str, &str)]) -> TempDir {
        let tmp = TempDir::new().unwrap();
        write_file(&tmp.path().join("pytest.ini"), "[pytest]\n");
        for (rel, content) in files {
            write_file(&tmp.path().join(rel), content);
        }
        tmp
    }

    fn module(name: &str) -> String {
        format!("def test_{name}():\n    pass\n")
    }

    /// Rootdir-relative posix paths of everything the walk selected, in walk order.
    fn discovered(tmp: &TempDir, args: &[PathBuf]) -> Vec<String> {
        let (config, targets) = discover_default(tmp.path(), args).unwrap();
        targets
            .iter()
            .map(|path| {
                path.strip_prefix(&config.rootdir)
                    .unwrap_or(path)
                    .to_string_lossy()
                    .replace('\\', "/")
            })
            .collect()
    }

    fn ids(manifest: &CollectionManifest) -> Vec<String> {
        manifest.tests.iter().map(|t| t.id.clone()).collect()
    }

    // --- the walk ---------------------------------------------------------

    /// pytest walks a directory's entries **sorted by name**, descending into a
    /// subdirectory at the position its name sorts to — not all files first, not all
    /// directories first.  Source: `_pytest/main.py::Dir.collect` (`for direntry in
    /// scandir(self.path)`) over `_pytest/pathlib.py::scandir`, which sorts by
    /// `entry.name`; `Session.genitems` then recurses into each yielded collector in
    /// order, making the traversal a name-ordered depth-first walk.
    ///
    /// `sub` therefore comes before `test_a.py` and `zsub` after `test_b.py` — the whole
    /// point of this fixture.
    #[test]
    fn walk_is_name_sorted_and_depth_first() {
        let tmp = tree(&[
            ("test_b.py", &module("b")),
            ("test_a.py", &module("a")),
            ("helper.py", &module("helper")),
            ("sub/test_c.py", &module("c")),
            ("zsub/test_d.py", &module("d")),
        ]);

        assert_eq!(
            discovered(&tmp, &[]),
            vec!["sub/test_c.py", "test_a.py", "test_b.py", "zsub/test_d.py"]
        );
    }

    /// Inside a package, `__init__.py` is walked **first** whatever its name sorts to:
    /// `_pytest/python.py::Package.collect`'s `sort_key` is
    /// `(entry.name != "__init__.py", entry.name)` ("Always collect `__init__.py` first").
    ///
    /// `AAA.py` is the fixture's whole point — `'A'` (0x41) sorts before `'_'` (0x5F), so
    /// plain name order would put it ahead of `__init__.py` and only the package rule
    /// prevents that.  `python_files = *.py` is what makes both files visible at all.
    #[test]
    fn a_packages_init_is_walked_first() {
        let tmp = TempDir::new().unwrap();
        write_file(
            &tmp.path().join("pytest.ini"),
            "[pytest]\npython_files = *.py\n",
        );
        write_file(&tmp.path().join("pkg/__init__.py"), "");
        write_file(&tmp.path().join("pkg/AAA.py"), &module("aaa"));
        write_file(&tmp.path().join("pkg/zzz.py"), &module("zzz"));

        assert_eq!(
            discovered(&tmp, &[]),
            vec!["pkg/__init__.py", "pkg/AAA.py", "pkg/zzz.py"]
        );
    }

    /// `python_files` selects files by basename glob (`_pytest/python.py::pytest_collect_file`
    /// -> `path_matches_patterns`), and the patterns come from the config, not from a
    /// hard-coded list.
    #[test]
    fn python_files_is_config_driven() {
        let tmp = TempDir::new().unwrap();
        write_file(
            &tmp.path().join("pytest.ini"),
            "[pytest]\npython_files = check_*.py\n",
        );
        write_file(&tmp.path().join("check_one.py"), &module("one"));
        write_file(&tmp.path().join("test_two.py"), &module("two"));

        assert_eq!(discovered(&tmp, &[]), vec!["check_one.py"]);
    }

    /// The default `norecursedirs` list plus the two unconditional pytest prunes:
    /// `__pycache__` (`_pytest/main.py::pytest_ignore_collect` first branch) and virtualenv
    /// roots (`_in_venv`, detected by `pyvenv.cfg`).
    #[test]
    fn default_norecursedirs_and_pytest_prunes_are_honoured() {
        let tmp = tree(&[
            ("keep/test_keep.py", &module("keep")),
            ("build/test_build.py", &module("build")),
            ("dist/test_dist.py", &module("dist")),
            ("node_modules/test_nm.py", &module("nm")),
            (".hidden/test_hidden.py", &module("hidden")),
            ("__pycache__/test_cached.py", &module("cached")),
            ("myenv/test_venv.py", &module("venv")),
            ("myenv/pyvenv.cfg", "home = /usr\n"),
        ]);

        assert_eq!(discovered(&tmp, &[]), vec!["keep/test_keep.py"]);
    }

    /// `--ignore` drops a file or a whole directory the walk reaches; `--ignore-glob`
    /// matches the absolute path as one string.
    #[test]
    fn ignore_and_ignore_glob_drop_what_the_walk_reaches() {
        let tmp = TempDir::new().unwrap();
        for file in [
            "test_a.py",
            "sub/test_b.py",
            "sub/test_c.py",
            "gen/test_d.py",
        ] {
            let path = tmp.path().join(file);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, "def test_x(): pass\n").unwrap();
        }
        let config = resolve_config(tmp.path(), &[]).unwrap();
        let found = |context: serde_json::Value| -> Vec<String> {
            let ignore = Ignore::from_context(Some(&context), tmp.path());
            let (targets, _, _, _) =
                discover_targets(&config, tmp.path(), &[], false, &ignore).unwrap();
            targets
                .iter()
                .map(|path| to_posix(path.strip_prefix(tmp.path()).unwrap()))
                .collect()
        };
        assert_eq!(
            found(serde_json::json!({"ignore": ["gen", "sub/test_b.py"]})),
            ["sub/test_c.py", "test_a.py"]
        );
        assert_eq!(
            found(serde_json::json!({"ignore_glob": ["*/test_[bd].py"]})),
            ["sub/test_c.py", "test_a.py"]
        );
    }

    /// Setting `norecursedirs` **replaces** the default list (it is a plain `args` ini),
    /// so `build/` becomes collectable and the configured name is pruned instead.
    #[test]
    fn custom_norecursedirs_replaces_the_defaults() {
        let tmp = TempDir::new().unwrap();
        write_file(
            &tmp.path().join("pytest.ini"),
            "[pytest]\nnorecursedirs = skipme *_data\n",
        );
        write_file(&tmp.path().join("build/test_build.py"), &module("build"));
        write_file(&tmp.path().join("skipme/test_skip.py"), &module("skip"));
        write_file(&tmp.path().join("raw_data/test_data.py"), &module("data"));

        assert_eq!(discovered(&tmp, &[]), vec!["build/test_build.py"]);
    }

    /// A `norecursedirs` pattern containing a separator is matched against the whole path,
    /// not the basename — `_pytest/pathlib.py::fnmatch_ex` (`if sep not in pattern: name =
    /// path.name else: name = str(path)`), with the relative-pattern rule
    /// `pattern = f"*{os.sep}{pattern}"` for an absolute path.
    #[test]
    fn separator_bearing_patterns_match_the_whole_path() {
        let tmp = TempDir::new().unwrap();
        write_file(
            &tmp.path().join("pytest.ini"),
            "[pytest]\nnorecursedirs = fixtures/data\n",
        );
        write_file(
            &tmp.path().join("fixtures/data/test_data.py"),
            &module("data"),
        );
        write_file(
            &tmp.path().join("fixtures/keep/test_keep.py"),
            &module("keep"),
        );
        write_file(
            &tmp.path().join("other/data/test_other.py"),
            &module("other"),
        );

        assert_eq!(
            discovered(&tmp, &[]),
            vec!["fixtures/keep/test_keep.py", "other/data/test_other.py"]
        );
    }

    /// `fnmatch_ex` unit coverage: basename branch, whole-path branch, and the
    /// absolute-path/relative-pattern rewrite.
    #[test]
    fn fnmatch_ex_matches_pytests_two_branches() {
        let root = if cfg!(windows) {
            Path::new(r"C:\repo\tests\data\test_a.py")
        } else {
            Path::new("/repo/tests/data/test_a.py")
        };

        assert!(fnmatch_ex("test_*.py", root), "basename branch");
        assert!(!fnmatch_ex("check_*.py", root), "basename branch, no match");
        assert!(fnmatch_ex("tests/data/*.py", root), "whole-path branch");
        assert!(
            !fnmatch_ex("tests/other/*.py", root),
            "whole-path branch, no match"
        );
        // A relative pattern is anchored with a leading `*<sep>` for an absolute path,
        // so it matches a *suffix* of the path rather than nothing at all.
        assert!(fnmatch_ex("data/test_a.py", root));
        // A separator-free pattern never sees the directories.
        assert!(!fnmatch_ex("data", root));
    }

    /// Pins the deliberate version choice in [`is_absolute_pattern`] — 3.12's `ntpath.isabs`
    /// rule, where a single leading separator means *absolute* — at the one input that can
    /// actually tell the two rules apart.
    ///
    /// On a drive path they agree by accident (see that function's docs: the 3.13+ rule
    /// anchors the pattern into a **doubled** separator, which no drive path contains), so
    /// asserting there would pin nothing — verified: that form of this test survived the
    /// "use the 3.13+ rule" mutation.  A UNC path carries a doubled separator at position 0,
    /// so a pattern whose first segment is the server name is where the rules diverge: the
    /// 3.13+ rule anchors `\srv\share\*.py` to `*\\srv\share\*.py` and matches; ours treats
    /// it as an absolute pattern and does not.
    #[cfg(windows)]
    #[test]
    fn a_single_leading_separator_pattern_follows_the_312_isabs_rule() {
        let unc = Path::new(r"\\srv\share\test_a.py");

        assert!(
            !fnmatch_ex(r"\srv\share\*.py", unc),
            "one leading separator is an absolute pattern on the 3.12 floor: no anchoring"
        );
        // Control: the same pattern without that separator is relative, gets anchored, and
        // does match — so the assertion above turns on the leading separator alone.
        assert!(fnmatch_ex(r"srv\share\*.py", unc));
    }

    /// An explicitly named file is an *initial path*, and pytest skips the `python_files`
    /// filter for those: `_pytest/python.py::pytest_collect_file` only consults
    /// `path_matches_patterns` when `not parent.session.isinitpath(file_path)`.
    #[test]
    fn an_explicit_file_arg_bypasses_python_files() {
        let tmp = tree(&[
            ("checks.py", &module("solo")),
            ("other.py", &module("other")),
        ]);

        assert_eq!(
            discovered(&tmp, &[tmp.path().join("checks.py")]),
            vec!["checks.py"]
        );
    }

    /// ...and an explicitly named directory is walked even when it matches
    /// `norecursedirs`: `Dir.collect` skips `pytest_ignore_collect` for an initial path.
    #[test]
    fn an_explicit_dir_arg_bypasses_norecursedirs() {
        let tmp = tree(&[("build/test_build.py", &module("build"))]);

        assert_eq!(
            discovered(&tmp, &[tmp.path().join("build")]),
            vec!["build/test_build.py"]
        );
    }

    /// A missing arg is pytest's `UsageError("file or directory not found: ...")`
    /// (`_pytest/main.py::resolve_collection_argument`) — never an empty, quietly
    /// successful collection.
    #[test]
    fn a_missing_arg_is_a_loud_error() {
        let tmp = tree(&[("test_a.py", &module("a"))]);

        let err = discover_default(tmp.path(), &[tmp.path().join("nope")]).unwrap_err();
        assert!(
            err.to_string().contains("not found"),
            "unexpected message: {err}"
        );
    }

    /// With no args and `invocation_dir == rootdir`, `testpaths` decides the roots
    /// (`_pytest/config/__init__.py::Config._decide_args`).
    #[test]
    fn testpaths_supply_the_roots_when_there_are_no_args() {
        let tmp = TempDir::new().unwrap();
        write_file(
            &tmp.path().join("pytest.ini"),
            "[pytest]\ntestpaths = suite\n",
        );
        write_file(&tmp.path().join("suite/test_in.py"), &module("in"));
        write_file(&tmp.path().join("outside/test_out.py"), &module("out"));

        assert_eq!(discovered(&tmp, &[]), vec!["suite/test_in.py"]);
    }

    // --- duplicate path arguments (see `NodeCache` for the probe table) ----

    /// A directory argument suppresses a file argument for the same file, in **both**
    /// orders.  Probed: `pytest pkg pkg/test_b.py` and `pytest pkg/test_b.py pkg` each
    /// collect `test_three` exactly once.
    #[test]
    fn a_directory_arg_and_a_file_inside_it_collect_the_file_once() {
        let tmp = tree(&[("sub/test_a.py", &module("a"))]);
        let dir = tmp.path().join("sub");
        let file = tmp.path().join("sub/test_a.py");

        assert_eq!(
            discovered(&tmp, &[dir.clone(), file.clone()]),
            vec!["sub/test_a.py"]
        );
        assert_eq!(discovered(&tmp, &[file, dir]), vec!["sub/test_a.py"]);
    }

    /// The same **file** named twice is collected twice — pytest's documented backward-compat
    /// hole in its collection cache (`Session.collect`: *"files given directly multiple
    /// times on the command line should not be deduplicated"*).  Probed: `pytest test_a.py
    /// test_a.py` reports `4 tests collected` for a two-test file, and three occurrences
    /// give 6.
    ///
    /// Deduplicating here would be the *safer-looking* choice and would silently run half
    /// the tests a `pytest a.py a.py` invocation asks for.
    #[test]
    fn the_same_file_argument_twice_is_collected_twice() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let file = tmp.path().join("test_a.py");

        assert_eq!(
            discovered(&tmp, &[file.clone(), file.clone()]),
            vec!["test_a.py", "test_a.py"]
        );
        assert_eq!(
            discovered(&tmp, &[file.clone(), file.clone(), file]),
            vec!["test_a.py", "test_a.py", "test_a.py"]
        );
    }

    /// ...and "the same file" is decided after normalisation, not by argument spelling:
    /// probed, `pytest test_a.py ./test_a.py` also collects 4.
    #[test]
    fn two_spellings_of_one_file_argument_still_collect_it_twice() {
        let tmp = tree(&[("test_a.py", &module("a"))]);

        assert_eq!(
            discovered(
                &tmp,
                &[tmp.path().join("test_a.py"), tmp.path().join("./test_a.py"),]
            ),
            vec!["test_a.py", "test_a.py"]
        );
    }

    /// A directory argument repeated is still walked once — the cache hole is about files,
    /// so nothing bypasses it here.  Probed: `pytest . .` and `pytest pkg pkg` each collect
    /// the tree once.
    #[test]
    fn a_repeated_directory_argument_is_walked_once() {
        let tmp = tree(&[("sub/test_a.py", &module("a")), ("test_b.py", &module("b"))]);
        let root = tmp.path().to_path_buf();

        assert_eq!(
            discovered(&tmp, &[root.clone(), root]),
            vec!["sub/test_a.py", "test_b.py"]
        );
    }

    // --- node-id arguments (see `NodeCache` and `select_node_ids`) ----------

    /// The entries for `args` (relative to the tree), each as its target's path and whether
    /// it carries `::` names.
    fn node_targets(tmp: &TempDir, args: &[&str]) -> Result<Vec<(String, bool)>, CollectError> {
        let dir = normpath(tmp.path());
        let args: Vec<PathBuf> = args.iter().map(PathBuf::from).collect();
        let config = resolve_config(&dir, &args).unwrap();
        let (targets, entries, _, _) =
            discover_targets(&config, &dir, &args, false, &Ignore::default())?;
        Ok(entries
            .iter()
            .map(|entry| {
                let rel = targets[entry.target].strip_prefix(&config.rootdir).unwrap();
                (to_posix(rel), !entry.names.is_empty())
            })
            .collect())
    }

    /// K node ids into one module object are **one** target, so the file is collected once
    /// (200 ids into a 3 000-test file took 23 s when each id was its own target).  A plain
    /// file argument between them re-collects the directory, and pytest then holds two
    /// module objects — so two targets, and `test_a` runs twice, as probed.
    #[test]
    fn node_ids_into_one_module_share_one_target_and_one_collection() {
        let tmp = tree(&[("test_m.py", &module("a")), ("sub/test_n.py", &module("n"))]);
        let targets = |args: &[&str]| {
            let dir = normpath(tmp.path());
            let args: Vec<PathBuf> = args.iter().map(PathBuf::from).collect();
            let config = resolve_config(&dir, &args).unwrap();
            discover_targets(&config, &dir, &args, false, &Ignore::default())
                .unwrap()
                .0
                .len()
        };
        let ids: Vec<String> = (0..50).map(|i| format!("test_m.py::test_{i}")).collect();
        let ids: Vec<&str> = ids.iter().map(String::as_str).collect();
        assert_eq!(targets(&ids), 1);
        assert_eq!(
            targets(&[
                "test_m.py::test_a",
                "sub/test_n.py::test_n",
                "test_m.py::test_b"
            ]),
            2
        );
        assert_eq!(
            targets(&["test_m.py::test_a", "test_m.py", "test_m.py::test_a"]),
            2
        );

        // ...and the worker is asked for it once.  The counting worker reports no tests, so
        // the ids then miss; only the request count is the point here.
        let logs = TempDir::new().unwrap();
        let args: Vec<PathBuf> = ids.iter().map(|id| tmp.path().join(id)).collect();
        assert!(collect_default(tmp.path(), &args, &counting_worker(logs.path()), 1).is_err());
        let requests: usize = fs::read_dir(logs.path())
            .unwrap()
            .map(|entry| {
                fs::read_to_string(entry.unwrap().path())
                    .unwrap()
                    .lines()
                    .count()
            })
            .sum();
        assert_eq!(requests, 1);
    }

    /// The pytest 8.4.2 probes, file level: a collector some argument walked *through*
    /// expands to nothing, and a plain file argument re-collects its directory, handing out
    /// fresh objects.
    #[test]
    fn node_id_targets_follow_pytests_collection_cache() {
        let tmp = tree(&[("test_m.py", &module("a")), ("sub/test_n.py", &module("n"))]);
        let id = |path: &str| (path.to_string(), true);
        let whole = |path: &str| (path.to_string(), false);
        let cases: Vec<(&[&str], Vec<(String, bool)>)> = vec![
            (&["test_m.py::test_a"], vec![id("test_m.py")]),
            // `.` was walked through to reach test_m.py, so it yields nothing.
            (&["test_m.py::test_a", "."], vec![id("test_m.py")]),
            (
                &["test_m.py::test_a", "sub"],
                vec![id("test_m.py"), whole("sub/test_n.py")],
            ),
            // The file argument's module is the one the id walks through: nothing.
            (&["test_m.py", "test_m.py::test_a"], vec![id("test_m.py")]),
            // ...but after the id, it re-collects the directory: a fresh module, all of it.
            (
                &["test_m.py::test_a", "test_m.py"],
                vec![id("test_m.py"), whole("test_m.py")],
            ),
            (
                &["sub", "test_m.py", "sub/test_n.py::test_n"],
                vec![
                    whole("sub/test_n.py"),
                    whole("test_m.py"),
                    id("sub/test_n.py"),
                ],
            ),
        ];
        for (args, expected) in cases {
            assert_eq!(node_targets(&tmp, args).unwrap(), expected, "{args:?}");
        }
    }

    #[test]
    fn a_directory_with_selection_parts_is_pytests_usage_error() {
        let tmp = tree(&[("sub/test_n.py", &module("n"))]);
        let err = node_targets(&tmp, &["sub::test_n"]).unwrap_err();
        assert_eq!(
            err.to_string(),
            "directory argument cannot contain :: selection parts: sub::test_n"
        );
    }

    /// `ERROR: file or directory not found:` names the argument as typed, parts included.
    #[test]
    fn a_missing_node_id_file_is_reported_as_typed() {
        let tmp = tree(&[("test_m.py", &module("a"))]);
        let err = node_targets(&tmp, &["nope.py::test_a"]).unwrap_err();
        assert_eq!(
            err.to_string(),
            "file or directory not found: nope.py::test_a"
        );
    }

    #[test]
    fn a_node_id_into_a_file_no_collector_claims_blames_the_directory() {
        let tmp = tree(&[("notes.dat", "x\n")]);
        let name = tmp
            .path()
            .file_name()
            .unwrap()
            .to_string_lossy()
            .into_owned();
        let err = node_targets(&tmp, &["notes.dat::x"])
            .unwrap_err()
            .to_string();
        assert!(
            err.ends_with(&format!(
                "notes.dat::x\n(no match in any of [<Dir {name}>])"
            )),
            "{err}"
        );
    }

    /// The name half, end to end through a real worker: a class some argument walked
    /// through does not expand, the same item reached twice runs once, and every miss is
    /// reported together in argument order.
    #[test]
    fn node_id_names_select_through_the_real_worker() {
        let tmp = tree(&[(
            "test_m.py",
            "class TestC:\n    def test_one(self):\n        pass\n\n    def test_two(self):\n        pass\n\n\ndef test_a():\n    pass\n",
        )]);
        let ids_for = |args: &[&str]| {
            let args: Vec<PathBuf> = args.iter().map(|arg| tmp.path().join(arg)).collect();
            collect_default(tmp.path(), &args, &real_worker(), 1).map(|manifest| ids(&manifest))
        };

        assert_eq!(
            ids_for(&["test_m.py::TestC", "test_m.py::TestC::test_one"]).unwrap(),
            vec!["test_m.py::TestC::test_one"]
        );
        assert_eq!(
            ids_for(&["test_m.py::TestC", "test_m.py::TestC"]).unwrap(),
            vec!["test_m.py::TestC::test_one", "test_m.py::TestC::test_two"]
        );
        assert_eq!(
            ids_for(&[
                "test_m.py::test_a",
                "test_m.py::TestC::test_two",
                "test_m.py::test_a"
            ])
            .unwrap(),
            vec!["test_m.py::test_a", "test_m.py::TestC::test_two"]
        );

        let err = ids_for(&[
            "test_m.py::nope",
            "test_m.py::TestC::nope",
            "test_m.py::test_a::x",
        ])
        .unwrap_err()
        .to_string();
        let file = normpath(&tmp.path().join("test_m.py"))
            .display()
            .to_string();
        assert_eq!(
            err,
            format!(
                "not found: {file}::nope\n(no match in any of [<Module test_m.py>])\n\n\
                 ERROR: not found: {file}::TestC::nope\n(no match in any of [<Class TestC>])\n\n\
                 ERROR: found no collectors for {file}::test_a::x"
            )
        );
    }

    // --- non-Python path arguments (see `initial_file_target`) -------------

    /// A `.txt` or `.rst` argument collects **nothing and is not an error**: pytest's
    /// doctest tier claims it unconditionally for an initial path
    /// (`_pytest/doctest.py::_is_doctest`), finds no doctests, and exits 5.  the engine has no
    /// doctest tier and reaches the same observable answer by producing no target.
    #[test]
    fn a_text_or_rst_argument_collects_nothing_without_failing() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        write_file(&tmp.path().join("notes.txt"), "hi\n");
        write_file(&tmp.path().join("notes.rst"), "hi\n");

        assert!(discovered(&tmp, &[tmp.path().join("notes.txt")]).is_empty());
        assert!(discovered(&tmp, &[tmp.path().join("notes.rst")]).is_empty());
    }

    /// Any other non-Python file argument is a **usage error** — pytest's `found no
    /// collectors for ...` (exit 4).  Probed with `.dat` and `.md`, both exit 4, against
    /// `.txt`/`.rst`'s exit 5: the two halves of the same suffix decision.
    #[test]
    fn any_other_non_python_argument_is_a_usage_error() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        write_file(&tmp.path().join("notes.dat"), "hi\n");

        let path = tmp.path().join("notes.dat");
        let err = discover_default(tmp.path(), &[path.clone()]).unwrap_err();
        assert!(
            matches!(&err, CollectError::NoCollectors(reported) if reported == &path),
            "unexpected error: {err}"
        );
        assert!(err.to_string().starts_with("found no collectors for"));
    }

    // --- markdown code blocks (rustest's own tier) ------------------------

    /// A `.md` argument **is** a target with code blocks on — the one row where rustest
    /// deliberately answers something pytest does not (pytest: exit 4, `found no collectors`).
    #[test]
    fn a_markdown_argument_is_a_target_when_codeblocks_are_on() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        write_file(
            &tmp.path().join("guide.md"),
            "```python\nassert True\n```\n",
        );

        let (_config, targets) =
            discover(tmp.path(), &[tmp.path().join("guide.md")], true).unwrap();
        assert_eq!(targets, vec![tmp.path().join("guide.md")]);
    }

    /// The default inverts: a markdown argument is a usage error unless codeblocks are
    /// explicitly enabled.  This is pytest's answer, which is why it is now the default.
    #[test]
    fn a_markdown_argument_is_a_usage_error_by_default() {
        let tmp = tempfile::tempdir().unwrap();
        let md = tmp.path().join("notes.md");
        std::fs::write(&md, "```python\nassert True\n```\n").unwrap();
        let options = CollectOptions::default();
        let err = plan_with_options(tmp.path(), &[md], 1, &options).unwrap_err();
        // `CollectError` only derives `Debug` -- the message lives in `Display`, same as
        // the neighbouring `found no collectors for` assertion below uses.
        assert!(
            err.to_string().contains("found no collectors"),
            "unexpected error: {err}"
        );
    }

    /// `[tool.rustest] codeblocks = true` enables it with no CLI flag.
    #[test]
    fn config_alone_enables_codeblocks() {
        let tmp = tempfile::tempdir().unwrap();
        std::fs::write(
            tmp.path().join("pyproject.toml"),
            "[tool.rustest]\ncodeblocks = true\n",
        )
        .unwrap();
        let md = tmp.path().join("notes.md");
        std::fs::write(&md, "```python\nassert True\n```\n").unwrap();
        let options = CollectOptions::default(); // codeblocks: None
        let dispatch = plan_with_options(tmp.path(), &[md], 1, &options).unwrap();
        assert!(
            !dispatch.targets.is_empty(),
            "config should have enabled markdown"
        );
    }

    /// `--no-codeblocks` beats a config that turns them on.  This is the override the flag
    /// exists for now that the default is off.
    #[test]
    fn cli_off_beats_config_on() {
        let tmp = tempfile::tempdir().unwrap();
        std::fs::write(
            tmp.path().join("pyproject.toml"),
            "[tool.rustest]\ncodeblocks = true\n",
        )
        .unwrap();
        let md = tmp.path().join("notes.md");
        std::fs::write(&md, "```python\nassert True\n```\n").unwrap();
        let options = CollectOptions {
            codeblocks: Some(false),
            ..CollectOptions::default()
        };
        let err = plan_with_options(tmp.path(), &[md], 1, &options).unwrap_err();
        assert!(err.to_string().contains("found no collectors"));
    }

    /// A directory walk still finds no markdown, whatever the setting says.  Unchanged
    /// behaviour, pinned so the flip does not accidentally widen the walk.
    #[test]
    fn a_directory_walk_finds_no_markdown_even_when_enabled() {
        let tmp = tempfile::tempdir().unwrap();
        std::fs::write(
            tmp.path().join("pyproject.toml"),
            "[tool.rustest]\ncodeblocks = true\n",
        )
        .unwrap();
        std::fs::write(tmp.path().join("notes.md"), "```python\nassert True\n```\n").unwrap();
        let options = CollectOptions::default();
        let dispatch = plan_with_options(tmp.path(), &[tmp.path().to_path_buf()], 1, &options);
        // No `.py` and no walked `.md` means nothing to collect.
        assert!(dispatch.is_err() || dispatch.unwrap().targets.is_empty());
    }

    /// ...and with `--no-codeblocks` the pytest answer is restored exactly, which is what
    /// makes the extension opt-out rather than unavoidable.
    #[test]
    fn a_markdown_argument_is_a_usage_error_when_codeblocks_are_off() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let path = tmp.path().join("guide.md");
        write_file(&path, "```python\nassert True\n```\n");

        let err = discover(tmp.path(), &[path.clone()], false).unwrap_err();
        assert!(
            matches!(&err, CollectError::NoCollectors(reported) if reported == &path),
            "unexpected error: {err}"
        );
    }

    /// A directory walk finds **no** markdown, whatever `--no-codeblocks` says.
    ///
    /// It used to, and Phase 4 Task 1's re-sweep measured what that costs: pytest walks a
    /// tree and collects no markdown at all, so `rustest tests/` on any repo with python
    /// fences in its docs found tests `pytest tests/` never sees -- 13 of them on the
    /// acceptance target, 4 failing because documentation snippets do not import what they
    /// reference. Testing the docs is still `rustest README.md docs/`, which is how this
    /// repo tests its own; it is no longer something a `tests/` run does unasked.
    #[test]
    fn the_walk_finds_no_markdown() {
        let tmp = tree(&[("test_b.py", &module("b"))]);
        write_file(
            &tmp.path().join("guide.md"),
            "```python
assert True
```
",
        );

        assert_eq!(discovered(&tmp, &[]), vec!["test_b.py"]);
    }

    /// ...and naming the file is still how you get it.
    #[test]
    fn a_named_markdown_file_is_still_collected() {
        let tmp = tree(&[("test_b.py", &module("b"))]);
        write_file(
            &tmp.path().join("guide.md"),
            "```python
assert True
```
",
        );

        assert_eq!(
            discovered(&tmp, &[tmp.path().join("guide.md")]),
            vec!["guide.md"]
        );
    }

    /// `python_files` governs `.py` and nothing else: a project narrowing it must not
    /// acquire a second collector for a `.md` file, and must not pick markdown up off a
    /// walk either.
    #[test]
    fn markdown_is_not_matched_against_python_files() {
        let tmp = TempDir::new().unwrap();
        write_file(
            &tmp.path().join("pytest.ini"),
            "[pytest]
python_files = check_*.py
",
        );
        write_file(
            &tmp.path().join("guide.md"),
            "```python
assert True
```
",
        );
        write_file(&tmp.path().join("test_a.py"), &module("a"));

        assert!(discovered(&tmp, &[]).is_empty());
        assert_eq!(
            discovered(&tmp, &[tmp.path().join("guide.md")]),
            vec!["guide.md"]
        );
    }

    // --- routing ----------------------------------------------------------

    /// A file imports under its bare stem unless its directory is a package, and then under
    /// its dotted name from the top of the package chain: `_worker.py::resolve_module_identity`,
    /// which is what decides whether two files clash in one interpreter (issue #179).
    #[test]
    fn import_names_are_the_dotted_names_the_worker_imports_under() {
        let tmp = tree(&[
            ("alpha/test_dup.py", ""),
            ("beta/nested/test_dup.py", ""),
            ("pkg/__init__.py", ""),
            ("pkg/test_dup.py", ""),
            ("pkg/sub/__init__.py", ""),
            ("pkg/sub/test_dup.py", ""),
            // Not an identifier: the chain stops below it, as pytest's does.
            ("my-tests/__init__.py", ""),
            ("my-tests/inner/__init__.py", ""),
            ("my-tests/inner/test_dup.py", ""),
            // No `__init__.py` in between: `orphan` is not part of `pkg`.
            ("pkg/orphan/test_dup.py", ""),
            // An identifier to Python and not to this port, which stops below where the
            // worker does: the file may share a worker it did not need to, never the reverse.
            ("café/__init__.py", ""),
            ("café/test_dup.py", ""),
        ]);
        let named = |files: &[&str]| {
            let targets: Vec<PathBuf> = files.iter().map(|file| tmp.path().join(file)).collect();
            import_names(&targets)
        };
        assert_eq!(
            named(&[
                "alpha/test_dup.py",
                "beta/nested/test_dup.py",
                "pkg/test_dup.py",
                "pkg/sub/test_dup.py",
                "my-tests/inner/test_dup.py",
                "pkg/orphan/test_dup.py",
                "pkg/sub/__init__.py",
                "my-tests/__init__.py",
                "café/test_dup.py",
            ]),
            [
                "test_dup",
                "test_dup",
                "pkg.test_dup",
                "pkg.sub.test_dup",
                "inner.test_dup",
                "test_dup",
                "pkg.sub",
                "__init__",
                "test_dup",
            ]
        );
    }

    /// Distinct names spread over the pool, so the tie-break hash does not silently
    /// degenerate into one worker.
    #[test]
    fn routing_spreads_distinct_names_across_the_pool() {
        let workers = 4;
        let mut counts = vec![0usize; workers];
        for i in 0..200 {
            counts[worker_for(&format!("test_mod_{i}"), workers)] += 1;
        }
        let min = *counts.iter().min().unwrap();
        let max = *counts.iter().max().unwrap();
        assert!(min > 0, "a worker got nothing: {counts:?}");
        assert!(max < min * 3, "badly unbalanced: {counts:?}");
    }

    /// Build a tree of `(name, bytes-of-body)` and return the per-worker file lists the
    /// plan produced, as stems, so a routing assertion reads as the shape it is about.
    fn routed(files: &[(&str, usize)], workers: usize) -> Vec<Vec<String>> {
        let bodies: Vec<(String, String)> = files
            .iter()
            .map(|(name, bulk)| {
                // A real body, padded with a comment so the *file size* varies without the
                // test count doing so — which is exactly the signal `route` weighs.
                (
                    (*name).to_string(),
                    format!("{}\n# {}\n", module("x"), "p".repeat(*bulk)),
                )
            })
            .collect();
        let spec: Vec<(&str, &str)> = bodies
            .iter()
            .map(|(name, body)| (name.as_str(), body.as_str()))
            .collect();
        let tmp = tree(&spec);
        let dispatch = plan_with_options(
            tmp.path(),
            &[],
            workers,
            &CollectOptions {
                codeblocks: Some(true),
                tier: TierMode::DynamicOnly,
                cache: CacheMode::Off,
                ..CollectOptions::default()
            },
        )
        .unwrap();
        dispatch
            .assignments
            .iter()
            .map(|files| {
                files
                    .iter()
                    .map(|(_, path)| path.file_stem().unwrap().to_string_lossy().into_owned())
                    .collect()
            })
            .collect()
    }

    /// **A recorded duration outweighs the byte heuristic.** Four files of one size: by size
    /// alone two workers get two each; with the previous run's record saying `test_a` took
    /// ten seconds and the rest a tenth, `test_a` gets a worker to itself. Under
    /// `-p no:cacheprovider` the record is not read, and a corrupt one is no record.
    #[test]
    fn routing_follows_the_recorded_durations() {
        let body = module("x");
        let files = [
            ("test_a.py", body.as_str()),
            ("test_b.py", body.as_str()),
            ("test_c.py", body.as_str()),
            ("test_d.py", body.as_str()),
        ];
        let plan = |tmp: &TempDir, hook_context: Option<serde_json::Value>| {
            let dispatch = plan_with_options(
                tmp.path(),
                &[],
                2,
                &CollectOptions {
                    tier: TierMode::DynamicOnly,
                    cache: CacheMode::Off,
                    hook_context,
                    ..CollectOptions::default()
                },
            )
            .unwrap();
            let mut stems: Vec<Vec<String>> = dispatch
                .assignments
                .iter()
                .map(|files| {
                    files
                        .iter()
                        .map(|(_, path)| path.file_stem().unwrap().to_string_lossy().into_owned())
                        .collect()
                })
                .collect();
            stems.sort();
            stems
        };
        let by_size = |stems: &[Vec<String>]| stems.iter().all(|files| files.len() == 2);
        let tmp = tree(&files);
        assert!(by_size(&plan(&tmp, None)));

        let cache = tmp.path().join(crate::engine::cache::CACHE_DIR);
        crate::engine::cache::record_durations(
            &cache,
            [
                ("test_a.py::test_x".to_string(), 10.0),
                ("test_b.py::test_x".to_string(), 0.1),
                ("test_c.py::test_x".to_string(), 0.1),
                ("test_d.py::test_x".to_string(), 0.1),
            ],
            true,
        );
        assert_eq!(
            plan(&tmp, None),
            vec![
                vec!["test_a".to_string()],
                vec![
                    "test_b".to_string(),
                    "test_c".to_string(),
                    "test_d".to_string()
                ],
            ]
        );
        let no_cache = serde_json::json!({"blocked_plugins": ["cacheprovider"]});
        assert!(by_size(&plan(&tmp, Some(no_cache))));

        std::fs::write(
            cache.join("v").join("rustest").join("durations"),
            "{not json",
        )
        .unwrap();
        assert!(by_size(&plan(&tmp, None)));
    }

    /// **Within-file splitting.** A file whose recorded cost alone exceeds the pool's share is
    /// collected by several workers, one slice each, at most one per worker; the plan is the
    /// same every time for the same record. No record, or a name another file shares, keeps
    /// every file whole.
    #[test]
    fn a_costly_recorded_file_is_split_across_distinct_workers() {
        let body = module("x");
        let files = [
            ("test_big.py", body.as_str()),
            ("test_b.py", body.as_str()),
            ("test_c.py", body.as_str()),
            ("sub/test_c.py", body.as_str()),
        ];
        let tmp = tree(&files);
        let plan = |workers: usize| {
            let mut dispatch = plan_with_options(
                tmp.path(),
                &[],
                workers,
                &CollectOptions {
                    tier: TierMode::DynamicOnly,
                    cache: CacheMode::Off,
                    ..CollectOptions::default()
                },
            )
            .unwrap();
            dispatch.split_costly_files(workers);
            let relative = dispatch.relative_targets();
            dispatch
                .split_targets()
                .into_iter()
                .map(|(target, workers)| (relative[target].clone(), workers))
                .collect::<Vec<_>>()
        };
        assert!(plan(4).is_empty(), "no record, files of one size: no split");

        let cache = tmp.path().join(crate::engine::cache::CACHE_DIR);
        let mut ran: Vec<(String, f64)> = (0..10)
            .map(|index| (format!("test_big.py::test_{index}"), 1.0))
            .collect();
        for file in ["test_b.py", "test_c.py", "sub/test_c.py"] {
            ran.push((format!("{file}::test_x"), 5.0));
        }
        crate::engine::cache::record_own_durations(&cache, ran, true);

        let split = plan(4);
        assert_eq!(split.len(), 1, "{split:?}");
        let (file, workers) = &split[0];
        assert_eq!(file, "test_big.py");
        assert!(workers.len() >= 2 && workers.windows(2).all(|pair| pair[0] < pair[1]));
        assert_eq!(plan(4), split, "deterministic for one record");
        assert!(plan(1).is_empty(), "a pool of one splits nothing");
    }

    /// **A first run.** With no record at all, a file that is more than one worker's share of
    /// the suite by size is split; once any record exists, only the record decides.
    #[test]
    fn a_first_run_splits_a_file_that_outweighs_a_workers_share_by_size() {
        let small = module("x");
        let big = format!(
            "{small}
# {}
",
            "x".repeat(64 * 1024)
        );
        let files = [
            ("test_big.py", big.as_str()),
            ("test_b.py", small.as_str()),
            ("test_c.py", small.as_str()),
        ];
        let tmp = tree(&files);
        let plan = |workers: usize| {
            let mut dispatch = plan_with_options(
                tmp.path(),
                &[],
                workers,
                &CollectOptions {
                    tier: TierMode::DynamicOnly,
                    cache: CacheMode::Off,
                    ..CollectOptions::default()
                },
            )
            .unwrap();
            dispatch.split_costly_files(workers);
            let relative = dispatch.relative_targets();
            dispatch
                .split_targets()
                .into_iter()
                .map(|(target, workers)| (relative[target].clone(), workers.len()))
                .collect::<Vec<_>>()
        };
        assert_eq!(plan(4), [("test_big.py".to_string(), 4)]);
        assert!(plan(1).is_empty(), "a pool of one splits nothing");

        let cache = tmp.path().join(crate::engine::cache::CACHE_DIR);
        let ran = vec![("test_b.py::test_x".to_string(), 0.001)];
        crate::engine::cache::record_own_durations(&cache, ran, true);
        assert!(plan(4).is_empty(), "a record exists: it decides, not size");
    }

    /// Slices are contiguous and about equal by cost; a cut inside a class moves to the
    /// class's edge when that stays within a quarter slice of even, and stays put otherwise.
    #[test]
    fn slices_are_contiguous_by_cost_and_prefer_class_edges() {
        let flat: Vec<Option<&str>> = vec![None; 4];
        assert_eq!(cut_slices(&[1, 1, 1, 1], &flat, 2), vec![0, 0, 1, 1]);
        assert_eq!(cut_slices(&[3, 1, 1, 1], &flat, 2), vec![0, 1, 1, 1]);
        assert_eq!(cut_slices(&[1, 1, 1, 1], &flat, 4), vec![0, 1, 2, 3]);

        let classes = [
            Some("A"),
            Some("A"),
            Some("A"),
            Some("A"),
            Some("A"),
            Some("B"),
            Some("B"),
            Some("B"),
        ];
        assert_eq!(
            cut_slices(&[1; 8], &classes, 2),
            vec![0, 0, 0, 0, 0, 1, 1, 1],
            "the cut at 4 moves to A's end"
        );
        let one_class = [Some("A"); 8];
        assert_eq!(
            cut_slices(&[1; 8], &one_class, 2),
            vec![0, 0, 0, 0, 1, 1, 1, 1],
            "no edge near enough: cut inside the class"
        );
        assert_eq!(
            cut_slices(&[1], &[None], 3),
            vec![0],
            "fewer tests than slices"
        );
    }

    /// A complete run replaces its files' entries (a deleted test leaves the record); a
    /// partial one only overwrites what it ran. Sub-millisecond tests keep their weight.
    #[test]
    fn the_duration_record_is_bounded_and_keeps_microseconds() {
        let tmp = TempDir::new().unwrap();
        let record = |ran: &[(&str, f64)], complete: bool| {
            crate::engine::cache::record_durations(
                tmp.path(),
                ran.iter().map(|(id, s)| ((*id).to_string(), *s)),
                complete,
            );
            crate::engine::cache::read_durations(tmp.path())
        };
        record(&[("a.py::gone", 1.0), ("a.py::kept", 0.0004)], true);
        let after = record(&[("a.py::kept", 0.0004), ("b.py::t", 1.0)], true);
        assert_eq!(after.keys().collect::<Vec<_>>(), ["a.py::kept", "b.py::t"]);
        assert_eq!(after["a.py::kept"], 400);
        let partial = record(&[("c.py::t", 2.0)], false);
        assert_eq!(partial.len(), 3);
    }

    /// **No worker gets nothing while another gets two.**  This is the shape the stem hash
    /// could not produce: `fnv1a(stem) % 16` is not a permutation, so at Pynite's `-n 16`
    /// two of sixteen workers were handed no files at all and still paid a full interpreter
    /// startup, while the top three held 67% of the pool's CPU.  Eight equal files into
    /// eight bins must be one apiece.
    #[test]
    fn routing_leaves_no_worker_empty_while_another_holds_two() {
        let files: Vec<(String, usize)> = (0..8)
            .map(|index| (format!("test_m{index}.py"), 100))
            .collect();
        let spec: Vec<(&str, usize)> = files
            .iter()
            .map(|(name, bulk)| (name.as_str(), *bulk))
            .collect();

        let plan = routed(&spec, 8);

        let sizes: Vec<usize> = plan.iter().map(Vec::len).collect();
        assert_eq!(sizes, vec![1; 8], "equal files must fill the pool evenly");
    }

    /// The pathological file gets a worker to itself.
    ///
    /// jsonschema is the worked example: 93.8% of its tests live in one module, and under
    /// the hash that module shared a worker with whatever else collided with it.  A
    /// bin-pack puts the heavy item down first and everything else goes elsewhere.
    #[test]
    fn routing_gives_the_heaviest_file_a_worker_of_its_own() {
        let plan = routed(
            &[
                ("test_huge.py", 200_000),
                ("test_a.py", 10),
                ("test_b.py", 10),
                ("test_c.py", 10),
            ],
            2,
        );

        let heavy = plan
            .iter()
            .find(|files| files.iter().any(|stem| stem == "test_huge"))
            .expect("the big file is routed somewhere");
        assert_eq!(
            heavy,
            &vec!["test_huge".to_string()],
            "the mega-file must not share a worker: {plan:?}"
        );
    }

    /// Same import name, same worker — through the **plan**, not through [`worker_for`] alone,
    /// because the bin-pack is what has to honour it now and it is the property pytest's
    /// `import file mismatch` reproduction rests on.  The two files differ wildly in size
    /// so a router weighing them independently would certainly split them.
    #[test]
    fn routing_keeps_a_same_stem_pair_together_however_they_are_weighed() {
        let plan = routed(
            &[
                ("alpha/test_dup.py", 60_000),
                ("beta/test_dup.py", 10),
                ("test_other.py", 10),
            ],
            3,
        );

        let together = plan
            .iter()
            .any(|files| files.iter().filter(|stem| *stem == "test_dup").count() == 2);
        assert!(
            together,
            "a same-stem pair was split across workers: {plan:?}"
        );
    }

    /// Same stem in **different packages**: the files import as `pkg_a.test_dup`,
    /// `pkg_b.test_dup` and `pkg_c.test_dup`, clash nowhere, and take a worker each (issue
    /// #179: one worker ran all three while the rest of the pool sat idle).
    #[test]
    fn routing_spreads_same_stem_files_that_are_in_packages() {
        let plan = routed(
            &[
                ("pkg_a/__init__.py", 0),
                ("pkg_a/test_dup.py", 10),
                ("pkg_b/__init__.py", 0),
                ("pkg_b/test_dup.py", 10),
                ("pkg_c/__init__.py", 0),
                ("pkg_c/test_dup.py", 10),
            ],
            3,
        );
        assert_eq!(plan, vec![vec!["test_dup".to_string()]; 3]);
    }

    /// ...and such a file can be split, where a file that shares its import name cannot.
    #[test]
    fn a_costly_file_in_a_package_splits_though_another_package_has_its_stem() {
        let body = module("x");
        let tmp = tree(&[
            ("pkg_a/__init__.py", ""),
            ("pkg_a/test_dup.py", body.as_str()),
            ("pkg_b/__init__.py", ""),
            ("pkg_b/test_dup.py", body.as_str()),
        ]);
        let mut ran: Vec<(String, f64)> = (0..10)
            .map(|index| (format!("pkg_a/test_dup.py::test_{index}"), 1.0))
            .collect();
        ran.push(("pkg_b/test_dup.py::test_x".to_string(), 5.0));
        let cache = tmp.path().join(crate::engine::cache::CACHE_DIR);
        crate::engine::cache::record_own_durations(&cache, ran, true);

        let mut dispatch = plan_with_options(
            tmp.path(),
            &[],
            4,
            &CollectOptions {
                tier: TierMode::DynamicOnly,
                cache: CacheMode::Off,
                ..CollectOptions::default()
            },
        )
        .unwrap();
        dispatch.split_costly_files(4);
        let relative = dispatch.relative_targets();
        let split: Vec<&str> = dispatch
            .split_targets()
            .into_keys()
            .map(|target| relative[target].as_str())
            .collect();
        assert_eq!(split, ["pkg_a/test_dup.py"]);
    }

    /// Each worker's files stay in **walk order**, however the packing reordered them.
    ///
    /// Import order is not cosmetic: it decides what is in `sys.modules` when the next
    /// module runs, and a real corpus target turns on exactly that (jsonschema's
    /// `test_import_cli` passes only if an earlier file in the same process imported
    /// `jsonschema.cli`).  Under the stem hash a worker's files were always a subsequence of
    /// the walk — the closest a pool can get to pytest's single-process order — and bin
    /// packing must not quietly trade that away for a scheduling convenience.
    ///
    /// The sizes here are chosen so the pack order and the walk order **disagree**: the
    /// heaviest file sorts last in the walk, so a router that appended in packing order
    /// would put it first.
    #[test]
    fn routing_keeps_each_workers_files_in_walk_order() {
        let plan = routed(
            &[
                ("test_a.py", 10),
                ("test_b.py", 20_000),
                ("test_c.py", 30),
                ("test_d.py", 40_000),
            ],
            1,
        );

        assert_eq!(
            plan[0],
            vec!["test_a", "test_b", "test_c", "test_d"],
            "one worker must import its files in the order the walk found them"
        );
    }

    /// The same tree plans identically every time.  Bin packing walks a hash map, and a
    /// router that inherited that iteration order would produce a different plan per run —
    /// which would make a `-n 4` reproduction of a routing bug not a reproduction.
    #[test]
    fn routing_is_deterministic() {
        let spec = [
            ("test_a.py", 5_000),
            ("test_b.py", 5_000),
            ("test_c.py", 1_000),
            ("test_d.py", 1_000),
            ("test_e.py", 40_000),
        ];

        let first = routed(&spec, 3);
        for _ in 0..4 {
            assert_eq!(routed(&spec, 3), first, "the plan is not stable");
        }
    }

    // --- the init line ----------------------------------------------------

    /// `init` carries **both** directories, and they are not interchangeable: `rootdir` is
    /// wherever the config file was found by walking *up*, `invocation_dir` is where the run
    /// started.  Nothing else in this suite would notice a producer that sent `rootdir`
    /// twice — the worker ignores `invocation_dir` for now — so this asserts on the raw line
    /// a stand-in worker received, from a layout where the two genuinely differ.
    ///
    /// The invocation directory is handed over with a `.` segment on purpose: it must reach
    /// the worker normalised, exactly as `discover` normalises it before resolving config.
    #[test]
    fn init_carries_a_normalised_invocation_dir_distinct_from_the_rootdir() {
        let tmp = tree(&[("sub/test_a.py", &module("a"))]);
        let logs = TempDir::new().unwrap();
        let log = logs.path().join("init.json");
        let sub = tmp.path().join("sub");

        let manifest =
            collect_default(&sub.join("."), &[], &init_recording_worker(&log), 1).unwrap();
        assert!(manifest.tests.is_empty(), "the stand-in collects nothing");

        let line = fs::read_to_string(&log).unwrap();
        let init: WorkerRequest = serde_json::from_str(line.trim()).unwrap();
        let WorkerRequest::Init {
            rootdir,
            invocation_dir,
            ..
        } = init
        else {
            panic!("expected an init request, got: {line}");
        };

        assert_eq!(invocation_dir, to_posix(&sub));
        assert_eq!(rootdir, to_posix(tmp.path()));
        assert_ne!(
            rootdir, invocation_dir,
            "the fixture must keep the two apart, or this test proves nothing"
        );
    }

    /// `--cov` reaches the worker on `init`, and a run without it carries **no key at all**.
    ///
    /// Both halves are asserted against the raw line a stand-in worker received, because the
    /// absence is what the worker keys "register a `sys.monitoring` tool" on: a producer that
    /// always sent `"coverage":null` would still decode (the documented `Option` tolerance) and
    /// would still be off-contract, and nothing else in this suite would notice.
    #[test]
    fn init_carries_the_coverage_instruction_only_when_coverage_was_asked_for() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let logs = TempDir::new().unwrap();

        let plain = logs.path().join("plain.json");
        let _ = collect_default(tmp.path(), &[], &init_recording_worker(&plain), 1).unwrap();
        let line = fs::read_to_string(&plain).unwrap();
        assert!(
            !line.contains(r#""coverage":"#),
            "a run without --cov must not carry the key: {line}"
        );

        let measured = logs.path().join("measured.json");
        let wire = CoverageWire {
            sources: vec![to_posix(&tmp.path().join("src"))],
            data_dir: to_posix(logs.path()),
        };
        let _ = collect_with_launcher(
            tmp.path(),
            &[],
            &init_recording_worker(&measured),
            1,
            &CollectOptions {
                codeblocks: Some(true),
                tier: TierMode::DynamicOnly,
                cache: CacheMode::Off,
                coverage: Some(wire.clone()),
                ..CollectOptions::default()
            },
        )
        .unwrap();

        let line = fs::read_to_string(&measured).unwrap();
        let init: WorkerRequest = serde_json::from_str(line.trim()).unwrap();
        let WorkerRequest::Init { coverage, .. } = init else {
            panic!("expected an init request, got: {line}");
        };
        assert_eq!(coverage, Some(wire));
    }

    // --- end to end, with the real worker ---------------------------------

    /// The manifest is in **walk order**, whatever order the workers answered in, and the
    /// rootdir is posix with the pinned schema version.
    #[test]
    fn manifest_entries_follow_walk_order_across_two_workers() {
        let tmp = tree(&[
            ("test_b.py", &module("b")),
            ("test_a.py", &module("a")),
            ("sub/test_c.py", &module("c")),
            ("zsub/test_d.py", &module("d")),
        ]);

        // Without this the fixture could quietly become a one-worker test the day the hash
        // changes, and would then assert nothing about ordering across workers at all.
        let (_, targets) = discover_default(tmp.path(), &[]).unwrap();
        let used: HashSet<usize> = import_names(&targets)
            .iter()
            .map(|name| worker_for(name, 2))
            .collect();
        assert!(
            used.len() >= 2,
            "the fixture must actually spread over both workers, got {used:?}"
        );

        let manifest = collect_default(tmp.path(), &[], &real_worker(), 2).unwrap();

        assert_eq!(
            ids(&manifest),
            vec![
                "sub/test_c.py::test_c",
                "test_a.py::test_a",
                "test_b.py::test_b",
                "zsub/test_d.py::test_d",
            ]
        );
        assert_eq!(
            manifest.schema_version,
            crate::engine::manifest::MANIFEST_SCHEMA_VERSION
        );
        assert!(!manifest.rootdir.contains('\\'), "{}", manifest.rootdir);
        assert!(manifest.errors.is_empty(), "{:?}", manifest.errors);
    }

    /// The reason routing is by import name: two `test_dup.py` in different non-package
    /// directories land on the **same** worker, so the second import hits Python's module
    /// cache and produces pytest's own "import file mismatch" collection error.  With
    /// round-robin they would land on different processes and both collect cleanly —
    /// silently disagreeing with pytest.
    #[test]
    fn same_stem_files_reproduce_pytests_import_file_mismatch() {
        let tmp = tree(&[
            ("alpha/test_dup.py", &module("alpha")),
            ("beta/test_dup.py", &module("beta")),
        ]);

        let manifest = collect_default(tmp.path(), &[], &real_worker(), 2).unwrap();

        assert_eq!(ids(&manifest), vec!["alpha/test_dup.py::test_alpha"]);
        assert_eq!(manifest.errors.len(), 1, "{:?}", manifest.errors);
        assert_eq!(manifest.errors[0].path, "beta/test_dup.py");
        assert!(
            manifest.errors[0].message.contains("import file mismatch"),
            "unexpected message: {}",
            manifest.errors[0].message
        );
    }

    /// ...and so do two files with one **dotted** name under different roots: `pkg.test_dup`
    /// twice. This is where [`import_names`] and the worker's own naming must agree, on a real
    /// tree: grouped here, the second import is the mismatch; apart, both would collect.
    #[test]
    fn same_dotted_name_under_two_roots_keeps_pytests_import_file_mismatch() {
        let tmp = tree(&[
            ("alpha/pkg/__init__.py", ""),
            ("alpha/pkg/test_dup.py", &module("alpha")),
            ("beta/pkg/__init__.py", ""),
            ("beta/pkg/test_dup.py", &module("beta")),
        ]);

        let manifest = collect_default(tmp.path(), &[], &real_worker(), 2).unwrap();

        assert_eq!(ids(&manifest), vec!["alpha/pkg/test_dup.py::test_alpha"]);
        assert_eq!(manifest.errors.len(), 1, "{:?}", manifest.errors);
        assert_eq!(manifest.errors[0].path, "beta/pkg/test_dup.py");
        assert!(
            manifest.errors[0].message.contains("import file mismatch"),
            "unexpected message: {}",
            manifest.errors[0].message
        );
    }

    /// A file that cannot be imported is **data**, not a run-ending failure: it becomes a
    /// manifest error entry while its neighbours still collect.
    #[test]
    fn an_unimportable_file_becomes_an_error_entry() {
        let tmp = tree(&[
            ("test_broken.py", "def test_a(:\n"),
            ("test_ok.py", &module("ok")),
        ]);

        let manifest = collect_default(tmp.path(), &[], &real_worker(), 1).unwrap();

        assert_eq!(ids(&manifest), vec!["test_ok.py::test_ok"]);
        assert_eq!(manifest.errors.len(), 1, "{:?}", manifest.errors);
        assert_eq!(manifest.errors[0].path, "test_broken.py");
        assert!(
            manifest.errors[0].message.contains("SyntaxError"),
            "unexpected message: {}",
            manifest.errors[0].message
        );
    }

    /// The pool is clamped to the number of files: eight workers for two files must start
    /// exactly **two** interpreters, and between them they must be asked for both files.
    /// Spawning six idle Pythons is pure latency on a small suite, and the clamp is
    /// invisible from the manifest — only a worker that can count itself can pin it.
    #[test]
    fn the_pool_is_clamped_to_the_number_of_files() {
        let tmp = tree(&[("test_a.py", &module("a")), ("test_b.py", &module("b"))]);
        let logs = TempDir::new().unwrap();

        let manifest = collect_default(tmp.path(), &[], &counting_worker(logs.path()), 8).unwrap();
        assert!(
            manifest.tests.is_empty() && manifest.errors.is_empty(),
            "the counting worker reports no tests of its own"
        );

        let mut spawned = 0;
        let mut requested = Vec::new();
        for entry in fs::read_dir(logs.path()).unwrap().flatten() {
            spawned += 1;
            requested.extend(
                fs::read_to_string(entry.path())
                    .unwrap()
                    .lines()
                    .map(str::to_string),
            );
        }
        assert_eq!(spawned, 2, "one interpreter per file, no more");

        requested.sort();
        assert_eq!(requested.len(), 2, "{requested:?}");
        assert!(requested[0].ends_with("/test_a.py"), "{requested:?}");
        assert!(requested[1].ends_with("/test_b.py"), "{requested:?}");
    }

    /// The whole pool is **running** before any of it is handshaken.
    ///
    /// This is the shape [`spawn_pool`] exists in two phases for, and it is asserted
    /// without a clock: each stand-in worker registers itself on disk at startup and then
    /// refuses to answer `init` until it can see all four registrations.  Under a loop that
    /// spawned-and-handshaked one worker at a time, worker 0 would wait for three siblings
    /// that are not spawned until it answers — a deadlock, which the worker's own 30 s
    /// bailout turns into a handshake failure rather than a hung test binary.  Passing
    /// therefore means the four interpreters really were alive at the same time.
    #[test]
    fn the_whole_pool_boots_before_any_handshake() {
        let tmp = tree(&[
            ("test_a.py", &module("a")),
            ("test_b.py", &module("b")),
            ("test_c.py", &module("c")),
            ("test_d.py", &module("d")),
        ]);
        let logs = TempDir::new().unwrap();
        let script = format!(
            "import glob, json, os, sys, time\n\
             open('{dir}/live-%d' % os.getpid(), 'w').close()\n\
             deadline = time.monotonic() + 30.0\n\
             while len(glob.glob('{dir}/live-*')) < 4:\n\
             \x20   if time.monotonic() > deadline:\n\
             \x20       sys.exit('only %d of 4 workers were alive' % len(glob.glob('{dir}/live-*')))\n\
             \x20   time.sleep(0.01)\n\
             while True:\n\
             \x20   line = sys.stdin.readline()\n\
             \x20   if not line:\n\
             \x20       break\n\
             \x20   message = json.loads(line)\n\
             \x20   if message['op'] == 'init':\n\
             \x20       {READY}\n\
             \x20   elif message['op'] == 'collect_file':\n\
             \x20       sys.stdout.write(json.dumps({{'op': 'collected', 'path': message['path']}}) + chr(10))\n\
             \x20   else:\n\
             \x20       sys.stdout.write('{{\"op\":\"bye\"}}' + chr(10))\n\
             \x20       sys.stdout.flush()\n\
             \x20       break\n\
             \x20   sys.stdout.flush()\n",
            dir = to_posix(logs.path())
        );

        let manifest = collect_default(tmp.path(), &[], &scripted_worker(&script), 4)
            .expect("four workers must be alive at once");

        assert!(manifest.tests.is_empty() && manifest.errors.is_empty());
    }

    /// A process a *test* started dies when the worker that ran the test is reaped.
    ///
    /// The leak this pins is not hypothetical: the Phase 4b profile found four werkzeug
    /// `live_apps/run.py` reloaders still spinning eleven hours after the sweep that
    /// started them, and four more appeared during Task 2 itself.  `Child::kill` cannot
    /// see them — they are the worker's children, not the orchestrator's — so only the job
    /// object closes this.
    ///
    /// The grandchild appends a byte every 20 ms.  After collection returns (every worker
    /// dropped), the file stops growing iff it is dead; a live one would add ~50 bytes a
    /// second.  Both windows are 1 s, i.e. ~50x the heartbeat, so the assertion does not
    /// depend on scheduler luck — and the "it was really running" half is asserted too, so
    /// a grandchild that never started could not pass this by staying at zero.
    #[cfg(windows)]
    #[test]
    fn a_reaped_worker_takes_its_grandchildren_with_it() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let beat = TempDir::new().unwrap();
        let beat_path = to_posix(&beat.path().join("heartbeat"));
        let gc_path = beat.path().join("grandchild.py");
        fs::write(
            &gc_path,
            "import sys, time\n\
             beat = open(sys.argv[1], 'ab', buffering=0)\n\
             while True:\n\
             \x20   beat.write(b'.')\n\
             \x20   time.sleep(0.02)\n",
        )
        .unwrap();
        // `close_fds=False` is the *hostile* setting on purpose: the grandchild inherits
        // whatever it can, exactly as a real test's `subprocess.Popen` would.  The worker
        // refuses to answer `init` until the heartbeat is ticking, so "it was alive during
        // the run" is established by the run itself rather than by a sleep.
        let script = format!(
            "import json, os, subprocess, sys, time\n\
             child = subprocess.Popen([sys.executable, r'{gc}', r'{beat}'], close_fds=False)\n\
             deadline = time.monotonic() + 30.0\n\
             while not os.path.exists(r'{beat}') or os.path.getsize(r'{beat}') == 0:\n\
             \x20   if time.monotonic() > deadline:\n\
             \x20       sys.exit('the grandchild never started')\n\
             \x20   time.sleep(0.01)\n\
             while True:\n\
             \x20   line = sys.stdin.readline()\n\
             \x20   if not line:\n\
             \x20       break\n\
             \x20   message = json.loads(line)\n\
             \x20   if message['op'] == 'init':\n\
             \x20       {READY}\n\
             \x20   elif message['op'] == 'collect_file':\n\
             \x20       sys.stdout.write(json.dumps({{'op': 'collected', 'path': message['path']}}) + chr(10))\n\
             \x20   else:\n\
             \x20       sys.stdout.write('{{\"op\":\"bye\"}}' + chr(10))\n\
             \x20       sys.stdout.flush()\n\
             \x20       break\n\
             \x20   sys.stdout.flush()\n",
            gc = to_posix(&gc_path),
            beat = beat_path
        );

        let manifest = collect_default(tmp.path(), &[], &scripted_worker(&script), 1).unwrap();
        assert!(manifest.errors.is_empty(), "{:?}", manifest.errors);

        let size = || fs::metadata(beat.path().join("heartbeat")).map_or(0, |meta| meta.len());
        std::thread::sleep(std::time::Duration::from_millis(1000));
        let settled = size();
        assert!(
            settled > 0,
            "the grandchild never ran, so nothing was proved"
        );
        std::thread::sleep(std::time::Duration::from_millis(1000));
        assert_eq!(
            settled,
            size(),
            "the grandchild outlived the worker that spawned it"
        );
    }

    /// Nothing to collect means no process is spawned at all — asserted with a launcher
    /// that could not possibly start.
    #[test]
    fn an_empty_tree_spawns_no_worker() {
        let tmp = tree(&[("notes.txt", "nothing here")]);
        let impossible = WorkerLauncher::scripted("rustest-no-such-interpreter", Vec::new());

        let manifest = collect_default(tmp.path(), &[], &impossible, 4).unwrap();

        assert!(manifest.tests.is_empty());
        assert!(manifest.errors.is_empty());
    }

    /// A worker that cannot be started is loud, and names the program.
    #[test]
    fn a_worker_that_cannot_spawn_is_loud() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let impossible = WorkerLauncher::scripted("rustest-no-such-interpreter", Vec::new());

        let err = collect_default(tmp.path(), &[], &impossible, 1).unwrap_err();
        assert!(
            err.to_string().contains("rustest-no-such-interpreter"),
            "unexpected message: {err}"
        );
    }

    // --- protocol drift ---------------------------------------------------

    /// A worker declaring another protocol version fails the handshake; the message
    /// carries both versions so the skew is diagnosable.
    #[test]
    fn a_protocol_version_mismatch_is_fatal() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let script = "import sys\n\
             sys.stdin.readline()\n\
             sys.stdout.write('{\"op\":\"ready\",\"protocol_version\":999}\\n')\n\
             sys.stdout.flush()\n\
             sys.stdin.readline()\n";

        let err = collect_default(tmp.path(), &[], &scripted_worker(script), 1).unwrap_err();
        let message = err.to_string();
        assert!(message.contains("999"), "unexpected message: {message}");
        assert!(
            message.contains(&crate::engine::protocol::PROTOCOL_VERSION.to_string()),
            "unexpected message: {message}"
        );
    }

    /// A worker that dies mid-protocol names the file that was in flight.  Silence here
    /// would drop a whole file's tests from the manifest with nothing to show for it.
    #[test]
    fn a_dying_worker_names_the_file_in_flight() {
        let tmp = tree(&[("test_inflight.py", &module("inflight"))]);
        let script = format!(
            "import sys\n\
             sys.stdin.readline()\n\
             {READY}\n\
             sys.stdout.flush()\n\
             sys.stdin.readline()\n\
             sys.exit(3)\n"
        );

        let err = collect_default(tmp.path(), &[], &scripted_worker(&script), 1).unwrap_err();
        let message = err.to_string();
        assert!(
            message.contains("test_inflight.py"),
            "unexpected message: {message}"
        );
        // The exit status is the diagnosis (the real worker exits 2 only on drift), so it
        // has to survive into the message.
        assert!(
            message.contains(&exit_status_phrase(3)),
            "unexpected message: {message}"
        );
    }

    /// An undecodable line is fatal per worker and **surfaces the raw line** — the op name
    /// is the only clue to what a skewed peer was trying to say.
    #[test]
    fn an_undecodable_line_surfaces_itself() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let script = format!(
            "import sys\n\
             sys.stdin.readline()\n\
             {READY}\n\
             sys.stdout.flush()\n\
             sys.stdin.readline()\n\
             sys.stdout.write('{{\"op\":\"progress\",\"done\":3}}\\n')\n\
             sys.stdout.flush()\n\
             sys.stdin.readline()\n"
        );

        let err = collect_default(tmp.path(), &[], &scripted_worker(&script), 1).unwrap_err();
        let message = err.to_string();
        assert!(
            message.contains(r#"{"op":"progress","done":3}"#),
            "the raw line must survive into the error: {message}"
        );
    }

    /// The one malformed shape serde cannot reject (`protocol.rs` documents the tolerance):
    /// a `collected` carrying both `tests` and `error`.  The orchestrator must treat it
    /// exactly like a decode error.
    #[test]
    fn a_hybrid_collected_is_protocol_fatal() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let script = format!(
            "import sys, json\n\
             sys.stdin.readline()\n\
             {READY}\n\
             sys.stdout.flush()\n\
             path = json.loads(sys.stdin.readline())['path']\n\
             sys.stdout.write(json.dumps({{'op': 'collected', 'path': path,\n\
             'tests': [{{'id': 'test_a.py::test_a', 'path': 'test_a.py', 'qualname': 'test_a'}}],\n\
             'error': {{'path': 'test_a.py', 'message': 'boom'}}}}) + '\\n')\n\
             sys.stdout.flush()\n\
             sys.stdin.readline()\n"
        );

        let err = collect_default(tmp.path(), &[], &scripted_worker(&script), 1).unwrap_err();
        let message = err.to_string();
        assert!(
            message.contains("tests") && message.contains("error"),
            "unexpected message: {message}"
        );
        assert!(
            message.contains("test_a.py"),
            "the file must be named: {message}"
        );
    }

    /// A response for a file other than the one requested means the stream has slipped;
    /// accepting it would attribute one file's tests to another.
    #[test]
    fn a_mismatched_response_path_is_protocol_fatal() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let script = format!(
            "import sys\n\
             sys.stdin.readline()\n\
             {READY}\n\
             sys.stdout.flush()\n\
             sys.stdin.readline()\n\
             sys.stdout.write('{{\"op\":\"collected\",\"path\":\"/elsewhere/test_z.py\"}}\\n')\n\
             sys.stdout.flush()\n\
             sys.stdin.readline()\n"
        );

        let err = collect_default(tmp.path(), &[], &scripted_worker(&script), 1).unwrap_err();
        let message = err.to_string();
        assert!(
            message.contains("test_z.py"),
            "unexpected message: {message}"
        );
    }

    /// A worker that answers every file but then refuses to shut down cleanly is still a
    /// failure: a non-zero exit means the process did not finish the protocol.
    #[test]
    fn unrun_hooks_note_is_sorted_pluralised_and_absent_when_empty() {
        let mut hooks = BTreeSet::new();
        assert_eq!(unrun_hooks_note(&hooks), None);
        // A conftest the worker could not import is a collection error, not a hook to name.
        hooks.insert(format!(
            "{IMPORT_FAILURE_PREFIX}conftest.py: ImportError: x"
        ));
        assert_eq!(unrun_hooks_note(&hooks), None);
        hooks.insert("tests/conftest.py::pytest_addoption".to_string());
        assert_eq!(
            unrun_hooks_note(&hooks).unwrap(),
            "NOTE: 1 pytest hook in conftest files is not run (rustest has no plugin system): tests/conftest.py::pytest_addoption"
        );
        hooks.insert("conftest.py::pytest_configure".to_string());
        assert_eq!(
            unrun_hooks_note(&hooks).unwrap(),
            "NOTE: 2 pytest hooks in conftest files are not run (rustest has no plugin system): conftest.py::pytest_configure, tests/conftest.py::pytest_addoption"
        );
        // What the hook runtime refused is a reason of its own, never listed as a hook.
        hooks.insert(format!("{HOOK_RUNTIME_PREFIX}conftest.py::pytest_configure is a hook wrapper, which rustest's hook runtime does not support"));
        assert_eq!(
            unrun_hooks_note(&hooks).unwrap().lines().collect::<Vec<_>>(),
            [
                "NOTE: 2 pytest hooks in conftest files are not run (rustest has no plugin system): conftest.py::pytest_configure, tests/conftest.py::pytest_addoption",
                "NOTE: rustest's hook runtime: conftest.py::pytest_configure is a hook wrapper, which rustest's hook runtime does not support; no conftest hook ran after it, and unregistered marks are not checked",
            ]
        );
        // A stage the barrier dropped is a whole reason too, and says what it cost.
        let dropped = BTreeSet::from([MODIFY_ITEMS_DISAGREE.to_string()]);
        assert_eq!(
            unrun_hooks_note(&dropped).unwrap(),
            format!("NOTE: {MODIFY_ITEMS_DISAGREE}; its effects were not applied")
        );
        // A warning filter that does not parse is no collection error, so it is named.
        let mut filters = BTreeSet::new();
        filters.insert(format!(
            "{WARNING_FILTER_PREFIX}'bogus': ValueError: invalid action: 'bogus'"
        ));
        assert_eq!(
            unrun_hooks_note(&filters).unwrap(),
            "NOTE: rustest could not import the warning filter 'bogus': ValueError: invalid action: 'bogus'; it was ignored"
        );
    }

    #[test]
    fn a_worker_failing_shutdown_is_loud() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let script = format!(
            "import sys, json\n\
             sys.stdin.readline()\n\
             {READY}\n\
             sys.stdout.flush()\n\
             path = json.loads(sys.stdin.readline())['path']\n\
             sys.stdout.write(json.dumps({{'op': 'collected', 'path': path}}) + '\\n')\n\
             sys.stdout.flush()\n\
             sys.stdin.readline()\n\
             sys.stderr.write('worker refused to say bye\\n')\n\
             sys.exit(7)\n"
        );

        let err = collect_default(tmp.path(), &[], &scripted_worker(&script), 1).unwrap_err();
        let message = err.to_string();
        // The status is genuinely absent on this path — the worker vanished before `bye`,
        // so nothing was waited for — which makes its stderr the only diagnosis there is.
        assert!(
            message.contains("refused to say bye"),
            "the worker's own stderr should reach the operator: {message}"
        );
    }

    /// ...and a worker that says `bye` politely and *then* exits non-zero has still
    /// failed.  The real worker exits 2 exactly when it hit protocol drift
    /// (`_worker.py::main`), so swallowing the status would turn a bug into a quietly
    /// short manifest.
    #[test]
    fn a_nonzero_exit_after_bye_is_still_a_failure() {
        let tmp = tree(&[("test_a.py", &module("a"))]);
        let script = format!(
            "import sys, json\n\
             sys.stdin.readline()\n\
             {READY}\n\
             sys.stdout.flush()\n\
             path = json.loads(sys.stdin.readline())['path']\n\
             sys.stdout.write(json.dumps({{'op': 'collected', 'path': path}}) + '\\n')\n\
             sys.stdout.flush()\n\
             sys.stdin.readline()\n\
             sys.stdout.write('{{\"op\":\"bye\"}}\\n')\n\
             sys.stdout.flush()\n\
             sys.exit(9)\n"
        );

        let err = collect_default(tmp.path(), &[], &scripted_worker(&script), 1).unwrap_err();
        let message = err.to_string();
        assert!(
            message.contains(&exit_status_phrase(9)),
            "unexpected message: {message}"
        );
    }

    // ----------------------------------------------------------------------
    // The two-tier differential (Rust half)
    // ----------------------------------------------------------------------
    //
    // Tier D is the oracle, so the question these tests ask is always the same: **does
    // enabling Tier S change the manifest?**  Every one of them collects the identical tree
    // twice — once at `TierMode::Auto`, once at `TierMode::DynamicOnly` — and diffs the two.
    // The third leg (pytest itself) is the conformance harness's `--collect` gate and
    // `python/tests/test_static_tier.py`, which cannot run from here because it needs
    // pytest in a subprocess.
    //
    // Tier attribution is asserted alongside, because a differential on its own is satisfied
    // by a Tier S that refuses everything: the two manifests would agree and prove nothing.

    /// Collect `tmp` twice and assert the two manifests are identical **apart from `tier`**,
    /// returning the hybrid one so callers can assert attribution on it.
    fn differential(tmp: &tempfile::TempDir, workers: usize) -> CollectionManifest {
        let hybrid = collect(
            tmp.path(),
            &[],
            &crate::engine::test_python(),
            workers,
            &CollectOptions::default(),
        )
        .expect("hybrid collection succeeds");
        let oracle = collect(
            tmp.path(),
            &[],
            &crate::engine::test_python(),
            workers,
            &CollectOptions {
                tier: TierMode::DynamicOnly,
                ..CollectOptions::default()
            },
        )
        .expect("Tier D collection succeeds");

        let stripped = CollectionManifest {
            tests: hybrid
                .tests
                .iter()
                .cloned()
                .map(|mut test| {
                    test.tier = crate::engine::manifest::Tier::Dynamic;
                    test
                })
                .collect(),
            ..hybrid.clone()
        };
        assert_eq!(
            stripped, oracle,
            "Tier S changed the manifest; the hybrid was {hybrid:?}"
        );
        hybrid
    }

    /// Which tier answered each id.
    fn tiers(manifest: &CollectionManifest) -> Vec<(String, crate::engine::manifest::Tier)> {
        manifest
            .tests
            .iter()
            .map(|test| (test.id.clone(), test.tier))
            .collect()
    }

    /// The headline case: a mixed tree where every dynamism rule fires on a different file.
    ///
    /// The static half is not a formality — if it were empty the differential would pass
    /// vacuously — so the attribution assertion below names the tier of *every* id.
    #[test]
    fn the_hybrid_manifest_equals_the_tier_d_manifest_on_a_mixed_tree() {
        let tmp = tree(&[
            // static
            ("test_plain.py", "def test_one():\n    pass\n"),
            (
                "test_params.py",
                "import pytest\n\n\n@pytest.mark.parametrize(\"v\", [1, 2])\ndef test_p(v):\n    pass\n",
            ),
            (
                "test_klass.py",
                "class TestBox:\n    def test_m(self):\n        pass\n",
            ),
            // dynamic: a foreign import
            (
                "test_imports.py",
                "import itertools\n\ncounter = itertools.count()\n\n\ndef test_i():\n    pass\n",
            ),
            // dynamic: a parametrized fixture
            (
                "test_fixture_params.py",
                "import pytest\n\n\n@pytest.fixture(params=[1, 2])\ndef n(request):\n    return request.param\n\n\ndef test_f(n):\n    pass\n",
            ),
            // dynamic: unittest
            (
                "test_unit.py",
                "import unittest\n\n\nclass TestLegacy(unittest.TestCase):\n    def test_u(self):\n        pass\n",
            ),
            // dynamic: a non-literal mark argument
            (
                "test_skipif.py",
                "import pytest\n\n\n@pytest.mark.skipif(1 + 1 == 2, reason=\"x\")\ndef test_s():\n    pass\n",
            ),
        ]);

        let manifest = differential(&tmp, 2);

        use crate::engine::manifest::Tier::{Dynamic, Static};
        assert_eq!(
            tiers(&manifest),
            vec![
                ("test_fixture_params.py::test_f[1]".to_string(), Dynamic),
                ("test_fixture_params.py::test_f[2]".to_string(), Dynamic),
                ("test_imports.py::test_i".to_string(), Dynamic),
                ("test_klass.py::TestBox::test_m".to_string(), Static),
                ("test_params.py::test_p[1]".to_string(), Static),
                ("test_params.py::test_p[2]".to_string(), Static),
                ("test_plain.py::test_one".to_string(), Static),
                ("test_skipif.py::test_s".to_string(), Dynamic),
                ("test_unit.py::TestLegacy::test_u".to_string(), Dynamic),
            ]
        );
    }

    /// A tree Tier S answers **entirely** spawns no interpreter at all, and still produces the
    /// manifest Tier D would.
    #[test]
    fn a_fully_static_tree_is_collected_without_a_worker() {
        let tmp = tree(&[
            ("test_a.py", "def test_one():\n    pass\n"),
            ("sub/test_b.py", "def test_two():\n    pass\n"),
        ]);

        // A launcher that cannot possibly start: if any worker were spawned this would be a
        // `Spawn` error rather than a manifest.
        let manifest = collect_with_launcher(
            tmp.path(),
            &[],
            &WorkerLauncher::scripted("definitely-not-an-interpreter", Vec::new()),
            2,
            &CollectOptions::default(),
        )
        .expect("a fully-static tree needs no worker");

        assert_eq!(
            manifest
                .tests
                .iter()
                .map(|test| test.id.as_str())
                .collect::<Vec<_>>(),
            ["sub/test_b.py::test_two", "test_a.py::test_one"]
        );
        differential(&tmp, 2);
    }

    // --- the manifest cache and pre-spawn selection ------------------------

    fn unspawnable() -> WorkerLauncher {
        WorkerLauncher::scripted("definitely-not-an-interpreter", Vec::new())
    }

    /// The warm `--collect-only` claim, both halves at once: the second collection of a fully
    /// static tree **starts no process** (the launcher cannot start one) and **parses nothing**
    /// (`misses == 0`, counted where a file reaches the parser).
    #[test]
    fn a_warm_collect_of_a_static_tree_spawns_nothing_and_parses_nothing() {
        let tmp = tree(&[
            ("test_a.py", "def test_one():\n    pass\n"),
            ("sub/test_b.py", "def test_two():\n    pass\n"),
        ]);
        let options = CollectOptions::default();

        let cold = collect_with_launcher(tmp.path(), &[], &unspawnable(), 2, &options)
            .expect("a fully-static tree needs no worker");
        let warm = collect_with_launcher(tmp.path(), &[], &unspawnable(), 2, &options)
            .expect("...and neither does the warm one");
        assert_eq!(cold, warm);
        assert_eq!(
            ids(&warm),
            ["sub/test_b.py::test_two", "test_a.py::test_one"]
        );

        // The parse count, through the same entry point a user calls.
        let dispatch = plan_with_options(tmp.path(), &[], 2, &options).unwrap();
        let stats = dispatch.cache.as_ref().expect("the cache is on").stats();
        assert_eq!(stats.misses(), 0, "the warm collection parsed a file");
        assert_eq!(stats.hits(), 2);
    }

    /// The store is written where the gitignore already covers, under the rootdir the run
    /// resolved -- not under the invocation directory, which may be a subdirectory of it.
    #[test]
    fn the_store_lands_under_the_rootdirs_cache_directory() {
        let tmp = tree(&[("sub/test_a.py", "def test_one():\n    pass\n")]);
        let sub = tmp.path().join("sub");
        let _ = collect_with_launcher(&sub, &[], &unspawnable(), 1, &CollectOptions::default())
            .unwrap();

        assert!(tmp.path().join(".rustest_cache/manifest").is_dir());
        assert!(!sub.join(".rustest_cache").exists());
    }

    /// A Tier D result is **never** cached: it is what a worker reported after importing the
    /// module, and an import depends on the interpreter, the installed packages and whatever
    /// the conftests did when they ran -- none of which is in the key.  Enforced structurally
    /// (only `static_pass_cached` writes), asserted here.
    #[test]
    fn a_dynamic_only_run_writes_nothing() {
        let tmp = tree(&[("test_a.py", "def test_one():\n    pass\n")]);

        let manifest = collect(
            tmp.path(),
            &[],
            &worker_python(),
            1,
            &CollectOptions {
                tier: TierMode::DynamicOnly,
                ..CollectOptions::default()
            },
        )
        .unwrap();
        assert_eq!(ids(&manifest), ["test_a.py::test_one"]);
        assert!(
            !tmp.path().join(".rustest_cache/manifest").exists(),
            "the run path wrote a manifest cache entry"
        );
    }

    /// ...and a *mixed* tree caches only its static half, so a worker's answer can never end
    /// up in the store by way of a directory that also holds a static file.
    #[test]
    fn a_mixed_tree_caches_only_its_static_half() {
        let tmp = tree(&[
            ("test_static.py", "def test_one():\n    pass\n"),
            // Dynamic but perfectly importable: a module-level *call* is Tier S's rule 5.
            // A missing import here would make the file a collection error rather than a
            // Tier D answer, which is a different thing to be asserting about.
            (
                "test_dynamic.py",
                "_marker = list()\n\n\ndef test_two():\n    pass\n",
            ),
        ]);
        let options = CollectOptions::default();

        let cold = collect(tmp.path(), &[], &worker_python(), 2, &options).unwrap();
        let warm = collect(tmp.path(), &[], &worker_python(), 2, &options).unwrap();
        assert_eq!(cold, warm);

        let dispatch = plan_with_options(tmp.path(), &[], 2, &options).unwrap();
        let stats = dispatch.cache.as_ref().unwrap().stats();
        assert_eq!(stats.hits(), 1, "the static file was not served");
        assert_eq!(stats.misses(), 1, "the dynamic file was cached");

        let raw = std::fs::read_dir(tmp.path().join(".rustest_cache/manifest"))
            .unwrap()
            .flatten()
            .map(|entry| fs::read_to_string(entry.path()).unwrap())
            .collect::<String>();
        assert!(raw.contains("test_static.py"), "{raw}");
        assert!(!raw.contains("test_dynamic.py"), "{raw}");
    }

    /// `-k` is evaluated against the (cached) static manifest **before the pool is sized**, so
    /// a fully static tree whose every test is deselected starts no interpreter -- proven by
    /// handing it a launcher that could not start one.
    #[test]
    fn a_fully_deselected_static_tree_spawns_nothing_and_counts_correctly() {
        let tmp = tree(&[
            ("test_a.py", "def test_one():\n    pass\n"),
            (
                "test_b.py",
                "def test_two():\n    pass\n\n\ndef test_three():\n    pass\n",
            ),
        ]);

        let manifest = collect_with_launcher(
            tmp.path(),
            &[],
            &unspawnable(),
            2,
            &CollectOptions {
                keyword: Some("matches_nothing_at_all".to_string()),
                ..CollectOptions::default()
            },
        )
        .expect("a deselected static tree needs no worker");

        assert!(manifest.tests.is_empty());
        // The seventh graded value: "0 collected" and "3 collected, 3 deselected" are
        // different sentences and the corpus grades both.
        assert_eq!(manifest.deselected, 3);
    }

    /// A partial `-k` keeps what matches and counts what it removed, on the static side.
    #[test]
    fn a_partial_selection_keeps_the_matching_static_tests() {
        let tmp = tree(&[(
            "test_a.py",
            "def test_keep():\n    pass\n\n\ndef test_drop():\n    pass\n",
        )]);

        let manifest = collect_with_launcher(
            tmp.path(),
            &[],
            &unspawnable(),
            1,
            &CollectOptions {
                keyword: Some("keep".to_string()),
                ..CollectOptions::default()
            },
        )
        .unwrap();

        assert_eq!(ids(&manifest), ["test_a.py::test_keep"]);
        assert_eq!(manifest.deselected, 1);
    }

    /// The count is the **sum of both tiers**, and it has to be: the predicate is per test, so
    /// partitioning the tests between a pre-spawn pass and a post-worker one changes nothing
    /// about the answer -- but only if both halves are actually counted.
    #[test]
    fn deselected_counts_both_tiers() {
        let tmp = tree(&[
            (
                "test_static.py",
                "def test_keep_s():\n    pass\n\n\ndef test_drop_s():\n    pass\n",
            ),
            (
                "test_dynamic.py",
                "_marker = list()\n\n\ndef test_keep_d():\n    pass\n\n\ndef test_drop_d():\n    pass\n",
            ),
        ]);
        let selected = CollectOptions {
            keyword: Some("keep".to_string()),
            ..CollectOptions::default()
        };

        let hybrid = collect(tmp.path(), &[], &worker_python(), 2, &selected).unwrap();
        // The oracle: the same selection with the static tier forbidden, so every test took
        // the post-worker path.  Identical ids and an identical count is what says the
        // pre-spawn pass changed nothing but the moment of the decision.
        let oracle = collect(
            tmp.path(),
            &[],
            &worker_python(),
            2,
            &CollectOptions {
                tier: TierMode::DynamicOnly,
                ..selected.clone()
            },
        )
        .unwrap();

        assert_eq!(ids(&hybrid), ids(&oracle));
        assert_eq!(hybrid.deselected, oracle.deselected);
        assert_eq!(hybrid.deselected, 2);
        assert_eq!(
            ids(&hybrid),
            [
                "test_dynamic.py::test_keep_d",
                "test_static.py::test_keep_s"
            ]
        );
    }

    /// A file that fails to import is still collected and still reported, however aggressively
    /// the expression deselects.  This is why a Tier D file can never be pruned before its
    /// worker runs, and it is the rule that keeps `-k` from hiding a broken file.
    #[test]
    fn selection_never_hides_a_collection_error() {
        let tmp = tree(&[(
            "test_broken.py",
            "import definitely_not_installed_anywhere\n\n\ndef test_one():\n    pass\n",
        )]);

        let manifest = collect(
            tmp.path(),
            &[],
            &worker_python(),
            1,
            &CollectOptions {
                keyword: Some("matches_nothing_at_all".to_string()),
                ..CollectOptions::default()
            },
        )
        .unwrap();

        assert!(manifest.tests.is_empty());
        assert_eq!(manifest.errors.len(), 1);
        assert_eq!(manifest.errors[0].path, "test_broken.py");
    }

    /// A malformed expression is a usage error even when there is nothing to apply it to --
    /// pytest compiles it from `pytest_collection_modifyitems`, which runs for every session.
    #[test]
    fn a_malformed_selection_expression_is_an_error_on_an_empty_tree() {
        let tmp = tree(&[]);

        let err = collect_with_launcher(
            tmp.path(),
            &[],
            &unspawnable(),
            1,
            &CollectOptions {
                keyword: Some("and".to_string()),
                ..CollectOptions::default()
            },
        )
        .expect_err("a malformed -k is a usage error");
        assert!(matches!(err, CollectError::Selection(_)), "{err:?}");
        assert!(err.to_string().contains("-k"), "{err}");
    }

    /// The cache never changes the answer -- the three-way differential's own property,
    /// applied to the cache: a warm hybrid manifest equals the Tier D oracle, `tier` aside.
    #[test]
    fn a_warm_manifest_still_equals_the_tier_d_oracle() {
        let tmp = tree(&[
            ("test_a.py", "def test_one():\n    pass\n"),
            (
                "test_p.py",
                "import pytest\n\n\n@pytest.mark.parametrize(\"x\", [1, \"a\"])\ndef test_p(x):\n    pass\n",
            ),
        ]);
        // Warm the cache first, then run the whole differential against the warm state.
        let _ = collect(
            tmp.path(),
            &[],
            &worker_python(),
            2,
            &CollectOptions::default(),
        )
        .unwrap();
        differential(&tmp, 2);
    }

    /// Walk order is the manifest's order **whatever tier answered**, which is the property
    /// the mixed tree can hide: alphabetically interleaving static and dynamic files means a
    /// tier-grouped assembly would reorder them and the ids would still all be present.
    #[test]
    fn ids_stay_in_walk_order_across_the_tier_boundary() {
        let tmp = tree(&[
            ("test_a_static.py", "def test_a():\n    pass\n"),
            (
                "test_b_dynamic.py",
                "import itertools\n\nSEEN = []\nSEEN.append(1)\n\n\ndef test_b():\n    pass\n",
            ),
            ("test_c_static.py", "def test_c():\n    pass\n"),
            (
                "test_d_dynamic.py",
                "import itertools\n\nSEEN = []\nSEEN.append(1)\n\n\ndef test_d():\n    pass\n",
            ),
        ]);

        let manifest = differential(&tmp, 3);

        assert_eq!(
            manifest
                .tests
                .iter()
                .map(|test| test.id.as_str())
                .collect::<Vec<_>>(),
            [
                "test_a_static.py::test_a",
                "test_b_dynamic.py::test_b",
                "test_c_static.py::test_c",
                "test_d_dynamic.py::test_d"
            ]
        );
    }

    /// Each refused file is refused for the **rule it was written to trip**.
    ///
    /// Tier attribution alone cannot see this: a detector with one rule that fired on
    /// everything would produce an identical `Static`/`Dynamic` split and an identical
    /// manifest. Reading `Dispatch::dynamism` is what turns "it flagged" into "it flagged
    /// because", and it is the assertion that fails when a rule is relaxed by accident.
    #[test]
    fn each_refusal_names_the_rule_that_fired() {
        use crate::engine::static_collect::Reason;

        let tmp = tree(&[
            ("test_static.py", "def test_s():\n    pass\n"),
            ("test_foreign.py", "import numpy\n\n\ndef test_f():\n    pass\n"),
            ("test_star.py", "from pytest import *\n\n\ndef test_s2():\n    pass\n"),
            (
                "test_getattr.py",
                "def __getattr__(name):\n    raise AttributeError(name)\n",
            ),
            (
                "test_cond.py",
                "if True:\n\n    def test_c():\n        pass\n",
            ),
            (
                "test_bases.py",
                "class TestX(Base):\n    def test_b(self):\n        pass\n",
            ),
            (
                "test_unit.py",
                "class TestY(unittest.TestCase):\n    def test_u(self):\n        pass\n",
            ),
            (
                "test_param.py",
                "import pytest\n\nC = [1]\n\n\n@pytest.mark.parametrize(\"v\", C)\ndef test_p(v):\n    pass\n",
            ),
            (
                "test_fixparam.py",
                "import pytest\n\n\n@pytest.fixture(params=[1])\ndef n(request):\n    return request.param\n",
            ),
            ("test_syntax.py", "def test_x(:\n    pass\n"),
        ]);

        let (config, targets) = discover_default(tmp.path(), &[]).unwrap();
        let reasons: Vec<(String, Option<Reason>)> = targets
            .iter()
            .zip(crate::engine::static_collect::static_pass(
                &targets,
                &config.rootdir,
                &config,
            ))
            .map(|(path, outcome)| {
                (
                    path.file_name().unwrap().to_string_lossy().into_owned(),
                    outcome.err().map(|reason| reason.reason),
                )
            })
            .collect();

        assert_eq!(
            reasons,
            vec![
                ("test_bases.py".to_string(), Some(Reason::ClassBases)),
                ("test_cond.py".to_string(), Some(Reason::ConditionalDef)),
                (
                    "test_fixparam.py".to_string(),
                    Some(Reason::ParametrizedFixture)
                ),
                ("test_foreign.py".to_string(), Some(Reason::ForeignImport)),
                ("test_getattr.py".to_string(), Some(Reason::ModuleGetattr)),
                (
                    "test_param.py".to_string(),
                    Some(Reason::NonLiteralParametrize)
                ),
                ("test_star.py".to_string(), Some(Reason::StarImport)),
                ("test_static.py".to_string(), None),
                ("test_syntax.py".to_string(), Some(Reason::ParseError)),
                ("test_unit.py".to_string(), Some(Reason::UnittestCase)),
            ]
        );
    }

    /// A file Tier S cannot parse is a **collection error**, and only Tier D knows pytest's
    /// wording for it — so the file must route to D rather than vanish.
    #[test]
    fn an_unparsable_file_still_reaches_the_worker() {
        let tmp = tree(&[
            ("test_bad.py", "def test_x(:\n    pass\n"),
            ("test_ok.py", "def test_ok():\n    pass\n"),
        ]);

        let manifest = differential(&tmp, 2);

        assert_eq!(manifest.errors.len(), 1, "{:?}", manifest.errors);
        assert_eq!(manifest.errors[0].path, "test_bad.py");
        assert_eq!(
            manifest.tests[0].tier,
            crate::engine::manifest::Tier::Static,
            "the good file is still static"
        );
    }

    /// Two same-stem files in different non-package directories are pytest's `import file
    /// mismatch`: the second is a collection error, and reproducing it needs both of them in
    /// one interpreter.  Tier S refuses the pair outright, and the differential is what proves
    /// the refusal is not merely cautious but necessary.
    #[test]
    fn a_same_stem_pair_keeps_pytests_import_mismatch_error() {
        let tmp = tree(&[
            ("a/test_dup.py", "def test_one():\n    pass\n"),
            ("b/test_dup.py", "def test_two():\n    pass\n"),
        ]);

        let manifest = differential(&tmp, 2);

        assert_eq!(manifest.errors.len(), 1, "{:?}", manifest.errors);
        assert!(
            manifest.errors[0].message.contains("import file mismatch"),
            "unexpected message: {}",
            manifest.errors[0].message
        );
    }

    /// A conftest fixture with `params=` multiplies the ids of every test in the directory —
    /// including a test file that mentions no fixture at all.  Nothing in that file's own AST
    /// says so, which is why the rule is about the *chain* and not about the file.
    #[test]
    fn a_parametrized_conftest_fixture_routes_the_whole_directory_to_d() {
        let tmp = tree(&[
            (
                "conftest.py",
                "import pytest\n\n\n@pytest.fixture(params=[1, 2], autouse=True)\ndef flavour(request):\n    return request.param\n",
            ),
            ("test_quiet.py", "def test_q():\n    pass\n"),
        ]);

        let manifest = differential(&tmp, 1);

        assert_eq!(
            manifest
                .tests
                .iter()
                .map(|test| test.id.as_str())
                .collect::<Vec<_>>(),
            ["test_quiet.py::test_q[1]", "test_quiet.py::test_q[2]"],
            "the autouse fixture's parameters reached a file that never mentions it"
        );
        assert!(manifest
            .tests
            .iter()
            .all(|test| test.tier == crate::engine::manifest::Tier::Dynamic));
    }

    /// The whole point restated as a test: with `collect_tier = "d"` nothing is static, so a
    /// caller can always get the oracle leg.
    #[test]
    fn dynamic_only_mode_produces_no_static_entries() {
        let tmp = tree(&[("test_a.py", "def test_one():\n    pass\n")]);

        let manifest = collect(
            tmp.path(),
            &[],
            &crate::engine::test_python(),
            1,
            &CollectOptions {
                tier: TierMode::DynamicOnly,
                ..CollectOptions::default()
            },
        )
        .unwrap();

        assert!(manifest
            .tests
            .iter()
            .all(|test| test.tier == crate::engine::manifest::Tier::Dynamic));
    }

    // --- pytest fallback ----------------------------------------------------

    /// `--collect-only` with the option on, through the default tier: Tier S sends the
    /// hook conftest's directory to a worker, the worker names the hook, and the manifest
    /// is the fallback alone. A skippable hook is not enough.
    #[test]
    fn collection_falls_back_on_a_hook_only_pytest_can_run() {
        let options = CollectOptions {
            cache: CacheMode::Off,
            pytest_fallback: true,
            ..CollectOptions::default()
        };
        let hooked = tree(&[
            ("conftest.py", "def pytest_itemcollected(item):\n    pass\n"),
            ("test_a.py", &module("a")),
        ]);
        let manifest =
            collect_with_launcher(hooked.path(), &[], &real_worker(), 1, &options).unwrap();
        assert!(
            manifest
                .pytest_fallback
                .iter()
                .any(|reason| reason.contains("pytest_itemcollected")),
            "{:?}",
            manifest.pytest_fallback
        );
        assert!(manifest.tests.is_empty());

        let harmless = tree(&[
            (
                "conftest.py",
                "def pytest_report_header(config):\n    return 'x'\n",
            ),
            ("test_a.py", &module("a")),
        ]);
        let manifest =
            collect_with_launcher(harmless.path(), &[], &real_worker(), 1, &options).unwrap();
        assert!(manifest.pytest_fallback.is_empty());
        assert_eq!(manifest.tests.len(), 1);
    }

    /// #161: `--collect-only` lists what a run would run. The `pytest_collection_modifyitems`
    /// deselection applies, with fallback on or off and in one worker or several (each
    /// imports the other's module first, as in a run), and nothing is handed to pytest.
    #[test]
    fn collect_only_applies_modifyitems_deselection() {
        let hook = "def pytest_collection_modifyitems(config, items):\n\
                    \x20   drop = [item for item in items if 'drop' in item.nodeid]\n\
                    \x20   config.hook.pytest_deselected(items=drop)\n\
                    \x20   items[:] = [item for item in items if item not in drop]\n";
        let keep_and_drop = "def test_keep():\n    pass\ndef test_drop():\n    pass\n";
        let drop_too = "def test_drop_too():\n    pass\n";
        // The second tree's hook is in `a/`, so Tier S answers `b/` without importing it.
        let trees = [
            (
                tree(&[
                    ("conftest.py", hook),
                    ("test_d.py", keep_and_drop),
                    ("test_e.py", drop_too),
                ]),
                "test_d.py::test_keep",
            ),
            (
                tree(&[
                    ("a/conftest.py", hook),
                    ("a/test_d.py", keep_and_drop),
                    ("b/test_e.py", drop_too),
                ]),
                "a/test_d.py::test_keep",
            ),
            // No test beside the hook: Tier S answers every file, and only the hook runtime's
            // own worker imports the conftest (this used to panic: an empty pool).
            (
                tree(&[
                    ("a/conftest.py", hook),
                    ("b/test_d.py", keep_and_drop),
                    ("b/test_e.py", drop_too),
                ]),
                "b/test_d.py::test_keep",
            ),
        ];
        for (hooked, kept) in &trees {
            for workers in [1, 2] {
                for pytest_fallback in [false, true] {
                    let options = CollectOptions {
                        cache: CacheMode::Off,
                        pytest_fallback,
                        ..CollectOptions::default()
                    };
                    let manifest = collect_with_launcher(
                        hooked.path(),
                        &[],
                        &real_worker(),
                        workers,
                        &options,
                    )
                    .unwrap();
                    let ids: Vec<&str> =
                        manifest.tests.iter().map(|test| test.id.as_str()).collect();
                    let case = format!("{kept} workers={workers} fallback={pytest_fallback}");
                    assert_eq!(ids, [*kept], "{case}");
                    assert_eq!(manifest.deselected, 2, "{case}");
                    assert!(manifest.pytest_fallback.is_empty(), "{case}");
                }
            }
        }
    }

    /// A conftest that only mentions `pytest_` turns the hook runtime on; with every file
    /// answered by Tier S the listing is still Tier S's (it used to panic on an empty pool).
    #[test]
    fn collect_only_with_a_hookless_conftest_on_a_static_tree() {
        let tmp = tree(&[
            ("conftest.py", "# see pytest_configure in the docs\n"),
            ("test_a.py", &module("a")),
        ]);
        for pytest_fallback in [false, true] {
            let options = CollectOptions {
                cache: CacheMode::Off,
                pytest_fallback,
                ..CollectOptions::default()
            };
            let manifest =
                collect_with_launcher(tmp.path(), &[], &real_worker(), 1, &options).unwrap();
            let ids: Vec<&str> = manifest.tests.iter().map(|test| test.id.as_str()).collect();
            assert_eq!(ids, ["test_a.py::test_a"]);
            assert!(manifest.pytest_fallback.is_empty());
        }
    }

    // =====================================================================
    // the hook runtime's conftest list (protocol v13)
    // =====================================================================

    fn conftest_paths(dir: &Path, args: &[&str]) -> Vec<(String, bool)> {
        let dir = normpath(dir);
        let args: Vec<PathBuf> = args.iter().map(PathBuf::from).collect();
        let config = resolve_config(&dir, &args).unwrap();
        let (_, _, walked, _) =
            discover_targets(&config, &dir, &args, false, &Ignore::default()).unwrap();
        let root = to_posix(&config.rootdir);
        session_conftests(&config, &dir, &args, &[], &walked)
            .unwrap()
            .0
            .into_iter()
            .map(|wire| (wire.path[root.len() + 1..].to_string(), wire.initial))
            .collect()
    }

    /// pytest's order: the argument's chain and its `test*` subdirectories first (initial),
    /// then the walk, which reaches a directory with no test file too.
    #[test]
    fn the_conftest_list_is_initial_then_walk_order() {
        let tmp = tree(&[
            ("conftest.py", "def pytest_configure(config):\n    pass\n"),
            ("a/conftest.py", "X = 1\n"),
            ("a/test_a.py", &module("a")),
            ("helpers/conftest.py", "Y = 1\n"),
            ("tests/conftest.py", "Z = 1\n"),
            ("tests/test_t.py", &module("t")),
        ]);
        assert_eq!(
            conftest_paths(tmp.path(), &[]),
            vec![
                ("conftest.py".to_string(), true),
                ("tests/conftest.py".to_string(), true),
                ("a/conftest.py".to_string(), false),
                ("helpers/conftest.py".to_string(), false),
            ]
        );
    }

    /// A later conftest is due before the first target the walk reaches after its directory:
    /// `helpers/` holds no test file, so its conftest waits for `zz/test_z.py` (target 1).
    #[test]
    fn a_later_conftest_is_due_at_the_next_target_in_walk_order() {
        let tmp = tree(&[
            ("conftest.py", "def pytest_configure(config):\n    pass\n"),
            ("a/conftest.py", "X = 1\n"),
            ("a/test_a.py", &module("a")),
            ("helpers/conftest.py", "Y = 1\n"),
            ("zz/conftest.py", "Z = 1\n"),
            ("zz/test_z.py", &module("z")),
        ]);
        let dir = normpath(tmp.path());
        let config = resolve_config(&dir, &[]).unwrap();
        let (_, _, walked, _) =
            discover_targets(&config, &dir, &[], false, &Ignore::default()).unwrap();
        let (_, late, _) = session_conftests(&config, &dir, &[], &[], &walked).unwrap();
        let names: Vec<(usize, String)> = late
            .iter()
            .map(|(at, path)| {
                (
                    *at,
                    path.parent()
                        .unwrap()
                        .file_name()
                        .unwrap()
                        .to_string_lossy()
                        .to_string(),
                )
            })
            .collect();
        assert_eq!(
            names,
            vec![
                (0, "a".to_string()),
                (1, "helpers".to_string()),
                (1, "zz".to_string())
            ]
        );
    }

    /// pytest's `anchor.glob("test*")` is case-insensitive on Windows: `TestSuite/conftest.py`
    /// is initial there, so its `pytest_sessionstart` runs (review p31).
    #[cfg(windows)]
    #[test]
    fn a_capitalised_test_directory_is_initial_on_windows() {
        let tmp = tree(&[
            (
                "TestSuite/conftest.py",
                "def pytest_sessionstart(session):\n    pass\n",
            ),
            ("TestSuite/test_s.py", &module("s")),
        ]);
        assert_eq!(
            conftest_paths(tmp.path(), &[]),
            vec![("TestSuite/conftest.py".to_string(), true)]
        );
    }

    /// No conftest mentions `pytest_`: no hook runtime, and only the initial conftests are
    /// sent (an emulated plugin's initialization window imports them; nothing else does).
    #[test]
    fn a_hook_free_session_sends_only_the_initial_conftests() {
        let tmp = tree(&[
            (
                "conftest.py",
                "import pytest\n\n@pytest.fixture\ndef f():\n    return 1\n",
            ),
            ("sub/conftest.py", "X = 1\n"),
            ("sub/test_a.py", &module("a")),
        ]);
        assert_eq!(
            conftest_paths(tmp.path(), &[]),
            [("conftest.py".to_string(), true)]
        );
        let dir = normpath(tmp.path());
        let config = resolve_config(&dir, &[]).unwrap();
        let (_, _, walked, _) =
            discover_targets(&config, &dir, &[], false, &Ignore::default()).unwrap();
        let (_, late, hook_runtime) = session_conftests(&config, &dir, &[], &[], &walked).unwrap();
        assert!(late.is_empty() && !hook_runtime);
    }
}
