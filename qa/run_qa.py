#!/usr/bin/env python
"""Release candidate QA for conda-build, scripted so it can run on CI runners.

Run this with the Python of the environment that has the candidate installed.
It checks the install, builds a few small recipes with that install, and writes
a summary. Every check runs even if an earlier one fails.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shlex
import subprocess
import sys
import sysconfig
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
RECIPES = HERE / "recipes"
PREFIX = Path(sys.prefix)
ON_WIN = sys.platform == "win32"

# What sysconfig.get_platform() reports for a Python built for each conda subdir.
PYTHON_PLATFORMS = {
    "linux-64": ("linux-x86_64",),
    "linux-aarch64": ("linux-aarch64",),
    "osx-arm64": ("macosx-",),
    "win-64": ("win-amd64",),
    "win-arm64": ("win-arm64",),
}


class CheckFailed(Exception):
    pass


@dataclass
class Context:
    args: argparse.Namespace
    workdir: Path
    logs: Path
    env: dict[str, str]
    facts: dict[str, str] = field(default_factory=dict)
    results: list[dict[str, str]] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)

    @property
    def subdir(self) -> str:
        return self.args.expect_subdir

    def conda(self, *args: str) -> list[str]:
        return [sys.executable, "-m", "conda", *args]


def child_env(workdir: Path, condarc: Path, pkgs_dir: Path) -> dict[str, str]:
    """Environment for child processes.

    The tested prefix comes first on PATH and no conda state is inherited from
    the conda that created the environment.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(("CONDA_", "_CE_", "_CONDA_"))
    }
    if ON_WIN:
        dirs = [
            PREFIX,
            PREFIX / "Library" / "mingw-w64" / "bin",
            PREFIX / "Library" / "usr" / "bin",
            PREFIX / "Library" / "bin",
            PREFIX / "Scripts",
            PREFIX / "bin",
        ]
    else:
        dirs = [PREFIX / "bin"]
    path_key = next((key for key in env if key.upper() == "PATH"), "PATH")
    env[path_key] = os.pathsep.join([*map(str, dirs), env.get(path_key, "")])
    env["CONDARC"] = str(condarc)
    env["CONDA_PKGS_DIRS"] = str(pkgs_dir)
    env["CONDA_CHANNEL_PRIORITY"] = "flexible"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def show(cmd: list[str]) -> str:
    return " ".join(shlex.quote(str(part)) for part in cmd)


def run(
    ctx: Context,
    cmd: list[str],
    log: str,
    *,
    record: bool = True,
    extra_env: dict[str, str] | None = None,
) -> int:
    """Run a command, echo its output, and append it to a log file."""
    line = show(cmd)
    if extra_env:
        line = " ".join(f"{key}={value}" for key, value in extra_env.items()) + " " + line
    if record:
        ctx.commands.append(line)
    print(f"$ {line}", flush=True)
    with (ctx.logs / log).open("ab") as fh:
        fh.write(f"$ {line}\n".encode())
        proc = subprocess.Popen(
            cmd,
            env={**ctx.env, **(extra_env or {})},
            cwd=ctx.workdir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        assert proc.stdout is not None
        for chunk in proc.stdout:
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()
            fh.write(chunk)
        code = proc.wait()
        fh.write(f"[exit {code}]\n".encode())
    print(f"[exit {code}]", flush=True)
    return code


def capture(ctx: Context, cmd: list[str]) -> str:
    proc = subprocess.run(
        cmd, env=ctx.env, cwd=ctx.workdir, capture_output=True, check=False
    )
    out = proc.stdout.decode("utf-8", "replace")
    if proc.returncode:
        err = proc.stderr.decode("utf-8", "replace")
        raise CheckFailed(f"{show(cmd)} exited {proc.returncode}: {err.strip()[-400:]}")
    return out


def must_pass(
    ctx: Context, cmd: list[str], log: str, *, extra_env: dict[str, str] | None = None
) -> None:
    code = run(ctx, cmd, log, extra_env=extra_env)
    if code:
        raise CheckFailed(f"exit {code} from: {show(cmd)}")


def log_lines(ctx: Context, log: str, marker: str) -> list[str]:
    text = (ctx.logs / log).read_text("utf-8", "replace")
    found = []
    for line in text.splitlines():
        if marker in line:
            item = line[line.index(marker) + len(marker) :].strip()
            if item not in found:
                found.append(item)
    return found


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def package_files(ctx: Context, package: Path) -> tuple[Path, list[str]]:
    """Extract a built package and return the directory and its file list."""
    dest = ctx.workdir / "extracted" / package.name
    code = (
        "import sys; from conda_package_handling.api import extract; "
        "extract(sys.argv[1], dest_dir=sys.argv[2])"
    )
    capture(ctx, [sys.executable, "-c", code, str(package), str(dest)])
    files = (dest / "info" / "files").read_text("utf-8").splitlines()
    return dest, [name.replace("\\", "/") for name in files]


def build(
    ctx: Context,
    recipe: str,
    pattern: str,
    where: str,
    *options: str,
    name: str = "",
    extra_env: dict[str, str] | None = None,
) -> Path:
    """Build and test a recipe, then return the package it produced."""
    name = name or recipe
    croot = ctx.workdir / "bld" / name
    log = f"build-{name}.log"
    cmd = ctx.conda("build", *options, "--croot", str(croot), str(RECIPES / recipe))
    must_pass(ctx, cmd, log, extra_env=extra_env)
    found = sorted((croot / where).glob(pattern))
    if len(found) != 1:
        names = [path.name for path in found]
        raise CheckFailed(f"expected one {where}/{pattern} in {croot}, found {names}")
    return found[0]


# ---------------------------------------------------------------- checks


def check_install(ctx: Context) -> str:
    info = json.loads(capture(ctx, ctx.conda("info", "--json")))
    records = [
        json.loads(path.read_text("utf-8"))
        for path in (PREFIX / "conda-meta").glob("conda-build-*.json")
    ]
    records = [record for record in records if record["name"] == "conda-build"]
    if len(records) != 1:
        raise CheckFailed(f"expected one conda-build record, found {len(records)}")
    record = records[0]
    solver = info.get("solver")
    solver = solver.get("name", "n/a") if isinstance(solver, dict) else solver or "n/a"

    recorded_sha = record.get("sha256") or ""
    tarball = Path(record.get("package_tarball_full_path") or "")
    file_sha = sha256(tarball) if tarball.is_file() else ""

    ctx.facts.update(
        {
            "Platform": f"{info['platform']} ({platform.platform()})",
            "Hardware": (
                f"machine {platform.machine()}, "
                f"runner arch {os.environ.get('RUNNER_ARCH', 'n/a')}, "
                f"image {os.environ.get('ImageOS', 'n/a')} "
                f"{os.environ.get('ImageVersion', '')}".strip()
            ),
            "conda-build": f"`{record['version']}`, build `{record['build']}`",
            "Package": record.get("url", "n/a"),
            "SHA-256": f"`{file_sha or recorded_sha or 'n/a'}`"
            + (" (hash of the downloaded file)" if file_sha else " (from the index)"),
            "Python": f"{platform.python_version()} ({sysconfig.get_platform()})",
            "conda": f"{info['conda_version']}, solver {solver}",
            "Channels for builds": ", ".join(ctx.args.channel),
        }
    )

    for name, cmd in (
        ("conda info", ctx.conda("info")),
        ("conda config --show-sources", ctx.conda("config", "--show-sources")),
        ("conda list", ctx.conda("list", "--show-channel-urls")),
    ):
        print(f"--- {name}", flush=True)
        run(ctx, cmd, "environment.log", record=False)

    problems = []
    if record["version"] != ctx.args.expect_version:
        problems.append(f"installed {record['version']}, expected {ctx.args.expect_version}")
    if info["platform"] != ctx.subdir:
        problems.append(f"conda platform is {info['platform']}, expected {ctx.subdir}")
    python_platform = sysconfig.get_platform()
    if not python_platform.startswith(PYTHON_PLATFORMS[ctx.subdir]):
        problems.append(f"Python is built for {python_platform}, expected {ctx.subdir}")
    if file_sha and recorded_sha and file_sha != recorded_sha:
        problems.append(f"file hash {file_sha} differs from index hash {recorded_sha}")
    if problems:
        raise CheckFailed("; ".join(problems))
    return f"{record['version']} {record['build']} on {info['platform']}, Python built for {python_platform}"


def check_module_version(ctx: Context) -> str:
    imported = capture(
        ctx, [sys.executable, "-c", "import conda_build; print(conda_build.__version__)"]
    ).strip()
    if imported != ctx.args.expect_version:
        raise CheckFailed(
            f"`conda_build.__version__` is `{imported}`, the package is `{ctx.args.expect_version}`"
        )
    return f"`conda_build.__version__` is `{imported}`"


def check_pip(ctx: Context) -> str:
    must_pass(ctx, [sys.executable, "-m", "pip", "check"], "pip-check.log")
    return "`pip check` reports no broken requirements"


def check_cli(ctx: Context) -> str:
    commands = (
        "build",
        "render",
        "skeleton",
        "inspect",
        "debug",
        "metapackage",
        "convert",
        "develop",
    )
    failed = [
        name
        for name in commands
        if run(ctx, ctx.conda(name, "--help"), "cli-help.log", record=False)
    ]
    if failed:
        raise CheckFailed(f"--help failed for: {', '.join(failed)}")
    return f"`conda <command> --help` works for {', '.join(commands)}"


def check_v0_python(ctx: Context) -> str:
    package = build(ctx, "v0-py", "qa-v0-py-1.0.0-*.conda", "noarch")
    return f"built and tested `{package.name}`"


def check_v0_compiled(ctx: Context) -> str:
    package = build(ctx, "v0-c", "qa-v0-c-1.0.0-*.conda", ctx.subdir)
    _, files = package_files(ctx, package)
    binary = [name for name in files if "qa-hello" in name]
    return f"built and tested `{package.name}` ({', '.join(binary)})"


def check_v1_python(ctx: Context) -> str:
    package = build(ctx, "v1-py", "qa-v1-py-1.0.0-*.conda", "noarch")
    return f"built and tested `{package.name}`"


def check_v1_python_utf8(ctx: Context) -> str:
    # Before Python 3.15, output written to a pipe on Windows uses the ANSI
    # code page. This repeats the v1 build with UTF-8 mode switched on.
    package = build(
        ctx,
        "v1-py",
        "qa-v1-py-1.0.0-*.conda",
        "noarch",
        name="v1-py-utf8",
        extra_env={"PYTHONUTF8": "1"},
    )
    return f"built and tested `{package.name}` with `PYTHONUTF8=1`"


def check_python_paths(ctx: Context) -> str:
    package = build(ctx, "py-paths", "qa-py-paths-1.0.0-*.conda", ctx.subdir)
    _, files = package_files(ctx, package)
    module = [name for name in files if name.endswith("qa_py_paths/__init__.py")]
    if len(module) != 1 or "site-packages/" not in module[0]:
        raise CheckFailed(f"module not packaged under site-packages: {module}")
    seen = log_lines(ctx, "build-py-paths.log", "QA-PATHS ")
    if not any(line.startswith("STDLIB_DIR=") for line in seen):
        raise CheckFailed("the path comparison did not run during the build")
    details = [f"built and tested `{package.name}`", f"packaged as `{module[0]}`"]
    details += [f"`{line}`" for line in seen]
    return "<br>".join(details)


def check_legacy_noarch(ctx: Context) -> str:
    # conda runs every pre-link script of a transaction before it links any
    # package, so link.py only finds a Python that an earlier transaction put
    # there. conda-build's own test phase installs both at once, hence --no-test.
    package = build(
        ctx, "legacy-noarch", "qa-legacy-noarch-1.0.0-*.conda", "noarch", "--no-test"
    )
    dest, files = package_files(ctx, package)
    for name in ("link.py", "site-packages/qa_legacy_noarch.py"):
        if name not in files:
            raise CheckFailed(f"{name} missing from {package.name}: {files}")
    log = "legacy-noarch-install.log"
    must_pass(ctx, [sys.executable, "-m", "py_compile", str(dest / "link.py")], log)

    env_prefix = ctx.workdir / "legacy-env"
    channel = (ctx.workdir / "bld" / "legacy-noarch").as_uri()
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    must_pass(
        ctx,
        ctx.conda("create", "--yes", "--prefix", str(env_prefix), f"python={version}"),
        log,
    )
    must_pass(
        ctx,
        ctx.conda(
            "install",
            "--yes",
            "--prefix",
            str(env_prefix),
            "--channel",
            channel,
            "qa-legacy-noarch",
        ),
        log,
    )
    # link.py records what it linked in this file; conda itself does not write it.
    manifest = env_prefix / "conda-meta" / f"{package.name.removesuffix('.conda')}.files"
    if not manifest.is_file():
        raise CheckFailed(f"link.py did not write {manifest.name}")
    linked = [
        line
        for line in manifest.read_text("utf-8").splitlines()
        if line.endswith("qa_legacy_noarch.py")
    ]
    if not linked:
        raise CheckFailed(f"{manifest.name} does not list the module")

    in_env = ctx.conda("run", "--prefix", str(env_prefix), "--no-capture-output")
    must_pass(ctx, [*in_env, "python", str(HERE / "checks" / "legacy_installed.py")], log)
    must_pass(ctx, [*in_env, "qa-legacy-noarch"], log)
    seen = log_lines(ctx, log, "QA-PATHS ")
    details = [
        f"built `{package.name}`",
        f"`link.py` compiles, and ran when the package was installed into a Python {version} environment",
        f"`link.py` linked `{linked[0]}`",
    ]
    details += [f"`{line}`" for line in seen]
    return "<br>".join(details)


# ---------------------------------------------------------------- driver


def run_check(ctx: Context, name: str, func) -> None:
    print(f"::group::{name}", flush=True)
    start = time.time()
    try:
        detail = func(ctx)
        status = "pass"
    except CheckFailed as exc:
        status, detail = "FAIL", str(exc)
    except Exception as exc:  # keep going so one broken check does not hide the rest
        traceback.print_exc()
        status, detail = "FAIL", f"{type(exc).__name__}: {exc}"
    seconds = time.time() - start
    print(f"{status}: {name} ({seconds:.0f}s) {detail}", flush=True)
    print("::endgroup::", flush=True)
    ctx.results.append(
        {"check": name, "status": status, "detail": detail, "seconds": f"{seconds:.0f}"}
    )


def write_summary(ctx: Context) -> str:
    failed = [result for result in ctx.results if result["status"] != "pass"]
    lines = [
        f"## conda-build {ctx.args.expect_version} QA on {ctx.subdir}",
        "",
        f"Result: {'FAIL' if failed else 'pass'} "
        f"({len(ctx.results) - len(failed)} of {len(ctx.results)} checks passed)",
        "",
        "| | |",
        "|---|---|",
        *(f"| {key} | {value} |" for key, value in ctx.facts.items()),
        "",
        "| Check | Result | Seconds | Details |",
        "|---|---|---|---|",
    ]
    for result in ctx.results:
        detail = result["detail"].replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {result['check']} | {result['status']} | {result['seconds']} | {detail} |"
        )
    lines += ["", "<details><summary>Commands</summary>", "", "```"]
    lines += ctx.commands
    lines += ["```", "", "</details>", ""]
    text = "\n".join(lines)
    (ctx.workdir / "summary.md").write_text(text, "utf-8")
    (ctx.logs / "results.json").write_text(
        json.dumps({"facts": ctx.facts, "results": ctx.results}, indent=2), "utf-8"
    )
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(text)
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect-version", required=True)
    parser.add_argument("--expect-subdir", required=True, choices=sorted(PYTHON_PLATFORMS))
    parser.add_argument(
        "--channel",
        action="append",
        required=True,
        help="channel for build dependencies, highest priority first",
    )
    parser.add_argument("--workdir", required=True, type=Path)
    parser.add_argument("--pkgs-dir", type=Path, help="package cache, default <workdir>/pkgs")
    parser.add_argument(
        "--python-item",
        action="store_true",
        help="also check Python paths and a legacy noarch_python package",
    )
    args = parser.parse_args()

    workdir = args.workdir.resolve()
    logs = workdir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    condarc = workdir / "condarc.yml"
    condarc.write_text(
        "channels:\n" + "".join(f"  - {channel}\n" for channel in args.channel), "utf-8"
    )
    env = child_env(workdir, condarc, (args.pkgs_dir or workdir / "pkgs").resolve())
    ctx = Context(args=args, workdir=workdir, logs=logs, env=env)

    checks = [
        ("Install", check_install),
        ("Module version", check_module_version),
        ("pip check", check_pip),
        ("Command line", check_cli),
        ("v0 recipe, noarch Python", check_v0_python),
        ("v0 recipe, compiled", check_v0_compiled),
        ("v1 recipe, noarch Python", check_v1_python),
    ]
    if ON_WIN and sys.version_info < (3, 15):
        checks.append(("v1 recipe, noarch Python, UTF-8 mode", check_v1_python_utf8))
    if args.python_item:
        checks += [
            ("Python package and path variables", check_python_paths),
            ("Legacy noarch_python package", check_legacy_noarch),
        ]
    for name, func in checks:
        run_check(ctx, name, func)

    print(write_summary(ctx), flush=True)
    return 1 if any(result["status"] != "pass" for result in ctx.results) else 0


if __name__ == "__main__":
    sys.exit(main())
