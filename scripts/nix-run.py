#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Runs a command of Nix, such as nix or nixfmt, in Docker if it is not installed, for the recipes that need Nix.

Usage: nix-run.py <command> [<argument>...]

In Docker, the command runs in the image of build/docker/nix, which is built first, with the current directory mounted.
An argument with a `*` stands for the files that match it, as in a shell. The script exits with EX_UNAVAILABLE when
neither the command nor Docker is installed.
"""

import argparse
import platform
import shutil
import sys
from pathlib import Path

from lib.attended import attend
from lib.cmd import warn

IMAGE = "hl-nixos-helper"
# The status for a tool that is missing, from sysexits.h, as contrib/bin/setup.py has it.
EX_UNAVAILABLE = 69


def expanded(args: list[str]) -> list[str]:
    """Return the arguments with each pattern replaced by the files that match it, or kept if none does."""
    return [
        name
        for arg in args
        for name in (sorted(path.as_posix() for path in Path().glob(arg)) if "*" in arg else ()) or [arg]
    ]


def in_docker(command: list[str]) -> int:
    """Build the image, run the command in it, and return the exit status."""
    status = attend("docker", "build", "-t", IMAGE, "build/docker/nix")
    if status != 0:
        return status
    options = [
        "--rm",
        "-t",
        f"--platform=linux/{platform.machine().lower()}",
        "--security-opt",
        "seccomp=unconfined",
        "-v",
        f"{Path.cwd()}:/etc/nixos",
        "-w",
        "/etc/nixos",
    ]
    return attend("docker", "run", *options, IMAGE, *command)


def main() -> int:
    """Run the command, and return its exit status."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", help="the command to run")
    parser.add_argument("args", nargs=argparse.REMAINDER, help="its arguments")
    opts = parser.parse_args()

    args = expanded(opts.args)
    if shutil.which(opts.command) is not None:
        return attend(opts.command, *args)
    if shutil.which("docker") is not None:
        return in_docker([opts.command, *args])
    warn(f"Error: neither {opts.command} nor Docker is installed")
    warn("Please install Nix from https://nixos.org/download or Docker from https://www.docker.com/get-started")
    return EX_UNAVAILABLE


if __name__ == "__main__":
    sys.exit(main())
