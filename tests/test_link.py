# Copyright (C) 2014 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import importlib
import sys
import sysconfig
from os.path import join, normpath
from pathlib import Path

import pytest

from conda_build import _link


@pytest.fixture
def reload_link():
    yield
    importlib.reload(_link)  # restore real globals after each test


def test_site_packages_matches_sysconfig(reload_link):
    importlib.reload(_link)
    expected = (
        Path(sysconfig.get_path("purelib")).relative_to(normpath(sys.prefix)).as_posix()
    )
    assert _link.SITE_PACKAGES == expected
    assert _link.BIN_DIR == join(
        normpath(sys.prefix), "Scripts" if sys.platform == "win32" else "bin"
    )


def test_site_packages_py315_windows(reload_link, monkeypatch):
    monkeypatch.setattr(_link.sys, "platform", "win32")
    monkeypatch.setattr(
        _link.sysconfig,
        "get_path",
        lambda name: str(Path(_link.sys.prefix) / "lib" / "python" / "site-packages"),
    )
    importlib.reload(_link)
    assert _link.SITE_PACKAGES == "lib/python/site-packages"
    assert _link.BIN_DIR.endswith("Scripts")


def test_site_packages_free_threaded(reload_link, monkeypatch):
    monkeypatch.setattr(
        _link.sysconfig,
        "get_path",
        lambda name: str(
            Path(_link.sys.prefix) / "lib" / "python3.14t" / "site-packages"
        ),
    )
    importlib.reload(_link)
    assert _link.SITE_PACKAGES == "lib/python3.14t/site-packages"


def test_generated_link_runs_standalone(tmp_path, monkeypatch, testing_metadata):
    from conda_build.noarch_python import transform

    site_packages = _link.SITE_PACKAGES
    payload_path = f"{site_packages}/pkg/mod.py"
    payload = tmp_path / payload_path
    payload.parent.mkdir(parents=True)
    payload.write_text("value = 1\n")
    (tmp_path / "conda-meta").mkdir()

    transform(testing_metadata, [payload_path], str(tmp_path))
    link_py = tmp_path / "link.py"
    dist = testing_metadata.dist()

    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(
        sysconfig, "get_path", lambda _name: str(tmp_path / site_packages)
    )
    exec(
        compile(link_py.read_text(), str(link_py), "exec"),
        {"__name__": "__main__", "__file__": str(link_py)},
    )

    assert payload.read_text() == "value = 1\n"
    manifest = (tmp_path / "conda-meta" / f"{dist}.files").read_text().splitlines()
    assert payload_path in manifest


def test_generated_link_has_no_conda_build_import():
    source = Path(_link.__file__).read_text()
    assert "from ." not in source
    assert "from conda_build" not in source
    assert "import conda_build" not in source
