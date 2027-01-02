#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Keeps the minimum Rust version in Cargo.toml in step with the dependency updates of Renovate on `develop`.

Usage:
  rust-version.py require <output>
  rust-version.py raise <artifact> <manifest> <toolchain> <output>
  rust-version.py label <owner/repo> <owner>:<branch>

`require` finds the highest Rust version that a locked dependency of the current directory declares. When it is higher
than the declared minimum, and the toolchain of the repository is new enough, it writes the version and the packages
that need it to `rust-version.json` in the output directory. It runs in the checkout of an update, without credentials.

`raise` checks the directory that `require` has written, as one that it does not trust, and writes `Cargo.toml` with
the new version and the message of the commit to the output directory. It reads the manifest of the update and the
toolchain file of its target only as data.

`label` adds the label to the pull requests from a branch into `develop` that change the minimum Rust version, and
removes it from the others. It reads their manifests only as data, from GitHub, with GH_TOKEN.
"""

import argparse
import json
import math
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from lib.cargo import RUST_VERSION
from lib.cmd import output

type Version = tuple[int, int, int]

TARGET = "develop"
LABEL = "msrv"
ARTIFACT = "rust-version.json"
MANIFEST = "Cargo.toml"
MESSAGE = "message"
# Cargo accepts a version without the last parts, and no pre-release.
VERSION = re.compile(r"(\d{1,6})(?:\.(\d{1,6})(?:\.(\d{1,6}))?)?", re.ASCII)
CHANNEL = re.compile(r'^channel = "(.*)"$', re.MULTILINE)
PACKAGE = re.compile(r"[A-Za-z0-9_-]{1,64} [0-9A-Za-z.+-]{1,64}", re.ASCII)


class VersionError(Exception):
    """A version is missing, or is not what it must be."""


def parse(text: str) -> Version:
    """Read a Rust version."""
    if not (match := VERSION.fullmatch(text)):
        msg = f"{text!r} is not a Rust version"
        raise VersionError(msg)
    return int(match[1]), int(match[2] or 0), int(match[3] or 0)


def show(version: Version) -> str:
    """Write a Rust version in full, as the manifest has it."""
    return ".".join(map(str, version))


def only(pattern: re.Pattern[str], text: str) -> str:
    """Return the value of a setting that a file must have exactly once."""
    found = pattern.findall(text)
    if len(found) != 1:
        msg = f"Expected one line that matches {pattern.pattern}, found {len(found)}"
        raise VersionError(msg)
    return str(found[0])


def newest(toolchain: str) -> tuple[float, float, float]:
    """Return the newest Rust version that the toolchain file allows. A channel without a patch has the newest one."""
    channel = only(CHANNEL, toolchain)
    major, minor, patch = parse(channel)
    return major, minor, patch if channel.count(".") > 1 else math.inf


def requirement(packages: Iterable[dict[str, Any]]) -> tuple[Version, list[str]]:
    """Return the highest Rust version that dependencies declare, or zero, and those that declare it."""
    declared = [
        (parse(package["rust_version"]), f"{package['name']} {package['version']}")
        for package in packages
        # The packages of the workspace have no source.
        if package["source"] and package["rust_version"]
    ]
    highest = max((version for version, _ in declared), default=(0, 0, 0))
    return highest, sorted({package for version, package in declared if version == highest})


def require(directory: Path) -> None:
    """Write the version that the locked dependencies need, if the manifest has to change."""
    # The dependencies of all platforms count, and the optional ones too.
    metadata = json.loads(output("cargo", "metadata", "--locked", "--all-features", "--format-version", "1"))
    version, packages = requirement(metadata["packages"])
    declared = parse(only(RUST_VERSION, Path(MANIFEST).read_text(encoding="utf-8")))
    if version <= declared:
        print(f"The locked dependencies need no newer Rust than {show(declared)}.")
        return
    needed = f"Rust {show(version)} is needed by {', '.join(packages)}"
    if version > newest(Path("rust-toolchain.toml").read_text(encoding="utf-8")):
        print(f"::notice::{needed}, but rust-toolchain.toml has an older one, so the update is left alone.")
        return
    print(f"{needed}.")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / ARTIFACT).write_text(
        json.dumps({"version": show(version), "packages": packages}) + "\n", encoding="utf-8"
    )


def read_artifact(directory: Path) -> tuple[Version, list[str]]:
    """Read what `require` has written, and refuse anything else."""
    file = directory / ARTIFACT
    if [*directory.iterdir()] != [file] or file.is_symlink() or not file.is_file():
        msg = f"The artifact must hold only {ARTIFACT}"
        raise VersionError(msg)
    try:
        match json.loads(file.read_text(encoding="utf-8")):
            case {"version": str(version), "packages": [_, *_] as packages, **others} if not others and all(
                isinstance(package, str) and PACKAGE.fullmatch(package) for package in packages
            ):
                return parse(version), packages
    except ValueError:
        pass
    msg = f"{ARTIFACT} does not have the expected form"
    raise VersionError(msg)


def raise_version(directory: Path, manifest: Path, toolchain: Path, result: Path) -> None:
    """Write the manifest with the version of the artifact, and the message of its commit."""
    version, packages = read_artifact(directory)
    # Bytes, so that nothing but the version changes, such as the ends of lines.
    text = manifest.read_bytes().decode("utf-8")
    declared = parse(only(RUST_VERSION, text))
    if version <= declared:
        msg = f"Rust {show(version)} is not newer than the declared {show(declared)}"
        raise VersionError(msg)
    if version > newest(toolchain.read_text(encoding="utf-8")):
        msg = f"Rust {show(version)} is newer than the toolchain of the repository"
        raise VersionError(msg)
    message = [
        f"build(deps): raise the minimum Rust version to {show(version)}",
        "",
        "These packages need it:",
        "",
        *(f"* {package}" for package in packages),
    ]
    result.mkdir(parents=True, exist_ok=True)
    (result / MANIFEST).write_bytes(RUST_VERSION.sub(f'rust-version = "{show(version)}"', text).encode("utf-8"))
    (result / MESSAGE).write_text("\n".join(message) + "\n", encoding="utf-8")


def declared_at(repo: str, commit: str) -> list[str]:
    """Return the minimum Rust version at a commit, as it is written there, whatever that is."""
    raw = ("-H", "Accept: application/vnd.github.raw")
    return RUST_VERSION.findall(output("gh", "api", *raw, f"repos/{repo}/contents/{MANIFEST}?ref={commit}"))


def changes_version(repo: str, pull: dict[str, Any]) -> bool:
    """Tell whether a pull request changes the minimum Rust version of `develop`."""
    if pull["base"]["ref"] != TARGET:
        return False
    head = pull["head"]["sha"]
    # The target may have got another version since the branch was made.
    base = output("gh", "api", f"repos/{repo}/compare/{TARGET}...{head}?per_page=1", "--jq", ".merge_base_commit.sha")
    return declared_at(repo, base.strip()) != declared_at(repo, head)


def label(repo: str, head: str) -> None:
    """Make the label of the open pull requests from a branch match what they change."""
    for pull in json.loads(output("gh", "api", f"repos/{repo}/pulls?state=open&per_page=100&head={quote(head)}")):
        number, labels = pull["number"], f"repos/{repo}/issues/{pull['number']}/labels"
        labeled = any(entry["name"] == LABEL for entry in pull["labels"])
        if changes_version(repo, pull) == labeled:
            print(f"#{number}: nothing to change")
        elif labeled:
            output("gh", "api", "--silent", "--method", "DELETE", f"{labels}/{LABEL}")
            print(f"#{number}: removed the label")
        else:
            output("gh", "api", "--silent", "--method", "POST", labels, "-f", f"labels[]={LABEL}")
            print(f"#{number}: added the label")


def main() -> int:
    """Run a command."""
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("require")
    command.add_argument("output", type=Path)
    command = commands.add_parser("raise")
    for name in ("artifact", "manifest", "toolchain", "output"):
        command.add_argument(name, type=Path)
    command = commands.add_parser("label")
    command.add_argument("repo")
    command.add_argument("head")
    args = parser.parse_args()
    try:
        match args.command:
            case "require":
                require(args.output)
            case "raise":
                raise_version(args.artifact, args.manifest, args.toolchain, args.output)
            case "label":
                label(args.repo, args.head)
    except VersionError as error:
        print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
