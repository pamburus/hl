#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Exercise the check for new vulnerabilities without a live advisory database."""

import io
import runpy
import sys
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from lib.git import run_git

check = runpy.run_path(str(Path(__file__).with_name("check-new-vulnerabilities.py")))["main"]
OLD = ("RUSTSEC-1", "leaf", "1.0.0")


def expect(actual: object, expected: object) -> None:
    """Raise an error with both values when a test expectation fails."""
    if actual != expected:
        msg = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(msg)


class NewVulnerabilitiesTest(TestCase):
    """Check which differences between the audits of the base and the current lockfile fail."""

    def run_check(self, before: set[tuple[str, str, str]], after: set[tuple[str, str, str]]) -> tuple[int, str]:
        """Check a lockfile against its first commit, and return the status and the errors."""

        def audit(*, fetch: bool = False, lockfile: Path = Path("Cargo.lock")) -> set[tuple[str, str, str]]:
            return {("base", True): before, ("current", False): after}[lockfile.read_text(encoding="utf-8"), fetch]

        with TemporaryDirectory() as directory, chdir(directory):
            repo = Path(directory)
            run_git(repo, "init", "-q")
            (repo / "Cargo.lock").write_text("base", encoding="utf-8")
            run_git(repo, "add", "Cargo.lock")
            run_git(repo, "commit", "-qm", "base")
            (repo / "Cargo.lock").write_text("current", encoding="utf-8")
            with (
                patch.dict(check.__globals__, {"audit": audit}),
                patch.object(sys, "argv", ["check", "HEAD"]),
                patch("sys.stderr", new_callable=io.StringIO) as errors,
            ):
                return check(), errors.getvalue()

    def test_added_vulnerabilities_fail(self) -> None:
        """Another advisory, or another affected version of the same crate, is new."""
        for added in (("RUSTSEC-2", "leaf", "1.0.0"), ("RUSTSEC-1", "leaf", "2.0.0"), ("RUSTSEC-1", "other", "1.0.0")):
            with self.subTest(added=added):
                status, errors = self.run_check({OLD}, {OLD, added})
                expect(status, 1)
                advisory, name, version = added
                expect(errors, f"{name} {version} is affected by https://rustsec.org/advisories/{advisory}.html\n")

    def test_known_vulnerabilities_pass(self) -> None:
        """A vulnerability of the base passes when it stays, moves with its crate to another version, or goes."""
        for after in ({OLD}, {("RUSTSEC-1", "leaf", "1.0.1")}, set[tuple[str, str, str]]()):
            with self.subTest(after=after):
                expect(self.run_check({OLD}, after), (0, ""))


if __name__ == "__main__":
    main()
