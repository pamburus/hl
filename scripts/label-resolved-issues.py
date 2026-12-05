#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Adds a label to the open issues that commits on release lines close, until the commits reach master.

It also removes the label from issues whose closing commits have all been reverted.

Usage: label-resolved-issues.py <owner/repo>

Environment:
  LABEL          label to manage (default: resolved)
  REOPENED       number of a reopened issue, from which the label is removed unless unreleased commits still close it
  DRY_RUN        print the changes instead of making them when set to 1
  GITHUB_OUTPUT  file to which `unlabeled=<numbers>` is appended, listing the issues the run removes the label from,
                 separated by spaces, as GitHub Actions sets it for step outputs

Release lines are read from the remote-tracking branches of `origin`, so run `git fetch --prune origin` first.

Reverts and backports are recognized by the lines that `git revert` and `git cherry-pick -x` add to the message, as
required by docs/guidelines/commits.md.

The label stays on an issue whose closing commit leaves a release line without a revert, for example when the branch
is deleted or force-pushed, because the commit is no longer seen. Remove the label by hand in that case.

A revert undoes the commits it names and the backports of them on the same line, but not the commits they were
backported from. When a revert of a backport is merged forward into the line of the original, the original keeps the
label. Remove the label by hand in that case as well.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

from lib.cmd import line_buffered, output, succeeds, try_output, warn
from lib.git import fields
from lib.issues.edits import Edits, by_number
from lib.issues.keywords import HASH, LINE_START, closing_pattern, collect_closed, matches

# The start of the line written by `git revert`, also when reworded.
REVERT_START = re.compile(rf"{LINE_START}This reverts commit (?P<hash>{HASH})", re.IGNORECASE)
# Written by `git revert`, with a full or abbreviated hash, followed by the subject and date with `--reference`; the
# second part is added when reverting a merge.
REVERT = re.compile(
    rf"{REVERT_START.pattern}"
    rf"(?:(?: \([^\n]*\))?,\s+reversing\s+changes\s+made\s+to\s+(?P<parent>{HASH}))?(?:\.|\s\()",
    re.IGNORECASE,
)
# The length of a full commit hash.
FULL_HASH_LENGTH = 40
# Written by `git cherry-pick -x`.
CHERRY_PICK = re.compile(
    rf"{LINE_START}\(cherry picked from commit (?P<hash>[0-9a-f]{{{FULL_HASH_LENGTH}}})\)", re.IGNORECASE
)
MASTER = "origin/master"
DEVELOP = "refs/remotes/origin/develop"
RELEASE_LINES = (DEVELOP, "refs/remotes/origin/stable", "refs/remotes/origin/release/*")


def commit_of(name: str) -> str | None:
    """Return the full hash of a commit, or None if the clone does not have it."""
    found = try_output("git", "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
    return None if found is None else found.rstrip("\n")


class Scan:
    """The issues that the commits on the release lines close, and those whose closing commits have been reverted."""

    def __init__(self, repo: str) -> None:
        """Find the commits released as cherry-picks in a repository, before the release lines are scanned."""
        self.closing = closing_pattern(repo)
        self.resolved: set[str] = set()
        self.reverted: set[str] = set()
        # Commits released as cherry-picks, for example when a backport to a release line made the latest release.
        log = output(
            "git", "log", "-z", "--regexp-ignore-case", "--grep=cherry picked from commit", "--format=%B", MASTER
        )
        self.released_origins = {match["hash"] for text in fields(log) for match in matches(CHERRY_PICK, text)}

    def is_released(self, commit: str) -> bool:
        """Return whether a commit has been released, itself or as a cherry-pick."""
        return commit in self.released_origins or succeeds("git", "merge-base", "--is-ancestor", commit, MASTER)

    def branch(self, ref: str) -> None:
        """Scan the commits of a release line that are not on master.

        The walk starts from the newest commit, so that a revert is seen before the commits it reverts. A revert that is
        itself reverted has no effect.
        """
        cancelled: set[str] = set()
        log = fields(output("git", "log", "-z", "--topo-order", "--format=%H%x00%B", f"{MASTER}..{ref}"))
        for commit, message in zip(log[::2], log[1::2], strict=False):
            identities = [commit, *(match["hash"] for match in matches(CHERRY_PICK, message))]
            if commit in cancelled:
                self.reverted |= collect_closed(self.closing, message)
                continue
            # A revert seen so far cancels the commit or a commit it was cherry-picked from.
            if not cancelled.intersection(identities):
                cancelled.update(revert_targets(commit, message))
            self.classify(commit, message, identities[1:], cancelled)

    def classify(self, commit: str, message: str, origins: list[str], cancelled: set[str]) -> None:
        """Add the issues that a commit closes to resolved or reverted.

        A squashed pull request can bundle several cherry-picked commits. An issue that one of them closes counts as
        resolved if a commit that closes it stands, that is, is neither released nor cancelled by a revert. Otherwise it
        is skipped if such a commit has been released, and counts as reverted if a revert cancels them all. An issue
        that none of them closes counts as reverted if a revert cancels some of them and none stands, and as resolved
        otherwise.
        """
        # The scan covers only commits that are not on master, so the commit itself can only have been released as a
        # cherry-pick.
        if commit in self.released_origins:
            return
        released: set[str] = set()
        undone: set[str] = set()
        kept: set[str] = set()
        standing = cancelled_any = False
        for origin in origins:
            text = try_output("git", "log", "-1", "--format=%B", origin, quiet=True) or ""
            if self.is_released(origin):
                released |= collect_closed(self.closing, text)
            elif origin in cancelled:
                undone |= collect_closed(self.closing, text)
                cancelled_any = True
            else:
                kept |= collect_closed(self.closing, text)
                standing = True
        for number in collect_closed(self.closing, message):
            if number in kept:
                self.resolved.add(number)
            elif number in released:
                continue
            elif number in undone or (cancelled_any and not standing):
                self.reverted.add(number)
            else:
                self.resolved.add(number)


def revert_targets(commit: str, message: str) -> list[str]:
    """Return the commits that a commit reverts, warning about the references to commits that are not available."""
    targets: list[str] = []
    recognized = 0
    for match in matches(REVERT, message):
        recognized += 1
        # The reverted commit may be missing from the clone if it was made on a branch that is gone.
        target = commit_of(match["hash"])
        if target is None:
            warn(f"warning: {commit} reverts {match['hash']}, which is not available")
            # A full hash can still match the origin of a cherry-picked commit.
            if len(match["hash"]) == FULL_HASH_LENGTH:
                targets.append(match["hash"])
            continue
        targets.append(target)
        if match["parent"]:
            # A reverted merge undoes every commit it brought in.
            parent = commit_of(match["parent"])
            if parent is None:
                warn(f"warning: {commit} reverts a merge onto {match['parent']}, which is not available")
            else:
                targets += output("git", "rev-list", target, f"^{parent}").splitlines()
    if sum(1 for _ in matches(REVERT_START, message)) > recognized:
        warn(f"warning: {commit} has a reworded `This reverts commit` line, which is ignored")
    return targets


def open_issues(repo: str, label: str) -> dict[str, bool]:
    """Return the open issues, mapped to whether they have the label.

    Pull requests, closed and transferred issues are not listed.
    """
    listed = output(
        "gh",
        "issue",
        "list",
        f"--repo={repo}",
        "--state=open",
        "--limit=10000",
        "--json=number,labels",
        f'--jq=.[] | "\\(.number) \\(any(.labels[]; .name == {json.dumps(label)}))"',
    )
    return {number: labeled == "true" for number, labeled in (line.split() for line in listed.splitlines())}


def main() -> int:
    """Label and unlabel the issues, and return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("repo", help="the repository, as <owner/repo>")
    repo = parser.parse_args().repo
    label = os.environ.get("LABEL") or "resolved"
    reopened = os.environ.get("REOPENED", "")
    edits = Edits(dry_run=os.environ.get("DRY_RUN") == "1")

    scan = Scan(repo)
    branches = output("git", "for-each-ref", "--format=%(refname)", *RELEASE_LINES)
    if DEVELOP not in branches:
        warn(f"{sys.argv[0]}: origin/develop is not available")
        return 1
    for branch in branches.split():
        scan.branch(branch)

    issues = open_issues(repo, label)
    # Open issues that lose the label in this run, which the issue status sync moves back.
    unlabeled: set[str] = set()

    for number in by_number(scan.resolved):
        if issues.get(number) is False:
            print(f"Labeling #{number}")
            edits.apply("gh", "issue", "edit", number, f"--repo={repo}", f"--add-label={label}")

    for number in by_number(scan.reverted - scan.resolved):
        if issues.get(number):
            print(f"Unlabeling #{number}: its closing commits have been reverted")
            edits.apply("gh", "issue", "edit", number, f"--repo={repo}", f"--remove-label={label}")
            issues[number] = False
            unlabeled.add(number)

    if reopened and reopened not in scan.resolved and issues.get(reopened):
        print(f"Unlabeling #{reopened}: it has been reopened and no unreleased commit closes it")
        edits.apply("gh", "issue", "edit", reopened, f"--repo={repo}", f"--remove-label={label}")
        unlabeled.add(reopened)

    if path := os.environ.get("GITHUB_OUTPUT"):
        with Path(path).open("a", encoding="utf-8") as out:
            out.write(f"unlabeled={' '.join(by_number(unlabeled))}\n")

    return int(edits.failed)


if __name__ == "__main__":
    line_buffered()
    sys.exit(main())
