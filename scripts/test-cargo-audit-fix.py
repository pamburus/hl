#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["semver==3.1.0"]
# ///
"""Exercise the stable security updater without a live advisory database or Cargo build."""

import io
import json
import runpy
import subprocess
import tomllib
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from unittest import TestCase, main
from unittest.mock import patch
from urllib.error import URLError

updater = runpy.run_path(str(Path(__file__).with_name("cargo-audit-fix.py")))["main"]


def package(version: str, *, name: str = "leaf") -> str:
    """Construct a crates.io package entry for a test lockfile."""
    return (
        f'[[package]]\nname = "{name}"\n'
        f'version = "{version}"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
    )


def expect(actual: object, expected: object) -> None:
    """Raise an error with both values when a test expectation fails."""
    if actual != expected:
        msg = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(msg)


def metadata(args: list[str], *, check: bool, stdout: int | None) -> subprocess.CompletedProcess[bytes]:
    """Stand in for Cargo's package inventory from the fixture's current lockfile."""
    expect(args, ["cargo", "metadata", "--format-version=1", "--locked", "--all-features"])
    expect(check, expected=True)
    expect(stdout, subprocess.PIPE)
    packages = tomllib.loads(Path("Cargo.lock").read_text(encoding="utf-8"))["package"]
    return subprocess.CompletedProcess(args, 0, json.dumps({"packages": packages}).encode())


class SecurityUpdateTest(TestCase):
    """Check advisory clearance and rollback in the targeted updater."""

    def check_updates(
        self,
        *,
        expected_status: int,
        expected_version: str,
        change_unrelated: bool = False,
        failure: Literal["msrv", "metadata-before", "metadata-after", "audit-1", "audit-2"] | None = None,
    ) -> None:
        """Run the full update loop with deterministic audit results and Cargo behavior."""
        version = "1.2.0"
        inventory_calls = 0
        # The inventory calls after the first accepted patch are before and after the second update.
        failed_inventory_call = {"metadata-before": 4, "metadata-after": 5}.get(failure or "", 0)
        failed_audit_status = {"audit-1": 1, "audit-2": 2}.get(failure or "", 0)
        path = Path("Cargo.lock")
        unrelated = package("2.0.0", name="unrelated")
        resolved_unrelated = package("2.0.1", name="unrelated") if change_unrelated else unrelated
        candidates = ("1.2.2",) if change_unrelated else ("1.2.1", "1.2.2")

        def audit(args: list[str]) -> subprocess.CompletedProcess[bytes]:
            flags = [] if version == "1.2.0" else ["--no-fetch"]
            expect(args, ["cargo", "audit", "--json", *flags])
            if failed_audit_status and version == "1.2.2":
                return subprocess.CompletedProcess(args, failed_audit_status, b"", b"Advisory database unavailable\n")
            advisories = {"1.2.0": ("A", "B"), "1.2.1": ("B",)}.get(version, ())
            report = {
                "vulnerabilities": {
                    "list": [
                        {"advisory": {"id": advisory}, "package": {"name": "leaf", "version": version}}
                        for advisory in advisories
                    ]
                }
            }
            return subprocess.CompletedProcess(args, int(bool(advisories)), json.dumps(report).encode(), b"")

        def cargo(
            args: list[str], *, check: bool, stdout: int | None = None, capture_output: bool = False
        ) -> subprocess.CompletedProcess[bytes]:
            nonlocal version, inventory_calls
            if args[1] == "metadata":
                inventory_calls += 1
                if inventory_calls == failed_inventory_call:
                    raise subprocess.CalledProcessError(1, args)
                return metadata(args, check=check, stdout=stdout)
            expect(check, expected=False)
            if capture_output:
                return audit(args)
            if args[1] == "update":
                expect(args[3], f"leaf@{version}")
                version = args[-1]
                path.write_text(package(version) + resolved_unrelated, encoding="utf-8")
                return subprocess.CompletedProcess(args, 0)
            expect(args[1:4], ["+1.86.0", "check", "--locked"])
            return subprocess.CompletedProcess(args, int(version == "1.2.2" and failure == "msrv"))

        with TemporaryDirectory() as directory, chdir(directory):
            path.write_text(package(version) + unrelated, encoding="utf-8")
            Path("Cargo.toml").write_text('[package]\nrust-version = "1.86.0"\n', encoding="utf-8")
            with (
                patch.dict(updater.__globals__, {"patch_versions": lambda *_: list(candidates)}),
                patch.object(subprocess, "run", side_effect=cargo),
                patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                expect(updater(), expected_status)
            if expected_version == "1.2.1":
                expect("Manual security review required for B (leaf 1.2.1)." in output.getvalue(), expected=True)
            expect(path.read_text(encoding="utf-8"), package(expected_version) + unrelated)

    def test_continue_to_complete_fix(self) -> None:
        """A partial fix must not stop the search for a compatible complete fix."""
        self.check_updates(expected_status=0, expected_version="1.2.2")

    def test_keep_partial_fix_when_next_patch_fails(self) -> None:
        """An incompatible later patch must not undo earlier security fixes."""
        self.check_updates(expected_status=2, expected_version="1.2.1", failure="msrv")

    def test_keep_partial_fix_when_next_metadata_fails(self) -> None:
        """A failed inventory check must restore the last verified lockfile and report the residual advisory."""
        self.check_updates(expected_status=2, expected_version="1.2.1", failure="metadata-after")

    def test_restore_lockfile_when_unrelated_package_changes(self) -> None:
        """Reject a security fix that also changes another resolved dependency."""
        self.check_updates(expected_status=2, expected_version="1.2.0", change_unrelated=True)

    def test_keep_partial_fix_when_next_initial_inventory_fails(self) -> None:
        """An inventory failure before the next update leaves its advisory outstanding."""
        self.check_updates(expected_status=2, expected_version="1.2.1", failure="metadata-before")

    def test_keep_partial_fix_when_next_audit_fails(self) -> None:
        """An audit failure rolls back the tentative patch and leaves its advisory outstanding."""
        for failure in ("audit-1", "audit-2"):
            with self.subTest(failure=failure):
                self.check_updates(expected_status=2, expected_version="1.2.1", failure=failure)

    def test_patch_selection_with_build_metadata(self) -> None:
        """Keep the full version of a newer stable patch and skip prereleases and same-patch builds."""
        versions = ["1.2.10", "1.2.4+spec-1.1.0", "1.2.3+spec-1.2.0", "1.2.5-rc.1+build", "1.3.0"]
        index = b"\n".join(json.dumps({"vers": version, "yanked": False}).encode() for version in versions)
        patch_versions = updater.__globals__["patch_versions"]
        with patch.dict(updater.__globals__, {"urlopen": lambda *_args, **_kwargs: io.BytesIO(index)}):
            expect(patch_versions("toml", "1.2.3+spec-1.1.0", "1.86.0"), ["1.2.4+spec-1.1.0", "1.2.10"])

    def test_keep_verified_patch_when_later_registry_request_fails(self) -> None:
        """A registry error for a second crate leaves the verified first patch available."""
        path = Path("Cargo.lock")
        unrelated = package("2.0.0", name="unrelated")

        def audit(*, fetch: bool = False) -> set[tuple[str, str, str]]:
            outstanding = {("B", "unrelated", "2.0.0")}
            return outstanding | {("A", "leaf", "1.2.0")} if fetch else outstanding

        def patch_versions(name: str, _version: str, _msrv: str) -> list[str]:
            if name == "unrelated":
                message = "registry unavailable"
                raise URLError(message)
            return ["1.2.1"]

        def cargo(args: list[str], *, check: bool, stdout: int | None = None) -> subprocess.CompletedProcess[bytes]:
            if args[1] == "metadata":
                return metadata(args, check=check, stdout=stdout)
            expect(check, expected=False)
            if args[1] == "update":
                expect(args[3:], ["leaf@1.2.0", "--precise", "1.2.1"])
                path.write_text(package("1.2.1") + unrelated, encoding="utf-8")
            return subprocess.CompletedProcess(args, 0)

        with TemporaryDirectory() as directory, chdir(directory):
            path.write_text(package("1.2.0") + unrelated, encoding="utf-8")
            Path("Cargo.toml").write_text('[package]\nrust-version = "1.86.0"\n', encoding="utf-8")
            with (
                patch.dict(updater.__globals__, {"audit": audit, "patch_versions": patch_versions}),
                patch.object(subprocess, "run", side_effect=cargo),
            ):
                expect(updater(), 2)
            expect(path.read_text(encoding="utf-8"), package("1.2.1") + unrelated)


if __name__ == "__main__":
    main()
