"""Test step: the installed module has to live in the site-packages Python reports."""

import os
import sys
import sysconfig
from pathlib import Path

import qa_py_paths

purelib = os.path.abspath(sysconfig.get_path("purelib"))
module = os.path.abspath(qa_py_paths.__file__)
print("QA-PATHS installed module=" + Path(os.path.relpath(module, sys.prefix)).as_posix())
if not os.path.normcase(module).startswith(os.path.normcase(purelib) + os.sep):
    sys.exit(f"{module} is outside {purelib}")
