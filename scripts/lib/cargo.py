"""Reading the output of cargo."""

import re

# Colors and other text attributes that cargo writes to a terminal.
COLOR = re.compile(rb"\x1b\[[0-9;]*m")
# A change of a package that `cargo update` reports, matched as by grep, whose spaces are those of the C locale.
CHANGE = re.compile(rb"\A\s*(Updating|Removing)\s+[a-zA-Z0-9_-]+\s+v", re.ASCII)


def update_changes(output: bytes) -> list[bytes]:
    """Return the lines of the output of `cargo update` that report the change of a package, without colors."""
    lines = output.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    return [line for line in (COLOR.sub(b"", line) for line in lines) if CHANGE.match(line)]
