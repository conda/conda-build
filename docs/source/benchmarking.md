# Benchmarking

Conda-build measures benchmark tests with
[pytest-benchmark](https://pytest-benchmark.readthedocs.io/en/stable/) and reports
CI measurements to Bencher when the repository has a project and upload key.
Local runs produce JSON without contacting Bencher.

## Run benchmarks locally

From the existing repository checkout, create an environment matching the Linux
CI job's Python version and requirement files:

```bash
conda create --yes -n conda-build-benchmarks --override-channels -c defaults \
  --file tests/requirements.txt \
  --file tests/requirements-Linux.txt \
  --file tests/requirements-ci.txt \
  python=3.14
conda activate conda-build-benchmarks
python -m pip install --no-deps --no-build-isolation -e .
PYTHONHASHSEED=0 python -m pytest -o addopts= -m benchmark \
  --benchmark-json benchmark_results.json
```

The CI requirement file includes pytest-benchmark. The Linux requirements
include platform tools, so use Ubuntu 26.04 to match CI. These
requirements are version constraints, not a lockfile. Record the resolved
packages with `conda list --explicit` when sharing a reproduction.

The `-o addopts=` option clears the ordinary suite's coverage and duration-tracking
options. Run benchmarks in one process without coverage or parallel
workers. Append a test path or `-k` expression for a smaller selection. The
initial suite has six test functions and eleven parameterised cases covering
recipe rendering, build indexes, selectors, installed-package lookup, variant
conversion, and subpackage pins. The build-index case uses a local offline
channel, with no network access in the timed operation.

Keep the machine, Python version, dependencies, input data, and cache state the
same when comparing revisions. Preserve edits in your existing checkout before
switching revisions. CI performs the base/head comparison described below in
its disposable checkout. A local result from another machine is useful for
investigation, but belongs to a separate performance history.

The JSON is ignored by Git. Before sharing local results or dependency lists,
review their hostnames, commit metadata, paths, and package URLs for private
information.

## Write useful benchmarks

Mark the test with `@pytest.mark.benchmark` and pass the operation to the
`benchmark` fixture. A marker alone selects a test but does not produce a
pytest-benchmark measurement. Keep fixture construction and result assertions
outside the timed operation unless that work is what the benchmark measures.

Use fixed local inputs and stable parameter IDs. Check the returned result so
an accidental no-op cannot appear as an improvement. Name benchmarks after
the operation and workload, and change the name when the timed work or inputs
change enough to make older measurements incomparable.

State whether a cache-sensitive case is cold or warm. Reset mutable state
between rounds. Use
[`benchmark.pedantic`](https://pytest-benchmark.readthedocs.io/en/stable/pedantic.html)
with a setup callable and one iteration per round when each operation needs
fresh state. Keep downloads and channel resolution outside timing when measuring
local processing. For end-to-end cases that intentionally include them, treat
network and cache changes as possible causes of timing changes.

## Understand CI results

`linux-benchmarks` in the Tests workflow runs on Ubuntu 26.04 with Python 3.14
and `PYTHONHASHSEED=0`. Pull requests measure the event's exact base and head
commits sequentially on the same runner. Both use the head revision's resolved
dependencies, tests, and pytest configuration. CI restores the head's `tests`
and `pyproject.toml` while measuring the base, then restores the head source.
A base failure discards its incomplete JSON and still permits head measurement.

```text
Tests workflow                         Track Benchmarks workflow
read-only checkout                     workflow_run on the default branch
    |                                      |
base then head measurements                 | upload credentials
    |                                      |
benchmark-results-v3 -----------------> validate data -> Bencher
```

The flat `benchmark-results-v3` artifact is retained for seven days. It contains
`benchmark_results.json`, `baseline_results.json` for successful PR base runs,
`event.json`, and `runner_metadata.json`, plus the resolved dependency inventory.
A skipped benchmark job produces no artifact. Missing base results
or different benchmark names produce a neutral comparison check and no upload.
The head JSON remains available in the producer artifact.

The separate reporter uses the
[shared conda action](https://github.com/conda/actions/blob/db55e797e8a23a8aac33d6f052e1601ad143bfd3/bencher/README.md).
It reads fixed JSON filenames and validates the commits, PR metadata, benchmark
names, runner label, CPU model, architecture, and Python version. It skips stale
PR heads and never checks out or executes code from the producer artifact.
Only this workflow receives the Bencher key and the GitHub permissions to write
checks and PR feedback. This also supports PRs from forks.
The reporting job follows GitHub's `ubuntu-latest` image. The benchmark producer
uses the pinned Ubuntu 26.04 label. The shared action also accepts Ubuntu 24.04
for existing producers and keeps measurements from each Ubuntu release in
separate testbeds.

Once configured, PRs and pushes to `main`, `feature/**`, and release branches
ending in `.x` are uploaded. Scheduled and manually dispatched test runs retain
artifacts without uploading them. The reporter installs Bencher CLI 0.6.12 and
uses its `python_pytest` adapter to import latency measurements from JSON.

Select `pr-<number>` in Bencher for a PR comparison. Every producer run and
attempt gets a separate base branch, so PR measurements never replace the
`main` history. Testbeds identify Ubuntu version, architecture, Python
major/minor version, and CPU model. Image patch versions remain
diagnostics. They do not adjust timings or thresholds.

PR measurements initially use `pr-policy: informational`. They produce a
neutral check and do not gate merging. A neutral check says that measurements
were collected, not that performance is unchanged. Upload failures still fail
the reporting job. Once repeated runs show that the suite is stable, maintainers
can select `pr-policy: percentage` in the reporting workflow. That policy alerts
on latency increases above 25% against the matching base measurement.

Pushes maintain each branch's history with a 99% t-test and 10 to 64 prior
measurements. The 99% value is a statistical prediction level, not a 1% slowdown
allowance. New benchmarks and testbeds need enough history before they can
produce alerts. The shared action configures these thresholds automatically.

Inspect raw results, dependency changes, runner diagnostics, and repeated
measurements before changing a threshold or claiming a speedup. The same CPU
model can have different contention or cache state. Bencher wall-clock timings
start new histories and are not directly comparable with earlier CodSpeed
measurements.

## Enable reporting for the repository

A maintainer must configure Bencher and GitHub separately from merging the code.
The presence of the workflow does not mean a project or key has been created.

1. Sign in to the [Bencher console](https://bencher.dev/console), select the
   organisation, and create a project for conda-build. Copy its actual slug.
2. In that project's settings, create a project API key for CI uploads. Prefer
   this project-scoped key over a user token. Copy the key when it is shown.
3. Set the repository variable and secret in GitHub's **Settings → Secrets and
   variables → Actions**, or use the following interactive commands:

   ```bash
   gh variable set BENCHER_PROJECT_SLUG --repo conda/conda-build
   gh secret set BENCHER_API_KEY --repo conda/conda-build
   ```

   Enter the slug at the first prompt and the key at the hidden secret prompt.
   Do not put the key in command arguments, workflow files, or logs. See the
   [GitHub CLI secret instructions](https://cli.github.com/manual/gh_secret_set).
4. Merge the reporting workflow onto the default branch. GitHub only starts a
   `workflow_run` reporter once it exists there. A subsequent eligible push with
   benchmark results can begin the branch history. Confirm the first report
   appears in the intended project and review a PR's neutral comparison check.

The reporter uses `vars.BENCHER_PROJECT_SLUG` and `secrets.BENCHER_API_KEY`.
It remains disabled until the project variable is set.
Its GitHub token needs `actions: read`, `checks: write`, and
`pull-requests: write`. Keep upload credentials in the reporting workflow.
See Bencher's [GitHub Actions guide](https://bencher.dev/docs/how-to/github-actions/)
and [project key reference](https://bencher.dev/docs/api/projects/keys/) for
account setup, and the
[pinned reporter implementation](https://github.com/conda/actions/blob/db55e797e8a23a8aac33d6f052e1601ad143bfd3/bencher/report.py)
for the comparison and threshold options.
