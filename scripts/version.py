#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Prints the version of hl in the working tree, for `just version`."""

import sys

from lib.cmd import warn
from lib.package import hl_version


def main() -> int:
    """Print the version, and return the exit status."""
    version = hl_version()
    if version is None:
        warn("error: the workspace has no package hl")
        return 1
    print(version)
    return 0


if __name__ == "__main__":
    sys.exit(main())
