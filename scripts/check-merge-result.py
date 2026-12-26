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
import sys
import tempfile
import tomllib
from pathlib import Path

from lib.cmd import UTF8
from lib.git import GitError, changed_files, checked_git, content, fields
from lib.merge.paths import LOCK, MANIFEST, dependency_file
from lib.merge.versions import MASK, read

REGULAR = {"100644", "100755"}


class ResultError(Exception):
    """The merge has something that the merge helper does not make."""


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
            expected = checked_git("merge-file", "--stdout", "--quiet", *map(str, files))
        except GitError as error:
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
    if checked_git("rev-list", "--parents", "-n", "1", head).split()[1:] != [target, source]:
        msg = f"the merge must have {target} and {source} as its parents"
        raise ResultError(msg)
    # The workflow tells its own pushes by the committer.
    if checked_git("show", "-s", "--format=%ae %ce", head).split() != [email, email]:
        msg = f"the author and the committer of the merge must be {email}"
        raise ResultError(msg)


def check_tree(head: str, target: str, source: str, *, exact: bool) -> None:
    """Check the files of the merge, which must be those that git makes if `exact` is set."""
    # Git exits with status 1 when the merge has conflicts.
    tree, *conflicts = fields(
        checked_git("merge-tree", "--write-tree", "--name-only", "--no-messages", "-z", target, source, statuses=(0, 1))
    )
    changed = changed_files(tree, head)
    if exact and (changed or conflicts):
        msg = "the merge differs from the one that git makes"
        raise ResultError(msg)
    if not changed and not conflicts:
        return
    base = checked_git("merge-base", "--all", target, source).split()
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
    except (GitError, ResultError) as error:
        sys.exit(f"error: {error}")


if __name__ == "__main__":
    main()
