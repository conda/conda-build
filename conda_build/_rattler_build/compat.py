# Copyright (C) 2014 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import os
import sys
import time
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from inspect import signature
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from conda.base.context import context
from conda.models.channel import Channel, all_channel_urls
from rattler_build import (
    Package,
    RattlerBuildError,
    RecipeParseError,
)
from rattler_build.debug import DebugSession
from rattler_build.progress import SimpleProgressCallback
from rattler_build.render import RenderConfig, RenderedVariant
from rattler_build.stage0 import MultiOutputRecipe, Stage0Recipe
from rattler_build.tool_config import PlatformConfig, ToolConfiguration
from rattler_build.variant_config import JinjaConfig, VariantConfig

from ..build import handle_anaconda_upload
from ..config import CondaPkgFormat
from ..exceptions import CondaBuildUserError
from ..index import _delegated_update_index, _ensure_valid_channel
from ..utils import ensure_list, get_logger, on_win

if TYPE_CHECKING:
    import argparse

    from rattler_build.progress import LogEvent

    from ..config import Config

CONFIG_FILES = {"conda_build_config.yaml", "variants.yaml"}

# `.condarc` keys (under `conda_build:`) that are supported for v1 recipes but
# are named differently from the matching argparse `dest` listed in VALID_ARGS.
CONDARC_ONLY_KEYS = {"pkg_format"}

log = get_logger(__name__)


@dataclass(kw_only=True)
class OutputResult:
    name: str
    success: bool
    error: str | None = None


@dataclass(kw_only=True)
class RecipeResult:
    recipe_path: str
    outputs: list[OutputResult] = field(default_factory=list)
    error: str | None = None
    activation_string: str | None = None

    @property
    def failed(self) -> bool:
        return self.error is not None or any(
            not output.success for output in self.outputs
        )

    @property
    def success(self) -> bool:
        return bool(self.outputs) and not self.failed


class CondaProgressCallback(SimpleProgressCallback):
    def __init__(self, show_logs: bool = True):
        super().__init__()
        self.show_logs = show_logs

    def on_log(self, event: LogEvent) -> None:
        if not self.show_logs:
            return

        level_name = {"error": "error", "warn": "warning"}.get(event.level, "info")
        getattr(log, level_name)(event.message)


def check_arguments_rattler(
    command: str,
    parsed: argparse.Namespace,
    parsed_only_recipe: argparse.Namespace,
    config: Config,
) -> None:
    """Validate that arguments are compatible with rattler CLI commands.

    Compares the full argparse.namespace object containing all command-line arguments against
    a stripped-down version to check for any arguments that are not supported by
    rattler-build.

    Args:
        command: The CLI command being executed (e.g. 'build', 'debug')
        parsed: Namespace object containing all parsed command-line arguments
            from the main argument parser.
        parsed_only_recipe: Namespace object containing only the recipe file as
            an argument.
        config: Build configuration used to check the dependency cutoff.
    """

    policy = config.exclude_newer_policy
    if policy is not None and policy.active:
        required_arguments = {
            "exclude_newer",
            "exclude_newer_package",
            "exclude_newer_channel",
            "exclude_newer_include_unknown_timestamp",
        }
        for method in (
            RenderedVariant.run_build,
            Package.run_tests,
            DebugSession.create,
        ):
            if not required_arguments <= signature(method).parameters.keys():
                raise CondaBuildUserError(
                    "The installed py-rattler-build does not support exclude-newer "
                    "policies for v1 recipes. Install a version with build, test, "
                    "and debug policy support."
                )

    diff = {
        k: v for k, v in vars(parsed).items() if vars(parsed_only_recipe).get(k) != v
    }

    VALID_ARGS = {
        "build": {
            "anaconda_upload",
            "anaconda_token",
            "build_only",
            "user",
            "recipe",
            "variant_config_files",
            "exclusive_config_files",
            "extra_meta",
            "output_folder",
            "set_build_id",
            "debug",
            "notest",
            "quiet",
            "skip_existing",
            "include_recipe",
            "conda_pkg_format",
            "zstd_compression_level",
            "zstd_compression_threads",
            "channel",
            "override_channels",
            "build_only",
            "post",
            "exclude_newer",
            "root-dir",
            "croot",
        },
        "render": {
            "recipe",
            "variant_config_files",
            "exclusive_config_files",
            "channel",
            "override_channels",
            "exclude_newer",
        },
        "debug": {
            "recipe",
            "output_id",
            "variant_config_files",
            "exclusive_config_files",
            "channel",
            "override_channels",
            "activate_string_only",
            "exclude_newer",
        },
    }

    # check for unsupported CLI arguments
    unsupported_keys = diff.keys() - VALID_ARGS.get(command, set())
    if unsupported_keys:
        raise ValueError(
            f"Invalid arguments for conda-{command}: {', '.join(sorted(unsupported_keys))}"
        )

    # check for unsupported condarc values
    condarc_settings = set(context.conda_build.keys())
    unsupported_condarc_keys = (
        condarc_settings - set().union(*VALID_ARGS.values()) - CONDARC_ONLY_KEYS
    )

    if unsupported_condarc_keys:
        raise ValueError(
            f"Invalid condarc settings for conda-{command}: {', '.join(sorted(unsupported_condarc_keys))}"
        )


def exclude_newer_arguments(config: Config, channels: list[str]) -> dict:
    """Translate conda's resolved cutoffs into rattler-build's Python arguments."""
    policy = config.exclude_newer_policy
    if policy is None or not policy.active:
        return {}

    def as_datetime(cutoff):
        return datetime.fromtimestamp(cutoff, UTC) if cutoff is not None else None

    channel_cutoffs = {}
    for channel in channels:
        resolved = Channel(channel)
        for override in policy.channel_cutoffs:
            if override.matches({"channel": resolved}):
                url = resolved.urls(with_credentials=True, subdirs=[""])[0]
                channel_cutoffs[url.rstrip("/") + "/"] = as_datetime(override.cutoff)

    return {
        "exclude_newer": as_datetime(policy.global_cutoff),
        "exclude_newer_package": {
            name: as_datetime(cutoff)
            for name, cutoff in (policy.package_cutoffs or {}).items()
        },
        "exclude_newer_channel": channel_cutoffs,
        "exclude_newer_include_unknown_timestamp": True,
    }


def process_recipe(
    recipe_path: str,
    variant_config: VariantConfig,
    command: str,
    output_dir: str,
    channels: list[str],
    show_logs: bool,
    no_build_id: bool,
    package_format: str | None,
    no_include_recipe: bool,
    tool_config: ToolConfiguration,
    render_config: RenderConfig,
    parsed_args: argparse.Namespace,
    config: Config,
) -> RecipeResult:
    """
    Function to parse, render and optionally build or test a conda package recipe using the py-rattler-build API.

    Workflow:
        - Load and parse the recipe via `Stage0Recipe.from_file()`
        - Render the recipe variants according to the provided variant and render configuration objects
        - Build each rendered variant using `variant.run_build()`
        - If testing is enabled, run tests on the built package with `Package.run_tests()`
    """
    result = RecipeResult(recipe_path=recipe_path)
    cutoff_arguments = exclude_newer_arguments(config, channels)

    try:
        recipe = Stage0Recipe.from_file(Path(recipe_path))
    except RecipeParseError as e:
        result.error = f"Failed to process recipe file {recipe_path}: {e}"
        return result

    try:
        rendered = recipe.render(variant_config, render_config)
    except RattlerBuildError as e:
        result.error = f"Failed to render {recipe_path}: {e}"

        if "undefined value" in str(e):
            result.error = (
                f"{result.error}\n\n"
                "A Jinja variable in this recipe is undefined.\n"
                "This often indicates missing or incorrect variant file configuration.\n"
                "Please ensure you passed the correct conda_build_config.yaml\n"
                "or any other required variant configuration file."
            )

        return result

    if command == "render":
        for item in rendered:
            data = item.recipe.to_dict()
            print(yaml.safe_dump(data, indent=2, sort_keys=False))
        return result

    if command == "debug":
        if isinstance(recipe, MultiOutputRecipe):
            if not list(rendered):
                sys.exit(
                    f"No rendered outputs were produced for {Path(recipe_path).resolve()}"
                )
            if parsed_args.output_id is None:
                output_names = sorted(
                    {
                        variant.recipe.to_dict().get("package", {}).get("name")
                        for variant in rendered
                    }
                )
                raise CondaBuildUserError(
                    f"\nFound {len(output_names)} outputs in recipe. Please specify one "
                    f"using --output-id. Available outputs: {', '.join(output_names)}"
                )
            else:
                selected_output = None
                for variant in rendered:
                    name = variant.recipe.to_dict().get("package", {}).get("name")
                    if name == parsed_args.output_id:
                        selected_output = variant
                        break

                if selected_output is None:
                    raise CondaBuildUserError(
                        f"Output '{parsed_args.output_id}' not found. "
                    )

        else:
            selected_output = rendered[0]
        try:
            session = DebugSession.create(
                variant=selected_output,
                tool_config=tool_config,
                output_dir=os.path.join(output_dir, f"debug_{int(time.time() * 1000)}"),
                channels=channels,
                progress_callback=CondaProgressCallback(show_logs=True),
                **cutoff_arguments,
            )
        except RattlerBuildError as e:
            result.error = (
                f"Failed to setup debug scripts for output {selected_output}: {e}"
            )
            return result

        result.activation_string = (
            "cd {work_dir} && {source} {activation_file}\n".format(
                work_dir=session.paths.work_dir,
                source="call" if on_win else "source",
                activation_file=session.paths.build_env_script,
            )
        )

        return result

    for i, variant in enumerate(rendered, 1):
        print(
            f"\nBuilding variant {i}/{len(rendered)} for recipe {Path(recipe_path).resolve()}"
        )

        recipe_dict = variant.recipe.to_dict()
        package_section = recipe_dict.get("package", {})
        output_name = package_section.get("name")

        try:
            build_result = variant.run_build(
                tool_config=tool_config,
                output_dir=output_dir,
                channels=channels,
                progress_callback=CondaProgressCallback(show_logs=show_logs),
                no_build_id=no_build_id,
                package_format=package_format,
                no_include_recipe=no_include_recipe,
                **cutoff_arguments,
            )
        except RattlerBuildError as e:
            result.outputs.append(
                OutputResult(
                    name=output_name,
                    success=False,
                    error=str(e),
                )
            )
            continue

        built_packages = list(build_result.packages)

        for pkg_path in built_packages:
            try:
                pkg = Package.from_file(pkg_path)
            except RattlerBuildError as e:
                result.outputs.append(
                    OutputResult(
                        name=output_name,
                        success=False,
                        error=str(e),
                    )
                )
                continue

            if not (parsed_args.notest or parsed_args.build_only):
                try:
                    # tests are run in a different directory than build, so we need to add the build
                    # directory manually as a file:// channel
                    test_channels = [Path(output_dir).resolve().as_uri(), *channels]
                    test_cutoff_arguments = cutoff_arguments
                    if cutoff_arguments:
                        test_cutoff_arguments = {
                            **cutoff_arguments,
                            "exclude_newer_channel": {
                                **cutoff_arguments["exclude_newer_channel"],
                                test_channels[0].rstrip("/") + "/": None,
                            },
                        }

                    test_results = run_v1_tests(
                        pkg,
                        channels=test_channels,
                        show_logs=show_logs,
                        **test_cutoff_arguments,
                    )
                except RattlerBuildError as e:
                    result.outputs.append(
                        OutputResult(
                            name=output_name,
                            success=False,
                            error=str(e),
                        )
                    )
                    continue

                test_failed = [r for r in test_results if not r.success]

                if test_failed:
                    result.outputs.append(
                        OutputResult(
                            name=output_name,
                            success=False,
                            error="Package tests failed",
                        )
                    )
                    continue

            result.outputs.append(
                OutputResult(
                    name=output_name,
                    success=True,
                )
            )

            # Upload package to anaconda.org
            # use the existing conda-build logic:
            #   - if no argument is passed and anaconda_token or user is in .condarc; upload
            #   - if `--no-anaconda-upload`, `--build-only` or `--post` is passed; skip upload
            if not (config.build_only or config.post):
                handle_anaconda_upload(paths=str(pkg_path), config=config)

    return result


def is_v1_package(package_path: str | os.PathLike) -> bool:
    """Return whether a package was built from a v1 ``recipe.yaml`` recipe."""
    package_path = str(package_path)
    if not package_path.endswith((".conda", ".tar.bz2")) or not os.path.isfile(
        package_path
    ):
        return False

    from conda_package_streaming.package_streaming import stream_conda_component

    with closing(stream_conda_component(package_path, component="info")) as members:
        return any(
            member.name
            in {
                "info/tests/tests.yaml",
                "info/recipe/recipe.yaml",
                "info/recipe/rendered_recipe.yaml",
            }
            for _, member in members
        )


def run_v1_tests(
    package: Package, *, channels: list[str], show_logs: bool, **cutoff_arguments
) -> list:
    """Run v1 package tests, including ``downstream`` tests."""
    return package.run_tests(
        channel=channels,
        channel_priority=(
            "strict" if str(context.channel_priority) == "strict" else "disabled"
        ),
        progress_callback=CondaProgressCallback(show_logs=show_logs),
        **cutoff_arguments,
    )


def test_v1_package(package_path: str | os.PathLike, config: Config) -> bool:
    """Run tests in a conda package built from a v1 recipe."""
    package_path = Path(package_path).resolve()
    package = Package.from_file(package_path)

    local_roots = [Path(config.output_folder).resolve()]
    if package_path.parent.name in context.known_subdirs:
        local_roots.append(package_path.parent.parent)

    output_channel = local_roots[0].as_uri()
    channels = [
        output_channel if channel == "local" else channel
        for channel in [*ensure_list(config.channel_urls), *context.channels]
    ]
    # Include the upstream build output, plus siblings when the package lives
    # in a channel. A downloaded archive's cache directory is not a channel.
    for root in reversed(dict.fromkeys(local_roots)):
        _ensure_valid_channel(str(root), config.host_subdir)
        _delegated_update_index(str(root), verbose=config.verbose)
        channel = root.as_uri()
        if channel not in channels:
            channels.insert(0, channel)

    try:
        results = run_v1_tests(
            package,
            channels=list(all_channel_urls(channels, subdirs=("",))),
            show_logs=config.verbose,
        )
    except RattlerBuildError as e:
        raise CondaBuildUserError(f"Package tests failed: {e}") from e

    if any(not result.success for result in results):
        raise CondaBuildUserError("Package tests failed")

    return True


def run_rattler(
    command: str, parsed_args: argparse.Namespace, config: Config
) -> str | int:
    """Run rattler-build for v1 recipes"""
    if command not in ("build", "debug", "render"):
        raise ValueError(f"Unrecognized subcommand: {command}")

    # Initialize configuration defaults
    skip_existing: bool | None = None
    channel_priority: str | None = None
    output_dir: str = config.croot
    no_include_recipe: bool = False
    no_build_id: bool = False
    package_format: str | None = None
    channels: list[str] = []
    extra_context: dict[str, str] = {}
    show_logs: bool = getattr(parsed_args, "quiet", False) is False
    variant_config: VariantConfig = VariantConfig()

    # select list of channels to iterate over:
    #   a) select channels passed through the CLI if --override-channels
    #   b) use all channels from Conda's context otherwise
    if parsed_args.override_channels:
        if not parsed_args.channel:
            raise CondaBuildUserError(
                "Channels must be specified using -c/--channel argument when --override-channels is used."
            )
        source_channels = parsed_args.channel
    else:
        source_channels = context.channels

    policy = config.exclude_newer_policy
    for channel in source_channels:
        # handle multichannels ('defaults', 'local' and user defined multichannels)
        # TODO: fix multichannel priority
        if channel in context.custom_multichannels:
            channels.extend(
                subchannel.urls(with_credentials=True, subdirs=[""])[0]
                if policy is not None and policy.active
                else str(subchannel)
                for subchannel in context.custom_multichannels[channel]
            )
        else:
            channels.append(channel)

    if policy is not None and policy.active:
        # Resolve conda's channel aliases before matching overrides or passing
        # channels to rattler-build, which has its own channel configuration.
        channels = [
            Channel(channel).urls(with_credentials=True, subdirs=[""])[0]
            for channel in channels
        ]

    if context.channel_priority == "strict":
        channel_priority = "strict"
    else:
        channel_priority = "disabled"

    from ..variants import find_config_files

    if len(parsed_args.recipe) > 1:
        # multi-recipe case: check if any has cbc or variants.yaml
        # if yes -> unsupported case, error out
        # if no  -> find config files
        recipes_with_cfg = [
            recipe
            for recipe in parsed_args.recipe
            if any(Path(recipe, cfg).is_file() for cfg in CONFIG_FILES)
        ]
        if recipes_with_cfg:
            raise ValueError(
                f"Recipe configuration files detected but multiple recipes were passed: {recipes_with_cfg}\n"
                "Try building recipes separately."
            )
        else:
            # single-recipe case: include recipe config files if any exist
            config_files = find_config_files(None, config, recipe_config_filenames=None)
    else:
        config_files = find_config_files(
            Path(parsed_args.recipe[0]),
            config,
            recipe_config_filenames=CONFIG_FILES,
        )

    # configure variant
    # merge config files in the order they are stacked
    if config_files:
        for variant in config_files:
            if Path(variant).name == "conda_build_config.yaml":
                # legacy conda-build format
                jinja_config = JinjaConfig(
                    platform=PlatformConfig(
                        build_platform=config.build_subdir,
                        target_platform=config.host_subdir,
                    )
                )

                variant_config = variant_config.merge(
                    VariantConfig.from_conda_build_config(variant, jinja_config)
                )
            else:
                variant_config = variant_config.merge(VariantConfig.from_file(variant))

    def get_config_value(name, fallback=None):
        value = variant_config.get(name, fallback)

        if isinstance(value, list):
            if len(value) != 1:
                raise ValueError(
                    f"Expected a single value for {name}, got {len(value)} values: {value}"
                )
            return value[0]
        return value

    build_platform = config.build_subdir  # Overridable via CONDA_SUBDIR env var
    host_platform = get_config_value("target_platform", config.host_subdir)
    target_platform = get_config_value("target_platform", config.target_subdir)
    noarch_build_platform = get_config_value("noarch_build_platform")

    # common tool / platform / render configuration
    tool_config = ToolConfiguration(
        # test execution is handled manually in process_recipe()
        test_strategy=None,
        skip_existing=skip_existing,
        noarch_build_platform=noarch_build_platform,
        channel_priority=channel_priority,
    )

    platform_config = PlatformConfig(
        target_platform=target_platform,
        build_platform=build_platform,
        host_platform=host_platform,
    )

    render_config = RenderConfig(
        platform=platform_config,
        extra_context=extra_context,
    )

    if command == "build":
        if parsed_args.extra_meta:
            extra_context.update(parsed_args.extra_meta)
        if parsed_args.output_folder:
            output_dir = parsed_args.output_folder
        no_build_id = not parsed_args.set_build_id
        skip_existing = parsed_args.skip_existing or "none"
        no_include_recipe = not parsed_args.include_recipe
        if parsed_args.conda_pkg_format == CondaPkgFormat.V2:
            package_format = "conda"
        else:
            package_format = ".tar.bz2"

    if command in ("debug", "render"):
        recipes = [str(Path(parsed_args.recipe) / "recipe.yaml")]
    else:
        recipes = [
            str(Path(recipe_dir) / "recipe.yaml") for recipe_dir in parsed_args.recipe
        ]

    recipe_results: list[RecipeResult] = []

    for recipe_path in recipes:
        recipe_results.append(
            process_recipe(
                recipe_path=recipe_path,
                variant_config=variant_config,
                command=command,
                output_dir=output_dir,
                channels=channels,
                show_logs=show_logs,
                no_build_id=no_build_id,
                package_format=package_format,
                no_include_recipe=no_include_recipe,
                tool_config=tool_config,
                render_config=render_config,
                parsed_args=parsed_args,
                config=config,
            )
        )

        if command == "render":
            # we are expecting a single recipe result
            result = recipe_results[0]
            if result.failed:
                recipe_path = Path(result.recipe_path).resolve()

                raise CondaBuildUserError(
                    "\n".join(
                        [
                            "Error:   × Failed to render recipe",
                            f"  ╰─▶ {recipe_path}",
                            "",
                            f"      {result.error}",
                        ]
                    )
                )
            return 0

        if command == "debug":
            # we are expecting a single recipe result
            result = recipe_results[0]
            if result.failed:
                recipe_path = Path(result.recipe_path).resolve()

                raise CondaBuildUserError(
                    "\n".join(
                        [
                            "Error:   Failed to debug recipe",
                            f"  ╰─▶ {recipe_path}",
                            "",
                            f"      {result.error}",
                        ]
                    )
                )
            return result.activation_string

        recipe_count = len(recipe_results)
        total_outputs = sum(len(r.outputs) for r in recipe_results)
        succeeded_outputs = sum(
            1 for r in recipe_results for output in r.outputs if output.success
        )
        failed_outputs = total_outputs - succeeded_outputs

    print("\n=== Build summary ===")
    print(
        f"Tried to build {recipe_count} recipe file{'s' if recipe_count != 1 else ''}, "
        f"resulting in {total_outputs} output{'s' if total_outputs != 1 else ''}."
    )
    print(f"{succeeded_outputs} succeeded, {failed_outputs} failed.\n")
    print("Details:")

    for recipe in recipe_results:
        recipe_icon = "❌" if recipe.failed else "✅"
        print(f"- {recipe_icon} {Path(recipe.recipe_path).resolve()}")

        if recipe.outputs:
            for output in recipe.outputs:
                if output.success:
                    print(f"  - ✅ {output.name}: Succeeded")
                else:
                    print(f"  - ❌ {output.name}: {output.error}")
        elif recipe.error:
            print(f"  - ❌ recipe: {recipe.error}")

    failed = [r for r in recipe_results if r.failed]
    if failed:
        msg_lines = ["Recipe build failures:"]
        for recipe in failed:
            msg_lines.append(f"  - {Path(recipe.recipe_path).resolve()}")
            if recipe.outputs:
                for output in recipe.outputs:
                    if not output.success:
                        reason = output.error
                        msg_lines.append(f"      - {output.name}: {reason}")
            elif recipe.error:
                msg_lines.append(f"      - recipe: {recipe.error}")

        if parsed_args.debug:
            raise CondaBuildUserError("\n".join(msg_lines))
        else:
            return 1

    return 0
