#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Point the CI and coverage badges of the README in the current directory at a branch."""

import argparse
import re
import sys
from pathlib import Path

BADGE = re.compile(r"^(\[(?:ci|cov)-img\]: .*\bbranch[=/])[^/?&\s]+", re.MULTILINE)
BADGES = 2


def main() -> None:
    """Rewrite both badges, or fail without changing the README."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("branch", help="branch that the badges show")
    branch = parser.parse_args().branch
    path = Path("README.md")
    text, count = BADGE.subn(lambda match: match[1] + branch, path.read_text(encoding="utf-8"))
    if count != BADGES:
        sys.exit(f"Expected {BADGES} badges with a branch in {path}, found {count}")
    path.write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
