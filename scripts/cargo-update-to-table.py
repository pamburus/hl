#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Renders the changes of packages in the output of `cargo update` on stdin as a Markdown table, if there are any.

A line is a row of the package, its version before and its version after, or ❌ for a removed package. What follows
the versions on a line is kept after the row.
"""

import re
import sys

from lib.cargo import update_changes

ROWS = [
    (
        re.compile(rb"\A\s*Updating\s+([a-zA-Z0-9_-]+)\s+v(\S+)\s+->\s+v(\S+)", re.ASCII),
        rb"| \1 | v\2 | v\3 |",
    ),
    (
        re.compile(rb"\A\s*Removing\s+([a-zA-Z0-9_-]+)\s+v(\S+)", re.ASCII),
        "| \\1 | v\\2 | ❌ |".encode(),
    ),
]


def row(line: bytes) -> bytes:
    """Return the row of a line that reports a change."""
    for pattern, replacement in ROWS:
        line = pattern.sub(replacement, line, count=1)
    return line


def main() -> None:
    """Render the table of stdin to stdout."""
    changes = update_changes(sys.stdin.buffer.read())
    if changes:
        out = sys.stdout.buffer
        out.write(b"| Package | From | To |\n| --- | --- | --- |\n")
        out.writelines(row(line) + b"\n" for line in changes)


if __name__ == "__main__":
    main()
