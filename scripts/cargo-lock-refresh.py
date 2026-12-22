#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["semver==3.2.1"]
# ///
"""Refresh Cargo.lock under a minimum publication age, keeping locked versions that are younger than it.

A full `cargo update` with a minimum publication age fails, or downgrades a crate, when the lockfile holds a
version younger than the cooldown (rust-lang/cargo#17642). This script updates every other crates.io package
by name instead, so Cargo keeps the young ones locked and applies the cooldown to everything else.

Releases from trusted publishers skip the cooldown: such a crate is updated to its newest compatible release.
Packages that update brings in still go through the cooldown, and the update is undone if they cannot.

The script prints the changes to the lockfile on stdout as lines like those of `cargo update`, for people to read.
With `--summary`, it also writes them, with the versions it kept back, as Markdown for a pull request.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, override
from urllib.parse import quote
from urllib.request import Request, urlopen

from lib.cargo import CRATES_IO, index_entries
from lib.cmd import warn
from semver import Version

if TYPE_CHECKING:
    from collections.abc import Callable

USER_AGENT = "hl-cargo-lock-refresh (https://github.com/pamburus/hl)"
# The crawler policy of crates.io asks for at most one API request per second.
API_INTERVAL = 1.0


@dataclass(frozen=True, order=True)
class Package:
    """A locked package version."""

    name: str
    version: str

    @override
    def __str__(self) -> str:
        return f"{self.name} v{self.version}"

    @property
    def spec(self) -> str:
        """Name the package for `cargo update --package`, apart from any package of the same name elsewhere."""
        return f"{CRATES_IO}#{self.name}@{self.version}"


@dataclass(frozen=True)
class Release:
    """A release of a crate in the registry index."""

    version: str
    published: datetime | None
    yanked: bool = False


@dataclass(frozen=True)
class Publisher:
    """Who published a release: a crates.io user, or a repository through trusted publishing."""

    user: str | None = None
    github_repository: str | None = None


@dataclass(frozen=True)
class Policy:
    """The cooldown and the publishers whose releases skip it."""

    minimum_age: timedelta
    crates_io_users: frozenset[str] = frozenset()
    github_owners: frozenset[str] = frozenset()

    @classmethod
    def load(cls, path: Path) -> Policy:
        """Read the policy from a TOML file."""
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        trusted = data.get("trusted-publishers", {})
        return cls(
            minimum_age=timedelta(days=data["minimum-age-days"]),
            crates_io_users=frozenset(user.lower() for user in trusted.get("crates-io-users", [])),
            github_owners=frozenset(owner.lower() for owner in trusted.get("github-owners", [])),
        )

    def trusts(self, publisher: Publisher) -> bool:
        """Tell whether releases of this publisher skip the cooldown."""
        if publisher.user and publisher.user.lower() in self.crates_io_users:
            return True
        repository = publisher.github_repository
        return repository is not None and repository.split("/", 1)[0].lower() in self.github_owners


class Registry(Protocol):
    """Release metadata of crates."""

    def releases(self, name: str, *, fresh: bool = False) -> list[Release]:
        """Return the releases of a crate, read again from the registry when fresh."""
        ...

    def publisher(self, package: Package) -> Publisher:
        """Return the publisher of a release."""
        ...


class Cargo(Protocol):
    """Updates of the lockfile."""

    def update(self, specs: list[str], *, cooldown: bool) -> bool:
        """Update the given packages, with or without the cooldown, and tell whether Cargo succeeded."""
        ...


class CratesIo:
    """Read crates.io's sparse index and its API, caching the results."""

    def __init__(self) -> None:
        """Start with empty caches."""
        self._releases: dict[str, list[Release]] = {}
        self._publishers: dict[Package, Publisher] = {}
        self._lock = threading.Lock()
        self._api_last = 0.0

    def releases(self, name: str, *, fresh: bool = False) -> list[Release]:
        """Return the releases of a crate from the sparse index, fetched again when fresh."""
        with self._lock:
            if name in self._releases and not fresh:
                return self._releases[name]
        releases = [
            Release(
                version=entry["vers"],
                published=datetime.fromisoformat(entry["pubtime"]) if entry.get("pubtime") else None,
                yanked=entry.get("yanked", False),
            )
            for entry in index_entries(name, USER_AGENT)
        ]
        with self._lock:
            self._releases[name] = releases
        return releases

    def publisher(self, package: Package) -> Publisher:
        """Return the publisher of a release from the crates.io API."""
        if package in self._publishers:
            return self._publishers[package]
        delay = self._api_last + API_INTERVAL - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        url = f"https://crates.io/api/v1/crates/{quote(package.name)}/{quote(package.version)}"
        try:
            with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=30) as response:
                version = json.load(response)["version"]
        finally:
            self._api_last = time.monotonic()
        user = (version.get("published_by") or {}).get("login")
        trustpub = version.get("trustpub_data") or {}
        repository = trustpub.get("repository") if trustpub.get("provider") == "github" else None
        self._publishers[package] = Publisher(user=user, github_repository=repository)
        return self._publishers[package]


@dataclass
class CargoCli:
    """Run `cargo update` with the cooldown of the policy."""

    minimum_age: timedelta

    def update(self, specs: list[str], *, cooldown: bool) -> bool:
        """Update the packages; without the cooldown, Cargo may select any release of them and what they need."""
        env = dict(os.environ)
        env["CARGO_REGISTRY_GLOBAL_MIN_PUBLISH_AGE"] = f"{self.minimum_age.days} days"
        if cooldown:
            env.pop("CARGO_RESOLVER_INCOMPATIBLE_PUBLISH_AGE", None)
        else:
            env["CARGO_RESOLVER_INCOMPATIBLE_PUBLISH_AGE"] = "allow"
        args = ["cargo", "update"]
        for package in specs:
            args += ["--package", package]
        return subprocess.run(args, check=False, env=env).returncode == 0


def write_atomically(path: Path, content: bytes) -> None:
    """Replace the file with the content in one step, so that a run killed meanwhile leaves the old or the new file."""
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_bytes(content)
    temporary.replace(path)


def locked_packages(lockfile: Path) -> frozenset[Package]:
    """Return the crates.io packages in a lockfile."""
    lock = tomllib.loads(lockfile.read_text(encoding="utf-8"))
    return frozenset(
        Package(package["name"], package["version"])
        for package in lock.get("package", [])
        if package.get("source") == CRATES_IO
    )


def compatible(locked: Version, candidate: Version) -> bool:
    """Tell whether a caret requirement on the locked version allows the candidate."""
    if locked.major:
        return candidate.major == locked.major
    if locked.minor:
        return candidate.major == 0 and candidate.minor == locked.minor
    return (candidate.major, candidate.minor, candidate.patch) == (0, 0, locked.patch)


@dataclass(frozen=True)
class Change:
    """A change of a crate in the lockfile: an update, an addition or a removal."""

    name: str
    old: Version | None
    new: Version | None

    @override
    def __str__(self) -> str:
        if self.old and self.new:
            return f"    Updating {self.name} v{self.old} -> v{self.new}"
        if self.old:
            return f"    Removing {self.name} v{self.old}"
        return f"      Adding {self.name} v{self.new}"


def changes(before: frozenset[Package], after: frozenset[Package]) -> list[Change]:
    """Return the difference of two lockfiles."""
    names = sorted({package.name for package in before} | {package.name for package in after})
    result = []
    for name in names:
        old = sorted(Version.parse(p.version) for p in before if p.name == name and p not in after)
        new = sorted(Version.parse(p.version) for p in after if p.name == name and p not in before)
        if len(old) == len(new) == 1:
            result.append(Change(name, old[0], new[0]))
            continue
        result.extend(Change(name, version, None) for version in old)
        result.extend(Change(name, None, version) for version in new)
    return result


def summary(changed: list[Change], kept: dict[Package, str]) -> str:
    """Render the changes and the versions kept back as Markdown."""
    lines = []
    if changed:
        lines += ["| Package | From | To |", "| --- | --- | --- |"]
        lines += [f"| {c.name} | {f'v{c.old}' if c.old else '—'} | {f'v{c.new}' if c.new else '—'} |" for c in changed]
    else:
        lines.append("No package changes.")
    if kept:
        lines += ["", "Kept at their locked versions:", ""]
        lines += [f"* {package}: {reason}" for package, reason in sorted(kept.items())]
    return "\n".join(lines) + "\n"


@dataclass
class Refresher:
    """Refresh a lockfile under the policy."""

    lockfile: Path
    cargo: Cargo
    registry: Registry
    policy: Policy
    now: datetime
    log: Callable[[str], None] = warn
    kept: dict[Package, str] = field(default_factory=dict)
    held: set[Package] = field(default_factory=set)

    @property
    def cutoff(self) -> datetime:
        """The latest publication time that passes the cooldown."""
        return self.now - self.policy.minimum_age

    def release(self, package: Package) -> Release | None:
        """Return the release of the package version, reading the index again for a version published lately."""
        for fresh in (False, True):
            for release in self.registry.releases(package.name, fresh=fresh):
                if release.version == package.version:
                    return release
        return None

    def young(self, package: Package) -> bool:
        """Tell whether the package version is inside the cooldown."""
        return self.inside_cooldown(self.release(package))

    def inside_cooldown(self, release: Release | None) -> bool:
        """Tell whether the release is inside the cooldown; a version the index lacks counts as young."""
        if release is None:
            return True
        # The index has no publication time for the oldest releases.
        return release.published is not None and release.published > self.cutoff

    def trusted(self, package: Package) -> bool:
        """Tell whether the package version comes from a trusted publisher."""
        return self.policy.trusts(self.registry.publisher(package))

    def acceptable(self, package: Package) -> bool:
        """Tell whether the package version may enter the lockfile."""
        return not self.young(package) or self.trusted(package)

    @property
    def backup(self) -> Path:
        """Return where the run keeps a copy of the lockfile it found, until it finishes."""
        # Not ignored by git, so that a backup a killed run left shows in `git status`.
        return self.lockfile.with_name(f"{self.lockfile.name}.refresh-backup")

    def keep(self, package: Package, reason: str) -> None:
        """Record and log a version kept back."""
        self.kept[package] = reason
        self.log(f"Keeping {package}: {reason}")

    def run(self) -> list[Change]:
        """Refresh the lockfile and return its changes; a run that fails leaves the lockfile as it found it.

        A later run would take what a half-made update left for locked versions, and keep it. So the lockfile is
        backed up first, and put back if the run fails. A run that is killed leaves the backup, and the next run
        stops until someone decides what to do with it, since the lockfile may have changed since then.
        """
        if self.backup.exists():
            msg = (
                f"{self.backup} is left from a refresh that did not finish. If {self.lockfile} is still as that run "
                f"left it, restore it with `mv {self.backup} {self.lockfile}`; otherwise delete {self.backup}."
            )
            raise RuntimeError(msg)
        initial = locked_packages(self.lockfile)
        names = sorted({package.name for package in initial})
        with ThreadPoolExecutor(16) as executor:
            list(executor.map(self.registry.releases, names))

        write_atomically(self.backup, self.lockfile.read_bytes())
        try:
            changed = self.refresh(initial)
        except BaseException:
            self.backup.replace(self.lockfile)
            raise
        self.backup.unlink()
        return changed

    def refresh(self, initial: frozenset[Package]) -> list[Change]:
        """Refresh the lockfile that holds the initial packages, and return its changes."""
        held = self.held
        for package in sorted(initial):
            release = self.release(package)
            if self.inside_cooldown(release):
                held.add(package)
                self.keep(package, f"published {release.published if release else 'lately'}, inside the cooldown")
        specs = [package.spec for package in sorted(initial - held)]
        if specs and not self.cargo.update(specs, cooldown=True):
            msg = "cargo update failed"
            raise RuntimeError(msg)
        # Check what Cargo did rather than rely on it, so that a Cargo that ignores the cooldown fails the run.
        if rejected := self.rejected(initial):
            msg = f"cargo update brought in {', '.join(map(str, rejected))} inside the cooldown"
            raise RuntimeError(msg)
        if moved := self.moved(initial):
            msg = f"cargo update moved {', '.join(map(str, moved))}, which should stay locked inside the cooldown"
            raise RuntimeError(msg)

        seen: set[Package] = set()
        while upgrade := self.next_trusted_upgrade(seen):
            self.update_trusted(upgrade)

        final = locked_packages(self.lockfile)
        # A trusted update may have moved a version kept back from the main update.
        self.kept = {package: reason for package, reason in self.kept.items() if package in final}
        return changes(initial, final)

    def rejected(self, before: frozenset[Package]) -> list[Package]:
        """Return the packages that entered the lockfile since it held these, and that the policy rejects."""
        return [package for package in sorted(locked_packages(self.lockfile) - before) if not self.acceptable(package)]

    def moved(self, before: frozenset[Package], *, allowed: str | None = None) -> list[Package]:
        """Return the held packages that another version of the same crate replaced since the lockfile held these."""
        after = locked_packages(self.lockfile)
        added = {package.name for package in after - before}
        return sorted(p for p in self.held - after if p.name in added and p.name != allowed)

    def next_trusted_upgrade(self, seen: set[Package]) -> Package | None:
        """Return the next locked package, of those not seen yet, that a trusted release can update."""
        # The lockfile is read again each time, since a trusted update may replace packages not seen yet.
        for package in sorted(locked_packages(self.lockfile) - seen):
            seen.add(package)
            if self.trusted_upgrade(package):
                return package
        return None

    def trusted_upgrade(self, package: Package) -> bool:
        """Tell whether a trusted compatible release newer than the package waits in the cooldown."""
        locked = Version.parse(package.version)
        young = (
            Version.parse(release.version)
            for release in self.registry.releases(package.name)
            if not release.yanked and release.published and release.published > self.cutoff
        )
        newer = [v for v in young if not v.prerelease and v > locked and compatible(locked, v)]
        return bool(newer) and self.trusted(Package(package.name, str(max(newer))))

    def update_trusted(self, package: Package) -> None:
        """Update a crate of a trusted publisher without the cooldown, applying it to what the update brings in."""
        saved = self.lockfile.read_bytes()
        if problem := self.try_trusted(package):
            write_atomically(self.lockfile, saved)
            self.keep(package, f"from a trusted publisher, but {problem}")

    def try_trusted(self, package: Package) -> str | None:
        """Make the update of a trusted crate, and return what keeps it from being acceptable, if anything."""
        before = locked_packages(self.lockfile)
        if not self.cargo.update([package.spec], cooldown=False):
            return "cargo update failed"
        tried: set[Package] = set()
        # Each cooldown update may replace other packages the trusted update brought in, so look again after it.
        while pending := [p for p in self.rejected(before) if p.name != package.name and p not in tried]:
            added = pending[0]
            tried.add(added)
            if not self.cargo.update([added.spec], cooldown=True):
                return f"{added} is inside the cooldown and has no older compatible release"
        if rejected := self.rejected(before):
            return f"{', '.join(map(str, rejected))} would enter inside the cooldown"
        if moved := self.moved(before, allowed=package.name):
            return f"{', '.join(map(str, moved))} would move, but should stay locked inside the cooldown"
        return None


def main() -> None:
    """Refresh the lockfile of the workspace in the current directory."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--policy",
        type=Path,
        default=Path(".github/cargo-lock-refresh.toml"),
        help="the cooldown and the trusted publishers (default: %(default)s)",
    )
    parser.add_argument("--summary", type=Path, help="write the changes and the versions kept back as Markdown here")
    args = parser.parse_args()
    policy = Policy.load(args.policy)
    refresher = Refresher(
        lockfile=Path("Cargo.lock"),
        cargo=CargoCli(policy.minimum_age),
        registry=CratesIo(),
        policy=policy,
        now=datetime.now(UTC),
    )
    changed = refresher.run()
    for change in changed:
        print(change)
    if args.summary:
        args.summary.write_text(summary(changed, refresher.kept), encoding="utf-8")


if __name__ == "__main__":
    main()
