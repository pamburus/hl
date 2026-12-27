#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Check that an update of Cargo.lock changes only packages from crates.io.

The workflows that update dependencies make the new lockfile in one job and publish it from another, which checks it
with this script first. Only the packages from crates.io may differ. A version that both lockfiles have must keep its
checksum, and Cargo compares the checksums of the new versions with crates.io when it downloads them. An older version
passes too: whether it is vulnerable is for the audit of the pull request to tell.

The script needs only Python, so that the job that publishes runs no tool from elsewhere.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lib.cargo import CRATES_IO

CHECKSUM = re.compile(r"[0-9a-f]{64}")
PACKAGE_KEYS = {"name", "version", "source", "checksum", "dependencies"}


@dataclass(frozen=True)
class Lockfile:
    """The parts of a lockfile that an update may change, and those that it must keep."""

    crates: set[tuple[str, str, str]]
    # The packages of the workspace and of repositories, without their dependencies, whose versions an update changes.
    others: Counter[tuple[str, str, str | None, str | None]]
    rest: dict[str, Any]
    unknown_keys: set[str]

    @classmethod
    def load(cls, path: Path) -> Lockfile:
        """Read a lockfile."""
        rest = tomllib.loads(path.read_text(encoding="utf-8"))
        packages = rest.pop("package", [])
        return cls(
            crates={(p["name"], p["version"], p.get("checksum", "")) for p in packages if p.get("source") == CRATES_IO},
            others=Counter(
                (p["name"], p["version"], p.get("source"), p.get("checksum"))
                for p in packages
                if p.get("source") != CRATES_IO
            ),
            rest=rest,
            unknown_keys={key for package in packages for key in package} - PACKAGE_KEYS,
        )


def problems(old: Lockfile, new: Lockfile) -> list[str]:
    """Return what the new lockfile changes that an update must keep."""
    found = [
        f"{name} {version} from {source or 'the workspace'} was {action}"
        for action, difference in (("added", new.others - old.others), ("removed", old.others - new.others))
        for name, version, source, _ in sorted(difference, key=str)
    ]
    checksums = {(name, version): checksum for name, version, checksum in old.crates}
    for name, version, checksum in sorted(new.crates):
        if not CHECKSUM.fullmatch(checksum):
            found.append(f"{name} {version} has no valid checksum")
        elif checksums.get((name, version), checksum) != checksum:
            found.append(f"{name} {version} has another checksum")
    if new.rest != old.rest:
        found.append("something besides the packages changed")
    if new.unknown_keys:
        found.append(f"packages have unknown keys: {', '.join(sorted(new.unknown_keys))}")
    return found


def main() -> int:
    """Compare the lockfiles and report what an update must not change."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("old", type=Path, help="the lockfile before the update")
    parser.add_argument("new", type=Path, help="the lockfile after it")
    args = parser.parse_args()
    found = problems(Lockfile.load(args.old), Lockfile.load(args.new))
    for problem in found:
        # The lockfile is not trusted, so a line break in it must not start a line of the log.
        print(problem.encode("unicode_escape").decode(), file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
