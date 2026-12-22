#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["semver==3.2.1"]
# ///
"""Exercise the scheduled lockfile refresh without crates.io or Cargo."""

import runpy
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol, override
from unittest import TestCase, main
from urllib.error import URLError

refresh = runpy.run_path(str(Path(__file__).with_name("cargo-lock-refresh.py")))
Policy = refresh["Policy"]
Publisher = refresh["Publisher"]
Refresher = refresh["Refresher"]
Release = refresh["Release"]
locked_packages = refresh["locked_packages"]
summary = refresh["summary"]

NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)
OLD = NOW - timedelta(days=30)
YOUNG = NOW - timedelta(days=2)
POLICY = Policy(
    minimum_age=timedelta(days=7),
    crates_io_users=frozenset({"trusted-user"}),
    github_owners=frozenset({"trusted-org"}),
)
TRUSTED_USER = Publisher(user="Trusted-User")
TRUSTED_REPOSITORY = Publisher(github_repository="Trusted-Org/crates")
STRANGER = Publisher(user="stranger")

Locked = list[tuple[str, str]]
Call = tuple[tuple[tuple[str, str], ...], bool]
CRATES_IO = refresh["CRATES_IO"]


class Named(Protocol):
    """A package version as the refresh passes it to the registry."""

    name: str
    version: str


def expect(actual: object, expected: object) -> None:
    """Raise an error with both values when a test expectation fails."""
    if actual != expected:
        msg = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(msg)


def raised[E: BaseException](kind: type[E], call: Callable[[], object]) -> E:
    """Return the error of the given kind that the call raises, and fail when it raises none."""
    try:
        call()
    except kind as error:
        return error
    msg = f"Expected {kind.__name__}"
    raise AssertionError(msg)


def expect_in(part: str, text: str) -> None:
    """Raise an error when the text lacks the part."""
    if part not in text:
        msg = f"Expected {part!r} in {text!r}"
        raise AssertionError(msg)


def write_lock(path: Path, packages: Locked, *, git: Locked | None = None) -> None:
    """Write a lockfile with the root package, the given crates.io packages and packages from a Git repository."""
    entries = ['version = 4\n\n[[package]]\nname = "root"\nversion = "0.1.0"\n']
    entries += [
        f'[[package]]\nname = "{name}"\nversion = "{version}"\nsource = "git+https://example.com/fork#0123"\n'
        for name, version in git or []
    ]
    entries += [
        f'[[package]]\nname = "{name}"\nversion = "{version}"\nsource = "{CRATES_IO}"\n' for name, version in packages
    ]
    path.write_text("\n".join(entries), encoding="utf-8")


def lock_of(path: Path) -> Locked:
    """Read the crates.io packages of a lockfile."""
    return sorted((package.name, package.version) for package in locked_packages(path))


class FakeRegistry:
    """Serve releases and publishers from tables."""

    def __init__(
        self, releases: dict[str, list[tuple[str, datetime]]], publishers: dict[tuple[str, str], object]
    ) -> None:
        """Serve the given releases, and the given publishers, or a stranger for other releases."""
        self.release_table = releases
        self.publisher_table = publishers
        self.publisher_lookups: Locked = []
        # Releases published after the refresh first read the index.
        self.later: dict[str, list[tuple[str, datetime]]] = {}

    def releases(self, name: str, *, fresh: bool = False) -> list[object]:
        """Return the releases of a crate, with those published later when read again."""
        table = self.release_table.get(name, []) + (self.later.get(name, []) if fresh else [])
        return [Release(version, published) for version, published in table]

    def publisher(self, package: Named) -> object:
        """Return the publisher of a release."""
        key = (package.name, package.version)
        self.publisher_lookups.append(key)
        publisher = self.publisher_table.get(key, STRANGER)
        if isinstance(publisher, Exception):
            raise publisher
        return publisher


class FakeCargo:
    """Apply scripted updates to the lockfile and record the calls."""

    def __init__(self, lockfile: Path) -> None:
        """Script updates of the given lockfile."""
        self.lockfile = lockfile
        self.results: dict[Call, Locked | None] = {}
        self.interrupts: dict[Call, BaseException] = {}
        self.calls: list[Call] = []

    def on(
        self, packages: Locked, *, cooldown: bool, result: Locked | None, interrupt: BaseException | None = None
    ) -> None:
        """Make the update of these packages leave the lockfile with the given packages, or fail without them.

        With an interrupt, the update raises it once it has written the lockfile.
        """
        self.results[tuple(packages), cooldown] = result
        if interrupt is not None:
            self.interrupts[tuple(packages), cooldown] = interrupt

    def update(self, specs: list[str], *, cooldown: bool) -> bool:
        """Run the scripted update for these arguments, which must name crates.io packages with their versions."""
        packages = []
        for spec in specs:
            source, _, package = spec.partition("#")
            expect(source, CRATES_IO)
            name, _, version = package.partition("@")
            packages.append((name, version))
        call = (tuple(packages), cooldown)
        self.calls.append(call)
        if call not in self.results:
            msg = f"unexpected cargo update {call}"
            raise AssertionError(msg)
        result = self.results[call]
        if result is None:
            return False
        write_lock(self.lockfile, result)
        if call in self.interrupts:
            raise self.interrupts[call]
        return True


class RefreshTest(TestCase):
    """Check which packages the refresh updates and with what cooldown."""

    @override
    def setUp(self) -> None:
        """Make a directory for the lockfile."""
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lockfile = Path(directory.name) / "Cargo.lock"
        self.backup = Path(directory.name) / "Cargo.lock.refresh-backup"
        self.cargo = FakeCargo(self.lockfile)
        self.logged: list[str] = []
        self.kept: dict[str, str] = {}

    def refresh(self, locked: Locked, registry: FakeRegistry) -> list[str]:
        """Refresh a lockfile with the given packages and return the reported changes."""
        write_lock(self.lockfile, locked)
        refresher = Refresher(self.lockfile, self.cargo, registry, POLICY, NOW, log=self.logged.append)
        changes = [str(line) for line in refresher.run()]
        self.kept = {str(package): reason for package, reason in refresher.kept.items()}
        return changes

    def test_young_locked_versions_stay_out_of_the_update(self) -> None:
        """Every other package is named, with its version when its name is locked twice."""
        registry = FakeRegistry(
            {
                "aged": [("1.0.0", OLD), ("1.0.1", OLD)],
                "fresh": [("0.2.0", YOUNG)],
                "twin": [("1.0.0", OLD), ("2.0.0", OLD)],
            },
            {},
        )
        updated = [("aged", "1.0.1"), ("fresh", "0.2.0"), ("twin", "1.0.0"), ("twin", "2.0.0")]
        self.cargo.on([("aged", "1.0.0"), ("twin", "1.0.0"), ("twin", "2.0.0")], cooldown=True, result=updated)

        changes = self.refresh([("aged", "1.0.0"), ("fresh", "0.2.0"), ("twin", "1.0.0"), ("twin", "2.0.0")], registry)

        expect(self.cargo.calls, [((("aged", "1.0.0"), ("twin", "1.0.0"), ("twin", "2.0.0")), True)])
        expect(changes, ["    Updating aged v1.0.0 -> v1.0.1"])
        expect(self.backup.exists(), expected=False)
        expect(lock_of(self.lockfile), updated)
        expect(len(self.logged), 1)
        expect_in("fresh v0.2.0", self.logged[0])

    def test_failed_update_stops_the_refresh(self) -> None:
        """A failure of the main update is an error."""
        registry = FakeRegistry({"aged": [("1.0.0", OLD)]}, {})
        self.cargo.on([("aged", "1.0.0")], cooldown=True, result=None)

        error = raised(RuntimeError, lambda: self.refresh([("aged", "1.0.0")], registry))
        expect(str(error), "cargo update failed")

    def test_trusted_publishers_skip_the_cooldown(self) -> None:
        """A crates.io user and a GitHub owner of a trusted publish both qualify, ignoring case."""
        registry = FakeRegistry(
            {
                "by-user": [("0.1.0", OLD), ("0.1.1", YOUNG)],
                "by-repo": [("1.0.0", OLD), ("1.1.0", YOUNG)],
            },
            {("by-user", "0.1.1"): TRUSTED_USER, ("by-repo", "1.1.0"): TRUSTED_REPOSITORY},
        )
        locked = [("by-user", "0.1.0"), ("by-repo", "1.0.0")]
        self.cargo.on([("by-repo", "1.0.0"), ("by-user", "0.1.0")], cooldown=True, result=locked)
        self.cargo.on([("by-repo", "1.0.0")], cooldown=False, result=[("by-user", "0.1.0"), ("by-repo", "1.1.0")])
        self.cargo.on([("by-user", "0.1.0")], cooldown=False, result=[("by-user", "0.1.1"), ("by-repo", "1.1.0")])

        changes = self.refresh(locked, registry)

        expect(changes, ["    Updating by-repo v1.0.0 -> v1.1.0", "    Updating by-user v0.1.0 -> v0.1.1"])

    def test_young_locked_trusted_version_updates_to_the_newest(self) -> None:
        """A trusted crate held back from the main update still gets its newest release."""
        registry = FakeRegistry({"own": [("0.1.0", YOUNG), ("0.1.1", YOUNG)]}, {("own", "0.1.1"): TRUSTED_USER})
        self.cargo.on([("own", "0.1.0")], cooldown=False, result=[("own", "0.1.1")])

        changes = self.refresh([("own", "0.1.0")], registry)

        expect(self.cargo.calls, [((("own", "0.1.0"),), False)])
        expect(changes, ["    Updating own v0.1.0 -> v0.1.1"])
        expect(self.kept, {})

    def test_untrusted_and_incompatible_releases_wait(self) -> None:
        """Young releases of strangers, other major versions and pre-releases start no update."""
        registry = FakeRegistry(
            {
                "foreign": [("1.0.0", OLD), ("1.0.1", YOUNG)],
                "own": [("1.0.0", OLD), ("1.1.0-rc.1", YOUNG), ("2.0.0", YOUNG)],
            },
            {("own", "2.0.0"): TRUSTED_USER, ("own", "1.1.0-rc.1"): TRUSTED_USER},
        )
        locked = [("foreign", "1.0.0"), ("own", "1.0.0")]
        self.cargo.on([("foreign", "1.0.0"), ("own", "1.0.0")], cooldown=True, result=locked)

        changes = self.refresh(locked, registry)

        expect(changes, [])
        expect(registry.publisher_lookups, [("foreign", "1.0.1")])

    def test_what_a_trusted_update_brings_in_goes_through_the_cooldown(self) -> None:
        """A young dependency from a stranger is moved to an older release."""
        registry = FakeRegistry(
            {"own": [("0.1.0", OLD), ("0.1.1", YOUNG)], "dep": [("1.0.0", OLD), ("1.0.1", YOUNG)]},
            {("own", "0.1.1"): TRUSTED_USER},
        )
        self.cargo.on([("own", "0.1.0")], cooldown=True, result=[("own", "0.1.0")])
        self.cargo.on([("own", "0.1.0")], cooldown=False, result=[("own", "0.1.1"), ("dep", "1.0.1")])
        self.cargo.on([("dep", "1.0.1")], cooldown=True, result=[("own", "0.1.1"), ("dep", "1.0.0")])

        changes = self.refresh([("own", "0.1.0")], registry)

        expect(changes, ["      Adding dep v1.0.0", "    Updating own v0.1.0 -> v0.1.1"])

    def test_trusted_update_is_undone_when_its_dependency_cannot_wait(self) -> None:
        """Without an older release of the young dependency, the trusted crate stays as it was."""
        registry = FakeRegistry(
            {"own": [("0.1.0", OLD), ("0.1.1", YOUNG)], "dep": [("1.0.0", YOUNG)]},
            {("own", "0.1.1"): TRUSTED_USER},
        )
        self.cargo.on([("own", "0.1.0")], cooldown=True, result=[("own", "0.1.0")])
        self.cargo.on([("own", "0.1.0")], cooldown=False, result=[("own", "0.1.1"), ("dep", "1.0.0")])
        self.cargo.on([("dep", "1.0.0")], cooldown=True, result=None)

        changes = self.refresh([("own", "0.1.0")], registry)

        expect(changes, [])
        expect(lock_of(self.lockfile), [("own", "0.1.0")])
        expect_in("dep v1.0.0", self.logged[-1])

    def test_trusted_update_is_undone_when_cargo_picks_an_untrusted_release(self) -> None:
        """The release Cargo selects must come from a trusted publisher too."""
        registry = FakeRegistry(
            {"own": [("0.1.0", OLD), ("0.1.1", YOUNG), ("0.1.2", YOUNG)]},
            {("own", "0.1.2"): TRUSTED_USER},
        )
        self.cargo.on([("own", "0.1.0")], cooldown=True, result=[("own", "0.1.0")])
        self.cargo.on([("own", "0.1.0")], cooldown=False, result=[("own", "0.1.1")])

        changes = self.refresh([("own", "0.1.0")], registry)

        expect(changes, [])
        expect(lock_of(self.lockfile), [("own", "0.1.0")])

    def test_packages_are_named_apart_from_git_packages_of_the_same_name(self) -> None:
        """A crates.io package is named by its source too, so a Git package of its name leaves it unambiguous."""
        registry = FakeRegistry({"dup": [("1.0.0", OLD)]}, {})
        self.cargo.on([("dup", "1.0.0")], cooldown=True, result=[("dup", "1.0.0")])
        write_lock(self.lockfile, [("dup", "1.0.0")], git=[("dup", "1.0.0")])

        Refresher(self.lockfile, self.cargo, registry, POLICY, NOW, log=self.logged.append).run()

        expect(self.cargo.calls, [((("dup", "1.0.0"),), True)])

    def test_trusted_update_is_undone_when_a_lookup_fails(self) -> None:
        """An error while checking what a trusted update brought in leaves the lockfile as the run found it."""
        registry = FakeRegistry(
            {"own": [("0.1.0", OLD), ("0.1.1", YOUNG)], "dep": [("1.0.1", YOUNG)]},
            {("own", "0.1.1"): TRUSTED_USER, ("dep", "1.0.1"): URLError("unreachable")},
        )
        self.cargo.on([("own", "0.1.0")], cooldown=True, result=[("own", "0.1.0")])
        self.cargo.on([("own", "0.1.0")], cooldown=False, result=[("own", "0.1.1"), ("dep", "1.0.1")])

        raised(URLError, lambda: self.refresh([("own", "0.1.0")], registry))

        expect(lock_of(self.lockfile), [("own", "0.1.0")])

    def test_interrupted_run_leaves_the_lockfile_as_it_found_it(self) -> None:
        """A run that ends with an exit during a trusted update undoes the main update as well."""
        registry = FakeRegistry(
            {"aged": [("1.0.0", OLD), ("1.0.1", OLD)], "own": [("0.1.0", OLD), ("0.1.1", YOUNG)]},
            {("own", "0.1.1"): TRUSTED_USER},
        )
        initial = [("aged", "1.0.0"), ("own", "0.1.0")]
        self.cargo.on(initial, cooldown=True, result=[("aged", "1.0.1"), ("own", "0.1.0")])
        self.cargo.on(
            [("own", "0.1.0")],
            cooldown=False,
            result=[("aged", "1.0.1"), ("own", "0.1.1"), ("dep", "1.0.0")],
            interrupt=SystemExit(143),
        )

        raised(SystemExit, lambda: self.refresh(initial, registry))

        expect(lock_of(self.lockfile), initial)
        expect(self.backup.exists(), expected=False)

    def test_young_locked_version_that_nothing_needs_any_more_goes(self) -> None:
        """A young locked version that the update leaves without a dependent is removed, not counted as moved."""
        registry = FakeRegistry({"aged": [("1.0.0", OLD), ("1.0.1", OLD)], "fresh": [("0.1.1", YOUNG)]}, {})
        self.cargo.on([("aged", "1.0.0")], cooldown=True, result=[("aged", "1.0.1")])

        changes = self.refresh([("aged", "1.0.0"), ("fresh", "0.1.1")], registry)

        expect(changes, ["    Updating aged v1.0.0 -> v1.0.1", "    Removing fresh v0.1.1"])
        expect(self.kept, {})

    def test_trusted_update_is_undone_when_it_moves_a_young_locked_version(self) -> None:
        """A trusted update whose cooldown update of what it brings in moves another young locked version is undone."""
        registry = FakeRegistry(
            {
                "own": [("0.1.0", OLD), ("0.1.1", YOUNG)],
                "dep": [("1.0.0", OLD), ("1.0.1", YOUNG)],
                "fresh": [("0.1.0", OLD), ("0.1.1", YOUNG)],
            },
            {("own", "0.1.1"): TRUSTED_USER},
        )
        initial = [("fresh", "0.1.1"), ("own", "0.1.0")]
        self.cargo.on([("own", "0.1.0")], cooldown=True, result=initial)
        self.cargo.on(
            [("own", "0.1.0")], cooldown=False, result=[("dep", "1.0.1"), ("fresh", "0.1.1"), ("own", "0.1.1")]
        )
        self.cargo.on(
            [("dep", "1.0.1")], cooldown=True, result=[("dep", "1.0.0"), ("fresh", "0.1.0"), ("own", "0.1.1")]
        )

        changes = self.refresh(initial, registry)

        expect(changes, [])
        expect(lock_of(self.lockfile), initial)
        expect_in("fresh v0.1.1 would move", self.kept["own v0.1.0"])

    def test_backup_of_an_unfinished_run_stops_the_next(self) -> None:
        """A backup that a killed run left stops the next run, which changes neither file."""
        registry = FakeRegistry({"aged": [("1.0.0", OLD), ("1.0.1", OLD)]}, {})
        write_lock(self.backup, [("aged", "1.0.0")])

        error = raised(RuntimeError, lambda: self.refresh([("aged", "1.0.1")], registry))

        expect_in(str(self.backup), str(error))
        expect(self.cargo.calls, [])
        expect(lock_of(self.lockfile), [("aged", "1.0.1")])
        expect(lock_of(self.backup), [("aged", "1.0.0")])

    def test_main_update_that_moves_a_young_locked_version_fails(self) -> None:
        """A young locked version that Cargo moves despite being left out of the update fails the run."""
        registry = FakeRegistry(
            {"aged": [("1.0.0", OLD), ("1.0.1", OLD)], "fresh": [("0.1.0", OLD), ("0.1.1", YOUNG)]}, {}
        )
        initial = [("aged", "1.0.0"), ("fresh", "0.1.1")]
        self.cargo.on([("aged", "1.0.0")], cooldown=True, result=[("aged", "1.0.1"), ("fresh", "0.1.0")])

        error = raised(RuntimeError, lambda: self.refresh(initial, registry))

        expect_in("fresh v0.1.1", str(error))
        expect(lock_of(self.lockfile), initial)

    def test_trusted_update_skips_packages_an_earlier_one_replaced(self) -> None:
        """A trusted crate that an earlier trusted update already moved forward is not updated again."""
        registry = FakeRegistry(
            {"first": [("0.1.0", OLD), ("0.1.1", YOUNG)], "second": [("0.1.0", OLD), ("0.1.1", YOUNG)]},
            {("first", "0.1.1"): TRUSTED_USER, ("second", "0.1.1"): TRUSTED_USER},
        )
        locked = [("first", "0.1.0"), ("second", "0.1.0")]
        self.cargo.on(locked, cooldown=True, result=locked)
        self.cargo.on([("first", "0.1.0")], cooldown=False, result=[("first", "0.1.1"), ("second", "0.1.1")])

        changes = self.refresh(locked, registry)

        expect(changes, ["    Updating first v0.1.0 -> v0.1.1", "    Updating second v0.1.0 -> v0.1.1"])

    def test_cooldown_skips_dependencies_an_earlier_one_replaced(self) -> None:
        """Moving one young dependency back may move another, which then needs no update of its own."""
        registry = FakeRegistry(
            {
                "own": [("0.1.0", OLD), ("0.1.1", YOUNG)],
                "x": [("1.0.0", OLD), ("1.0.1", YOUNG)],
                "y": [("2.0.0", OLD), ("2.0.1", YOUNG)],
            },
            {("own", "0.1.1"): TRUSTED_USER},
        )
        self.cargo.on([("own", "0.1.0")], cooldown=True, result=[("own", "0.1.0")])
        self.cargo.on([("own", "0.1.0")], cooldown=False, result=[("own", "0.1.1"), ("x", "1.0.1"), ("y", "2.0.1")])
        self.cargo.on([("x", "1.0.1")], cooldown=True, result=[("own", "0.1.1"), ("x", "1.0.0"), ("y", "2.0.0")])

        changes = self.refresh([("own", "0.1.0")], registry)

        expect(changes, ["    Updating own v0.1.0 -> v0.1.1", "      Adding x v1.0.0", "      Adding y v2.0.0"])

    def test_release_published_during_the_run_counts_as_young(self) -> None:
        """A version that a trusted update brings in after the index was read is checked against the fresh index."""
        registry = FakeRegistry({"own": [("0.1.0", OLD), ("0.1.1", YOUNG)]}, {("own", "0.1.1"): TRUSTED_USER})
        registry.later["dep"] = [("1.0.0", NOW)]
        self.cargo.on([("own", "0.1.0")], cooldown=True, result=[("own", "0.1.0")])
        self.cargo.on([("own", "0.1.0")], cooldown=False, result=[("own", "0.1.1"), ("dep", "1.0.0")])
        self.cargo.on([("dep", "1.0.0")], cooldown=True, result=None)

        changes = self.refresh([("own", "0.1.0")], registry)

        expect(changes, [])
        expect(lock_of(self.lockfile), [("own", "0.1.0")])

    def test_version_missing_from_the_index_counts_as_young(self) -> None:
        """A version that even the fresh index lacks is kept out like a young one."""
        registry = FakeRegistry({"own": [("0.1.0", OLD), ("0.1.1", YOUNG)]}, {("own", "0.1.1"): TRUSTED_USER})
        self.cargo.on([("own", "0.1.0")], cooldown=True, result=[("own", "0.1.0")])
        self.cargo.on([("own", "0.1.0")], cooldown=False, result=[("own", "0.1.1"), ("ghost", "1.0.0")])
        self.cargo.on([("ghost", "1.0.0")], cooldown=True, result=None)

        changes = self.refresh([("own", "0.1.0")], registry)

        expect(changes, [])

    def test_main_update_that_brings_in_a_young_release_fails(self) -> None:
        """A young untrusted release that Cargo lets into the main update fails the run instead of being kept."""
        registry = FakeRegistry({"aged": [("1.0.0", OLD), ("1.0.1", YOUNG)]}, {})
        self.cargo.on([("aged", "1.0.0")], cooldown=True, result=[("aged", "1.0.1")])

        error = raised(RuntimeError, lambda: self.refresh([("aged", "1.0.0")], registry))
        expect_in("aged v1.0.1", str(error))
        expect(lock_of(self.lockfile), [("aged", "1.0.0")])

    def test_summary_lists_changes_and_kept_versions(self) -> None:
        """The Markdown summary has a row per change and a line per version kept back."""
        registry = FakeRegistry(
            {
                "aged": [("1.0.0", OLD), ("1.0.1", OLD)],
                "fresh": [("0.2.0", YOUNG)],
                "gone": [("1.0.0", OLD)],
                "new": [("3.0.0", OLD)],
            },
            {},
        )
        self.cargo.on(
            [("aged", "1.0.0"), ("gone", "1.0.0")],
            cooldown=True,
            result=[("aged", "1.0.1"), ("fresh", "0.2.0"), ("new", "3.0.0")],
        )
        write_lock(self.lockfile, [("aged", "1.0.0"), ("fresh", "0.2.0"), ("gone", "1.0.0")])
        refresher = Refresher(self.lockfile, self.cargo, registry, POLICY, NOW, log=self.logged.append)

        text = summary(refresher.run(), refresher.kept)

        expect(
            text.splitlines(),
            [
                "| Package | From | To |",
                "| --- | --- | --- |",
                "| aged | v1.0.0 | v1.0.1 |",
                "| gone | v1.0.0 | — |",
                "| new | — | v3.0.0 |",
                "",
                "Kept at their locked versions:",
                "",
                f"* fresh v0.2.0: published {YOUNG}, inside the cooldown",
            ],
        )

    def test_summary_without_changes(self) -> None:
        """An empty refresh says so."""
        expect(summary([], {}), "No package changes.\n")


class PolicyTest(TestCase):
    """Check the matching of publishers."""

    def test_publishers(self) -> None:
        """Only the listed user or the owner of a trusted publish's repository qualify."""
        expect(POLICY.trusts(TRUSTED_USER), expected=True)
        expect(POLICY.trusts(TRUSTED_REPOSITORY), expected=True)
        expect(POLICY.trusts(STRANGER), expected=False)
        expect(POLICY.trusts(Publisher(github_repository="trusted-user/crates")), expected=False)
        expect(POLICY.trusts(Publisher(user="trusted-org")), expected=False)
        expect(POLICY.trusts(Publisher()), expected=False)

    def test_policy_file(self) -> None:
        """The repository's policy file loads."""
        policy = Policy.load(Path(__file__).parents[1] / ".github" / "cargo-lock-refresh.toml")
        expect(policy.minimum_age, timedelta(days=7))


if __name__ == "__main__":
    main()
