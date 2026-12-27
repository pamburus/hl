#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Exercise the check of a lockfile update."""

import io
import runpy
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

from lib.cargo import CRATES_IO

check = runpy.run_path(str(Path(__file__).with_name("check-lockfile-update.py")))["main"]
A, B = "a" * 64, "b" * 64
FORK = "git+https://github.com/owner/fork.git?rev=1#1"


def package(name: str, version: str, source: str | None = CRATES_IO, checksum: str | None = A, more: str = "") -> str:
    """Write a package of a lockfile."""
    lines = ["[[package]]", f'name = "{name}"', f'version = "{version}"']
    if source:
        lines.append(f'source = "{source}"')
    if checksum:
        lines.append(f'checksum = "{checksum}"')
    return "\n".join([*lines, more, ""])


APP = package("app", "1.0.0", None, None, 'dependencies = ["leaf"]')
FORKED = package("forked", "1.0.0", FORK, None)
LEAF = package("leaf", "1.0.0")
OLD = ("version = 4\n", APP, FORKED, LEAF)


def expect(actual: object, expected: object) -> None:
    """Raise an error with both values when a test expectation fails."""
    if actual != expected:
        msg = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(msg)


class LockfileUpdateTest(TestCase):
    """Check which changes of a lockfile an update may make."""

    def run_check(self, new: tuple[str, ...]) -> tuple[int, str]:
        """Compare a lockfile with the old one, and return the status and the errors."""
        with TemporaryDirectory() as directory, patch("sys.stderr", new_callable=io.StringIO) as errors:
            before, after = Path(directory) / "old", Path(directory) / "new"
            before.write_text("\n".join(OLD), encoding="utf-8")
            after.write_text("\n".join(new), encoding="utf-8")
            with patch.object(sys, "argv", ["check", str(before), str(after)]):
                return check(), errors.getvalue()

    def test_updates_from_crates_io_pass(self) -> None:
        """Packages from crates.io may move, come and go, and change what the others depend on."""
        app = APP.replace('"leaf"', '"leaf", "twig"')
        for new in (
            OLD,
            (*OLD[:3], package("leaf", "1.0.1", checksum=B)),
            ("version = 4\n", app, FORKED, LEAF, package("twig", "1.0.0", checksum=B)),
            OLD[:3],
        ):
            with self.subTest(new=new):
                expect(self.run_check(new), (0, ""))

    def test_other_changes_fail(self) -> None:
        """Whatever else changes is reported."""
        moved = package("forked", "1.0.0", FORK.replace("1", "2"), None)
        mirror = "registry+https://example.org/index"
        for new, error in (
            ((*OLD[:3], package("leaf", "1.0.0", checksum=B)), "leaf 1.0.0 has another checksum\n"),
            ((*OLD[:3], package("leaf", "1.0.0", checksum=B), LEAF), "leaf 1.0.0 has another checksum\n"),
            (
                (*OLD[:2], package("forked", "1.0.0", FORK, B), LEAF),
                f"forked 1.0.0 from {FORK} was added\nforked 1.0.0 from {FORK} was removed\n",
            ),
            (
                (*OLD, package("twig\\n::error::x", "1.0.0", checksum=None)),
                "twig\\n::error::x 1.0.0 has no valid checksum\n",
            ),
            ((*OLD[:3], package("leaf", "1.0.1", checksum=None)), "leaf 1.0.1 has no valid checksum\n"),
            ((*OLD, package("twig", "1.0.0", mirror)), f"twig 1.0.0 from {mirror} was added\n"),
            ((*OLD, package("twig", "1.0.0", None, None)), "twig 1.0.0 from the workspace was added\n"),
            (
                ("version = 4\n", APP, moved, LEAF),
                f"forked 1.0.0 from {FORK.replace('1', '2')} was added\nforked 1.0.0 from {FORK} was removed\n",
            ),
            (("version = 4\n", APP, LEAF), f"forked 1.0.0 from {FORK} was removed\n"),
            (("version = 5\n", *OLD[1:]), "something besides the packages changed\n"),
            ((*OLD, '[patch.unused]\nname = "x"\n'), "something besides the packages changed\n"),
            ((*OLD[:3], package("leaf", "1.0.0", more='replace = "x"')), "packages have unknown keys: replace\n"),
        ):
            with self.subTest(error=error):
                expect(self.run_check(new), (1, error))


if __name__ == "__main__":
    main()
