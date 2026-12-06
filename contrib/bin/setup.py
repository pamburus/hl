#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Installs the tools of each setup that is given, or runs a tool without installing it, or tells how to install them.

It exits with EX_UNAVAILABLE when it finds no way to install or run a tool, so that a caller can tell that apart from a
failure of the tool itself.
"""

import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

# The versions of the tools, which CI sets up too.
TOOL_VERSIONS = Path(__file__).absolute().parent.parent.parent / ".github" / "tool-versions.json"


def tool_version(tool: str) -> str:
    """Return the version of a tool in the versions file."""
    versions: dict[str, dict[str, str]] = json.loads(TOOL_VERSIONS.read_text(encoding="utf-8"))
    return versions[tool]["version"]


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


def install(tool: str) -> bool:
    """Install a tool with the first of brew, apt-get, yum, pacman and scoop found, and return whether there was one."""
    managers = [
        ("brew", ["brew", "install"]),
        ("apt-get", ["sudo", "apt-get", "install"]),
        ("yum", ["sudo", "yum", "install"]),
        ("pacman", ["sudo", "pacman", "-S"]),
        ("scoop", ["scoop", "install"]),
    ]
    for manager, command in managers:
        if found(manager):
            run(*command, tool)
            return True
    return False


def setup_jq() -> None:
    """Install jq."""
    if not found("jq") and not install("jq"):
        please_install("jq", "https://jqlang.org/download/")


def setup_termframe() -> None:
    """Install termframe."""
    if found("termframe"):
        return
    if found("brew"):
        run("brew", "tap", "pamburus/homebrew-tap")
        run("brew", "install", "termframe")
    else:
        binstall_github("pamburus/termframe", "termframe", tool_version("termframe"))


def binstall_github(repo: str, crate: str, version: str) -> None:
    """Install the binary of a version of a crate that is not on crates.io from its repository on GitHub.

    cargo-binstall takes the version from the manifest of the default branch, which may not be released yet, unless
    the version is given, so it always is.
    """
    binstall(
        "--git", f"https://github.com/{repo}", f"{crate}@{version}", "--no-confirm", "--disable-strategies", "compile"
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


def setup_cargo_binstall() -> None:
    """Install cargo-binstall."""
    if found("cargo-binstall"):
        pass
    elif found("scoop"):
        run("scoop", "install", "cargo-binstall")
    elif found("cargo"):
        run("cargo", "install", "cargo-binstall", "--locked")
    else:
        please_install("cargo-binstall")


def binstall(*args: str) -> None:
    """Install a crate with cargo-binstall."""
    setup_cargo_binstall()
    run("cargo", "binstall", *args)


def setup_cargo_edit() -> None:
    """Install the version of cargo-edit that CI uses, unless it is installed."""
    pinned = tool_version("cargo-edit")
    binstall_pinned(
        "cargo-set-version", pinned, f"cargo-edit@{pinned}", "--locked", "--no-confirm", probe=("cargo", "set-version")
    )


def setup_rustfilt() -> None:
    """Install the version of rustfilt that CI uses, unless it is installed."""
    pinned = tool_version("rustfilt")
    binstall_pinned("rustfilt", pinned, f"rustfilt@{pinned}", "--locked", "--no-confirm")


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
    binstall_pinned(
        "cargo-audit", pinned, f"cargo-audit@{pinned}", "--locked", "--no-confirm", probe=("cargo", "audit")
    )


def setup_cargo_outdated() -> None:
    """Install cargo-outdated."""
    if not found("cargo-outdated"):
        binstall("cargo-outdated")


def setup_coverage_tools() -> None:
    """Install the tools of build/ci/coverage.sh."""
    setup_rustfilt()
    setup_jq()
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


def binstall_pinned(command: str, version: str, *args: str, probe: tuple[str, ...] = ()) -> None:
    """Install a command at a version with cargo-binstall, unless the command found on PATH has that version.

    The probe is how the recipes run the command, such as `cargo audit` for cargo-audit, and the command itself if it
    is not given. If another version still comes first after that, which cargo-binstall cannot change, it exits with
    EX_UNAVAILABLE, so that a recipe does not run a version other than the one CI uses.
    """
    probe = probe or (command,)
    if has_version(probe, version):
        return
    binstall(*args)
    if not has_version(probe, version):
        print(f"{shutil.which(command) or command} comes first on PATH and is not {command} {version}, which CI uses")
        print("Please remove it, or put the bin directory of cargo first on PATH")
        sys.exit(EX_UNAVAILABLE)


def setup_taplo() -> None:
    """Install the version of taplo that CI uses, unless it is installed."""
    pinned = tool_version("taplo")
    binstall_pinned("taplo", pinned, f"taplo-cli@{pinned}", "--locked", "--features=lsp", "--no-confirm")


def setup_gh() -> None:
    """Install gh."""
    if not found("gh") and not install("gh"):
        please_install("gh")


def setup_git_cliff() -> None:
    """Install the version of git-cliff that CI and the release workflow use, unless it is installed."""
    pinned = tool_version("git-cliff")
    binstall_pinned("git-cliff", pinned, f"git-cliff@{pinned}", "--locked", "--no-confirm")


def setup_bat() -> None:
    """Install bat."""
    if not found("bat") and not install("bat"):
        binstall("bat", "--locked")


SETUPS: dict[str, Callable[[], None]] = {
    "audit": setup_cargo_audit,
    "bat": setup_bat,
    "build": setup_cargo,
    "build-nightly": setup_cargo_nightly,
    "cargo-edit": setup_cargo_edit,
    "clippy": setup_clippy,
    "coverage": setup_coverage_tools,
    "gh": setup_gh,
    "git-cliff": setup_git_cliff,
    "jq": setup_jq,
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


def run_tool(tool: str, args: list[str]) -> NoReturn:
    """Run a tool with the first of its runners that works, and exit with its status.

    Each runner is probed first, so that a runner that cannot run the tool, such as a Node.js that is too old, is told
    apart from a failure of the tool, and the next one is tried.
    """
    found_runners = runners(tool)
    if found_runners is None:
        print(f"Unknown tool {tool}")
        sys.exit(1)
    commands, (probe, works), see = found_runners
    for command in commands:
        proc = launch((*command, *probe), quiet=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if works(proc):
            sys.exit(launch((*command, *args)).returncode)
    please_install(tool, see)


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
