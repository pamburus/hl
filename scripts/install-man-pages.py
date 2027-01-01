#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Installs the man page of the working tree into ~/share/man, for `just install-man-pages`."""

import sys
from pathlib import Path

from lib.attended import attend

ARGS = ("run", "--release", "--locked", "--", "--config", "-", "--man-page")


def main() -> int:
    """Write the page under a temporary name first, so that a failed build leaves the installed one as it is."""
    share = Path.home() / "share" / "man"
    page = share / "man1" / "hl.1"
    page.parent.mkdir(parents=True, exist_ok=True)
    tmp = page.with_name("hl.1.tmp")
    with tmp.open("wb") as file:
        status = attend("cargo", *ARGS, stdout=file)
    if status != 0:
        tmp.unlink()
        return status
    tmp.replace(page)
    print(f"NOTE: ensure {share} is added to the MANPATH environment variable")
    return 0


if __name__ == "__main__":
    sys.exit(main())
