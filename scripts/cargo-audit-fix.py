#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["semver==3.1.0"]
# ///
"""Apply RustSec fixes that change only patch versions in Cargo.lock."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from semver import Version

LOCKFILE = Path("Cargo.lock")
CRATES_IO = "registry+https://github.com/rust-lang/crates.io-index"


def audit(*, fetch: bool = False) -> set[tuple[str, str, str]]:
    """Read advisory IDs and affected package versions, distinguishing findings from audit errors."""
    args = ["cargo", "audit", "--json"]
    if not fetch:
        args.append("--no-fetch")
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


def rust_version(value: str) -> tuple[int, ...]:
    """Compare Cargo rust-version values, including versions without a patch component."""
    return tuple(int(part) for part in value.split(".")) + (0,) * (2 - value.count("."))


def patch_versions(name: str, current: str, msrv: str) -> list[str]:
    """Read non-yanked patch releases that declare a compatible MSRV, lowest first."""
    version = Version.parse(current)
    if version.prerelease or not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
        return []
    name = name.lower()
    path = {1: "1", 2: "2", 3: f"3/{name[0]}"}.get(len(name), f"{name[:2]}/{name[2:4]}")
    with urlopen(f"https://index.crates.io/{path}/{name}", timeout=30) as response:
        releases = [json.loads(entry) for entry in response]
    candidates = []
    for release in releases:
        candidate = Version.parse(release["vers"])
        minimum_rust = release.get("rust_version")
        if minimum_rust and rust_version(minimum_rust) > rust_version(msrv):
            continue
        if (
            not release["yanked"]
            and not candidate.prerelease
            and (candidate.major, candidate.minor) == (version.major, version.minor)
            and candidate.patch > version.patch
        ):
            candidates.append((candidate.patch, release["vers"]))
    return [value for _, value in sorted(candidates)]


def packages() -> Counter[tuple[str, str | None, str]]:
    """Count package identities, including their source and resolved version."""
    result = subprocess.run(
        ["cargo", "metadata", "--format-version=1", "--locked", "--all-features"], check=True, stdout=subprocess.PIPE
    )
    return Counter(
        (package["name"], package["source"], package["version"]) for package in json.loads(result.stdout)["packages"]
    )


def try_patch(
    name: str, old: str, new: str, findings: set[tuple[str, str, str]], msrv: str
) -> set[tuple[str, str, str]]:
    """Keep the new lockfile only if the patch clears a finding and builds at the MSRV."""
    expected = packages()
    key = (name, CRATES_IO, old)
    if expected[key] != 1:
        return findings
    del expected[key]
    expected[name, CRATES_IO, new] += 1

    before = LOCKFILE.read_bytes()
    accepted = False
    try:
        update = subprocess.run(["cargo", "update", "--package", f"{name}@{old}", "--precise", new], check=False)
        if update.returncode:
            return findings
        if packages() != expected:
            return findings
        remaining = audit()
        # An advisory that still affects this crate after the patch is an existing exposure.
        comparable = {
            (advisory, package, old if (package, version) == (name, new) else version)
            for advisory, package, version in remaining
        }
        if not comparable < findings:
            return findings
        check = subprocess.run(
            ["cargo", f"+{msrv}", "check", "--locked", "--workspace", "--all-targets", "--all-features"], check=False
        )
        accepted = check.returncode == 0
        return remaining if accepted else findings
    finally:
        if not accepted:
            LOCKFILE.write_bytes(before)


def main() -> int:
    """Try patches for each affected crate and report advisories requiring manual review."""
    msrv = tomllib.loads(Path("Cargo.toml").read_text(encoding="utf-8"))["package"]["rust-version"]
    findings = audit(fetch=True)
    installed = packages() if findings else Counter()
    for name, old in sorted({(name, version) for _, name, version in findings}):
        if (name, CRATES_IO, old) not in installed:
            continue
        current = old
        try:
            candidates = patch_versions(name, current, msrv)
        except (URLError, TimeoutError) as error:
            print(f"Could not look up updates for {name}: {error}", file=sys.stderr)
            continue
        for new in candidates:
            try:
                remaining = try_patch(name, current, new, findings, msrv)
            except (subprocess.CalledProcessError, json.JSONDecodeError) as error:
                print(f"Could not verify the patch for {name} {new}: {error}", file=sys.stderr)
                continue
            if remaining != findings:
                print(f"Updated {name} from {current} to {new}.")
                findings = remaining
                current = new
                if not any((package, version) == (name, current) for _, package, version in findings):
                    break
    for advisory, name, version in sorted(findings):
        print(f"Manual security review required for {advisory} ({name} {version}).")
    return 2 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
