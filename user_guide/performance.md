# Performance

This page is the evidence behind rustest's speed numbers: what was measured, on what, under
what conditions, and what those numbers do and do not license you to expect.

::: {.callout-note title="Speed is not this release's headline"}
The rewrite behind this version was spent on compatibility, stability and reliability: on
agreeing with pytest well enough to run your pytest suite unchanged. Performance work is the
*next* body of work. The figures below are real and measured, but they are a report on
where things stand, not a pitch. Earlier versions of rustest advertised much larger
multipliers; those described an engine that has since been deleted, and they have been
removed from every page rather than quietly carried forward.
:::

**The short version.** On sixteen real open-source pytest suites, rustest ran between
**1.2x and 5.7x** faster than pytest. Aggregated over all sixteen the figure is **1.3x**,
because one of those suites is almost entirely its own code and a test runner cannot make
your code faster. Across the other fifteen it is **2.74x**.

There is no single "rustest is Nx faster" number, and this page will not give you one. What
determines your speedup is measurable in advance.

## What a faster runner can actually win

A test run is your code plus the framework around it. rustest can only make the framework
part faster, so the ceiling on any speedup is the fraction of the run that *is* framework.
That fraction was measured per suite rather than assumed:

| Suite | Time spent in your test bodies | Framework share = the ceiling |
|---|---:|---:|
| werkzeug | 99% | 1% |
| more-itertools | 87% | 13% |
| jsonschema | 76% | 24% |
| attrs | 74% | 26% |
| rich | 74% | 26% |
| cachetools | 51% | 49% |
| dateutil | 30% | 70% |
| jinja2 | 28% | 72% |
| sqlparse | 26% | 74% |
| click | 22% | 78% |
| marshmallow | 10% | 90% |

Read that table before the one below. **A 1.62x on werkzeug and a 2.73x on
marshmallow are the same result**: werkzeug spends 99% of its wall clock inside its
own test bodies and marshmallow spends 10%. If your suite is 95% body (network calls,
database round-trips, numeric work), no runner can give you more than a few percent, and any
tool that promises otherwise is measuring something other than your suite.

Body share is measured at `-n 1`. A pooled run can exceed 100%, because several workers'
bodies run inside one wall-clock second, which is why some targets are absent from the list.

## The sixteen-suite sweep

Each target is a real, unmodified open-source pytest suite at a pinned revision, run
**sequentially**: one target at a time, each target's two runners one after the other and
never concurrently, because wall-clock is what this table reports and a suite competing for
cores reports a time that means nothing. Both columns are wall-clock measured around the
subprocess, so they are directly comparable to each other.

Verdicts are the harness's. **MATCH** means every node id and every outcome count is
identical to pytest's; **EXPLAINED** means every remaining difference is covered by a ledger
entry naming its mechanism; **DIVERGE** means something is not.

| # | Suite | Verdict | pytest | rustest | Speedup | Framework share | Notes |
|---|---|---|---:|---:|---:|---:|---|
| 1 | attrs | MATCH | 18.37s | 6.27s | **2.93x** | 26% | 1,387 tests |
| 2 | cachetools | MATCH | 5.74s | 4.83s | **1.19x** | 49% | 291 tests; few files, so little to parallelise |
| 3 | click | MATCH | 6.32s | 2.53s | **2.50x** | 78% | 1,686 ids, 31,000 deselected |
| 4 | dateutil | MATCH | 7.55s | 2.05s | **3.68x** | 70% | 2,095 tests |
| 5 | fastapi | EXPLAINED | 76.59s | 13.53s | **5.66x** | not measured | 3,289 ids; an anyio deselection asymmetry |
| 6 | humanize | MATCH | 2.88s | 1.48s | **1.95x** | not measured | 784 ids |
| 7 | jinja2 | MATCH | 4.59s | 1.93s | **2.38x** | 72% | 909 tests |
| 8 | jsonschema | MATCH | 28.37s | 9.76s | **2.91x** | 24% | 7,815 ids; pinned `-n 1` for correctness |
| 9 | marshmallow | EXPLAINED | 3.69s | 1.35s | **2.73x** | 90% | 4 ids: the target puts a wall-clock in a node id |
| 10 | more-itertools | MATCH | 11.36s | 6.25s | **1.82x** | 13% | 722 tests |
| 11 | pillow | MATCH | 89.64s | 41.26s | **2.17x** | not measured | 4,036 ids |
| 12 | psutil | EXPLAINED | 1948.05s | 1663.86s | **1.17x** | not measured | 713 ids, 712 statuses identical |
| 13 | pynite | MATCH | 94.12s | 27.08s | **3.48x** | not measured | 181 tests, numeric/FEA |
| 14 | rich | EXPLAINED | 9.44s | 4.79s | **1.97x** | 26% | 1 id: `test_suppress`, a known limitation |
| 15 | sqlparse | MATCH | 3.61s | 1.62s | **2.23x** | 74% | 482 ids incl. 2 xfailed + 1 xpassed |
| 16 | werkzeug | MATCH | 29.45s | 18.17s | **1.62x** | 1% | 969 ids; rustest leaks 0 processes, pytest leaks 6 |

**Scoreboard, run as a user runs each suite: 13 MATCH, 3 EXPLAINED, 0 DIVERGE.** Sixteen of
sixteen graded.

The fastapi row above is its engine-only run (rustest `--no-pytest-fallback`), which grades
EXPLAINED: that partial run deselects a different count under the `anyio` plugin (18 vs 9), by
design of how the target is invoked. Run as you would run it, fastapi has a plugin installed
that rustest does not run (`inline_snapshot`), so rustest hands the session to pytest whole and
it matches; werkzeug likewise when measured, for a test that uses pytest-timeout's `timeout`
mark, which rustest has since come to run natively.

None of the three EXPLAINED suites is rustest getting a test result wrong:

- **marshmallow** and **psutil**, where the cause is the *target's* own nondeterminism.
  marshmallow embeds a wall-clock reading in a node id. psutil's differences are a live
  CPU-frequency reading, which **failed on pytest's side and passed on rustest's**, and tests
  that race a process's start or exit under any parallel run (pytest-xdist fails one of them
  too).
- **rich**, whose `test_suppress` is the one class of test rustest structurally cannot pass:
  it introspects the *identity* of the `pytest` module object rather than using its API. See
  [pytest compatibility](pytest-compat.md).

### The aggregate, and why it is not the headline

**Totals across all sixteen: pytest 2,339.8s, rustest 1,806.8s, so 1.3x.**

That figure is dominated by the one suite that is almost entirely body time: psutil alone
is 1,948s of pytest's total. Across the other fifteen,
pytest spends **391.7s** and rustest **142.9s**, so **2.74x**.

Both numbers are real, and neither answers "how much faster will *my* suite be". That answer
is in the framework-share table at the top.

**Do not average the per-suite ratios.** A mean over sixteen suites is a statement about
which projects happened to be picked, not about the runner.

## Component numbers

The two things rustest actually optimises, measured on a generated 500-file / 5,000-test
suite:

| Component | pytest | rustest | Ratio |
|---|---:|---:|---:|
| Warm collection | 8.39s | 227.6ms | **~37x** |
| Marginal per-test framework overhead | 933.6µs | 117.9µs | **~8x** |

Collection is where the Rust core earns its keep: an AST-based collection tier that never
imports your modules, behind a content-addressed manifest cache. Marginal overhead is what is
left per test once the fixed per-run costs (spawning the worker pool, booting CPython in each
worker) are subtracted out.

::: {.callout-warning title="The overhead metric is noisy on ordinary hardware"}
The marginal-overhead figure above is the tracked gate measurement. When the benchmark
baselines were later regenerated on a machine carrying ordinary background load, the same
metric read 178µs/test, and **that move must not be read as a regression**. In the
investigation that followed, a byte-identical control build reported 93.6, 61.9, 37.1,
94.1, 16.0 and 37.0µs/test across six consecutive runs. A metric whose unchanged control
swings 6x cannot resolve a 40µs effect. Quote this number with that caveat, or not at all.
:::

### Small suites gain less

rustest pays a fixed cost per run: it spawns a worker pool and boots an interpreter in each
worker. On a hundred tests that fixed cost is most of the run, so the gap to pytest is
small. On thousands of tests it is spread thin, and what is left is the per-test overhead
ratio. The generated suites behind this, at 100, 1,000 and 5,000 tests, are tracked in
[`conformance/baselines.json`](https://github.com/Apex-Engineers-Inc/rustest/blob/main/conformance/baselines.json).

Full methodology (suite generation, command order, the ordering-bias caveat) and the raw data
are in
[`conformance/README.md`](https://github.com/Apex-Engineers-Inc/rustest/blob/main/conformance/README.md).

## The home page timings

The home page's race and speed chart come from `python -m conformance.bench.real_timings`, which writes
`conformance/real/timings.json`. For each suite:

- **Same workers.** Both runners get the same `-n`: the CPU count, which is what `-n auto`
  gives, with pytest running through pytest-xdist. marshmallow and jsonschema get one worker
  for both: xdist cannot run marshmallow (its test ids include the current time), and
  jsonschema has a test that depends on order.
- **First run.** Every `__pycache__` and both runners' caches are deleted first.
- **After one edit.** A comment is appended to one test file and the same runner runs again
  with its caches in place.
- Each runner does both runs before the other starts. Each figure is a single wall-clock
  reading on the machine named under the chart.

## Measuring conditions

Stated rather than implied, because they bound what the absolute seconds mean:

- **The machine is not idle and cannot be made idle.** A container backend holds roughly
  1.5 cores throughout and a browser about 0.5, measured immediately before the sweep. That
  is a tax on **both** columns, so the ratios are sound while the absolute seconds are an
  upper bound on what the hardware can do.
- Every target's virtualenv was reinstalled from wheels built from the measured tree, and
  each was verified by the target's *own* interpreter to be importing the compiled extension
  under test, so no row is measuring a stale build.
- One target is pinned to `-n 1` for correctness, not for speed: jsonschema has a proven
  import-order dependency. The pin costs it roughly a third of its wall clock, and that cost
  is visible in its row.

## Getting the most out of it

- **Use the worker pool.** `-n` defaults to 4, capped by CPU count. Work is distributed by
  file. With an explicit `-n`, a file that alone outweighs its share of the pool is cut into
  slices that run on several workers, by the last run's recorded call times or, on a first
  run, evenly by test count; without `-n` every file stays whole, so a suite concentrated in
  one enormous file cannot be parallelised past it. File granularity is what limits
  cachetools in the table above.
- **Use `--lf` while iterating.** As in pytest, `--lf` does not import the files that hold
  no remembered failure. Their directories are still collected, so their `conftest.py` files
  are imported, as pytest imports them; the file walk still covers the whole suite.
  `python -m conformance.bench.bench --lf` times it against a full run. Two caveats:
  - The skip needs a failure in a module-level test. When every remembered failure is a
    class's method, pytest imports every file, and so does rustest.
  - Which files to skip is predicted from the remembered ids and checked once the failing
    files are collected. When the prediction is wrong, because a failing test was renamed
    or removed since, the run starts again with the right answer, and the files the first
    attempt collected are imported twice.

  Paired with [`--llm`](llm-output.md) this is the tight loop that agent tooling wants.
- **`--cov` is opt-in and costs nothing when off.** Coverage runs through `sys.monitoring`
  rather than a plugin; a run that does not ask for it registers no monitoring tool at all.
- **Reduce your own body time first.** If the framework-share table says your suite is 95%
  body, profile the bodies. That is not a rustest limitation, it is arithmetic.

## Reproducing this

Everything above is regenerated by the repository's own conformance harness:

```bash
# The generated-suite benchmarks (--quick for the smallest size only);
# writes conformance/bench_results.json
uv run python -m conformance.bench.bench

# One real-world target, or every target in conformance/real/
uv run python -m conformance --real sqlparse
uv run python -m conformance --real all
```

`--real all` runs every target the harness knows, which is more than the sixteen in the
table above.

The `--real` sweep clones each target at its pinned revision, builds a wheel for that
target's interpreter, runs both runners sequentially, and grades node ids and outcome counts
against pytest's *before* reporting a time, so a fast run that got a different answer is
reported as a divergence rather than as a win.
