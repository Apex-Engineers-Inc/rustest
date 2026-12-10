"""Time pytest and rustest on the real suites: a first run, then a rerun after one edit.

Usage: python -m conformance.bench.real_timings [--wheels DIR] [--workers N] [SUITE ...]

This is what the documentation home page shows, so it measures what a user would see:

- **First run**: nothing cached. Every ``__pycache__`` in the checkout is deleted, and so is
  each runner's cache directory, before the runner's first run.
- **After one edit**: one test file gets a comment appended (the first ``test_*.py`` under
  the suite's test paths), and the same runner runs again with everything it cached on the
  first run still in place. The file is restored afterwards.

Each runner goes through both runs before the other starts, so neither inherits the other's
compiled files. Both get the same worker count, ``-n N`` (pytest through pytest-xdist, which
is installed for the run if missing), defaulting to the CPU count, which is what ``-n auto``
means; a suite marked ``serial_only`` runs on one worker under both. Otherwise they run with
the suite's own config and the arguments the conformance config gives both runners
(``conformance/real/<suite>.toml``). rustest runs as a user runs it, so a suite that
needs a plugin rustest does not run is handed to pytest and timed that way, and the record
says so.

Results go to ``conformance/real/timings.json``. Run it on an otherwise idle machine: these
are single wall-clock readings.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

from conformance.harness import real

#: The suites of the published sixteen-suite sweep, in the order the home page shows them.
SUITES = [
    "attrs",
    "cachetools",
    "click",
    "dateutil",
    "fastapi",
    "humanize",
    "jinja2",
    "jsonschema",
    "marshmallow",
    "more-itertools",
    "pillow",
    "pynite",
    "rich",
    "sqlparse",
    "werkzeug",
    "psutil",
]
#: Suites both runners get one worker for. marshmallow's parametrize ids include the current
#: time, so xdist's workers collect different ids and the session aborts; jsonschema's config
#: pins rustest to `-n 1` for an order-dependent test, and the pin must hold for pytest too.
NO_XDIST = {"marshmallow", "jsonschema"}
OUT = Path(__file__).resolve().parent.parent / "real" / "timings.json"
SUMMARY = re.compile(r"(\d+) (passed|failed|skipped|xfailed|xpassed|errors?)\b")


def _clean(target: real.RealTarget, cache: Path) -> None:
    for pyc in [p for p in target.repo.rglob("__pycache__") if p.is_dir()]:
        shutil.rmtree(pyc, ignore_errors=True)
    for name in (".pytest_cache", ".rustest_cache"):
        shutil.rmtree(target.repo / name, ignore_errors=True)
    shutil.rmtree(cache, ignore_errors=True)


def _edited_file(target: real.RealTarget) -> Path:
    for rel in target.test_paths:
        found = sorted((target.repo / rel).rglob("test_*.py"))
        if found:
            return found[0]
    raise RuntimeError(f"{target.name}: no test_*.py under {target.test_paths}")


def _count(output: str) -> int:
    """Tests run, from the summary line both runners print (`N passed, M skipped ...`)."""
    lines = [ln for ln in output.splitlines() if " in " in ln and SUMMARY.search(ln)]
    return sum(int(n) for n, _ in SUMMARY.findall(lines[-1])) if lines else 0


def _time(argv: list[str], target: real.RealTarget, env: dict[str, str]) -> dict[str, Any]:
    start = time.perf_counter()
    proc = subprocess.run(  # noqa: S603 - argv is built from a tracked config
        argv,
        cwd=target.repo,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=target.timeout_s,
        check=False,
    )
    seconds = time.perf_counter() - start
    out = proc.stdout + proc.stderr
    return {
        "seconds": round(seconds, 2),
        "exit": proc.returncode,
        "tests": _count(out),
        "_out": out,
    }


def measure(name: str, workers: int) -> dict[str, Any]:
    target = real.load_target(name)
    real.ensure_repo(target)
    real.ensure_env(target)
    real.ensure_xdist(target)
    n = ["-n", str(1 if target.serial_only or name in NO_XDIST else workers)]
    env = real._env_for(target, [])  # noqa: SLF001 - the harness's own environment rule
    edited = _edited_file(target)
    original = edited.read_bytes()
    cache = real.WORK_DIR / "_timings_cache" / name
    runners = {
        "pytest": [str(target.python), "-m", "pytest", *n, *target.pytest_args, *target.test_paths],
        "rustest": [
            str(target.python),
            "-m",
            "rustest",
            "-o",
            f"cache_dir={cache}",
            *n,
            *target.rustest_args,
            *target.test_paths,
        ],
    }
    row: dict[str, Any] = {
        "suite": name,
        "workers": int(n[1]),
        "edited": edited.relative_to(target.repo).as_posix(),
    }
    try:
        for runner, argv in runners.items():
            edited.write_bytes(original)
            _clean(target, cache)
            first = _time(argv, target, env)
            edited.write_bytes(original + b"\n# edited by conformance.bench.real_timings\n")
            second = _time(argv, target, env)
            row[runner] = {"first": first["seconds"], "second": second["seconds"]}
            row[f"{runner}_exit"] = [first["exit"], second["exit"]]
            row.setdefault("tests", first["tests"])
            if runner == "rustest":
                # The one line rustest prints on stderr when it hands a session over.
                row["handed_to_pytest"] = "rustest: handing this session to pytest" in first["_out"]
            print(
                f"{name:>15} {runner:>7}: first {first['seconds']:>8.2f}s"
                f"  after edit {second['seconds']:>8.2f}s  ({first['tests']} tests,"
                f" exit {first['exit']}/{second['exit']})",
                flush=True,
            )
    finally:
        edited.write_bytes(original)
        _clean(target, cache)
    return row


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("suites", nargs="*", default=SUITES)
    parser.add_argument(
        "--wheels",
        type=Path,
        help="install the rustest wheel in DIR that matches each venv's Python first",
    )
    parser.add_argument(
        "--workers", type=int, default=os.cpu_count() or 1, help="-n for both runners"
    )
    args = parser.parse_args(argv)

    previous = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {"suites": []}
    rows = {r["suite"]: r for r in previous["suites"]}
    for name in args.suites:
        if args.wheels:
            target = real.load_target(name)
            real.ensure_env(target)
            tag = subprocess.run(  # noqa: S603
                [str(target.python), "-c", "import sys; print(f'cp3{sys.version_info[1]}')"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            wheel = next(args.wheels.glob(f"rustest-*-{tag}-*.whl"), None)
            if wheel is None:
                raise SystemExit(f"{name}: no {tag} wheel in {args.wheels}")
            subprocess.run(  # noqa: S603
                [
                    "uv",
                    "pip",
                    "install",
                    "--python",
                    str(target.python),
                    "--reinstall-package",
                    "rustest",
                    str(wheel),
                ],
                check=True,
                capture_output=True,
            )
        rows[name] = measure(name, args.workers)
        result = {
            "measured": date.today().isoformat(),
            "machine": f"{platform.system()} {platform.machine()}, {os.cpu_count()} CPUs",
            "suites": [rows[s] for s in SUITES if s in rows],
        }
        OUT.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
