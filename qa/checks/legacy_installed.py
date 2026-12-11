"""Run inside an environment that installed qa-legacy-noarch through its link.py."""

import os
import sys
import sysconfig
from pathlib import Path

import qa_legacy_noarch

purelib = os.path.abspath(sysconfig.get_path("purelib"))
module = os.path.abspath(qa_legacy_noarch.__file__)
print("QA-PATHS linked module=" + Path(os.path.relpath(module, sys.prefix)).as_posix())
if not os.path.normcase(module).startswith(os.path.normcase(purelib) + os.sep):
    sys.exit(f"{module} is outside {purelib}")
