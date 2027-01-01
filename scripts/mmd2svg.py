#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Converts the Mermaid files of the repository to SVG files next to them, with mermaid-cli in Docker.

Docker has to be installed, which the recipe `mmd2svg` checks. The script exits with EX_UNAVAILABLE when Docker is not
running.
"""

import os
import sys
from pathlib import Path

from lib.attended import attend
from lib.cmd import executable, succeeds, warn
from lib.git import own_files

ROOT = Path(__file__).absolute().parent.parent
IMAGE = "minlag/mermaid-cli:latest"
# The status for a tool that is missing, from sysexits.h, as contrib/bin/setup.py has it.
EX_UNAVAILABLE = 69


def main() -> int:
    """Convert the files one by one, and return the status of the first conversion that fails, or 0."""
    if not succeeds(str(executable("docker")), "info"):
        warn("Error: Docker is not running")
        warn("Please start Docker Desktop or your Docker daemon")
        return EX_UNAVAILABLE
    # The files belong to the user who runs the script, where the system has user IDs.
    user = [] if sys.platform == "win32" else ["-u", f"{os.getuid()}:{os.getgid()}"]
    for file in own_files(ROOT, "*.mmd"):
        image = file.with_suffix(".svg")
        print(f"Converting: {file.as_posix()} -> {image.as_posix()}", flush=True)
        mount = ["-v", f"{ROOT / file.parent}:/data"]
        args = ["-i", f"/data/{file.name}", "-o", f"/data/{image.name}", "-b", "transparent"]
        status = attend("docker", "run", "--rm", *user, *mount, IMAGE, *args)
        if status != 0:
            return status
    print("All Mermaid files converted to SVG")
    return 0


if __name__ == "__main__":
    sys.exit(main())
