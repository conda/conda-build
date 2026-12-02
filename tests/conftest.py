# Copyright (C) 2014 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import warnings
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from conda.base.context import context, reset_context
from conda.common.compat import on_mac, on_win
from conda.testing.fixtures import http_test_server as http_test_server
from conda.testing.fixtures import path_factory as path_factory
from conda.utils import url_path
from conda_index.api import update_index
from filelock import FileLock, Timeout

import conda_build
import conda_build.config
import conda_build.environ
from conda_build.config import (
    Config,
    _get_or_merge_config,
    _src_cache_root_default,
    conda_pkg_format_default,
    enable_static_default,
    error_overdepending_default,
    error_overlinking_default,
    filename_hashing_default,
    no_rewrite_stdout_env_default,
)
from conda_build.metadata import MetaData
from conda_build.utils import check_call_env, copy_into, prepend_bin_path
from conda_build.variants import get_default_variant

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pytest import FixtureRequest, MonkeyPatch


# pip 26.2 bundles distlib's overly strict resource-path check on Windows.
# https://github.com/pypa/distlib/issues/263
# Remove once defaults provides pip 26.3.
WINDOWS_PIP_SPEC = "pip <26.2"


@pytest.fixture(autouse=True)
def constrain_pip_on_windows(monkeypatch: MonkeyPatch):
    if not on_win:
        return

    install_actions = conda_build.environ._install_actions

    def install_actions_with_pip_constraint(prefix, index, specs, **kwargs):
        specs = [WINDOWS_PIP_SPEC if str(spec) == "pip" else spec for spec in specs]
        return install_actions(prefix, index, specs, **kwargs)

    monkeypatch.setattr(
        conda_build.environ, "_install_actions", install_actions_with_pip_constraint
    )


@pytest.hookimpl
def pytest_report_header(config: pytest.Config):
    # ensuring the expected development conda is being run
    expected = Path(__file__).parent.parent / "conda_build" / "__init__.py"
    assert expected.samefile(conda_build.__file__)
    return f"conda_build.__file__: {conda_build.__file__}"


@pytest.fixture(scope="function")
def testing_workdir(monkeypatch: MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """Create a workdir in a safe temporary folder; cd into dir above before test, cd out after

    :param tmpdir: py.test fixture, will be injected
    :param request: py.test fixture-related, will be injected (see pytest docs)
    """
    saved_path = Path.cwd()
    monkeypatch.chdir(tmp_path)

    # temporary folder for profiling output, if any
    prof = tmp_path / "prof"
    prof.mkdir(parents=True)

    yield str(tmp_path)

    # if the original CWD has a prof folder, copy any new prof files into it
    if (saved_path / "prof").is_dir() and prof.is_dir():
        for file in prof.glob("*.prof"):
            copy_into(str(file), str(saved_path / "prof" / file.name))


@pytest.fixture
def local_python_source(tmp_path: Path) -> Path:
    """Provide a writable Python project for packaging tests without PyPI."""
    source = tmp_path / "python-source"
    shutil.copytree(Path(__file__).parent / "test-recipes" / "test-package", source)
    shutil.copyfile(Path(__file__).parents[1] / "LICENSE", source / "LICENSE")
    return source


@pytest.fixture(scope="function")
def testing_homedir() -> Iterator[Path]:
    """Create a temporary testing directory in the users home directory; cd into dir before test, cd out after."""
    saved = Path.cwd()
    try:
        with tempfile.TemporaryDirectory(dir=Path.home(), prefix=".pytest_") as home:
            os.chdir(home)

            yield home

            os.chdir(saved)
    except OSError:
        pytest.xfail(
            f"failed to create temporary directory () in {'%HOME%' if on_win else '${HOME}'} "
            "(tmpfs inappropriate for xattrs)"
        )


@pytest.fixture(scope="function")
def testing_config(testing_workdir, warm_package_cache):
    def boolify(v):
        return v == "true"

    testing_config_kwargs = dict(
        croot=testing_workdir,
        anaconda_upload=False,
        verbose=True,
        activate=False,
        debug=False,
        test_run_post=False,
        # These bits ensure that default values are used instead of any
        # present in ~/.condarc
        filename_hashing=filename_hashing_default,
        _src_cache_root=_src_cache_root_default,
        error_overlinking=boolify(error_overlinking_default),
        error_overdepending=boolify(error_overdepending_default),
        enable_static=boolify(enable_static_default),
        no_rewrite_stdout_env=boolify(no_rewrite_stdout_env_default),
        conda_pkg_format=conda_pkg_format_default,
        # Use template environment for faster test env creation when available
        test_env_template=str(warm_package_cache) if warm_package_cache else None,
    )

    if on_mac and "CONDA_BUILD_SYSROOT" in os.environ:
        var_dict = {
            "CONDA_BUILD_SYSROOT": [os.environ["CONDA_BUILD_SYSROOT"]],
        }
    else:
        var_dict = None

    result = Config(variant=var_dict, **testing_config_kwargs)
    result._testing_config_kwargs = testing_config_kwargs
    assert result.no_rewrite_stdout_env is False
    assert result._src_cache_root is None
    assert result.src_cache_root == testing_workdir
    return result


@pytest.fixture(scope="function", autouse=True)
def default_testing_config(testing_config, monkeypatch, request):
    """Monkeypatch get_or_merge_config to use testing_config by default

    This requests fixture testing_config, thus implicitly testing_workdir, too.
    """

    # Allow single tests to disable this fixture even if outer scope adds it.
    if "no_default_testing_config" in request.keywords:
        return

    def get_or_merge_testing_config(config, variant=None, **kwargs):
        if not config:
            # If no existing config, override kwargs that are None with testing config defaults.
            # (E.g., "croot" is None if called via "(..., *args.__dict__)" in cli.main_build.)
            kwargs.update(
                {
                    key: value
                    for key, value in testing_config._testing_config_kwargs.items()
                    if kwargs.get(key) is None
                }
            )
        return _get_or_merge_config(config, variant, **kwargs)

    monkeypatch.setattr(
        conda_build.config,
        "_get_or_merge_config",
        get_or_merge_testing_config,
    )


@pytest.fixture(scope="function")
def testing_metadata(request: FixtureRequest, testing_config: Config) -> MetaData:
    d = defaultdict(dict)
    d["package"]["name"] = request.function.__name__
    d["package"]["version"] = "1.0"
    d["build"]["number"] = "1"
    d["build"]["entry_points"] = []
    d["requirements"]["build"] = []
    d["requirements"]["run"] = []
    d["test"]["commands"] = ['echo "A-OK"', "exit 0"]
    d["about"]["home"] = "sweet home"
    d["about"]["license"] = "contract in blood"
    d["about"]["summary"] = "a test package"
    d["about"]["tags"] = ["a", "b"]
    d["about"]["identifiers"] = "a"
    testing_config.variant = get_default_variant(testing_config)
    testing_config.variants = [testing_config.variant]
    return MetaData.fromdict(d, config=testing_config)


@pytest.fixture(scope="function")
def testing_env(testing_workdir, request, monkeypatch):
    env_path = os.path.join(testing_workdir, "env")

    check_call_env(
        [
            "conda",
            "create",
            "-yq",
            "-p",
            env_path,
            "python={}".format(".".join(sys.version.split(".")[:2])),
        ]
    )
    monkeypatch.setenv(
        "PATH",
        prepend_bin_path(os.environ.copy(), env_path, prepend_prefix=True)["PATH"],
    )
    # cleanup is done by just cleaning up the testing_workdir
    return env_path


@pytest.fixture(
    scope="function",
    params=[
        pytest.param({}, id="default MACOSX_DEPLOYMENT_TARGET"),
        pytest.param(
            {"MACOSX_DEPLOYMENT_TARGET": ["10.9"]},
            id="override MACOSX_DEPLOYMENT_TARGET",
        ),
    ]
    if on_mac
    else [
        pytest.param({}, id="no MACOSX_DEPLOYMENT_TARGET"),
    ],
)
def variants_conda_build_sysroot(monkeypatch, request):
    if not on_mac:
        return {}

    # if we do not speciy a custom sysroot, we get what the
    # current SDK has
    if "CONDA_BUILD_SYSROOT" not in os.environ:
        monkeypatch.setenv(
            "CONDA_BUILD_SYSROOT",
            subprocess.run(
                ["xcrun", "--sdk", "macosx", "--show-sdk-path"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip(),
        )

        mdt = subprocess.run(
            ["xcrun", "--sdk", "macosx", "--show-sdk-version"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    else:
        # custom sysroots always have names like MacOSX<version>.sdk
        mdt = (
            os.path.basename(os.environ["CONDA_BUILD_SYSROOT"])
            .replace("MacOSX", "")
            .replace(".sdk", "")
        )

    monkeypatch.setenv("MACOSX_DEPLOYMENT_TARGET", mdt)

    return request.param


@pytest.fixture(scope="session")
def worker_package_cache(
    request: FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    """Give parallel workers private primary package caches for repodata."""
    if not hasattr(request.config, "workerinput"):
        yield
        return

    pkgs_dirs = (str(tmp_path_factory.mktemp("pkgs")), *context.pkgs_dirs)
    try:
        # The monkeypatch fixture is function-scoped, so this session-scoped
        # fixture needs its own patcher to restore the environment at teardown.
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setenv("CONDA_PKGS_DIRS", ",".join(pkgs_dirs))
            reset_context()
            yield
    finally:
        reset_context()


@pytest.fixture(scope="session", autouse=True)
def warm_package_cache(
    tmp_path_factory: pytest.TempPathFactory, worker_package_cache
) -> Path | None:
    """Pre-warm the conda package cache and create a template environment.

    Creates a persistent template environment with commonly-used packages
    (Python, pip, setuptools, expat) that ``create_env`` can clone from via
    ``conda create --clone`` instead of running a full solve.

    Under pytest-xdist, every worker enters this session-scoped fixture; the
    template is therefore created under the *shared* xdist base directory
    (``tmp_path_factory.getbasetemp().parent``) and guarded by a file lock so
    only the first worker actually invokes ``conda create``. The remaining
    workers wait on the lock and reuse the leader's template. Each worker's
    primary writable package cache is isolated by ``worker_package_cache`` before
    template creation.

    Returns:
        Path to the template environment, or None if creation failed.
    """
    shared_base = tmp_path_factory.getbasetemp().parent
    shared_base.mkdir(parents=True, exist_ok=True)
    template_env = shared_base / "warm_template_env"
    lock_path = shared_base / "warm_template_env.lock"
    ready_marker = template_env / ".conda-build-template-ready"

    def _have_ready_template() -> bool:
        return template_env.is_dir() and ready_marker.is_file()

    try:
        with FileLock(str(lock_path), timeout=600):
            if _have_ready_template():
                return template_env

            if template_env.exists():
                shutil.rmtree(template_env, ignore_errors=True)

            try:
                subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "conda",
                        "create",
                        "-p",
                        str(template_env),
                        "python",
                        WINDOWS_PIP_SPEC if on_win else "pip",
                        "setuptools",
                        "expat",
                        "-y",
                        "-q",
                        "--no-shortcuts",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            except subprocess.CalledProcessError as e:
                warnings.warn(f"Failed to create template environment: {e.stderr}")
                return None

            ready_marker.touch()
            return template_env
    except Timeout:
        if _have_ready_template():
            return template_env
        warnings.warn(
            "Timed out waiting for warm_package_cache template; "
            "tests will create envs from scratch.",
        )
        return None


@pytest.fixture(scope="session")
def conda_build_test_recipe_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Clone conda_build_test_recipe.

    This exposes the special dummy package "source code" used to test various git/svn/local recipe configurations.
    """
    # clone conda_build_test_recipe locally
    repo = tmp_path_factory.mktemp("conda_build_test_recipe", numbered=False)
    subprocess.run(
        ["git", "clone", "https://github.com/conda/conda_build_test_recipe", str(repo)],
        check=True,
    )
    return repo


@pytest.fixture
def conda_build_test_recipe_envvar(
    conda_build_test_recipe_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    """Exposes the cloned conda_build_test_recipe as an environment variable."""
    name = "CONDA_BUILD_TEST_RECIPE_PATH"
    monkeypatch.setenv(name, str(conda_build_test_recipe_path))
    return name


@pytest.fixture(scope="session")
def empty_channel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create a temporary, empty conda channel."""
    channel = tmp_path_factory.mktemp("empty_channel", numbered=False)
    update_index(channel)
    return channel


def _write_fake_conda_package(
    subdir_path: str, name: str, version: str, subdir: str
) -> None:
    """Write a minimal, fake ``.tar.bz2`` conda package containing nothing but an
    ``info/index.json``. conda-build's dependency resolution during render/finalize
    only ever inspects package *metadata* to compute variant hashes/pins -- it never
    downloads or extracts the resulting packages -- so a real interpreter, compiler,
    or payload of any kind is unnecessary here."""
    index_json = {
        "name": name,
        "version": version,
        "build": "h_mock_0",
        "build_number": 0,
        "depends": [],
        "subdir": subdir,
        "timestamp": 0,
    }
    data = json.dumps(index_json).encode("utf-8")
    fname = f"{name}-{version}-h_mock_0.tar.bz2"
    with tarfile.open(os.path.join(subdir_path, fname), "w:bz2") as tf:
        info = tarfile.TarInfo(name="info/index.json")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))


def _write_fake_conda_package_with_files(
    subdir_path: str,
    name: str,
    version: str,
    subdir: str,
    *,
    build: str,
    depends: list[str],
    files: dict[str, str],
    noarch: str | None = None,
) -> None:
    """Write a fake ``.tar.bz2`` that conda can install, not only solve against.

    ``files`` maps paths relative to the prefix to their contents.
    """
    index_json = {
        "name": name,
        "version": version,
        "build": build,
        "build_number": 0,
        "depends": depends,
        "subdir": subdir,
        "timestamp": 0,
    }
    if noarch:
        index_json["noarch"] = noarch

    archive_files = {
        "info/index.json": json.dumps(index_json).encode("utf-8"),
    }
    paths = []
    for relpath, content in files.items():
        data = content.encode("utf-8")
        archive_files[relpath] = data
        paths.append(
            {
                "_path": relpath,
                "path_type": "hardlink",
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_in_bytes": len(data),
            }
        )
    archive_files["info/paths.json"] = json.dumps(
        {"paths_version": 1, "paths": paths}
    ).encode("utf-8")
    archive_files["info/files"] = "\n".join(files).encode("utf-8")

    fname = f"{name}-{version}-{build}.tar.bz2"
    with tarfile.open(os.path.join(subdir_path, fname), "w:bz2") as tf:
        for archive_path, data in archive_files.items():
            info = tarfile.TarInfo(name=archive_path)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


@pytest.fixture
def offline_cross_python_channel(tmp_path, testing_config):
    """Provide target Python packages and separate build and host dependencies."""
    channel_dir = tmp_path / "offline-cross-channel"
    # conda_index expects a channel root that at least contains `noarch/`
    noarch_path = channel_dir / "noarch"
    noarch_path.mkdir(parents=True)
    _write_fake_conda_package(str(noarch_path), "pip", "24.0", "noarch")

    build_subdir = testing_config.build_subdir
    target_subdir = "osx-64" if build_subdir.startswith("linux-") else "linux-64"
    for subdir, name in ((build_subdir, "build-only"), (target_subdir, "host-only")):
        subdir_path = channel_dir / subdir
        subdir_path.mkdir()
        _write_fake_conda_package(str(subdir_path), name, "1.0", subdir)
    for version in ("3.10", "3.11"):
        _write_fake_conda_package(
            str(channel_dir / target_subdir), "python", version, target_subdir
        )
    update_index(str(channel_dir))
    return url_path(str(channel_dir))


@pytest.fixture
def offline_python_channel(tmp_path, testing_config):
    """Installable Python 3.10 and 3.11 packages for the host platform."""
    channel_dir = tmp_path / "offline-python-channel"
    # conda_index requires noarch/. conda also injects a pip dependency on python.
    noarch_path = channel_dir / "noarch"
    noarch_path.mkdir(parents=True)
    _write_fake_conda_package_with_files(
        str(noarch_path),
        "pip",
        "24.0",
        "noarch",
        build="py_0",
        depends=[],
        files={"share/pip-mock/.keep": ""},
        noarch="generic",
    )
    host_subdir = testing_config.host_subdir
    subdir_path = channel_dir / host_subdir
    subdir_path.mkdir()
    for version in ("3.10", "3.11"):
        _write_fake_conda_package_with_files(
            str(subdir_path),
            "python",
            version,
            host_subdir,
            build="h_mock_0",
            depends=[],
            files={"share/python-mock/.keep": ""},
        )
    update_index(str(channel_dir))
    return url_path(str(channel_dir))


@pytest.fixture
def offline_mingw_sysroot_channel(tmp_path):
    channel_dir = tmp_path / "offline-mingw-channel"
    noarch_path = channel_dir / "noarch"
    noarch_path.mkdir(parents=True)

    _write_fake_conda_package_with_files(
        str(noarch_path),
        "m2w64-sysroot_win-64",
        "1.0",
        "noarch",
        build="h_unix_0",
        depends=["__unix"],
        files={"x86_64-w64-mingw32/.keep": ""},
        noarch="generic",
    )
    _write_fake_conda_package_with_files(
        str(noarch_path),
        "m2w64-sysroot_win-64",
        "1.0",
        "noarch",
        build="h_win_0",
        depends=["__win"],
        files={"Library/.keep": ""},
        noarch="generic",
    )
    update_index(str(channel_dir))
    return url_path(str(channel_dir))
