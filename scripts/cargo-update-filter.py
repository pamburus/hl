#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Keeps the lines of the output of `cargo update` on stdin that report the change of a package, without colors."""

import sys

from lib.cargo import update_changes


def main() -> None:
    """Filter stdin to stdout."""
    sys.stdout.buffer.writelines(line + b"\n" for line in update_changes(sys.stdin.buffer.read()))


if __name__ == "__main__":
    main()
