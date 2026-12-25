#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Fail when Cargo.lock has known vulnerabilities that it does not have at a base revision.

Vulnerabilities that the base has too do not count, so that a new advisory does not fail every pull request.
"""

import argparse
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from lib.cargo import Vulnerability, audit
from lib.cmd import output


def new_vulnerabilities(before: set[Vulnerability], after: set[Vulnerability]) -> list[Vulnerability]:
    """Return the vulnerabilities added, except those that only moved to another version of the crate."""
    known = Counter((advisory, name) for advisory, name, _ in before)
    found = Counter((advisory, name) for advisory, name, _ in after)
    return sorted(
        (advisory, name, version)
        for advisory, name, version in after - before
        if found[advisory, name] > known[advisory, name]
    )


def main() -> int:
    """Compare the audits of the lockfile at the base revision and in the current directory."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "base", help="the revision to compare with, such as HEAD^1 in the merge commit of a pull request"
    )
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        lockfile = Path(directory) / "Cargo.lock"
        lockfile.write_text(output("git", "show", f"{args.base}:Cargo.lock"), encoding="utf-8")
        before = audit(fetch=True, lockfile=lockfile)
    # Without fetching again, so that both audits use the same advisories.
    added = new_vulnerabilities(before, audit())
    for advisory, name, version in added:
        print(f"{name} {version} is affected by https://rustsec.org/advisories/{advisory}.html", file=sys.stderr)
    return 1 if added else 0


if __name__ == "__main__":
    sys.exit(main())
