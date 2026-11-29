"""Sizes in bytes, written with an optional binary unit, as in `64MiB`."""

import re

# The units with the shift of their size, from the largest.
UNITS = {"GiB": 30, "MiB": 20, "KiB": 10, "": 0}


def parse_size(s: str) -> int:
    """Return a size given in bytes, KiB, MiB or GiB, in bytes."""
    m = re.fullmatch(rf"(\d+)\s*({'|'.join(UNITS)})", s)
    if not m:
        msg = f"invalid size: {s}"
        raise ValueError(msg)
    return int(m[1]) << UNITS[m[2]]


def format_size(n: int) -> str:
    """Return a size in the largest unit that divides it."""
    for unit, shift in UNITS.items():
        if shift and n >= 1 << shift and n % (1 << shift) == 0:
            return f"{n >> shift}{unit}"
    return str(n)
