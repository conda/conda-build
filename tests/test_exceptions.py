# Copyright (C) 2014 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import pytest

from conda_build.exceptions import (
    OverDependingError,
    OverLinkingError,
    RunPathError,
)


@pytest.mark.parametrize(
    "error_type", [OverLinkingError, OverDependingError, RunPathError]
)
def test_post_build_error_formatting(error_type):
    errors = ["lib/example.so not found"]
    exc = error_type(errors)

    assert errors[0] in str(exc)
    assert str(exc) in repr(exc)
