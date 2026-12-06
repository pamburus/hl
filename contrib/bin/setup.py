#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Installs the tools of each setup that is given, or tells how to install them."""

import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn

GIT_CLIFF_VERSION = (
    Path(__file__).absolute().parent.parent.parent / ".github" / "actions" / "setup-git-cliff" / "version"
)


def found(command: str) -> bool:
    """Return whether a command is found."""
    return shutil.which(command) is not None


# The status of a command that is not found, as a shell reports it.
NOT_FOUND = 127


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
    sys.exit(1)


def install(tool: str) -> bool:
    """Install a tool with the first of brew, apt-get, yum and pacman found, and return whether there was one."""
    managers = [
        ("brew", ["brew", "install"]),
        ("apt-get", ["sudo", "apt-get", "install"]),
        ("yum", ["sudo", "yum", "install"]),
        ("pacman", ["sudo", "pacman", "-S"]),
    ]
    for manager, command in managers:
        if found(manager):
            run(*command, tool)
            return True
    return False


def setup_jq() -> None:
    """Check that jq is installed."""
    if not found("jq"):
        please_install("jq", "https://stedolan.github.io/jq/")


def setup_termframe() -> None:
    """Install termframe."""
    if not found("termframe"):
        run("brew", "tap", "pamburus/homebrew-tap")
        run("brew", "install", "termframe")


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
    """Install cargo-edit."""
    if not succeeds("cargo", "set-version", "--help"):
        binstall("cargo-edit")


def setup_rustfilt() -> None:
    """Install rustfilt."""
    if not found("rustfilt"):
        binstall("rustfilt")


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
    """Install cargo-audit."""
    if found("cargo-audit"):
        return
    if found("brew"):
        run("brew", "install", "cargo-audit")
    elif found("apk"):
        run("sudo", "apk", "add", "cargo-audit")
    elif found("pacman"):
        run("sudo", "pacman", "-S", "cargo-audit")
    elif found("cargo"):
        binstall("cargo-audit")
    else:
        please_install("cargo-audit")


def setup_cargo_outdated() -> None:
    """Install cargo-outdated."""
    if not found("cargo-outdated"):
        binstall("cargo-outdated")


def setup_coverage_tools() -> None:
    """Install the tools of build/ci/coverage.py."""
    setup_llvm_profdata()
    setup_rustfilt()


def setup_taplo() -> None:
    """Install taplo."""
    if not found("taplo"):
        binstall("taplo-cli", "--locked", "--features=lsp")


def setup_tombi() -> None:
    """Install tombi."""
    if found("tombi"):
        return
    if found("brew"):
        run("brew", "install", "tombi")
    elif found("uv"):
        run("uv", "tool", "install", "tombi")
    else:
        please_install("tombi")


def setup_schema_tools() -> None:
    """Install the tools that check the schemas."""
    setup_tombi()
    setup_taplo()


def setup_gh() -> None:
    """Install gh."""
    if not found("gh") and not install("gh"):
        please_install("gh")


def install_git_cliff_binary() -> None:
    """Install the version of git-cliff that CI and the release workflow use, which the release notes test expects."""
    binstall(f"git-cliff@{GIT_CLIFF_VERSION.read_text(encoding='utf-8').strip()}", "--locked", "--no-confirm")


def setup_git_cliff() -> None:
    """Install git-cliff."""
    if found("git-cliff"):
        return
    if found("brew"):
        run("brew", "install", "git-cliff")
    elif found("apt-get") or found("yum"):
        manager = "apt-get" if found("apt-get") else "yum"
        if launch(("sudo", manager, "install", "git-cliff")).returncode != 0:
            install_git_cliff_binary()
    elif found("pacman"):
        run("sudo", "pacman", "-S", "git-cliff")
    else:
        install_git_cliff_binary()


def setup_bat() -> None:
    """Install bat, accepting the Debian and Ubuntu executable name batcat."""
    if not found("bat") and not found("batcat") and not install("bat"):
        binstall("bat", "--locked")


def setup_markdownlint() -> None:
    """Install markdownlint-cli2."""
    if found("markdownlint-cli2"):
        return
    if found("brew"):
        run("brew", "install", "markdownlint-cli2")
    elif found("npm"):
        run("npm", "install", "markdownlint-cli2", "--global")
    else:
        please_install("markdownlint-cli2")


def setup_yamllint() -> None:
    """Install yamllint."""
    if found("yamllint"):
        return
    if found("brew"):
        run("brew", "install", "yamllint")
    elif found("uv"):
        run("uv", "tool", "install", "yamllint")
    elif found("pipx"):
        run("pipx", "install", "yamllint")
    else:
        please_install("yamllint")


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
    "markdown-lint": setup_markdownlint,
    "outdated": setup_cargo_outdated,
    "schema": setup_schema_tools,
    "screenshots": setup_termframe,
    "yaml-lint": setup_yamllint,
}


def usage() -> NoReturn:
    """Print the usage and exit."""
    print(f"Usage: {sys.argv[0]} [options] <setup>...")
    print("Options:")
    print("  --help  Display this help message")
    print("Setups:")
    for name in SETUPS:
        print(f"  {name}")
    sys.exit(1)


def main() -> None:
    """Run the setups of the arguments."""
    args = sys.argv[1:]
    if args and args[0] in {"-h", "-?", "--help"}:
        usage()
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
