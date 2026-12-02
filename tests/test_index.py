# Copyright (C) 2014 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

from pathlib import Path

import pytest
from conda.base.context import context
from conda.common.path import url_to_path

from conda_build.index import get_build_index


@pytest.mark.benchmark
def test_get_build_index(benchmark, offline_python_channel: str) -> None:
    channel = Path(url_to_path(offline_python_channel))
    index, _, _ = benchmark(
        get_build_index,
        subdir=context.subdir,
        bldpkgs_dir=str(channel / context.subdir),
        output_folder=str(channel),
        clear_cache=True,
        omit_defaults=True,
        channel_urls=["local"],
    )
    assert {record.name for record in index} == {"python", "pip"}
