# Copyright (C) 2014 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import filelock
import pytest
from conda.core.prefix_data import PrefixData
from pytest import MonkeyPatch

import conda_build.utils as utils
from conda_build.exceptions import BuildLockError


@pytest.mark.skipif(
    utils.on_win, reason="only unix has python version in site-packages path"
)
def test_get_site_packages():
    # https://github.com/conda/conda-build/issues/1055#issuecomment-250961576
    # crazy unreal python version that should show up in a second
    crazy_path = os.path.join("/dummy", "lib", "python8.2", "site-packages")
    site_packages = utils.get_site_packages("/dummy", "8.2")
    assert site_packages == crazy_path


_UNSET = object()


def _write_python_record(
    prefix: Path,
    site_packages_path=_UNSET,
    files: list[str] | None = None,
) -> None:
    """Install a fake python into ``prefix`` so PrefixData can read it back."""
    (prefix / "conda-meta").mkdir(parents=True, exist_ok=True)
    record = {
        "name": "python",
        "version": "3.15.0",
        "build": "h1234567_0_cp315",
        "build_number": 0,
        "channel": "conda-forge",
        "subdir": "noarch",
        "fn": "python-3.15.0-h1234567_0_cp315.conda",
        "files": list(files or ()),
        "paths_data": {"paths_version": 1, "paths": []},
    }
    if site_packages_path is not _UNSET:
        record["python_site_packages_path"] = site_packages_path
    (prefix / "conda-meta" / "python-3.15.0-h1234567_0_cp315.json").write_text(
        json.dumps(record)
    )


@pytest.mark.parametrize(
    "site_packages_path",
    [
        # python >=3.15 on Windows, and any relocated layout
        "lib/python/site-packages",
        # free-threaded builds
        "lib/python3.15t/site-packages",
    ],
)
def test_get_site_packages_honors_python_record(
    tmp_path: Path, site_packages_path: str
) -> None:
    """python declares its own site-packages; the version alone cannot imply it."""
    _write_python_record(tmp_path, site_packages_path)
    PrefixData._cache_.clear()

    assert utils.get_site_packages(tmp_path, "3.15") == os.path.join(
        tmp_path, *site_packages_path.split("/")
    )


def test_get_site_packages_falls_back_without_python_record(
    tmp_path: Path, mocker
) -> None:
    """Non-Windows pythons predating the field keep the stdlib-derived site-packages."""
    mocker.patch.object(utils, "on_win", False)
    _write_python_record(tmp_path)
    PrefixData._cache_.clear()

    assert utils.get_site_packages(tmp_path, "3.15") == os.path.join(
        utils.get_stdlib_dir(tmp_path, "3.15"), "site-packages"
    )


def test_get_site_packages_missing_prefix() -> None:
    """A prefix that does not exist yet must not raise."""
    assert utils.get_site_packages("", "3.15")
    assert utils.get_site_packages(os.path.join("/dummy", "nope"), "3.15")


def test_get_stdlib_dir_windows_py315_plus(mocker):
    """Windows Python >=3.15 uses lib/python per CFEP-27."""
    mocker.patch.object(utils, "on_win", True)
    assert utils.get_stdlib_dir("/prefix", "3.15") == os.path.join(
        "/prefix", "lib", "python"
    )
    assert utils.get_stdlib_dir("/prefix", "3.16") == os.path.join(
        "/prefix", "lib", "python"
    )
    assert utils.get_stdlib_dir("/prefix", "3.14") == os.path.join("/prefix", "Lib")


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (["Lib/os.py", "Lib/encodings/__init__.py"], ("Lib",)),
        (["lib/python/os.py", "lib/python/encodings/__init__.py"], ("lib", "python")),
    ],
)
def test_get_stdlib_dir_windows_uses_python_record(
    tmp_path: Path, mocker, files: list[str], expected: tuple[str, ...]
) -> None:
    """The stdlib location comes from the installed python, not the version."""
    mocker.patch.object(utils, "on_win", True)
    _write_python_record(tmp_path, files=files)
    PrefixData._cache_.clear()

    assert utils.get_stdlib_dir(tmp_path, "3.15") == os.path.join(tmp_path, *expected)


def test_get_stdlib_dir_windows_ignores_unrelated_os_py(tmp_path: Path, mocker) -> None:
    """An unrelated os.py must not be mistaken for the standard library."""
    mocker.patch.object(utils, "on_win", True)
    _write_python_record(
        tmp_path,
        files=["Lib/pkg/os.py", "Lib/encodings/__init__.py"],
    )
    PrefixData._cache_.clear()

    assert utils.get_stdlib_dir(tmp_path, "3.15") == os.path.join(
        tmp_path, "lib", "python"
    )


def test_get_stdlib_dir_windows_custom_layout(tmp_path: Path, mocker) -> None:
    """Stdlib and site-packages may live in unrelated recorded directories."""
    mocker.patch.object(utils, "on_win", True)
    _write_python_record(
        tmp_path,
        "custom/site-packages",
        files=["custom/stdlib/os.py", "custom/stdlib/encodings/__init__.py"],
    )
    PrefixData._cache_.clear()

    assert utils.get_stdlib_dir(tmp_path, "3.15") == os.path.join(
        tmp_path, "custom", "stdlib"
    )
    assert utils.get_site_packages(tmp_path, "3.15") == os.path.join(
        tmp_path, "custom", "site-packages"
    )


def test_get_python_paths_existing_prefix_without_python(
    tmp_path: Path, mocker
) -> None:
    """A prefix with no python record keeps the fallback layouts."""
    mocker.patch.object(utils, "on_win", True)
    (tmp_path / "conda-meta").mkdir()
    PrefixData._cache_.clear()

    assert utils.get_stdlib_dir(tmp_path, "3.15") == os.path.join(
        tmp_path, "lib", "python"
    )
    assert utils.get_site_packages(tmp_path, "3.15") == os.path.join(
        tmp_path, "Lib", "site-packages"
    )


@pytest.mark.parametrize("py_ver", ["3.14", "3.15", "3.16"])
@pytest.mark.parametrize(
    "site_packages_path",
    [pytest.param(_UNSET, id="missing"), pytest.param(None, id="null")],
)
def test_get_site_packages_windows_uses_lib_without_path(
    tmp_path: Path, mocker, py_ver: str, site_packages_path
) -> None:
    """A missing or null python_site_packages_path uses the CEP-17 default."""
    mocker.patch.object(utils, "on_win", True)
    _write_python_record(tmp_path, site_packages_path)
    PrefixData._cache_.clear()

    assert utils.get_site_packages(tmp_path, py_ver) == os.path.join(
        tmp_path, "Lib", "site-packages"
    )


def test_prepend_sys_path():
    path = sys.path[:]
    with utils.sys_path_prepended(sys.prefix):
        assert sys.path != path
        assert sys.path[1].startswith(sys.prefix)


def test_copy_source_tree(namespace_setup):
    dst = os.path.join(namespace_setup, "dest")
    utils.copy_into(os.path.join(namespace_setup, "namespace"), dst)
    assert os.path.isfile(os.path.join(dst, "package", "module.py"))


def test_merge_namespace_trees(namespace_setup):
    dep = Path(namespace_setup, "other_tree", "namespace", "package", "dependency.py")
    dep.parent.mkdir(parents=True, exist_ok=True)
    dep.touch()

    utils.copy_into(os.path.join(namespace_setup, "other_tree"), namespace_setup)
    assert os.path.isfile(
        os.path.join(namespace_setup, "namespace", "package", "module.py")
    )
    assert os.path.isfile(dep)


@pytest.fixture(scope="function")
def namespace_setup(testing_workdir: os.PathLike) -> os.PathLike:
    module = Path(testing_workdir, "namespace", "package", "module.py")
    module.parent.mkdir(parents=True, exist_ok=True)
    module.touch()
    return testing_workdir


@pytest.mark.sanity
def test_disallow_merge_conflicts(namespace_setup: os.PathLike):
    duplicate = Path(namespace_setup, "dupe", "namespace", "package", "module.py")
    duplicate.parent.mkdir(parents=True, exist_ok=True)
    duplicate.touch()

    with pytest.raises(IOError):
        utils.merge_tree(
            os.path.dirname(duplicate),
            os.path.join(namespace_setup, "namespace", "package"),
        )


@pytest.mark.sanity
def test_is_subdir(testing_workdir):
    assert not utils.is_subdir(testing_workdir, testing_workdir)
    assert utils.is_subdir(testing_workdir, testing_workdir, strict=False)
    subdir = os.path.join(testing_workdir, "subdir")
    assert utils.is_subdir(subdir, testing_workdir)
    assert utils.is_subdir(subdir, testing_workdir, strict=False)


@pytest.mark.sanity
def test_disallow_down_tree_merge(testing_workdir):
    src = testing_workdir
    with open(os.path.join(src, "testfile"), "w") as f:
        f.write("test")
    with pytest.raises(AssertionError):
        utils.merge_tree(src, testing_workdir)
    with pytest.raises(AssertionError):
        utils.merge_tree(src, os.path.join(testing_workdir, "subdir"))


@pytest.mark.sanity
def test_allow_up_tree_merge(testing_workdir):
    src = os.path.join(testing_workdir, "subdir")
    os.makedirs(src)
    with open(os.path.join(src, "testfile"), "w") as f:
        f.write("test")
    utils.merge_tree(src, testing_workdir)


def test_expand_globs(testing_workdir):
    sub_dir = os.path.join(testing_workdir, "sub1")
    os.mkdir(sub_dir)
    ssub_dir = os.path.join(sub_dir, "ssub1")
    os.mkdir(ssub_dir)
    files = [
        "abc",
        "acb",
        os.path.join(sub_dir, "def"),
        os.path.join(sub_dir, "abc"),
        os.path.join(ssub_dir, "ghi"),
        os.path.join(ssub_dir, "abc"),
    ]
    for f in files:
        with open(f, "w") as _f:
            _f.write("weee")

    # Test dirs
    exp = utils.expand_globs([os.path.join("sub1", "ssub1")], testing_workdir)
    assert sorted(exp) == sorted(
        [
            os.path.sep.join(("sub1", "ssub1", "ghi")),
            os.path.sep.join(("sub1", "ssub1", "abc")),
        ]
    )

    # Test files
    exp = sorted(utils.expand_globs(["abc", files[2]], testing_workdir))
    assert exp == sorted(["abc", os.path.sep.join(("sub1", "def"))])

    # Test globs
    exp = sorted(utils.expand_globs(["a*", "*/*f", "**/*i"], testing_workdir))
    assert exp == sorted(
        [
            "abc",
            "acb",
            os.path.sep.join(("sub1", "def")),
            os.path.sep.join(("sub1", "ssub1", "ghi")),
        ]
    )


def test_filter_files():
    # Files that should be filtered out.
    files_list = [
        ".git/a",
        "something/.git/a",
        ".git\\a",
        "something\\.git\\a",
        "file.la",
        "something/file.la",
        "python.exe.conda_trash",
        "bla.dll.conda_trash_1",
        "bla.dll.conda_trash.conda_trash",
    ]
    assert not utils.filter_files(files_list, "")

    # Files that should *not* be filtered out.
    # Example of valid 'x.git' directory:
    #    lib/python3.4/site-packages/craftr/stl/craftr.utils.git/Craftrfile
    files_list = [
        "a",
        "x.git/a",
        "something/x.git/a",
        "x.git\\a",
        "something\\x.git\\a",
        "something/.gitmodules",
        "some/template/directory/.gitignore",
        "another.lab",
        "miniconda_trashcan.py",
        "conda_trash_avoider.py",
    ]
    assert len(utils.filter_files(files_list, "")) == len(files_list)


@pytest.mark.serial
def test_logger_filtering(caplog, capfd):
    import logging

    log = utils.get_logger(__name__, level=logging.DEBUG)
    log.debug("test debug message")
    log.info("test info message")
    log.info("test duplicate message")
    log.info("test duplicate message")
    log.warning("test warn message")
    log.error("test error message")
    out, err = capfd.readouterr()
    assert "test debug message" in out
    assert "test info message" in out
    assert "test warn message" not in out
    assert "test error message" not in out
    assert "test debug message" not in err
    assert "test info message" not in err
    assert "test warn message" in err
    assert "test error message" in err
    assert caplog.text.count("duplicate") == 1
    log.removeHandler(logging.StreamHandler(sys.stdout))
    log.removeHandler(logging.StreamHandler(sys.stderr))


def test_logger_config_from_file(testing_workdir, capfd, mocker):
    test_file = os.path.join(testing_workdir, "build_log_config.yaml")
    with open(test_file, "w") as f:
        f.write(
            f"""
version: 1
formatters:
  simple:
    format: '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
handlers:
  console:
    class: logging.StreamHandler
    level: WARN
    formatter: simple
    stream: ext://sys.stdout
loggers:
  {__name__}:
    level: WARN
    handlers: [console]
    propagate: no
root:
  level: DEBUG
  handlers: [console]
"""
        )
    mocker.patch(
        "conda.base.context.Context.conda_build",
        new_callable=mocker.PropertyMock,
        return_value={"log_config_file": test_file},
    )
    log = utils.get_logger(__name__)
    # default log level is INFO, but our config file should set level to DEBUG
    log.warning("test message")
    # output should have gone to stdout according to config above.
    out, err = capfd.readouterr()
    assert "test message" in out
    # make sure that it is not in stderr - this is testing override of defaults.
    assert "test message" not in err


def test_ensure_valid_spec():
    assert utils.ensure_valid_spec("python") == "python"
    assert utils.ensure_valid_spec("python 3.8") == "python 3.8.*"
    assert utils.ensure_valid_spec("python 3.8.2") == "python 3.8.2.*"
    assert utils.ensure_valid_spec("python 3.8.10 0") == "python 3.8.10 0"
    assert utils.ensure_valid_spec("python >=3.8,<3.9") == "python >=3.8,<3.9"
    assert utils.ensure_valid_spec("numpy x.x") == "numpy x.x"
    assert utils.ensure_valid_spec(utils.MatchSpec("numpy x.x")) == utils.MatchSpec(
        "numpy x.x"
    )


def test_insert_variant_versions(testing_metadata):
    testing_metadata.meta["requirements"]["build"] = ["python", "numpy 1.13"]
    testing_metadata.config.variant = {"python": "3.8", "numpy": "1.11"}
    utils.insert_variant_versions(
        testing_metadata.meta.get("requirements", {}),
        testing_metadata.config.variant,
        "build",
    )
    # this one gets inserted
    assert "python 3.8.*" in testing_metadata.meta["requirements"]["build"]
    # this one should not be altered
    assert "numpy 1.13" in testing_metadata.meta["requirements"]["build"]
    # the overall length does not change
    assert len(testing_metadata.meta["requirements"]["build"]) == 2


def test_subprocess_stats_call(testing_workdir):
    stats = {}
    utils.check_call_env(["hostname"], stats=stats, cwd=testing_workdir)
    assert stats
    stats = {}
    out = utils.check_output_env(["hostname"], stats=stats, cwd=testing_workdir)
    assert out
    assert stats
    with pytest.raises(subprocess.CalledProcessError):
        utils.check_call_env(["bash", "-c", "exit 1"], cwd=testing_workdir)


def test_try_acquire_locks(testing_workdir):
    # Acquiring two unlocked locks should succeed.
    lock1 = filelock.FileLock(os.path.join(testing_workdir, "lock1"))
    lock2 = filelock.FileLock(os.path.join(testing_workdir, "lock2"))
    with utils.try_acquire_locks([lock1, lock2], timeout=1):
        pass

    # Acquiring the same lock twice should fail.
    lock1_copy = filelock.FileLock(os.path.join(testing_workdir, "lock1"))
    # Also verify that the error message contains the word "lock", since we rely
    # on this elsewhere.
    with pytest.raises(BuildLockError, match="Failed to acquire all locks"):
        with utils.try_acquire_locks([lock1, lock1_copy], timeout=1):
            pass


def test_get_lock(testing_workdir):
    lock1 = utils.get_lock(os.path.join(testing_workdir, "lock1"))
    lock2 = utils.get_lock(os.path.join(testing_workdir, "lock2"))

    # Different folders should get different lock files.
    assert lock1.lock_file != lock2.lock_file

    # Same folder should get the same lock file.
    lock1_copy = utils.get_lock(os.path.join(testing_workdir, "lock1"))
    assert lock1.lock_file == lock1_copy.lock_file

    # ...even when not normalized
    lock1_unnormalized = utils.get_lock(
        os.path.join(testing_workdir, "foo", "..", "lock1")
    )
    assert lock1.lock_file == lock1_unnormalized.lock_file


def test_rec_glob(tmp_path: Path):
    (dirA := tmp_path / "dirA").mkdir()
    (dirB := tmp_path / "dirB").mkdir()

    (path1 := dirA / "fileA").touch()
    (path2 := dirA / "fileB").touch()
    (path3 := dirB / "fileA").touch()
    (path4 := dirB / "fileB").touch()

    assert {str(path1), str(path3)} == set(utils.rec_glob(tmp_path, "fileA"))
    assert {str(path3), str(path4)} == set(
        utils.rec_glob(
            tmp_path,
            ("fileA", "fileB"),
            ignores="dirA",
        )
    )
    assert {str(path2)} == set(utils.rec_glob(tmp_path, "fileB", ignores=["dirB"]))


@pytest.mark.parametrize("file", ["meta.yaml", "meta.yml", "conda.yaml", "conda.yml"])
def test_find_recipe(tmp_path: Path, file: str):
    # check that each of these are valid recipes
    for path in (
        tmp_path / file,
        tmp_path / "dirA" / file,
        tmp_path / "dirA" / "dirB" / file,
        tmp_path / "dirA" / "dirC" / file,
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        assert path.samefile(utils.find_recipe(tmp_path))
        path.unlink()


@pytest.mark.parametrize("file", ["meta.yaml", "meta.yml", "conda.yaml", "conda.yml"])
def test_find_recipe_relative(tmp_path: Path, monkeypatch: MonkeyPatch, file: str):
    (dirA := tmp_path / "dirA").mkdir()
    (path := dirA / file).touch()

    # check that even when given a relative recipe path we still return
    # the absolute path
    monkeypatch.chdir(tmp_path)
    assert path.samefile(utils.find_recipe("dirA"))


def test_find_recipe_no_meta(tmp_path: Path):
    # no recipe in tmp_path
    with pytest.raises(IOError):
        utils.find_recipe(tmp_path)


def test_find_recipe_file(tmp_path: Path):
    # provided recipe is valid
    (path := tmp_path / "meta.yaml").touch()
    assert path.samefile(utils.find_recipe(path))


def test_find_recipe_file_bad(tmp_path: Path):
    # missing recipe is invalid
    path = tmp_path / "not_a_recipe"
    with pytest.raises(IOError):
        utils.find_recipe(path)

    # provided recipe is invalid
    path.touch()
    with pytest.raises(IOError):
        utils.find_recipe(path)


@pytest.mark.parametrize("file", ["meta.yaml", "meta.yml", "conda.yaml", "conda.yml"])
def test_find_recipe_multipe_base(tmp_path: Path, file: str):
    (dirA := tmp_path / "dirA").mkdir()
    (dirB := dirA / "dirB").mkdir()
    (dirC := dirA / "dirC").mkdir()

    (path1 := tmp_path / file).touch()
    (dirA / file).touch()
    (dirB / file).touch()
    (dirC / file).touch()

    # multiple recipe, use the one at the top level
    assert path1.samefile(utils.find_recipe(tmp_path))


def test_compute_content_hash_same_tree(tmp_path: Path):
    """Identical directory trees produce the same hash."""
    for root in (tmp_path / "a", tmp_path / "b"):
        root.mkdir()
        (root / "file.txt").write_text("hello")
        (root / "sub").mkdir()
        (root / "sub" / "other.txt").write_text("world")

    assert utils.compute_content_hash(tmp_path / "a") == utils.compute_content_hash(
        tmp_path / "b"
    )


def test_compute_content_hash_different_content(tmp_path: Path):
    """Trees with different file contents produce different hashes."""
    (a := tmp_path / "a").mkdir()
    (b := tmp_path / "b").mkdir()
    (a / "file.txt").write_text("hello")
    (b / "file.txt").write_text("world")

    assert utils.compute_content_hash(a) != utils.compute_content_hash(b)


def test_compute_content_hash_different_filenames(tmp_path: Path):
    """Trees that differ only in file names produce different hashes."""
    (a := tmp_path / "a").mkdir()
    (b := tmp_path / "b").mkdir()
    (a / "foo.txt").write_text("hello")
    (b / "bar.txt").write_text("hello")

    assert utils.compute_content_hash(a) != utils.compute_content_hash(b)


def test_compute_content_hash_no_boundary_collision(tmp_path: Path):
    """Regression test for https://github.com/conda/ceps/issues/150.

    A single file whose name embeds the type separator must not hash the same
    as a pair of files whose path + content concatenation looks identical at
    the byte level.

    Tree 1: one file  ``testFhello-world``  with content ``www``
    Tree 2: file ``test`` (content ``hello``) + file ``world`` (content ``www``)

    Before the length-prefix fix these two trees produced the same hash.
    """
    (t1 := tmp_path / "t1").mkdir()
    (t2 := tmp_path / "t2").mkdir()

    # Tree 1 - single file whose name contains the "F" type separator
    (t1 / "testFhello-world").write_bytes(b"www")

    # Tree 2 - two separate files
    (t2 / "test").write_bytes(b"hello")
    (t2 / "world").write_bytes(b"www")

    assert utils.compute_content_hash(t1) != utils.compute_content_hash(t2)


def test_compute_content_hash_directory_entry(tmp_path: Path):
    """An empty subdirectory contributes to the hash."""
    (a := tmp_path / "a").mkdir()
    (b := tmp_path / "b").mkdir()
    (a / "sub").mkdir()
    # b has no subdirectory

    assert utils.compute_content_hash(a) != utils.compute_content_hash(b)


@pytest.mark.skipif(utils.on_win, reason="symlinks are unreliable on Windows")
def test_compute_content_hash_symlink(tmp_path: Path):
    """Symlink target is included in the hash."""
    (a := tmp_path / "a").mkdir()
    (b := tmp_path / "b").mkdir()
    (a / "link").symlink_to("target_a")
    (b / "link").symlink_to("target_b")

    assert utils.compute_content_hash(a) != utils.compute_content_hash(b)


def test_compute_content_hash_skip(tmp_path: Path):
    """Skipped paths do not affect the hash."""
    (a := tmp_path / "a").mkdir()
    (b := tmp_path / "b").mkdir()

    for root in (a, b):
        (root / "keep.txt").write_text("same")
        (root / "skip.txt").write_text("different")

    # Without skip, the hashes differ because skip.txt has different content.
    (a / "skip.txt").write_text("aaa")
    (b / "skip.txt").write_text("bbb")
    assert utils.compute_content_hash(a) != utils.compute_content_hash(b)

    # With skip, skip.txt is ignored and the hashes match.
    assert utils.compute_content_hash(
        a, skip=["skip.txt"]
    ) == utils.compute_content_hash(b, skip=["skip.txt"])


def test_compute_content_hash_algorithm(tmp_path: Path):
    """Different algorithm names produce hashes of the expected length."""
    (root := tmp_path / "root").mkdir()
    (root / "file.txt").write_text("data")

    sha256_hash = utils.compute_content_hash(root, algorithm="sha256")
    sha512_hash = utils.compute_content_hash(root, algorithm="sha512")

    assert len(sha256_hash) == 64  # SHA-256 -> 32 bytes -> 64 hex chars
    assert len(sha512_hash) == 128  # SHA-512 -> 64 bytes -> 128 hex chars


def test_compute_content_hash_legacy_differs_from_v2(tmp_path: Path):
    """legacy=True (CEP-19) and legacy=False (v2) produce different digests for the same tree."""
    (root := tmp_path / "root").mkdir()
    (root / "file.txt").write_text("hello")

    v2_hash = utils.compute_content_hash(root)
    v1_hash = utils.compute_content_hash(root, legacy=True)

    assert v2_hash != v1_hash


def test_compute_content_hash_legacy_reproduces_cep19_collision(tmp_path: Path):
    """legacy=True reproduces the CEP-19 collision: the two trees hash identically."""
    (t1 := tmp_path / "t1").mkdir()
    (t2 := tmp_path / "t2").mkdir()

    (t1 / "testFhello-world").write_bytes(b"www")

    (t2 / "test").write_bytes(b"hello")
    (t2 / "world").write_bytes(b"www")

    # The old algorithm collides on these trees.
    assert utils.compute_content_hash(t1, legacy=True) == utils.compute_content_hash(
        t2, legacy=True
    )
    # The new algorithm does not.
    assert utils.compute_content_hash(t1) != utils.compute_content_hash(t2)


def test_compute_content_hash_legacy_identical_plain_tree(tmp_path: Path):
    """legacy=True and legacy=False agree for trees whose paths contain no separator bytes."""
    (a := tmp_path / "a").mkdir()
    (b := tmp_path / "b").mkdir()
    for root in (a, b):
        (root / "readme.txt").write_text("same content")
        (root / "subdir").mkdir()

    # Both algorithms must agree that identical trees hash the same.
    assert utils.compute_content_hash(a, legacy=True) == utils.compute_content_hash(
        b, legacy=True
    )
    assert utils.compute_content_hash(a) == utils.compute_content_hash(b)


def test_compute_content_hash_legacy_deprecation_warning(tmp_path: Path):
    """compute_content_hash emits a PendingDeprecationWarning when legacy=True."""
    (root := tmp_path / "root").mkdir()
    (root / "file.txt").write_text("hello")

    with pytest.warns(PendingDeprecationWarning, match="content_sha\\*_v2"):
        utils.compute_content_hash(root, legacy=True)


@pytest.mark.parametrize("stem", ["meta", "conda"])
def test_find_recipe_multipe_bad(tmp_path: Path, stem: str):
    (dirA := tmp_path / "dirA").mkdir()
    (dirB := dirA / "dirB").mkdir()
    (dirC := dirA / "dirC").mkdir()

    # create multiple nested recipes at the same depth
    (dirB / f"{stem}.yml").touch()
    (dirC / f"{stem}.yaml").touch()

    # too many equal priority recipes found
    with pytest.raises(IOError):
        utils.find_recipe(tmp_path)

    # create multiple recipes at the top level
    (tmp_path / f"{stem}.yml").touch()
    (tmp_path / f"{stem}.yaml").touch()

    # too many recipes in the top level
    with pytest.raises(IOError):
        utils.find_recipe(tmp_path)


class IsCondaPkgTestData(NamedTuple):
    value: str
    expected: bool
    is_dir: bool
    create: bool


IS_CONDA_PKG_DATA = (
    IsCondaPkgTestData(
        value="aws-c-common-0.4.57-hb1e8313_1.tar.bz2",
        expected=True,
        is_dir=False,
        create=True,
    ),
    IsCondaPkgTestData(
        value="aws-c-common-0.4.57-hb1e8313_1.tar.bz2",
        expected=False,
        is_dir=False,
        create=False,
    ),
    IsCondaPkgTestData(value="somedir", expected=False, is_dir=True, create=False),
)


@pytest.mark.parametrize("value,expected,is_dir,create", IS_CONDA_PKG_DATA)
def test_is_conda_pkg(tmpdir, value: str, expected: bool, is_dir: bool, create: bool):
    if create:
        value = os.path.join(tmpdir, value)
        if is_dir:
            os.mkdir(value)
        else:
            with open(value, "w") as fp:
                fp.write("test")

    assert utils.is_conda_pkg(value) == expected


def test_prefix_files(tmp_path: Path):
    # all files within the prefix are found
    (prefix := tmp_path / "prefix1").mkdir()
    (file1 := prefix / "file1").touch()
    (dirA := prefix / "dirA").mkdir()
    (file2 := dirA / "file2").touch()
    (dirB := prefix / "dirB").mkdir()
    (file3 := dirB / "file3").touch()

    # files outside of the prefix are not found
    (prefix2 := tmp_path / "prefix2").mkdir()
    (prefix2 / "file4").touch()
    (dirC := prefix2 / "dirC").mkdir()
    (dirC / "file5").touch()

    # even if they are symlinked
    (link1 := prefix / "dirC").symlink_to(dirC)

    paths = {str(path.relative_to(prefix)) for path in (file1, file2, file3, link1)}
    assert paths == utils.prefix_files(str(prefix))


def test_chunks_empty():
    """chunks() on an empty list returns an empty list."""
    assert utils.chunks([], 100) == []


def test_chunks_all_fit_in_one():
    """When all items fit within the limit, a single chunk is returned."""
    items = ["ab", "cd", "ef"]  # each 2 chars + 3 padding = 5 per item, total 15
    result = utils.chunks(items, 100)
    assert result == [["ab", "cd", "ef"]]


def test_chunks_exact_limit():
    """Items that exactly fill the limit end up in one chunk."""
    # 1 char + 3 padding = 4 per item; 3 items = 12; limit = 12
    items = ["a", "b", "c"]
    result = utils.chunks(items, 12)
    assert result == [["a", "b", "c"]]


def test_chunks_splits_correctly():
    """Items are split into multiple chunks when the limit is exceeded."""
    # each item is 4 chars + 3 padding = 7; limit 14 fits exactly 2 per chunk
    items = ["aaaa", "bbbb", "cccc", "dddd"]
    result = utils.chunks(items, 14)
    assert result == [["aaaa", "bbbb"], ["cccc", "dddd"]]


def test_chunks_no_chunk_exceeds_limit():
    """Every chunk produced must have a total padded length <= n."""
    items = [f"file_{i:04d}.py" for i in range(200)]
    limit = 100
    result = utils.chunks(items, limit)
    for chunk in result:
        total = sum(len(f) + 3 for f in chunk)
        assert total <= limit, f"chunk exceeded limit: {total} > {limit}"


def test_chunks_all_items_present():
    """The union of all chunks must equal the original list (order preserved)."""
    items = [f"path/to/file_{i}.pyc" for i in range(50)]
    result = utils.chunks(items, 80)
    flattened = [item for chunk in result for item in chunk]
    assert flattened == items


def test_chunks_single_item_larger_than_limit():
    """A single item that exceeds the limit goes into its own chunk."""
    long_item = "x" * 200
    result = utils.chunks([long_item], 50)
    assert result == [[long_item]]


def test_chunks_mixed_sizes():
    """Items of varying sizes are chunked correctly."""
    items = ["a", "b" * 50, "c", "d" * 50, "e"]
    result = utils.chunks(items, 60)
    flattened = [item for chunk in result for item in chunk]
    assert flattened == items
    for chunk in result:
        # Each chunk that has more than one large item must be within limit
        # (single oversized items are allowed in their own chunk)
        if len(chunk) > 1:
            total = sum(len(f) + 3 for f in chunk)
            assert total <= 60


def test_chunks_old_bug_regression():
    """
    Regression test for the bug in the original chunks() implementation (PR #5780).

    The old algorithm had a fencepost error: when a chunk reached the limit it
    would yield line[start : i+1], then set start = i (not i+1), causing the
    item at index i to appear in BOTH the yielded chunk and the next one.

    Verify that no item appears more than once across all chunks.
    """
    items = [f"file_{i}.py" for i in range(30)]
    limit = 50
    result = utils.chunks(items, limit)
    flattened = [item for chunk in result for item in chunk]
    # No duplicates
    assert len(flattened) == len(set(flattened))
    # All original items present
    assert sorted(flattened) == sorted(items)


def test_max_cmd_line_length_default():
    """MAX_CMD_LINE_LENGTH has the correct platform default."""
    if utils.on_win:
        assert utils.MAX_CHUNK_SIZE == 8190
    else:
        assert utils.MAX_CHUNK_SIZE == 32760


def test_env_vars_sets_and_restores(monkeypatch: MonkeyPatch):
    monkeypatch.setenv("CONDA_BUILD_TEST_EXISTING", "original")
    monkeypatch.delenv("CONDA_BUILD_TEST_NEW", raising=False)

    with utils.env_vars(
        {"CONDA_BUILD_TEST_EXISTING": "changed", "CONDA_BUILD_TEST_NEW": "new"}
    ):
        assert os.environ["CONDA_BUILD_TEST_EXISTING"] == "changed"
        assert os.environ["CONDA_BUILD_TEST_NEW"] == "new"

    assert os.environ["CONDA_BUILD_TEST_EXISTING"] == "original"
    assert "CONDA_BUILD_TEST_NEW" not in os.environ


def test_env_vars_restores_on_exception(monkeypatch: MonkeyPatch):
    monkeypatch.setenv("CONDA_BUILD_TEST_EXISTING", "original")
    monkeypatch.delenv("CONDA_BUILD_TEST_NEW", raising=False)

    with pytest.raises(RuntimeError):
        with utils.env_vars(
            {"CONDA_BUILD_TEST_EXISTING": "changed", "CONDA_BUILD_TEST_NEW": "new"}
        ):
            raise RuntimeError

    assert os.environ["CONDA_BUILD_TEST_EXISTING"] == "original"
    assert "CONDA_BUILD_TEST_NEW" not in os.environ


def test_env_vars_preserves_empty_value(monkeypatch: MonkeyPatch):
    monkeypatch.setenv("CONDA_BUILD_TEST_EMPTY", "")

    with utils.env_vars({"CONDA_BUILD_TEST_EMPTY": "changed"}):
        assert os.environ["CONDA_BUILD_TEST_EMPTY"] == "changed"

    assert os.environ["CONDA_BUILD_TEST_EMPTY"] == ""


def test_env_vars_does_not_exist(monkeypatch: MonkeyPatch):
    with utils.env_vars({"CONDA_BUILD_TEST_EMPTY": "new"}):
        assert os.environ["CONDA_BUILD_TEST_EMPTY"] == "new"

    assert os.environ.get("CONDA_BUILD_TEST_EMPTY") is None


@pytest.mark.parametrize("var_map", [None, {}])
def test_env_vars_empty(var_map: dict[str, str] | None):
    before = dict(os.environ)
    with utils.env_vars(var_map):
        assert dict(os.environ) == before
    assert dict(os.environ) == before


def test_env_vars_encodes_values(monkeypatch: MonkeyPatch):
    monkeypatch.delenv("CONDA_BUILD_TEST_INT", raising=False)
    monkeypatch.delenv("CONDA_BUILD_TEST_BYTES", raising=False)

    with utils.env_vars({"CONDA_BUILD_TEST_INT": 1, b"CONDA_BUILD_TEST_BYTES": b"b"}):
        assert os.environ["CONDA_BUILD_TEST_INT"] == "1"
        assert os.environ["CONDA_BUILD_TEST_BYTES"] == "b"

    assert "CONDA_BUILD_TEST_INT" not in os.environ
    assert "CONDA_BUILD_TEST_BYTES" not in os.environ


def test_env_vars_callbacks(monkeypatch: MonkeyPatch):
    monkeypatch.delenv("CONDA_BUILD_TEST_NEW", raising=False)
    calls = []

    def callback():
        calls.append(("callback", os.environ.get("CONDA_BUILD_TEST_NEW")))

    def stack_callback(entering: bool):
        calls.append(("stack", entering, os.environ.get("CONDA_BUILD_TEST_NEW")))

    with utils.env_vars(
        {"CONDA_BUILD_TEST_NEW": "new"},
        callback=callback,
        stack_callback=stack_callback,
    ):
        assert calls == [("callback", "new"), ("stack", True, "new")]

    assert calls == [
        ("callback", "new"),
        ("stack", True, "new"),
        ("callback", None),
        ("stack", False, None),
    ]


def test_env_var(monkeypatch: MonkeyPatch):
    monkeypatch.delenv("CONDA_BUILD_TEST_NEW", raising=False)
    calls = []

    with utils.env_var("CONDA_BUILD_TEST_NEW", "new", callback=lambda: calls.append(1)):
        assert os.environ["CONDA_BUILD_TEST_NEW"] == "new"

    assert "CONDA_BUILD_TEST_NEW" not in os.environ
    assert calls == [1, 1]
