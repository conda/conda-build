# Copyright (C) 2014 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause

import io
import json
import logging
import os
import sys
from types import SimpleNamespace

import pytest
from rattler_build.package import Package
from rattler_build.render import RenderConfig
from rattler_build.stage0 import Stage0Recipe
from rattler_build.tool_config import PlatformConfig
from rattler_build.variant_config import VariantConfig

from conda_build._rattler_build import compat
from conda_build._rattler_build.compat import run_rattler
from conda_build.cli import main_build
from conda_build.config import Config

from .utils import reset_config as _reset_config


def test_variants():
    """
    Test variants with multiple values for one key.
    """

    recipe_yaml = """
package:
  name: test-multi-variant
  version: 1.0.0

build:
  string: np${{ numpy | replace(".", "") }}py${{ python | replace(".", "") }}h${{ hash }}_${{ build_number }}
  number: 0

requirements:
  host:
    - python ${{ python }}.*
    - numpy ${{ numpy }}.*
  run:
    - python ${{ python }}.*
    - numpy ${{ numpy }}.*

about:
  summary: Test recipe for multiple variant values
  """

    variant_yaml = """
python:
  - 3.11
  - 3.12

numpy:
  - 2.0
  """

    # load and render the recipe
    recipe = Stage0Recipe.from_yaml(recipe_yaml)
    variant_config = VariantConfig.from_yaml(variant_yaml)
    rendered = recipe.render(variant_config, RenderConfig())

    # we should have 2 variants
    assert len(rendered) == 2

    # check first output
    assert "python 3.11.*" in rendered[0].recipe.requirements.host
    assert "numpy 2.0.*" in rendered[0].recipe.requirements.host
    assert rendered[0].recipe.used_variant["python"] == "3.11"
    assert rendered[0].recipe.used_variant["numpy"] == "2.0"
    assert "np20py311" in rendered[0].recipe.build.string

    # check second output
    assert "python 3.12.*" in rendered[1].recipe.requirements.host
    assert "numpy 2.0.*" in rendered[1].recipe.requirements.host
    assert rendered[1].recipe.used_variant["python"] == "3.12"
    assert rendered[1].recipe.used_variant["numpy"] == "2.0"
    assert "np20py312" in rendered[1].recipe.build.string


def test_noarch_python(local_python_source):
    recipe_yaml = f"""
context:
  name: conda-build-test-project
  version: "1.0"

package:
  name: "${{{{ name|lower }}}}"
  version: "${{{{ version }}}}"

source:
  path: {json.dumps(str(local_python_source))}

build:
  noarch: python
  script: python -m pip install . --no-build-isolation --no-deps -vv

requirements:
  host:
    - python 3.10.*
    - pip
    - setuptools
    - wheel
  run:
    - python >=3.10

about:
  homepage: https://github.com/conda/conda-build
  license: BSD-3-Clause
  license_file: LICENSE
  summary: Test package for conda-build.
    """

    # load, render and build the recipe
    recipe = Stage0Recipe.from_yaml(recipe_yaml)
    rendered = recipe.render(VariantConfig(), RenderConfig())
    build_result = rendered[0].run_build()

    package = Package.from_file(build_result.packages[0])

    assert (
        "site-packages/conda_build_test_project-1.0.dist-info/INSTALLER"
        in package.files
    )
    assert (
        "site-packages/conda_build_test_project-1.0.dist-info/licenses/LICENSE"
        in package.files
    )

    assert "python" in package.depends
    assert "python >=3.10" in package.depends


def test_noarch_variant():
    recipe_yaml = """
context:
  name: rattler-build-demo
  version: 1
  build_variant: ${{ 'unix' if unix else 'win' }}
  build_number: 0

outputs:
  - package:
      name: ${{ name }}
      version: ${{ version }}
    build:
      noarch: generic
      number: ${{ build_number }}
      string: ${{ build_variant }}_${{ hash }}_${{ build_number }}
    requirements:
      run:
        - ${{ "__unix" if unix }}
        - ${{ "__win >=11.0.123 foobar" if win }}

  - package:
      name: ${{ name }}-subpackage
      version: ${{ version }}
    build:
      noarch: generic
      number: ${{ build_number }}
      string: ${{ build_variant }}_${{ hash }}_${{ build_number }}
    requirements:
      run:
        - ${{ pin_subpackage('rattler-build-demo', exact=True) }}
    """

    recipe = Stage0Recipe.from_yaml(recipe_yaml)

    platform_config = PlatformConfig(target_platform="linux-64")

    render_config = RenderConfig(platform=platform_config)
    rendered = recipe.render(VariantConfig(), render_config)

    assert len(rendered) == 2

    output1 = rendered[0].recipe.to_dict()
    assert output1["requirements"]["run"] == ["__unix"]
    assert output1["build"]["string"] == "unix_5600cae_0"

    output2 = rendered[1].recipe.to_dict()
    pin = {"pin_subpackage": {"name": "rattler-build-demo", "exact": True}}
    assert output2["build"]["string"] == "unix_63d9094_0"
    assert output2["build"]["noarch"] == "generic"
    assert output2["requirements"]["run"] == [pin]

    platform_config = PlatformConfig(target_platform="win-64")

    render_config = RenderConfig(platform=platform_config)
    rendered = recipe.render(VariantConfig(), render_config)

    assert len(rendered) == 2
    output1_win = rendered[0].recipe.to_dict()
    assert output1_win["requirements"]["run"] == ["__win >=11.0.123 foobar"]
    assert output1_win["build"]["string"] == "win_19aa286_0"
    assert output1_win["build"]["noarch"] == "generic"

    pin = {"pin_subpackage": {"name": "rattler-build-demo", "exact": True}}

    output2_win = rendered[1].recipe.to_dict()
    assert output2_win["build"]["string"] == "win_95d38b2_0"
    assert output2_win["build"]["noarch"] == "generic"
    assert output2_win["requirements"]["run"] == [pin]


def test_build_v1_root_dir(testing_workdir, testing_config, tmp_path):
    """Verify that root-dir setting will affect the package output folder"""
    root_dir = tmp_path / "custom-output"
    recipe = tmp_path / "recipe"
    recipe.mkdir()
    (recipe / "recipe.yaml").write_text(
        """
package:
  name: test-root-dir
  version: "1.0"

build:
  noarch: generic
"""
    )

    with open(os.path.join(testing_workdir, ".condarc"), "w") as f:
        print(
            "conda_build:",
            f"  root-dir: {root_dir}",
            "channels:",
            "  - conda-forge",
            sep="\n",
            file=f,
        )
    _reset_config([os.path.join(testing_workdir, ".condarc")])

    args = [str(recipe), "--no-test"]
    parser, args = main_build.parse_args(args)
    config = Config(**args.__dict__)

    run_rattler(command="build", parsed_args=args, config=config)

    built_pkgs = list((root_dir / "noarch").glob("test-root-dir-1.0-*.conda"))

    assert len(built_pkgs) == 1


@pytest.mark.parametrize(
    "encoding, ok, failed", [("cp1252", "[OK]", "[FAILED]"), ("utf-8", "✅", "❌")]
)
@pytest.mark.parametrize("success", [True, False])
def test_build_summary_encoding(tmp_path, monkeypatch, encoding, ok, failed, success):
    _, args = main_build.parse_args([str(tmp_path)])
    result = compat.RecipeResult(
        recipe_path=str(tmp_path / "recipe.yaml"),
        outputs=[
            compat.OutputResult(
                name="demo", success=success, error=None if success else "bad input"
            )
        ],
    )
    monkeypatch.setattr(compat, "process_recipe", lambda **kwargs: result)
    stream = io.TextIOWrapper(io.BytesIO(), encoding=encoding, write_through=True)
    monkeypatch.setattr(sys, "stdout", stream)

    status = run_rattler("build", args, Config(**vars(args)))

    assert status == (0 if success else 1)
    text = stream.buffer.getvalue().decode(encoding)
    marker = ok if success else failed
    assert f"- {marker} " in text and "recipe.yaml" in text
    assert f"- {marker} demo: {'Succeeded' if success else 'bad input'}" in text


def test_progress_log_encoding(monkeypatch):
    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", write_through=True)
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(compat.log, "handlers", [logging.StreamHandler(stream)])

    compat.CondaProgressCallback().on_log(
        SimpleNamespace(level="info", message="╰─ build café")
    )

    assert "build café" in stream.buffer.getvalue().decode("cp1252")
