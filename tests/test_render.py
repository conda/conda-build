# Copyright (C) 2014 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import json
import logging
import os
import re
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from conda.base.context import context
from conda.core.subdir_data import SubdirData
from conda.exceptions import PackagesNotFoundError
from conda.models.channel import Channel
from conda.models.match_spec import MatchSpec

from conda_build.api import get_output_file_paths
from conda_build.render import (
    _simplify_to_exact_constraints,
    execute_download_actions,
    find_pkg_dir_or_file_in_pkgs_dirs,
    get_env_dependencies,
    get_pin_from_build,
    open_recipe,
    render_recipe,
)
from conda_build.utils import CONDA_PACKAGE_EXTENSION_V1, on_linux

from .utils import metadata_path

if TYPE_CHECKING:
    from pathlib import Path

    from conda_build.config import Config
    from conda_build.metadata import MetaData


@pytest.mark.parametrize(
    "build",
    [
        pytest.param({"noarch": "python"}, id="noarch"),
        pytest.param({"noarch_python": True}, id="noarch_python"),
    ],
)
def test_noarch_output(build, testing_metadata):
    testing_metadata.meta["build"].update(build)
    output = get_output_file_paths(testing_metadata)
    assert os.path.sep + "noarch" + os.path.sep in output[0]


def test_reduce_duplicate_specs(testing_metadata):
    testing_metadata.meta["requirements"] = {
        "build": ["exact", "exact 1.2.3 1", "exact >1.0,<2"],
        "host": ["exact", "exact 1.2.3 1"],
    }
    _simplify_to_exact_constraints(testing_metadata)
    simplified = testing_metadata.meta["requirements"]

    assert simplified["build"] == simplified["host"]
    assert len(simplified["build"]) == 1
    assert "exact 1.2.3 1" in simplified["build"]


def test_pin_run_as_build_preserve_string(testing_metadata):
    m = testing_metadata
    m.config.variant["pin_run_as_build"]["pkg"] = {"max_pin": "x.x"}
    dep = get_pin_from_build(m, "pkg * somestring*", {"pkg": "1.2.3 somestring_h1234"})
    assert dep == "pkg >=1.2.3,<1.3.0a0 somestring*"


@pytest.mark.parametrize("package", ["missing", MatchSpec("missing")])
@pytest.mark.parametrize("permit_unsatisfiable_variants", [False, True])
def test_missing_package_specs(
    testing_metadata: MetaData,
    monkeypatch: pytest.MonkeyPatch,
    package: str | MatchSpec,
    permit_unsatisfiable_variants: bool,
):
    testing_metadata.meta["requirements"]["host"] = ["missing"]
    error = PackagesNotFoundError([package])
    # Older conda versions do not expose package specs on the exception.
    error.packages = [package]

    def missing_packages(*args, **kwargs):
        raise error

    monkeypatch.setattr(
        "conda_build.render.environ.get_package_records", missing_packages
    )

    if permit_unsatisfiable_variants:
        assert get_env_dependencies(
            testing_metadata,
            "host",
            testing_metadata.config.variant,
            permit_unsatisfiable_variants=True,
        ) == (["missing"], [], "missing")
    else:
        with pytest.raises(PackagesNotFoundError) as exc:
            get_env_dependencies(
                testing_metadata, "host", testing_metadata.config.variant
            )
        assert exc.value is error


@pytest.mark.parametrize(
    "create_package,subdir,is_file,files_only",
    [
        pytest.param(False, None, None, None, id="not found"),
        pytest.param(True, None, False, False, id="directory"),
        pytest.param(True, None, False, True, id="on demand"),
        pytest.param(True, "magic", False, True, id="on demand, different subdir"),
        pytest.param(True, None, True, None, id="file"),
    ],
)
def test_find_package(
    testing_metadata: MetaData,
    tmp_path: Path,
    create_package: bool,
    subdir: str | None,
    is_file: bool,
    files_only: bool,
):
    """
    Testing our ability to find the package directory or archive.

    The find_pkg_dir_or_file_in_pkgs_dirs function will scan the various
    locations where packages may exist locally and returns the full package path
    if found.
    """
    # setup
    distribution = uuid4().hex[:20]
    testing_metadata.config.croot = tmp_path
    host_cache = tmp_path / testing_metadata.config.host_subdir
    host_cache.mkdir()
    subdir = subdir or testing_metadata.config.host_subdir
    other_cache = tmp_path / subdir
    other_cache.mkdir(exist_ok=True)

    # generate a dummy package as needed
    package = None
    if create_package:
        # generate dummy package
        if is_file:
            (host_cache / (distribution + CONDA_PACKAGE_EXTENSION_V1)).touch()
        else:
            info = host_cache / distribution / "info"
            info.mkdir(parents=True)
            (info / "index.json").write_text(json.dumps({"subdir": subdir}))

        # expected package path
        if is_file or files_only:
            package = other_cache / (distribution + CONDA_PACKAGE_EXTENSION_V1)
        else:
            package = other_cache / distribution

    # attempt to find the package and check we found the expected path
    found = find_pkg_dir_or_file_in_pkgs_dirs(
        distribution,
        testing_metadata,
        files_only=files_only,
    )
    assert package is found is None or package.samefile(found)


def test_download_solved_package_with_missing_channel(
    testing_metadata: MetaData,
    offline_cross_python_channel: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    cache = tmp_path / "pkgs"
    testing_metadata.config.channel_urls = [
        (tmp_path / "missing-channel").as_uri(),
        offline_cross_python_channel,
    ]
    monkeypatch.setattr(context, "_pkgs_dirs", (str(cache),))
    monkeypatch.setattr(context, "_channels", (offline_cross_python_channel,))
    monkeypatch.setattr(context, "allow_non_channel_urls", False)
    record = next(
        SubdirData(Channel(f"{offline_cross_python_channel}/noarch")).query("pip")
    )

    package, dist = execute_download_actions(testing_metadata, [record], "host")[record]

    assert dist == "pip-24.0-h_mock_0"
    assert (cache / "pip-24.0-h_mock_0.tar.bz2").samefile(package)


def test_open_recipe(tmp_path: Path):
    path = tmp_path / "missing"
    with pytest.raises(
        SystemExit,
        match=rf"Error: non-existent: {re.escape(str(path))}",
    ):
        with open_recipe(path):
            pass

    (path := tmp_path / "bad.ext").touch()
    with pytest.raises(
        SystemExit,
        match=rf"Error: non-recipe: {re.escape(str(path))}",
    ):
        with open_recipe(path):
            pass


@pytest.mark.benchmark
def test_render_recipe(benchmark, testing_config: Config) -> None:
    recipes = benchmark(
        render_recipe, metadata_path / "_render_recipe", config=testing_config
    )

    if on_linux:
        assert len(recipes) == 48
    else:
        assert len(recipes) == 16


def test_distribute_variants_numpy_from_cbc_seen_by_selectors(
    tmp_path: Path, testing_config: Config, caplog: pytest.LogCaptureFixture
) -> None:
    """config.variant must be set before extract_* helpers; they call get_selectors."""
    recipe = tmp_path / "recipe"
    recipe.mkdir()
    (recipe / "meta.yaml").write_text(
        """
package:
  name: test_cbc_numpy_warn
  version: "1.0"

build:
  number: 0

requirements:
  run:
    - python
""".lstrip(),
        encoding="utf-8",
    )
    (recipe / "conda_build_config.yaml").write_text(
        """
numpy:
  - "1.26"
python:
  - "3.12"
""".lstrip(),
        encoding="utf-8",
    )
    testing_config.verbose = True
    testing_config.croot = tmp_path
    caplog.set_level(logging.WARNING)

    render_recipe(recipe, config=testing_config)

    assert "No numpy version specified" not in caplog.text
