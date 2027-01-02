#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Exercise how the minimum Rust version follows the dependency updates."""

import contextlib
import io
import json
import runpy
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, override
from unittest import TestCase
from unittest import main as run_tests
from unittest.mock import patch

from lib.cargo import CRATES_IO

main = runpy.run_path(str(Path(__file__).with_name("rust-version.py")))["main"]
MANIFEST = '[package]\nname = "app"\nrust-version = "{}"\n\n[package.metadata]\nother = {{ rust-version = "9" }}\n'
TOOLCHAIN = '[toolchain]\nchannel = "{}"\n'


def expect(actual: object, expected: object) -> None:
    """Raise an error with both values when a test expectation fails."""
    if actual != expected:
        msg = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(msg)


def package(name: str, rust_version: str | None, source: str | None = CRATES_IO) -> dict[str, Any]:
    """Return a package in the metadata of cargo."""
    return {"name": name, "version": "1.0.0", "source": source, "rust_version": rust_version}


def run(*args: str, output: object = None) -> tuple[int, str]:
    """Run the script with a fake for the commands that it starts, and return the status and what it prints."""
    with (
        patch.object(sys, "argv", ["rust-version.py", *args]),
        patch.dict(main.__globals__, {"output": output}),
        contextlib.redirect_stdout(io.StringIO()) as printed,
    ):
        return main(), printed.getvalue()


class RequireTest(TestCase):
    """Check which version the dependencies need."""

    def require(self, packages: list[dict[str, Any]], declared: str = "1.88.0", channel: str = "1.95") -> object:
        """Return what the script hands over, or None when it leaves the update alone."""
        with TemporaryDirectory() as directory, contextlib.chdir(directory):
            Path("Cargo.toml").write_text(MANIFEST.format(declared), encoding="utf-8")
            Path("rust-toolchain.toml").write_text(TOOLCHAIN.format(channel), encoding="utf-8")
            status, _ = run("require", "out", output=lambda *_: json.dumps({"packages": packages}))
            expect(status, 0)
            result = Path("out/rust-version.json")
            return json.loads(result.read_text(encoding="utf-8")) if result.exists() else None

    def test_newer_version(self) -> None:
        """The highest version counts, compared by number, with all packages that declare it."""
        packages = [
            package("b", "1.95"),
            package("a", "1.95.0"),
            package("c", "1.90"),
            package("d", "1.9"),
            package("e", "1"),
        ]
        expect(self.require(packages), {"version": "1.95.0", "packages": ["a 1.0.0", "b 1.0.0"]})

    def test_nothing_to_raise(self) -> None:
        """The version is never lowered, which also ends the round that the commit starts."""
        for packages in (
            [],
            [package("a", "1.88")],
            [package("a", "1.60"), package("b", None)],
            [package("app", "1.90", source=None)],
        ):
            with self.subTest(packages=packages):
                expect(self.require(packages), None)
        expect(self.require([package("a", "1.95")], declared="1.95.0"), None)

    def test_toolchain(self) -> None:
        """An update that needs more than the toolchain is left alone."""
        for needed, channel, raised in (
            ("1.96", "1.95", False),
            ("1.95.1", "1.95", True),
            ("1.95.1", "1.95.0", False),
            ("1.95.1", "1.95.1", True),
        ):
            with self.subTest(needed=needed, channel=channel):
                expect(self.require([package("a", needed)], channel=channel) is not None, raised)


class RaiseTest(TestCase):
    """Check what the script commits, and what it refuses."""

    @override
    def setUp(self) -> None:
        """Work in an empty directory."""
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(contextlib.chdir(directory.name))
        Path("artifact").mkdir()

    def raise_version(self, artifact: object, manifest: str = MANIFEST.format("1.88.0")) -> tuple[int, str]:
        """Run the script for an artifact."""
        Path("artifact/rust-version.json").write_text(json.dumps(artifact), encoding="utf-8")
        Path("Cargo.toml").write_bytes(manifest.encode())
        Path("toolchain").write_text(TOOLCHAIN.format("1.95"), encoding="utf-8")
        return run("raise", "artifact", "Cargo.toml", "toolchain", "out")

    def test_commit(self) -> None:
        """Only the version changes, and the message names the packages."""
        status, _ = self.raise_version({"version": "1.95.0", "packages": ["enum-map 3.1.0", "other 1.0.0+x"]})
        expect(status, 0)
        expect(Path("out/Cargo.toml").read_bytes(), MANIFEST.format("1.95.0").encode())
        expect(
            Path("out/message").read_text(encoding="utf-8"),
            "build(deps): raise the minimum Rust version to 1.95.0\n\n"
            "These packages need it:\n\n* enum-map 3.1.0\n* other 1.0.0+x\n",
        )

    def test_refused_artifacts(self) -> None:
        """Nothing is written for an artifact that is not what the other workflow makes."""
        good = ["a 1.0.0"]
        for artifact, error in (
            ({"version": "1.96.0", "packages": good}, "newer than the toolchain"),
            ({"version": "1.88.0", "packages": good}, "not newer"),
            ({"version": "1.87.0", "packages": good}, "not newer"),
            ({"version": '1.95"\nx = "', "packages": good}, "not a Rust version"),
            ({"version": "1.95.0\n", "packages": good}, "not a Rust version"),
            ({"version": 1.95, "packages": good}, "expected form"),
            ({"version": "1.95.0", "packages": []}, "expected form"),
            ({"version": "1.95.0", "packages": ["a 1.0.0\n\nCloses: #1"]}, "expected form"),
            ({"version": "1.95.0", "packages": [1]}, "expected form"),
            ({"version": "1.95.0", "packages": good, "more": 1}, "expected form"),
            (["1.95.0"], "expected form"),
        ):
            with self.subTest(artifact=artifact):
                status, printed = self.raise_version(artifact)
                expect((status, error in printed, Path("out").exists()), (1, True, False))

    def test_refused_files(self) -> None:
        """The artifact holds one regular file, and the manifest has one version."""
        artifact = {"version": "1.95.0", "packages": ["a 1.0.0"]}
        for manifest in ("", MANIFEST.format("1.88.0") * 2):
            expect(self.raise_version(artifact, manifest)[0], 1)
        Path("artifact/more").touch()
        expect(self.raise_version(artifact)[0], 1)
        Path("artifact/more").unlink()
        expect(self.raise_version(artifact)[0], 0)
        Path("artifact/rust-version.json").rename("moved")
        Path("artifact/rust-version.json").symlink_to("../moved")
        expect(run("raise", "artifact", "Cargo.toml", "toolchain", "out")[0], 1)


class LabelTest(TestCase):
    """Check which pull requests get the label."""

    def label(self, head: str, *, labels: tuple[str, ...] = (), target: str = "develop") -> list[str]:
        """Return the requests that change the labels of a pull request whose branch was made from Rust 1.88."""
        pull = {
            "number": 7,
            "base": {"ref": target},
            "head": {"sha": "head"},
            "labels": [{"name": name} for name in labels],
        }
        writes: list[str] = []

        def gh(*args: str) -> str:
            command = " ".join(args)
            if "--method" in args:
                writes.append(command.partition("--method ")[2])
                return ""
            if "/pulls?" in command:
                expect("head=owner%3Atopic%231" in command, expected=True)
                return json.dumps([pull])
            if "/compare/develop...head" in command:
                return "base\n"
            return MANIFEST.format({"base": "1.88.0", "head": head}[command.rpartition("?ref=")[2]])

        expect(run("label", "o/r", "owner:topic#1", output=gh)[0], 0)
        return writes

    def test_label(self) -> None:
        """The label is there exactly while a pull request into develop changes the version."""
        added = ["POST repos/o/r/issues/7/labels -f labels[]=msrv"]
        removed = ["DELETE repos/o/r/issues/7/labels/msrv"]
        for head, labels, target, expected in (
            ("1.95.0", ("rust",), "develop", added),
            ("1.95.0", ("rust", "msrv"), "develop", []),
            ("1.88.0", ("rust", "msrv"), "develop", removed),
            ("1.88.0", ("rust",), "develop", []),
            ("1.95.0", (), "stable", []),
            ("1.95.0", ("msrv",), "stable", removed),
        ):
            with self.subTest(head=head, labels=labels, target=target):
                expect(self.label(head, labels=labels, target=target), expected)


if __name__ == "__main__":
    run_tests()
