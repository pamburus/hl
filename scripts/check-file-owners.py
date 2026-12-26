#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Check that a pull request changes the listed files only on the branch that owns them.

Run it in a checkout with the commits of the pull request. It reads the event of GitHub Actions, and the lists of the
tree that the script is in, so that the pull request cannot change what it is checked against. It needs only git and
Python.
"""

import json
import os
import sys
from pathlib import Path
from typing import Any

from lib.git import GitError, changed_files, checked_git, content, fields
from lib.merge.forms import ACTION_DIGEST
from lib.merge.paths import dependency_file
from lib.merge.route import conflict_branches
from lib.merge.versions import MASK, read

LISTS = Path(__file__).resolve().parent.parent / "build/ci"
OWNERS = ("master", "stable", "develop")
MERGE_PARENTS = 2


class UncheckableError(Exception):
    """The commits of a pull request do not show what they change."""


def forward_merge(pull: dict[str, Any], pairs: list[dict[str, str]], repository: str) -> bool:
    """Tell whether a pull request comes from a branch of a pair, which another check requires to be a merge."""
    # The repository is null once a fork is deleted.
    if (pull["head"]["repo"] or {}).get("full_name") != repository:
        return False
    branch = pull["head"]["ref"]
    return any(
        branch == pair["reserved"]
        or branch.startswith(pair["manual"])
        or conflict_branches(pair["conflict"]).fullmatch(branch)
        for pair in pairs
    )


def only_versions(path: str, old: str, new: str) -> bool:
    """Tell whether two revisions of a file differ only in the versions of its dependencies."""
    if not dependency_file(path) or (metadata := changed_files(old, new).get(path)) is None:
        return False
    # A file that is added or removed has no mode on one side.
    before, after, *_ = metadata.removeprefix(":").split()
    if before != after:
        return False
    text = content(new, path)
    was, now = read(path, content(old, path)), read(path, text)
    # An action that moves to a branch or a tag is no longer pinned. Its version starts with the ref.
    refs = [version.split()[0].strip("\"'") for (kind, *_), version in now.versions - was.versions if kind == "action"]
    return MASK not in text and was.masked == now.masked and all(ACTION_DIGEST.fullmatch(ref) for ref in refs)


def changes(commit: str, parents: list[str]) -> list[str]:
    """Return the files that a commit changes.

    A merge changes only the files in which it differs from the merge that git makes, such as those with conflicts.
    """
    # Git does not compare a merge of more than two parents with the one that it makes.
    if len(parents) > MERGE_PARENTS:
        msg = f"{commit} merges several branches at once, which hides its changes. Merge them one at a time"
        raise UncheckableError(msg)
    return fields(checked_git("show", "--format=", "--name-only", "-z", "--remerge-diff", "--no-renames", commit))


def misplaced(target: str, head: str, owners: dict[str, list[str]]) -> list[tuple[str, str]]:
    """Return the files that a pull request changes but another branch than its target owns, with that branch.

    Each commit counts on its own, so that the result does not depend on how git merges them into the target.
    """
    owner = {path: branch for branch in OWNERS if branch != target for path in owners[branch]}
    # What the branch got from a maintained line is not a change of its own. The event keeps the commit that the target
    # had when it was opened, so take the lines as fetched.
    refs = [f"refs/remotes/origin/{name}" for name in ("master", "stable", "develop", "release/")]
    lines = checked_git("for-each-ref", "--format=%(objectname)", *refs).split()
    # A file does not count if the branch ends with the content that it got from a line, apart from versions.
    changed = set(owner)
    # A line that trails another one has only an older commit in common, whose content the branch has already replaced.
    bases = [base for line in lines for base in checked_git("merge-base", "--all", line, head, statuses=(0, 1)).split()]
    for base in checked_git("merge-base", "--independent", *bases).split() if bases else []:
        changed &= changed_files(base, head).keys()
        changed = {path for path in changed if not only_versions(path, base, head)}
    if not changed:
        return []
    found = set()
    for line in checked_git("rev-list", "--parents", head, "--not", *lines, "--").splitlines():
        commit, *parents = line.split()
        found |= {
            path
            for path in changed.intersection(changes(commit, parents))
            if not any(only_versions(path, parent, commit) for parent in parents)
        }
    return [(path, owner[path]) for path in sorted(found)]


def main() -> None:
    """Check the pull request of the event."""
    pull = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))["pull_request"]
    owners, pairs = (
        json.loads((LISTS / name).read_text(encoding="utf-8"))
        for name in ("workflow-owners.json", "forward-merge-pairs.json")
    )
    target = pull["base"]["ref"]
    pairs = [pair for pair in pairs if pair["target"] == target]
    # Older release lines take fixes of their own, and the pull requests to master have a check of all their paths.
    if not pairs or forward_merge(pull, pairs, os.environ["GITHUB_REPOSITORY"]):
        return
    try:
        found = misplaced(target, pull["head"]["sha"], owners)
    except GitError as error:
        sys.exit(f"error: {error}")
    except UncheckableError as error:
        print(f"::error::{error}.")
        sys.exit(1)
    for path, branch in found:
        # A path can hold line breaks, which would start another command in the log, and bytes that are not UTF-8.
        print(f"::error::{path!a} belongs to {branch}. Change it in a pull request to {branch}, not to {target}.")
    if found:
        print("The forward merges carry each change on from its owner, which build/ci/workflow-owners.json names.")
        sys.exit(1)


if __name__ == "__main__":
    main()
