# conda-build 26.11.0 release candidate QA

This branch runs the manual QA checks from the
[26.11.0 release issue](https://github.com/conda/conda-build/issues/6274) on
GitHub-hosted runners, for the platforms that were not tested by hand: Linux
x86-64, Linux ARM64, Windows x86-64 and Windows ARM64.

It shares no history with `main` and holds no conda-build source. Each job
installs the candidate from the release candidate channel into a fresh
environment and runs `qa/run_qa.py` with it. The script:

- checks the installed version, build and package hash, and runs `pip check`
- builds and tests a v0 noarch Python recipe, a v0 compiled recipe and a v1 recipe
- on Windows x86-64 with Python 3.15, builds a Python package while comparing
  conda-build's `STDLIB_DIR` and `SP_DIR` with what Python reports, then builds
  and installs a legacy `noarch_python` package so its generated `link.py` runs

Each job writes its results to the run summary and uploads its logs.

The branch can be deleted once 26.11.0 is released.
