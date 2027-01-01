#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Copies the installed hl to a name with its version, such as hl-0.1.0, for `just install-versioned`."""

import shutil
import sys
from pathlib import Path

from lib.cmd import output, warn


def main() -> int:
    """Copy the binary next to itself, and return the exit status."""
    bin_dir = Path.home() / ".cargo" / "bin"
    # Given by its path, as on Windows a name is looked up in the current directory first, whatever `path` is.
    installed = shutil.which(bin_dir / "hl")
    if installed is None:
        warn(f"error: hl is not installed in {bin_dir}")
        return 1
    binary = Path(installed)
    name = output(installed, "--version").strip().replace(" ", "-")
    shutil.copy(binary, binary.with_name(name + binary.suffix))
    return 0


if __name__ == "__main__":
    sys.exit(main())
