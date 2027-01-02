"""Reading the output of cargo and the crates.io index."""

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import NotRequired, TypedDict
from urllib.parse import quote
from urllib.request import Request, urlopen

# The source of packages from crates.io in Cargo.lock and in `cargo metadata`.
CRATES_IO = "registry+https://github.com/rust-lang/crates.io-index"

# The minimum Rust version in a manifest, as .github/workflows/ci-msrv.yml reads it.
RUST_VERSION = re.compile(r'^rust-version = "(.*)"$', re.MULTILINE)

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


def index_path(name: str) -> str:
    """Return the path of a crate's file in the sparse index of crates.io, under https://index.crates.io/."""
    name = name.lower()
    prefix = {1: "1", 2: "2", 3: f"3/{name[0]}"}.get(len(name), f"{name[:2]}/{name[2:4]}")
    return f"{prefix}/{quote(name)}"


class IndexEntry(TypedDict):
    """A release of a crate in the sparse index of crates.io."""

    vers: str
    yanked: bool
    pubtime: NotRequired[str]
    rust_version: NotRequired[str]


def index_entries(name: str, user_agent: str) -> list[IndexEntry]:
    """Read the releases of a crate from the sparse index of crates.io."""
    headers = {"User-Agent": user_agent}
    with urlopen(Request(f"https://index.crates.io/{index_path(name)}", headers=headers), timeout=30) as response:
        return [json.loads(line) for line in response if line.strip()]


# The ID of an advisory, and the name and version of the package it affects.
type Vulnerability = tuple[str, str, str]


def audit(*, fetch: bool = False, lockfile: Path | None = None) -> set[Vulnerability]:
    """Read advisory IDs and affected package versions, distinguishing findings from audit errors.

    Audit the lockfile of the current directory unless another one is given.
    """
    args = ["cargo", "audit", "--json"]
    if not fetch:
        args.append("--no-fetch")
    if lockfile:
        args += ["--file", str(lockfile)]
    result = subprocess.run(args, check=False, capture_output=True)
    # Cargo audit uses status 1 for both advisories and some operational failures.
    if result.returncode not in (0, 1) or (result.returncode == 1 and not result.stdout.strip()):
        if result.stderr:
            print(result.stderr.decode(errors="replace").rstrip(), file=sys.stderr)
        result.check_returncode()
    report = json.loads(result.stdout)
    return {
        (item["advisory"]["id"], item["package"]["name"], item["package"]["version"])
        for item in report["vulnerabilities"]["list"]
    }
