#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Check a forward merge that another job made, before the forward-merge workflow attests and publishes it.

Git merges the two lines again, and the merge may differ from that only where the merge helper resolves versions:

- in `Cargo.toml` and in files that conflict and hold dependency pins, only the versions of
  dependencies differ, and each is one that a side has for the same dependency, or that of a crate of the workspace
- in `Cargo.lock`, each package from a registry or a repository is one that a side locks
- nowhere at all when the pair limits its paths

The script needs only git and Python, so that the job that publishes runs no tool from elsewhere.
"""

import argparse
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from lib.cmd import UTF8
from lib.git import fields
from lib.merge.forms import (
    ACTION,
    ANNOTATED_TOOL,
    CARGO_ASSIGNMENT,
    CARGO_KEYS,
    CARGO_REQUIREMENT,
    CARGO_TABLE,
    PYTHON_REQUIREMENT,
    QUOTED_VERSION,
    RUNNER,
)
from lib.merge.paths import LOCK, MANIFEST, TOOL_VERSIONS, UV_SCRIPT, dependency_file

CRATE_TABLES = {"package", "workspace.package"}
# The lines of a manifest where `cargo set-version` writes the version of a crate of the workspace.
CRATE_VERSION = re.compile(r"""version = "(?P<version>[0-9A-Za-z.+-]+)"\s*""")
CRATE_REQUIREMENT = re.compile(
    r"""[\w-]+ = \{(?=[^{}]*\bpath = ")[^{}]*\bversion = "(?P<version>[0-9A-Za-z.+-]+)"[^{}]*\}\s*"""
)
VERSION_FIELD = re.compile(r"\bversion[ \t]*=[ \t]*")
TOOL = re.compile(r"""[ \t]*"(?P<name>[^"]+)": \{\s*""")
# Stands for a version. A merge with this character, which is for private use, is refused, so nothing passes for it.
MASK = "\ue000"
SCRIPT_START, SCRIPT_END = "# /// script", "# ///"
REGULAR = {"100644", "100755"}


class ResultError(Exception):
    """The merge has something that the merge helper does not make."""


def git(*args: str, statuses: tuple[int, ...] = (0,)) -> str:
    """Return the output of git, read as bytes to keep the carriage returns in it."""
    proc = subprocess.run(["git", *args], check=False, stdout=subprocess.PIPE)
    if proc.returncode not in statuses:
        msg = f"`git {' '.join(args)}` failed"
        raise ResultError(msg)
    return proc.stdout.decode(**UTF8)


def content(rev: str, path: str) -> str:
    """Return a file of a revision, which is empty if the revision has no such file."""
    entry = git("ls-tree", "-z", rev, "--", f":(top,literal){path}")
    return git("cat-file", "blob", entry.split("\t", 1)[0].split()[2]) if entry else ""


@dataclass(frozen=True)
class Entry:
    """The version of a dependency in a line, and what it belongs to, which is empty for a crate of the workspace."""

    owner: tuple[str, ...]
    start: int
    end: int


def manifest_entries(lines: list[str]) -> Iterator[list[Entry]]:
    """Find the requirements and the crate versions of a manifest."""
    table = ""
    for line in lines:
        if line.lstrip().startswith("["):
            header = CARGO_TABLE.fullmatch(line.rstrip("\r\n"))
            table = header[1] if header else ""
            yield []
            continue
        requirements = table.rsplit(".", 1)[-1] in CARGO_KEYS
        own = CRATE_VERSION.fullmatch(line) if table in CRATE_TABLES else None
        if requirements:
            own = CRATE_REQUIREMENT.fullmatch(line)
        if own:
            yield [Entry((), *own.span("version"))]
            continue
        found = None
        if requirements and (assignment := CARGO_ASSIGNMENT.fullmatch(line.rstrip("\r\n"))):
            offset = assignment.start("value")
            if assignment["value"].startswith("{"):
                field = VERSION_FIELD.search(line, offset)
                offset = field.end() if field else len(line)
            if found := CARGO_REQUIREMENT.match(line, offset):
                yield [Entry((table, assignment["name"]), *found.span("version"))]
        if not found:
            yield []


def tool_entries(lines: list[str]) -> Iterator[list[Entry]]:
    """Find the versions of the tools in the list of them."""
    name = ""
    for line in lines:
        if tool := TOOL.fullmatch(line):
            name = tool["name"]
        found = QUOTED_VERSION.fullmatch(line)
        yield [Entry((name,), *found.span("version"))] if found else []


def script_entries(lines: list[str]) -> Iterator[list[Entry]]:
    """Find the exact requirements in the metadata of a uv script."""
    inside = False
    for line in lines:
        text = line.rstrip("\r\n")
        inside = text == SCRIPT_START or (inside and text != SCRIPT_END)
        found = PYTHON_REQUIREMENT.finditer(line) if inside else ()
        yield [Entry((match["name"],), *match.span("version")) for match in found]


def workflow_entries(lines: list[str]) -> Iterator[list[Entry]]:
    """Find the actions, the runners and the annotated tools of a workflow or an action."""
    for before, line in pairwise(["", *lines]):
        if action := ACTION.fullmatch(line):
            # The commit and the version in the comment belong together.
            yield [Entry(("action", action["name"]), action.start("ref"), action.start("suffix"))]
        elif runner := RUNNER.fullmatch(line):
            yield [Entry(("runner", runner["name"]), *runner.span("version"))]
        elif (tool := ANNOTATED_TOOL.fullmatch(before)) and (found := QUOTED_VERSION.fullmatch(line)):
            yield [Entry((tool["datasource"], tool["name"]), *found.span("version"))]
        else:
            yield []


@dataclass(frozen=True)
class Contents:
    """The text of a file with its versions masked, and the versions, with what each belongs to."""

    masked: str
    versions: frozenset[tuple[tuple[str, ...], str]]


def read(path: str, text: str) -> Contents:
    """Take the versions out of a file."""
    lines = text.splitlines(keepends=True)
    if Path(path).name == MANIFEST:
        found = manifest_entries(lines)
    elif path == TOOL_VERSIONS:
        found = tool_entries(lines)
    else:
        found = script_entries(lines) if UV_SCRIPT.fullmatch(path) else workflow_entries(lines)
    masked, versions = [], set()
    for line, entries in zip(lines, found, strict=True):
        rest = line
        for entry in reversed(entries):
            versions.add((entry.owner, line[entry.start : entry.end]))
            rest = f"{rest[: entry.start]}{MASK}{rest[entry.end :]}"
        masked.append(rest)
    return Contents("".join(masked), frozenset(versions))


def check_versions(path: str, merged: str, base: str, target: str, source: str) -> None:
    """Check that a file is what git makes of the three others, but for versions that a side has for the same thing."""
    if MASK in merged:
        msg = f"{path} has the character that stands for a version"
        raise ResultError(msg)
    result, ours, old, theirs = (read(path, text) for text in (merged, target, base, source))
    with tempfile.TemporaryDirectory() as scratch:
        files = [Path(scratch, name) for name in ("target", "base", "source")]
        for file, side in zip(files, (ours, old, theirs), strict=True):
            file.write_bytes(side.masked.encode(**UTF8))
        try:
            expected = git("merge-file", "--stdout", "--quiet", *map(str, files))
        except ResultError as error:
            msg = f"{path} has conflicts in more than versions"
            raise ResultError(msg) from error
    if result.masked != expected:
        msg = f"{path} differs from the merge that git makes in more than versions"
        raise ResultError(msg)
    for owner, version in sorted(result.versions - ours.versions - theirs.versions):
        if owner:
            msg = f"{path} has a version of {' '.join(owner)} that neither side has: {version!r}"
            raise ResultError(msg)


def check_lock(merged: str, sides: list[str]) -> None:
    """Check that the lock file has only packages that one of the two sides locks, and the crates of the workspace."""
    try:
        lock, *known = (tomllib.loads(text) for text in (merged, *sides))
    except tomllib.TOMLDecodeError as error:
        msg = f"{LOCK} does not parse: {error}"
        raise ResultError(msg) from error

    def identity(package: dict[str, object]) -> tuple[object, ...]:
        return tuple(package.get(key) for key in ("name", "version", "source", "checksum"))

    packages = {identity(package) for side in known for package in side.get("package", [])}
    crates = {package["name"] for side in known for package in side.get("package", []) if "source" not in package}
    for package in lock.get("package", []):
        if identity(package) not in packages and ("source" in package or package["name"] not in crates):
            msg = f"{LOCK} has a package that neither side locks: {package['name']} {package['version']}"
            raise ResultError(msg)
    rest = {key: value for key, value in lock.items() if key != "package"}
    if all(rest != {key: value for key, value in side.items() if key != "package"} for side in known):
        msg = f"{LOCK} has settings that neither side has"
        raise ResultError(msg)


def check_commit(head: str, target: str, source: str, email: str) -> None:
    """Check the parents and the people of the merge commit."""
    if git("rev-list", "--parents", "-n", "1", head).split()[1:] != [target, source]:
        msg = f"the merge must have {target} and {source} as its parents"
        raise ResultError(msg)
    # The workflow tells its own pushes by the committer.
    if git("show", "-s", "--format=%ae %ce", head).split() != [email, email]:
        msg = f"the author and the committer of the merge must be {email}"
        raise ResultError(msg)


def check_tree(head: str, target: str, source: str, *, exact: bool) -> None:
    """Check the files of the merge, which must be those that git makes if `exact` is set."""
    # Git exits with status 1 when the merge has conflicts.
    tree, *conflicts = fields(
        git("merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", target, source, statuses=(0, 1))
    )
    changes = fields(git("diff-tree", "-r", "-z", "--raw", "--no-renames", tree, head))
    changed = dict(zip(changes[1::2], changes[::2], strict=True))
    if exact and (changed or conflicts):
        msg = "the merge differs from the one that git makes"
        raise ResultError(msg)
    if not changed and not conflicts:
        return
    base = git("merge-base", "--all", target, source).split()
    if len(base) != 1:
        msg = "the merge must have one merge base"
        raise ResultError(msg)
    for path in sorted(changed.keys() | set(conflicts)):
        if path in changed:
            # A file that is added or removed has no mode on one side.
            before, after, *_ = changed[path].removeprefix(":").split()
            if before != after or after not in REGULAR:
                msg = f"{path!r} was added or removed, or has another mode"
                raise ResultError(msg)
        if path != LOCK and Path(path).name != MANIFEST and not (path in conflicts and dependency_file(path)):
            msg = f"{path!r} differs from the merge that git makes"
            raise ResultError(msg)
        merged, ours, old, theirs = (content(rev, path) for rev in (head, target, base[0], source))
        if path == LOCK:
            check_lock(merged, [ours, theirs])
            continue
        check_versions(path, merged, old, ours, theirs)


def main() -> None:
    """Check the merge given on the command line."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("head", help="the merge commit")
    parser.add_argument("--target", required=True, help="the full hash of the first parent")
    parser.add_argument("--source", required=True, help="the full hash of the second parent")
    parser.add_argument("--email", required=True, help="the email of the author and the committer")
    parser.add_argument("--exact", action="store_true", help="accept only the tree that git makes")
    args = parser.parse_args()
    try:
        check_commit(args.head, args.target, args.source, args.email)
        check_tree(args.head, args.target, args.source, exact=args.exact)
    except ResultError as error:
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
