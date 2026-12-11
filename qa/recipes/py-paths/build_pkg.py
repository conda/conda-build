"""Build step: compare conda-build's Python path variables with Python's own, then install."""

import os
import subprocess
import sys
import sysconfig
from pathlib import Path

prefix = Path(sys.prefix)


def same(left, right):
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(
        os.path.normpath(right)
    )


def rel(path):
    return Path(os.path.relpath(path, prefix)).as_posix()


problems = []
for variable, key in (("STDLIB_DIR", "stdlib"), ("SP_DIR", "purelib")):
    got, want = os.environ[variable], sysconfig.get_path(key)
    print(f"QA-PATHS {variable}={rel(got)} (Python reports {rel(want)})")
    if not same(got, want):
        problems.append(f"{variable} is {got}, Python reports {want}")
    if not Path(got).is_dir():
        problems.append(f"{variable} does not exist: {got}")

if not (Path(os.environ["STDLIB_DIR"]) / "os.py").is_file():
    problems.append("os.py is not in STDLIB_DIR")

include = Path(sysconfig.get_path("include"))
header = include / "Python.h"
print(f"QA-PATHS headers={rel(include)} (Python.h {'found' if header.is_file() else 'MISSING'})")
if not header.is_file():
    problems.append(f"Python.h is not in {include}")

if problems:
    sys.exit("\n".join(problems))

subprocess.check_call(
    [sys.executable, "-m", "pip", "install", "./src", "-vv", "--no-deps", "--no-build-isolation"]
)
