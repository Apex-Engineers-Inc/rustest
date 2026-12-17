//! Workers started before the run knows what it will ask of them.
//!
//! A worker's first few hundred milliseconds — CPython booting and importing `rustest` — are
//! the same in every run, and so are the CLI's own imports and config reading, which used to
//! come first. [`prestart`] starts the workers *beside* the CLI instead (`rustest.__main__`,
//! before it imports anything else), and [`take`] hands them to the pool
//! ([`crate::engine::collect`]). `--watch` uses the same two calls to boot the next rerun's
//! pool while the user is still typing.
//!
//! **What makes it safe is that a prestarted worker has done nothing yet.** It sits at its
//! first `stdin.readline()`, having imported only `rustest` and the standard library. What a
//! spawn would have put in its environment — the xdist identity, capture, whatever the CLI set
//! in `os.environ` since — reaches it as one [`WorkerRequest::Environ`] line, sent before
//! `init`. It is used once, like any worker. Where that line would not be enough ([`take`]'s
//! `None`), the pool spawns a fresh worker as it always did.

use std::collections::HashMap;
use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::Child;
use std::sync::{Arc, Mutex, PoisonError};

use crate::engine::collect::{spawn_process, JobObject, WorkerLauncher};
use crate::engine::protocol::WorkerRequest;

type Environment = HashMap<OsString, OsString>;

struct Prestarted {
    /// `None` once taken.
    child: Option<Child>,
    job: Option<JobObject>,
    program: String,
    cwd: Option<PathBuf>,
    /// The environment it was started with: what [`take`] sends is the difference.
    environ: Arc<Environment>,
}

impl Drop for Prestarted {
    fn drop(&mut self) {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
        if let Some(job) = self.job.as_mut() {
            job.close();
        }
    }
}

static WAITING: Mutex<Vec<Prestarted>> = Mutex::new(Vec::new());

/// The variables rustest itself sets between [`prestart`] and [`take`], which nothing reads
/// before the worker's first request. Any other (pytest-env's `TZ`, `LD_LIBRARY_PATH`, ...) may
/// have been read already, by the interpreter, the C library or the loader: too late to change.
const DELIVERABLE: [&str; 2] = ["RUSTEST_", "PYTEST_"];

/// Start `workers` workers now, for the next pool, in place of any still waiting (a `--watch`
/// rerun that needed no pool leaves its own behind). Best effort: a worker that cannot start
/// here is started, and its failure reported, by the pool.
pub(crate) fn prestart(python_executable: &str, workers: usize, cache_dir: Option<&Path>) {
    discard();
    let launcher = WorkerLauncher::module(python_executable);
    let envs = launcher.environment(&[], cache_dir);
    let environ = Arc::new(with(std::env::vars_os().collect(), &envs));
    let cwd = std::env::current_dir().ok();
    for _ in 0..workers {
        let Ok(child) = spawn_process(&launcher, &envs) else {
            return;
        };
        let job = JobObject::adopt(&child);
        WAITING
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(Prestarted {
                job,
                child: Some(child),
                program: launcher.describe(),
                cwd: cwd.clone(),
                environ: Arc::clone(&environ),
            });
    }
}

/// A waiting worker for `launcher`, with the request line that gives it `envs`; `None` when
/// there is none, or when one started now would differ in a way that line cannot make up for.
pub(crate) fn take(
    launcher: &WorkerLauncher,
    envs: &[(String, Option<String>)],
) -> Option<(Child, Option<JobObject>, String)> {
    let mut waiting = WAITING.lock().unwrap_or_else(PoisonError::into_inner);
    let first = waiting.first()?;
    if first.program != launcher.describe() || first.cwd != std::env::current_dir().ok() {
        return None;
    }
    let wanted = with(std::env::vars_os().collect(), envs);
    let line = environ_line(&first.environ, &wanted)?;
    let mut taken = waiting.remove(0);
    // Not one that died waiting: the pool's own spawn reports why.
    let alive = matches!(taken.child.as_mut()?.try_wait(), Ok(None));
    alive
        .then(|| taken.child.take())
        .flatten()
        .map(|child| (child, taken.job.take(), line))
}

/// End the workers nobody took.
pub(crate) fn discard() {
    let unused = std::mem::take(&mut *WAITING.lock().unwrap_or_else(PoisonError::into_inner));
    drop(unused);
}

fn with(mut environ: Environment, envs: &[(String, Option<String>)]) -> Environment {
    for (key, value) in envs {
        match value {
            Some(value) => environ.insert(key.into(), value.into()),
            None => environ.remove(&OsString::from(key)),
        };
    }
    environ
}

/// The `environ` request that turns `have` into `want`. `None` when a variable that differs is
/// not [`DELIVERABLE`], or cannot be written as JSON.
fn environ_line(have: &Environment, want: &Environment) -> Option<String> {
    let mut set = Vec::new();
    let mut unset = Vec::new();
    let changed = want
        .iter()
        .filter(|(key, value)| have.get(*key) != Some(*value))
        .map(|(key, value)| (key, Some(value)))
        .chain(
            have.keys()
                .filter(|key| !want.contains_key(*key))
                .map(|key| (key, None)),
        );
    for (key, value) in changed {
        let key = key.to_str()?;
        if !DELIVERABLE.iter().any(|prefix| key.starts_with(prefix)) {
            return None;
        }
        match value {
            Some(value) => set.push((key.to_string(), value.to_str()?.to_string())),
            None => unset.push(key.to_string()),
        }
    }
    let request = WorkerRequest::Environ {
        set: set.into_iter().collect(),
        unset,
    };
    let mut line = serde_json::to_string(&request).ok()?;
    line.push('\n');
    Some(line)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn environment(pairs: &[(&str, &str)]) -> Environment {
        pairs.iter().map(|(k, v)| (k.into(), v.into())).collect()
    }

    #[test]
    fn the_line_carries_exactly_what_differs() {
        let have = environment(&[("KEEP", "1"), ("RUSTEST_A", "old"), ("PYTEST_B", "x")]);
        let want = environment(&[("KEEP", "1"), ("RUSTEST_A", "new")]);
        assert_eq!(
            environ_line(&have, &want).unwrap(),
            "{\"op\":\"environ\",\"set\":{\"RUSTEST_A\":\"new\"},\"unset\":[\"PYTEST_B\"]}\n"
        );
    }

    #[test]
    fn a_variable_that_may_have_been_read_already_needs_a_fresh_worker() {
        let have = environment(&[]);
        for key in [
            "PYTHONHASHSEED",
            "COVERAGE_PROCESS_START",
            "TZ",
            "LD_LIBRARY_PATH",
        ] {
            assert_eq!(environ_line(&have, &environment(&[(key, "1")])), None);
            assert_eq!(environ_line(&environment(&[(key, "1")]), &have), None);
        }
    }
}
