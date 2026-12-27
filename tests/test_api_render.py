# Copyright (C) 2014 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
This module tests the test API.  These are high-level integration tests.  Lower level unit tests
should go in test_render.py
"""

import os
import re
import textwrap
from itertools import count, islice

import pytest
import yaml
from conda.base.context import Context, context
from conda.common.compat import on_win
from conda.models.version import VersionSpec

from conda_build import api, render
from conda_build.exceptions import CondaBuildUserError
from conda_build.variants import validate_spec

from .utils import metadata_dir, variants_dir


def test_render_need_download(testing_config):
    # first, test that the download/render system renders all it can,
    #    and accurately returns its needs

    with pytest.raises((ValueError, SystemExit)):
        metadata, need_download, need_reparse_in_env = api.render(
            os.path.join(metadata_dir, "source_git_jinja2"),
            config=testing_config,
            no_download_source=True,
        )[0]
        assert need_download
        assert need_reparse_in_env

    # Test that allowing source download lets it to the right thing.
    metadata, need_download, need_reparse_in_env = api.render(
        os.path.join(metadata_dir, "source_git_jinja2"),
        config=testing_config,
        no_download_source=False,
        finalize=False,
    )[0]
    assert not need_download
    assert metadata.meta["package"]["version"] == "1.20.2"


def test_render_yaml_output(testing_workdir, testing_config):
    metadata, need_download, need_reparse_in_env = api.render(
        os.path.join(metadata_dir, "source_git_jinja2"), config=testing_config
    )[0]
    yaml_metadata = api.output_yaml(metadata)
    assert "package:" in yaml_metadata

    # writes file with yaml data in it
    api.output_yaml(metadata, os.path.join(testing_workdir, "output.yaml"))
    assert "package:" in open(os.path.join(testing_workdir, "output.yaml")).read()


def test_get_output_file_paths(testing_workdir, testing_metadata):
    testing_metadata = render.finalize_metadata(testing_metadata)
    api.output_yaml(testing_metadata, "recipe/meta.yaml")

    build_path = api.get_output_file_paths(
        os.path.join(testing_workdir, "recipe"),
        config=testing_metadata.config,
        no_download_source=True,
    )[0]
    assert build_path == os.path.join(
        testing_metadata.config.croot,
        testing_metadata.config.host_subdir,
        "test_get_output_file_paths-1.0-1.conda",
    )


def test_get_output_file_paths_metadata_object(testing_metadata):
    testing_metadata.final = True
    build_path = api.get_output_file_paths(testing_metadata)[0]
    assert build_path == os.path.join(
        testing_metadata.config.croot,
        testing_metadata.config.host_subdir,
        "test_get_output_file_paths_metadata_object-1.0-1.conda",
    )


def test_get_output_file_paths_jinja2(testing_config):
    # If this test does not raise, it's an indicator that the workdir is not
    #    being cleaned as it should.
    recipe = os.path.join(metadata_dir, "source_git_jinja2")

    # First get metadata with a recipe that is known to need a download:
    with pytest.raises((ValueError, SystemExit)):
        build_path = api.get_output_file_paths(
            recipe, config=testing_config, no_download_source=True
        )[0]

    metadata, need_download, need_reparse_in_env = api.render(
        recipe, config=testing_config, no_download_source=False
    )[0]
    build_path = api.get_output_file_paths(metadata)[0]
    _hash = metadata.hash_dependencies()
    python = "".join(metadata.config.variant["python"].split(".")[:2])
    assert build_path == os.path.join(
        testing_config.croot,
        testing_config.host_subdir,
        f"conda-build-test-source-git-jinja2-1.20.2-py{python}{_hash}_0_g262d444.conda",
    )


def test_output_without_jinja_does_not_download(mocker, testing_config):
    mock = mocker.patch("conda_build.source")
    api.get_output_file_paths(
        os.path.join(metadata_dir, "source_git"), config=testing_config
    )
    mock.assert_not_called()


def test_pin_compatible_semver(testing_config):
    recipe_dir = os.path.join(metadata_dir, "_pin_compatible")
    metadata = api.render(recipe_dir, config=testing_config)[0][0]
    assert "zlib >=1.2.11,<2.0a0" in metadata.get_value("requirements/run")


@pytest.mark.skipif(
    context.subdir == "osx-arm64",
    reason="python=3.6 package not available on osx-arm64",
)
def test_transitive_subpackage_dependency(testing_config):
    recipe_dir = os.path.join(metadata_dir, "transitive_subpackage")
    metadata = api.render(recipe_dir, config=testing_config)[1][0]
    assert not metadata.get_value("requirements/run")
    assert any(
        req.startswith("openssl 1.0.2")
        for req in metadata.get_value("requirements/host")
    )


def test_transitive_pin_subpackage_variant_rows(testing_config):
    """Each `pypin-tools` variant row must pick up the run requirements of the
    matching `pypin` variant row, not a different one. Regression test for
    issues #5645 / #5644 (PR #5603 bug, #5651 fix)."""
    recipe_dir = os.path.join(metadata_dir, "_transitive_pin_variants")
    testing_config.channel_urls = ["conda-forge"]
    # permit_unsatisfiable_variants=False to force a hard failure (matching real
    # `api.build()` behavior) if the merge-across-variants bug reappears, instead of
    # silently swallowing the conflict as api.render()'s default (True) would.
    metadata_tuples = api.render(
        recipe_dir, config=testing_config, permit_unsatisfiable_variants=False
    )

    tools_metas = [m for m, _, _ in metadata_tuples if m.name() == "pypin-tools"]
    assert len(tools_metas) == 2  # one per `python` row

    seen_python_pins = set()
    for m in tools_metas:
        own_python = m.config.variant["python"]
        host = m.get_value("requirements/host")
        run = m.get_value("requirements/run")

        # exactly one python entry in each section, matching this row's own version
        host_python = [r for r in host if r.split()[0] == "python"]
        run_python = [r for r in run if r.split()[0] == "python"]
        assert len(host_python) == 1
        assert len(run_python) == 1
        assert own_python.split(".")[:2] == host_python[0].split()[1].split(".")[:2]

        run_version = VersionSpec(run_python[0].split()[1])
        for python_version in ("3.10", "3.11"):
            assert run_version.match(python_version) == (python_version == own_python)
        seen_python_pins.add(run_python[0])

    # the two rows must have picked up *different* pinned python specs
    assert len(seen_python_pins) == 2


def test_transitive_pin_subpackage_variant_rows_cross_compile(
    testing_config, offline_cross_python_channel, monkeypatch
):
    """Same regression test as `test_transitive_pin_subpackage_variant_rows`, but
    rendered with a conda_build_config.yaml that forces "cross-compilation"
    (build_platform != target_platform).

    Related to regression for #5644
    """
    recipe_dir = os.path.join(metadata_dir, "_transitive_pin_variants_cross")
    monkeypatch.setattr(Context, "channels", property(lambda self: ()))
    testing_config.channel_urls = [offline_cross_python_channel]
    metadata_tuples = api.render(
        recipe_dir, config=testing_config, permit_unsatisfiable_variants=False
    )

    # sanity check: the conda_build_config.yaml actually forced cross-compilation
    for m, _, _ in metadata_tuples:
        assert m.config.host_subdir != m.config.build_subdir

    tools_metas = [m for m, _, _ in metadata_tuples if m.name() == "pypin-tools-cross"]
    assert len(tools_metas) == 2  # one per `python` row
    assert all(m.is_cross for m in tools_metas)

    seen_python_pins = set()
    for m in tools_metas:
        own_python = m.config.variant["python"]
        host = m.get_value("requirements/host")
        run = m.get_value("requirements/run")
        assert m.get_value("requirements/build") == ["build-only 1.0 h_mock_0"]
        assert "host-only 1.0 h_mock_0" in host
        assert not any(r.split()[0] == "build-only" for r in host)

        # exactly one python entry in each section, matching this row's own version
        host_python = [r for r in host if r.split()[0] == "python"]
        run_python = [r for r in run if r.split()[0] == "python"]
        assert len(host_python) == 1
        assert len(run_python) == 1
        assert own_python.split(".")[:2] == host_python[0].split()[1].split(".")[:2]

        run_version = VersionSpec(run_python[0].split()[1])
        for python_version in ("3.10", "3.11"):
            assert run_version.match(python_version) == (python_version == own_python)
        seen_python_pins.add(run_python[0])

    # the two rows must have picked up *different* pinned python specs
    assert len(seen_python_pins) == 2


@pytest.mark.slow
@pytest.mark.xfail(on_win, reason="Defaults channel has conflicting vc packages")
def test_resolved_packages_recipe(testing_config):
    recipe_dir = os.path.join(metadata_dir, "_resolved_packages_host_build")
    metadata = api.render(recipe_dir, config=testing_config)[0][0]
    assert all(len(pkg.split()) == 3 for pkg in metadata.get_value("requirements/run"))
    run_requirements = {x.split()[0] for x in metadata.get_value("requirements/run")}
    for package in [
        "curl",  # direct dependency
        "numpy",  # direct dependency
        "zlib",  # indirect dependency of curl
        "python",  # indirect dependency of numpy
    ]:
        assert package in run_requirements


@pytest.mark.slow
def test_host_entries_finalized(testing_config):
    recipe = os.path.join(metadata_dir, "_host_entries_finalized")
    metadata_tuples = api.render(recipe, config=testing_config)
    assert len(metadata_tuples) == 2
    outputs = api.get_output_file_paths(metadata_tuples)
    assert any("py27" in out for out in outputs)
    assert any("py39" in out for out in outputs)


def test_hash_no_apply_to_custom_build_string(testing_metadata, testing_workdir):
    testing_metadata.meta["build"]["string"] = "steve"
    testing_metadata.meta["requirements"]["build"] = ["zlib 1.2.8"]

    api.output_yaml(testing_metadata, "meta.yaml")
    metadata = api.render(testing_workdir)[0][0]

    assert metadata.build_id() == "steve"
    assert metadata.build_id(force_final_hash=True) == "steve"


def test_pin_depends(testing_config):
    """This is deprecated functionality - replaced by the more general variants pinning scheme"""
    recipe = os.path.join(metadata_dir, "_pin_depends_strict")
    metadata = api.render(recipe, config=testing_config)[0][0]
    # the recipe python is not pinned, but having pin_depends set will force it to be.
    assert any(
        re.search(r"python\s+[23]\.", dep)
        for dep in metadata.meta["requirements"]["run"]
    )


def test_cross_recipe_with_only_build_section(testing_config):
    recipe = os.path.join(metadata_dir, "_cross_prefix_elision_compiler_used")
    metadata = api.render(recipe, config=testing_config, bypass_env_check=True)[0][0]
    assert metadata.config.host_subdir != context.subdir
    assert metadata.config.build_prefix != metadata.config.host_prefix
    assert not metadata.build_is_host


def test_cross_info_index_platform(testing_config):
    recipe = os.path.join(metadata_dir, "_cross_build_unix_windows")
    metadata = api.render(recipe, config=testing_config, bypass_env_check=True)[0][0]
    info_index = metadata.info_index()
    assert metadata.config.host_subdir != context.subdir
    assert metadata.config.host_subdir == info_index["subdir"]
    assert metadata.config.host_platform != metadata.config.platform
    assert metadata.config.host_platform == info_index["platform"]


def test_noarch_with_platform_deps(testing_workdir, testing_config):
    recipe_path = os.path.join(metadata_dir, "_noarch_with_platform_deps")
    build_ids = {}
    for subdir_ in ["linux-64", "linux-aarch64", "linux-ppc64le", "osx-64", "win-64"]:
        platform, arch = subdir_.split("-")
        metadata = api.render(
            recipe_path, config=testing_config, platform=platform, arch=arch
        )[0][0]
        build_ids[subdir_] = metadata.build_id()

    # one hash for each platform, plus one for the archspec selector
    assert len(set(build_ids.values())) == 4
    assert build_ids["linux-64"] == build_ids["linux-aarch64"]
    assert (
        build_ids["linux-64"] != build_ids["linux-ppc64le"]
    )  # not the same due to archspec


def test_noarch_with_no_platform_deps(testing_workdir, testing_config):
    recipe_path = os.path.join(metadata_dir, "_noarch_with_no_platform_deps")
    build_ids = set()
    for platform, arch in [
        ("osx", "64"),
        ("osx", "arm64"),
        ("linux", "64"),
        ("linux", "aarch64"),
        ("win", "64"),
        ("win", "arm64"),
    ]:
        metadata = api.render(
            recipe_path,
            config=testing_config,
            platform=platform,
            arch=arch,
        )[0][0]
        build_ids.add(metadata.build_id())

    assert len(build_ids) == 1


def test_setting_condarc_vars_with_env_var_expansion(testing_workdir, mocker):
    os.makedirs("config")
    # python won't be used - the stuff in the recipe folder will override it
    python_versions = ["2.6", "3.4", "3.11"]
    config = {"python": python_versions, "bzip2": ["0.9", "1.0"]}
    with open(os.path.join("config", "conda_build_config.yaml"), "w") as f:
        yaml.dump(config, f, default_flow_style=False)

    mocker.patch(
        "conda.base.context.Context.conda_build",
        new_callable=mocker.PropertyMock,
        return_value={
            "config_file": "${TEST_WORKDIR}/config/conda_build_config.yaml",
            **context.conda_build,
        },
    )

    os.environ["TEST_WORKDIR"] = testing_workdir
    metadata = api.render(
        os.path.join(variants_dir, "19_used_variables"),
        bypass_env_check=True,
        finalize=False,
    )[0][0]
    # this one should have gotten clobbered by the values in the recipe
    assert metadata.config.variant["python"] not in python_versions
    # this confirms that we loaded the config file correctly
    assert len(metadata.config.squished_variants["bzip2"]) == 2


def test_self_reference_run_exports_pin_subpackage_picks_up_version_correctly():
    recipe = os.path.join(metadata_dir, "_self_reference_run_exports")
    metadata = api.render(recipe)[0][0]
    run_exports = metadata.meta.get("build", {}).get("run_exports", [])
    assert run_exports
    assert len(run_exports) == 1
    assert run_exports[0].split()[1] == ">=1.0.0,<2.0a0"


@pytest.mark.parametrize(
    "explicit_build_string", [False, True], ids=["implicit", "explicit"]
)
def test_self_reference_exact_run_exports_picks_up_final_build_id(
    testing_config, explicit_build_string
):
    recipe = os.path.join(metadata_dir, "_self_reference_run_exports_exact")
    metadata = api.render(
        recipe,
        config=testing_config,
        variants={"explicit_build_string": [explicit_build_string]},
    )[0][0]
    assert metadata.get_value("build/run_exports") == [
        f"{metadata.name()} {metadata.version()} {metadata.build_id()}"
    ]


def test_run_exports_with_pin_compatible_in_subpackages(testing_config):
    recipe = os.path.join(metadata_dir, "_run_exports_in_outputs")
    metadata_tuples = api.render(recipe, config=testing_config)
    for metadata, _, _ in metadata_tuples:
        if metadata.name().startswith("gfortran_"):
            run_exports = set(
                metadata.meta.get("build", {}).get("run_exports", {}).get("strong", [])
            )
            assert len(run_exports) == 1
            # len after splitting should be more than one because of pin_compatible.  If it's only zlib, we've lost the
            #    compatibility bound info.  This is generally due to lack of rendering of an output, such that the
            #    compatibility bounds just aren't added in.
            assert all(len(export.split()) > 1 for export in run_exports), run_exports


def test_ignore_build_only_deps():
    metadata_tuples = api.render(
        os.path.join(variants_dir, "python_in_build_only"),
        bypass_env_check=True,
        finalize=False,
    )
    assert len(metadata_tuples) == 1


def test_merge_build_host_build_key():
    metadata = api.render(os.path.join(metadata_dir, "_no_merge_build_host"))[0][0]
    assert not any("bzip2" in dep for dep in metadata.meta["requirements"]["run"])


def test_merge_build_host_empty_host_section():
    metadata = api.render(os.path.join(metadata_dir, "_empty_host_avoids_merge"))[0][0]
    assert not any("bzip2" in dep for dep in metadata.meta["requirements"]["run"])


def test_pin_expression_works_with_prereleases(testing_config):
    recipe = os.path.join(metadata_dir, "_pinning_prerelease")
    metadata_tuples = api.render(recipe, config=testing_config)
    assert len(metadata_tuples) == 2
    metadata = next(
        metadata
        for metadata, _, _ in metadata_tuples
        if metadata.meta["package"]["name"] == "bar"
    )
    assert "foo >=3.10.0.rc1,<3.11.0a0" in metadata.meta["requirements"]["run"]


def test_pin_expression_works_with_python_prereleases(testing_config):
    recipe = os.path.join(metadata_dir, "_pinning_prerelease_python")
    metadata_tuples = api.render(recipe, config=testing_config)
    assert len(metadata_tuples) == 2
    metadata = next(
        metadata
        for metadata, _, _ in metadata_tuples
        if metadata.meta["package"]["name"] == "bar"
    )
    assert "python >=3.10.0rc1,<3.11.0a0" in metadata.meta["requirements"]["run"]


@pytest.mark.benchmark
@pytest.mark.parametrize("unused_axes", [0, 6, 10])
def test_render_unused_variant_axes(testing_config, unused_axes):
    # The global matrix grows from 2 to 2,048 rows, but only Python matters.
    variants = {f"pin_{i}": ["1"] for i in range(500)}
    variants.update({f"axis_{i}": ["1", "2"] for i in range(unused_axes)})
    variants["python"] = ["3.11", "3.12"]

    rendered = api.render(
        os.path.join(variants_dir, "variant_recipe"),
        config=testing_config,
        variants=variants,
        finalize=False,
        bypass_env_check=True,
    )
    versions = sorted(m.config.variant["python"] for m, _, _ in rendered)
    assert versions == ["3.11", "3.12"]


@pytest.mark.benchmark
def test_pin_subpackage_benchmark(testing_config):
    # Performance regression test for https://github.com/conda/conda-build/pull/5224
    recipe = os.path.join(metadata_dir, "_pin_subpackage_benchmark")

    # Create variant config of size comparable (for subdir linux-64) to
    #   https://github.com/conda-forge/conda-forge-pinning-feedstock/blob/3c7d60f56a8cb7d1b8f5a8da0b02ae1f1f0982d7/recipe/conda_build_config.yaml
    # Addendum: Changed number of single-value keys from 327 to 33 to reduce benchmark duration.
    def create_variants():
        # ("pkg_1, ("1.1", "1.2", ...)), ("pkg_2", ("2.1", "2.2", ...)), ...
        packages = ((f"pkg_{i}", (f"{i}.{j}" for j in count(1))) for i in count(1))
        variant = {}
        variant["zip_keys"] = []
        for version_count, package_count in [(1, 4), (4, 3), (4, 3)]:
            zipped = []
            for package, versions in islice(packages, package_count):
                zipped.append(package)
                variant[package] = list(islice(versions, version_count))
            variant["zip_keys"].append(zipped)
        # for version_count, package_count in [(3, 1), (2, 4), (1, 327)]:
        for version_count, package_count in [(3, 1), (2, 4), (1, 33)]:
            for package, versions in islice(packages, package_count):
                variant[package] = list(islice(versions, version_count))
        validate_spec("<generated>", variant)
        return variant

    metadata_tuples = api.render(
        recipe, config=testing_config, channels=[], variants=create_variants()
    )
    assert len(metadata_tuples) == 11 - 3  # omits libarrow-all, pyarrow, pyarrow-tests


def test_api_render_missing_jinja2(testing_config, testing_workdir):
    with open(os.path.join(testing_workdir, "meta.yaml"), "w") as f:
        f.write(
            textwrap.dedent(
                """
            package:
              name: blah-{{ foo }}
              version: 0.1

            build:
              number: 0

            requirements:
              host:
                - python {{ python_min }}
              run:
                - python
            """
            )
        )

    meta = api.render(
        testing_workdir,
        finalize=False,
        bypass_env_check=True,
        trim_skip=False,
    )
    assert meta is not None
    assert any("python" in val for val in meta[0][0].get_value("requirements/host"))
    assert not any(
        "{{ python_min }}" in val for val in meta[0][0].get_value("requirements/run")
    )
    assert meta[0][0].get_value("package/name") == "blah-"

    with pytest.raises(CondaBuildUserError):
        api.render(
            testing_workdir,
            finalize=True,
            bypass_env_check=True,
            trim_skip=False,
        )
