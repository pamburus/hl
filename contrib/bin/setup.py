#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Installs the tools of each setup that is given, or runs a tool without installing it, or tells how to install them.

It exits with EX_UNAVAILABLE when it finds no way to install or run a tool, so that a caller can tell that apart from a
failure of the tool itself.
"""

import contextlib
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

ROOT = Path(__file__).absolute().parent.parent.parent

# The versions of the tools, which CI sets up too.
TOOL_VERSIONS = ROOT / ".github" / "tool-versions.json"

# How long a temporary directory of an install may stay in the store before setup takes it for one left by a crash.
STALE_SECONDS = 24 * 60 * 60


def tool_pin(tool: str) -> dict[str, str]:
    """Return a tool's entry in the versions file."""
    versions: dict[str, dict[str, str]] = json.loads(TOOL_VERSIONS.read_text(encoding="utf-8"))
    return versions[tool]


def tool_version(tool: str) -> str:
    """Return the version of a tool in the versions file."""
    return tool_pin(tool)["version"]


def found(command: str) -> bool:
    """Return whether a command is found."""
    return shutil.which(command) is not None


# The status of a command that is not found, as a shell reports it.
NOT_FOUND = 127

# The status with which the script exits when it finds no way to install or run a tool, from sysexits.h.
EX_UNAVAILABLE = 69


def launch(
    args: tuple[str, ...], *, quiet: bool = False, stdout: int | None = None, stderr: int | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a command found on PATH, reporting it with the status of a shell if it is not found.

    The command is resolved first, so that a launcher such as `npm.cmd` on Windows is found by its name.
    """
    sys.stdout.flush()
    program = shutil.which(args[0])
    if program is None:
        if not quiet:
            print(f"{args[0]}: command not found", file=sys.stderr)
        return subprocess.CompletedProcess(args, NOT_FOUND, "")
    return subprocess.run(
        [program, *args[1:]], check=False, encoding="utf-8", errors="surrogateescape", stdout=stdout, stderr=stderr
    )


def run(*args: str) -> None:
    """Run a command, or exit with its status if it fails."""
    status = launch(args).returncode
    if status != 0:
        sys.exit(status)


def succeeds(*args: str) -> bool:
    """Return whether a command succeeds, discarding its output and errors."""
    return launch(args, quiet=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def output(*args: str) -> str:
    """Return the output of a command, or exit with its status if it fails."""
    proc = launch(args, stdout=subprocess.PIPE)
    if proc.returncode != 0:
        sys.exit(proc.returncode)
    return proc.stdout


def please_install(tool: str, see: str | None = None) -> NoReturn:
    """Tell how to install a tool and exit."""
    if see is None:
        print(f"Please install {tool} manually")
    else:
        print(f"Please install {tool}")
        print(f"See {see}")
    sys.exit(EX_UNAVAILABLE)


def setup_termframe() -> None:
    """Install the version of termframe that the versions file pins, from its repository on GitHub.

    It is not on crates.io. cargo-binstall takes the version from the manifest of the default branch, which may not be
    released yet, unless the version is given, so it always is.
    """
    pinned = tool_version("termframe")
    stored(
        "termframe",
        pinned,
        "--git",
        "https://github.com/pamburus/termframe",
        f"termframe@{pinned}",
        "--disable-strategies",
        "compile",
        probe_args=("--config", "-"),
    )


def rust_is_required() -> NoReturn:
    """Tell how to install Rust and exit."""
    please_install("rust", "https://doc.rust-lang.org/cargo/getting-started/installation.html")


def setup_cargo() -> None:
    """Check that cargo is installed."""
    if not found("cargo"):
        rust_is_required()


def setup_cargo_nightly() -> None:
    """Install the nightly toolchain."""
    setup_cargo()
    setup_rustup()
    if not succeeds("rustup", "run", "nightly", "cargo", "--version"):
        print("installing nightly toolchain")
        run("rustup", "toolchain", "install", "nightly")


def setup_cargo_binstall() -> str:
    """Find the pinned installer or build it in the worktree's bootstrap cache."""
    pin = tool_pin("cargo-binstall")
    version = pin["version"]
    installed = shutil.which("cargo-binstall")
    if installed and binstall_version(installed) == version:
        return installed
    cache = Path(os.environ.get("HL_BINSTALL_CACHE", ROOT / ".tools" / sysconfig.get_platform() / "bootstrap"))
    root = cache / version
    installed = shutil.which("cargo-binstall", path=root / "bin")
    if installed and binstall_version(installed) == version:
        return installed
    toolchain = pin["rust-toolchain"]
    setup_rustup()
    if not succeeds("rustup", "run", toolchain, "cargo", "--version"):
        run("rustup", "toolchain", "install", toolchain, "--profile", "minimal")
    run(
        "rustup",
        "run",
        toolchain,
        "cargo",
        "install",
        "cargo-binstall",
        "--version",
        version,
        "--locked",
        "--root",
        str(root),
    )
    installed = shutil.which("cargo-binstall", path=root / "bin")
    if installed is None or binstall_version(installed) != version:
        please_install("cargo-binstall")
    return installed


def binstall_version(command: str) -> str:
    """Read cargo-binstall's bare version string."""
    proc = launch((command, "-V"), quiet=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def binstall(*args: str) -> None:
    """Install a crate with cargo-binstall, without asking."""
    run(setup_cargo_binstall(), *args, "--no-confirm")


def setup_cargo_edit() -> None:
    """Install the version of cargo-edit that CI uses, unless it is installed."""
    pinned = tool_version("cargo-edit")
    stored("cargo-set-version", pinned, f"cargo-edit@{pinned}", "--locked", subcommand="set-version")


def setup_rustfilt() -> None:
    """Install the version of rustfilt that CI uses."""
    pinned = tool_version("rustfilt")
    stored("rustfilt", pinned, f"rustfilt@{pinned}", "--locked")


def setup_rustup() -> None:
    """Check that rustup is installed."""
    if not found("rustup"):
        please_install("rustup", "https://rustup.rs")


def setup_rustc() -> None:
    """Check that rustc is installed."""
    if not found("rustc"):
        rust_is_required()


def setup_llvm_profdata() -> None:
    """Install llvm-profdata of the toolchain."""
    setup_rustc()
    sysroot = output("rustc", "--print=sysroot").strip()
    host = re.search(r"^host: (.*)$", output("rustc", "-vV"), re.MULTILINE)
    if host is None or not found(str(Path(sysroot) / "lib" / "rustlib" / host[1] / "bin" / "llvm-profdata")):
        setup_rustup()
        run("rustup", "component", "add", "llvm-tools-preview")


def setup_clippy() -> None:
    """Install clippy."""
    setup_rustup()
    if not re.search(r"clippy.*\(installed\)", output("rustup", "component", "list")):
        run("rustup", "component", "add", "clippy")


def setup_cargo_audit() -> None:
    """Install the version of cargo-audit that the security update workflow uses, unless it is installed."""
    pinned = tool_version("cargo-audit")
    stored("cargo-audit", pinned, f"cargo-audit@{pinned}", "--locked", subcommand="audit")


def setup_cargo_outdated() -> None:
    """Install cargo-outdated."""
    if not found("cargo-outdated"):
        binstall("cargo-outdated")


def setup_coverage_tools() -> None:
    """Install the tools of build/ci/coverage.py."""
    setup_rustfilt()
    setup_llvm_profdata()


def has_version(probe: tuple[str, ...], version: str) -> bool:
    """Return whether a command is installed at a version, as it prints it with `--version` after a name.

    The name differs from the command for some tools, such as `rust_demangle` for rustfilt, so only the version counts.
    """
    proc = launch((*probe, "--version"), quiet=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    match proc.stdout.split():
        case [_, printed] if proc.returncode == 0:
            return printed == version
        case _:
            return False


@functools.cache
def platform_dir() -> Path:
    """Return the directory of the tools of this system and machine, relative to a worktree.

    The justfile names them, as `<system>/<machine>`, so that checkouts on several systems, such as Windows and WSL, may
    share a worktree, each with its own binaries. Its recipes give the name in HL_TOOLS_PLATFORM, since they put the
    tools directory of that name first on PATH, and setup asks `just platform` for it when it runs on its own.
    """
    name = os.environ.get("HL_TOOLS_PLATFORM")
    if name is None:
        if not found("just"):
            binstall(f"just@{tool_version('just')}", "--locked")
        # The state of the repository, which the justfile exports for builds, needs git, which the platform does not.
        justfile = str(ROOT / "justfile")
        name = output("just", "--justfile", justfile, "--set", "repository-state", "none", "platform").strip()
    return Path(".tools", *name.split("/"))


@functools.cache
def tools_bin() -> Path:
    """Return the directory of the pinned tools that the justfile puts first on PATH for its recipes.

    HL_TOOLS_BIN and HL_TOOLS_STORE move it and the store, so that a test does not touch those of the repository.
    """
    if (tools := os.environ.get("HL_TOOLS_BIN")) is not None:
        return Path(tools)
    return ROOT / platform_dir() / "bin"


def store_dir() -> Path:
    """Return the store of the pinned tools: HL_TOOLS_STORE, or `share` in the platform's tools of the main worktree.

    All worktrees share the main worktree, which `git worktree list` names first. A bare repository has none, and a
    checkout without git is on its own, so each of them keeps the store in its own tools directory. A checkout without
    git is told by the missing `.git` at its top, since git would find a repository that holds the checkout.
    """
    if (store := os.environ.get("HL_TOOLS_STORE")) is not None:
        return Path(store)
    first: list[str] = []
    if (ROOT / ".git").exists() and (git := shutil.which("git")) is not None:
        # The variables that select a repository, which a hook of another repository may set, are left out, so that git
        # looks at this checkout.
        local = subprocess.run([git, "rev-parse", "--local-env-vars"], check=False, capture_output=True, text=True)
        env = {name: value for name, value in os.environ.items() if name not in local.stdout.split()}
        # The output is decoded after it is read, since reading text would turn a carriage return in a path into a
        # newline.
        proc = subprocess.run(
            [git, "-C", str(ROOT), "worktree", "list", "--porcelain", "-z"],
            check=False,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        # With -z, the fields end with NUL, which no path holds, and an empty field ends a worktree.
        if proc.returncode == 0:
            first = proc.stdout.decode("utf-8", "surrogateescape").split("\0\0", 1)[0].split("\0")
    shared = bool(first) and first[0].startswith("worktree ") and "bare" not in first[1:]
    return (Path(first[0].removeprefix("worktree ")) if shared else ROOT) / platform_dir() / "share"


def stored(
    command: str, version: str, *args: str, subcommand: str | None = None, probe_args: tuple[str, ...] = ()
) -> None:
    """Install a tool at a version into the store, unless it is there, and link it into the tools directory.

    Nothing is done when the command that comes first on PATH, which is the tools directory in the recipes, already has
    that version, such as one that CI installs. A cargo subcommand is run as cargo runs it, which looks it up on PATH,
    or in the bin directory of cargo first when that is not on PATH.

    The store holds a directory for each version in a directory for each tool, which never changes once it exists, so
    that each version is downloaded once for all worktrees and reading it needs no lock. cargo-binstall installs into a
    temporary directory next to it, which is renamed to the version directory once the tool prints that version, so
    that another process sees either no version directory or a complete one. When another process renamed its own
    first, that one is used.
    """
    probe = ("cargo", subcommand, *probe_args) if subcommand else (command, *probe_args)
    if has_version(probe, version):
        return
    store = store_dir()
    target = store / command / version
    if not target.is_dir():
        target.parent.mkdir(parents=True, exist_ok=True)
        ignore_all(store)
        remove_stale(target.parent)
        tmp = Path(tempfile.mkdtemp(prefix=".tmp-", dir=target.parent))
        binstall("--root", str(tmp), "--no-track", *args)
        installed = shutil.which(command, path=tmp / "bin")
        if installed is None or not has_version((installed, *probe[1:]), version):
            shutil.rmtree(tmp, ignore_errors=True)
            print(f"The {command} that cargo-binstall installed does not print version {version}, which CI uses")
            sys.exit(EX_UNAVAILABLE)
        try:
            tmp.rename(target)
        except OSError:
            if not target.is_dir():
                raise
            shutil.rmtree(tmp, ignore_errors=True)
    link_tools(target / "bin")
    if not has_version(probe, version):
        print(f"{command} {version}, which CI uses, is in {tools_bin()}, but `{' '.join(probe)}` does not run it")
        print(f"Please put {tools_bin()} first on PATH, as the recipes do")
        sys.exit(EX_UNAVAILABLE)


def remove_stale(tool: Path) -> None:
    """Remove the temporary directories of installs that a crash left in the store of a tool, never a version."""
    for tmp in tool.glob(".tmp-*"):
        with contextlib.suppress(FileNotFoundError):
            if time.time() - tmp.stat().st_mtime > STALE_SECONDS:
                shutil.rmtree(tmp, ignore_errors=True)


def ignore_all(directory: Path) -> None:
    """Make git ignore a directory of tools, even when the worktree is on a branch whose .gitignore does not name it."""
    if not (ignore := directory / ".gitignore").exists():
        ignore.write_text("*\n", encoding="utf-8")


def link_tools(bin_dir: Path) -> None:
    """Link each file of a bin directory of the store into the tools directory, replacing a link to another version.

    A hard link works on Windows too; a copy is made when the store is on another volume. The new link is made under a
    temporary name and renamed over the old one, so that a recipe never finds the tool missing.
    """
    tools = tools_bin()
    tools.mkdir(parents=True, exist_ok=True)
    ignore_all(tools)
    for source in bin_dir.iterdir():
        link = tools / source.name
        if link.exists() and link.samefile(source):
            continue
        tmp = tools / f".{source.name}.{uuid.uuid4().hex}.tmp"
        try:
            tmp.hardlink_to(source)
        except OSError:
            shutil.copy2(source, tmp)
        tmp.replace(link)


def setup_taplo() -> None:
    """Install the version of taplo that CI uses."""
    pinned = tool_version("taplo")
    stored("taplo", pinned, f"taplo-cli@{pinned}", "--locked", "--features=lsp")


def setup_git_cliff() -> None:
    """Install the version of git-cliff that CI and the release workflow use."""
    pinned = tool_version("git-cliff")
    stored("git-cliff", pinned, f"git-cliff@{pinned}", "--locked")


def setup_bat() -> None:
    """Install bat with cargo-binstall, unless it is found."""
    if not found("bat"):
        binstall("bat", "--locked")


def setup_markdownlint() -> None:
    """Download markdownlint-cli2 into the cache of npm, which npx may break when it does so twice at the same time."""
    find_runner("markdownlint-cli2")


SETUPS: dict[str, Callable[[], None]] = {
    "audit": setup_cargo_audit,
    "bat": setup_bat,
    "build": setup_cargo,
    "build-nightly": setup_cargo_nightly,
    "cargo-edit": setup_cargo_edit,
    "clippy": setup_clippy,
    "coverage": setup_coverage_tools,
    "git-cliff": setup_git_cliff,
    "markdownlint-cli2": setup_markdownlint,
    "outdated": setup_cargo_outdated,
    "schema": setup_taplo,
    "screenshots": setup_termframe,
}


# The ways to run each tool that runs without installing it, at its version in the versions file, in order of
# preference, with where to get it otherwise. An installed copy is not used, since its version may differ. A function
# gives them, so that the versions file is read only when a tool runs. markdownlint-cli2 runs with the Node.js that uv
# provides last, since the Node.js of the system may be too old for it.
# The arguments that check whether a runner can run a tool, and the check of the result of running the tool with them.
Probe = tuple[tuple[str, ...], Callable[[subprocess.CompletedProcess[str]], bool]]


def runners(tool: str) -> tuple[tuple[tuple[str, ...], ...], Probe, str] | None:
    """Return the ways to run a tool, how to probe them, and where to get it otherwise, or None for an unknown tool."""
    match tool:
        case "markdownlint-cli2":
            version = tool_version(tool)
            package = f"markdownlint-cli2@{version}"
            return (
                (("npx", "--yes", package), ("uv", "tool", "run", "--from", "nodejs-wheel", "npx", "--yes", package)),
                # It takes `--version` for a glob of files to lint, and prints its version first in its help, with
                # status 2.
                (("--help",), lambda proc: proc.stdout.startswith(f"markdownlint-cli2 v{version} ")),
                "https://github.com/DavidAnson/markdownlint-cli2#install",
            )
        case "tombi":
            return (
                (("uv", "tool", "run", f"tombi=={tool_version(tool)}"),),
                (("--version",), lambda proc: proc.returncode == 0),
                "https://tombi-toml.github.io/tombi/docs/installation",
            )
        case _:
            return None


TOOLS = ("markdownlint-cli2", "tombi")


def find_runner(tool: str) -> tuple[str, ...]:
    """Return the first of the runners of a tool that works, or tell how to install the tool and exit.

    Each runner is probed first, so that a runner that cannot run the tool, such as a Node.js that is too old, is told
    apart from a failure of the tool, and the next one is tried. The probe downloads the tool if it is not cached yet.
    """
    found_runners = runners(tool)
    if found_runners is None:
        print(f"Unknown tool {tool}")
        sys.exit(1)
    commands, (probe, works), see = found_runners
    for command in commands:
        proc = launch((*command, *probe), quiet=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if works(proc):
            return command
    please_install(tool, see)


def run_tool(tool: str, args: list[str]) -> NoReturn:
    """Run a tool with the first of its runners that works, and exit with its status."""
    sys.exit(launch((*find_runner(tool), *args)).returncode)


def usage() -> NoReturn:
    """Print the usage and exit."""
    print(f"Usage: {sys.argv[0]} [options] <setup>...")
    print(f"       {sys.argv[0]} run <tool> [<arg>...]")
    print("Options:")
    print("  --help  Display this help message")
    print("Setups:")
    for name in SETUPS:
        print(f"  {name}")
    print("Tools:")
    for name in TOOLS:
        print(f"  {name}")
    print(f"Exits with {EX_UNAVAILABLE} when it finds no way to install or run a tool.")
    sys.exit(1)


def main() -> None:
    """Run the setups of the arguments."""
    args = sys.argv[1:]
    if args and args[0] in {"-h", "-?", "--help"}:
        usage()
    if args and args[0] == "run":
        if len(args) == 1:
            usage()
        run_tool(args[1], args[2:])
    if args and args[0] == "--":
        args = args[1:]
    elif args and args[0].startswith("-"):
        print(f"Unknown option {args[0]}")
        sys.exit(1)

    for name in args:
        setup = SETUPS.get(name)
        if setup is None:
            print(f"Unknown setup {name}")
            sys.exit(1)
        setup()


if __name__ == "__main__":
    main()
