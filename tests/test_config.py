# Copyright (C) 2014 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import os
import sys
from pathlib import Path

import pytest

from conda_build.config import Config, get_or_merge_config
from conda_build.utils import on_win, rm_rf


@pytest.fixture
def config() -> Config:
    """a tiny bit of a fixture to save us from manually creating a new Config each test"""
    return Config()


@pytest.fixture
def build_id() -> str:
    """Small support fixture for setting build id's in multiple builds which may need them"""
    return "test123"


def test_set_build_id(config, build_id):
    config.build_id = build_id
    # windows always uses the short prefix due to its limitation of 260 char paths
    if sys.platform == "win32":
        assert config.host_prefix == os.path.join(config.croot, build_id, "_h_env")
    else:
        long_prefix = os.path.join(
            config.croot, build_id, "_h_env" + "_placehold" * 25
        )[: config.prefix_length]
        assert config.host_prefix == long_prefix


def test_keep_old_work(config: Config, build_id: str, tmp_path: Path):
    config.keep_old_work = True
    config.croot = tmp_path
    config.build_id = build_id

    magic = "a_touched_file.magic"

    # empty working directory
    orig_dir = Path(config.work_dir)
    assert orig_dir.exists()
    assert not len(os.listdir(config.work_dir))

    # touch a file so working directory is not empty
    (orig_dir / magic).touch()
    assert orig_dir.exists()
    assert len(os.listdir(config.work_dir)) == 1
    assert Path(config.work_dir, magic).exists()

    config.compute_build_id("a_new_name", reset=True)

    # working directory should still exist (in new location) and have the touched file
    assert not orig_dir.exists()
    assert len(os.listdir(config.work_dir)) == 1
    assert Path(config.work_dir, magic).exists()


def test_compute_build_id_work_dir_vanished(
    config: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """
    Without a build id the work directory is ``<croot>/work``, shared by every
    process that uses the same croot. Another process may move it away between
    the check for an old work directory and the move into the new build folder.
    """
    config.croot = tmp_path
    shared_work_dir = Path(config.work_dir)
    assert shared_work_dir == tmp_path / "work"

    def rm_rf_then_lose_work_dir(path: str) -> None:
        # last call before the move, stands in for the other process
        rm_rf(path)
        shared_work_dir.rmdir()

    monkeypatch.setattr("conda_build.config.rm_rf", rm_rf_then_lose_work_dir)

    config.compute_build_id("a_new_name")

    # the build id is set and there was nothing to carry over
    assert config.build_id.startswith("a_new_name_")
    assert Path(config.work_dir) == tmp_path / config.build_id / "work"
    assert not os.listdir(config.work_dir)


@pytest.mark.skipif(on_win, reason="Windows uses only the short prefix")
def test_long_build_prefix_length(config):
    config.use_long_build_prefix = True
    config.prefix_length = 80
    assert len(config.host_prefix) == config.prefix_length
    config.prefix_length = 255
    assert len(config.host_prefix) == config.prefix_length


@pytest.mark.skipif(on_win, reason="Windows uses only the short prefix")
def test_long_test_prefix_length(config):
    # defaults to True in conda-build 3.0+
    assert config.long_test_prefix
    assert "_plac" in config.test_prefix
    config.long_test_prefix = True
    # The length of the testing prefix is reduced by 2 characters to check if the null
    # byte padding causes issues
    config.prefix_length = 80
    assert len(config.test_prefix) == config.prefix_length - 2
    config.prefix_length = 255
    assert len(config.test_prefix) == config.prefix_length - 2


def test_build_id_at_end_of_long_build_prefix(config, build_id):
    config.build_id = build_id
    assert build_id in config.host_prefix


def test_create_config_with_subdir():
    config = Config(host_subdir="steve-128")
    assert config.host_platform == "steve"
    assert config.host_subdir == "steve-128"


def test_set_platform(config):
    config.host_platform = "steve"
    arch = config.arch
    assert config.host_subdir == "steve-" + str(arch)


def test_set_subdir(config):
    config.host_subdir = "steve"
    arch = config.arch
    assert config.host_subdir == "steve-" + str(arch)
    assert config.host_platform == "steve"

    config.host_subdir = "steve-128"
    assert config.host_subdir == "steve-128"
    assert config.host_platform == "steve"
    assert config.host_arch == "128"


def test_set_bits(config):
    config.host_arch = 128
    assert config.host_subdir == config.platform + "-" + str(128)
    assert config.host_arch == 128


def test_get_or_create_config_does_not_change_passed_in_config(config):
    # arguments merged into existing configs should only affect new config, not the one that
    #    was passed in
    assert config.dirty is False
    newconfig = get_or_merge_config(config, dirty=True)
    assert newconfig.dirty is True
    assert config.dirty is False
