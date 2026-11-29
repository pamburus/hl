#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""A git-cliff commit preprocessor (`replace_command`) that numbers the commits of pull requests landed as merges.

It gives the commits of a pull request landed as a merge commit the number of that pull request, as a squashed commit
has it.

It reads the commit message from stdin and the commit from COMMIT_SHA, which git-cliff sets. When the subject does not
end with a pull request number, such as `(#N)`, and the commit came into the first-parent history of the tip through the
merge of pull request N, it appends ` (#N)` to the subject. GitHub writes the subject of that merge as
`Merge pull request #N ...` or, when the repository takes it from the pull request title, as `<title> (#N)`. Of nested
pull requests, such as one merged into a feature branch that is then merged into develop, the innermost one gives the
number.

The commits of a pull request landed with rebase and merge leave nothing in the history that names the pull request, so
they keep no number.

The tip is the end of the range that git-cliff renders. git-cliff does not pass it to the command, so the caller sets it
in CLIFF_TIP; it is HEAD by default. With a range that ends elsewhere and no CLIFF_TIP, commits that came in through
another line, such as a release branch, get the wrong number or none.

The message is written to stdout, changed or not. On an error, it is written unchanged, with a warning on stderr,
because git-cliff drops a commit whose preprocessor fails without reporting it.
"""

import os
import re
import subprocess
import sys

NUMBERED = re.compile(rb" \(#[0-9]+\)\Z")
MERGE = re.compile(rb"\AMerge pull request #(?P<number>[0-9]+)| \(#(?P<titled>[0-9]+)\)\Z")


class UnchangedError(Exception):
    """The message is left unchanged, for the reason given."""


def git(*args: str) -> bytes:
    """Return the output of a git command without the trailing newlines, as a command substitution does."""
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE).stdout.rstrip(b"\n")


def landed_pr(commit: str) -> bytes | None:
    """Return the number of the innermost pull request that brought a commit into the first-parent history of the tip.

    The oldest commit of the first-parent history of the tip that descends from the commit is the one that brought it
    in: a merge, or its child when the commit is in the first-parent history itself. The two lists are intersected,
    because `--first-parent` combined with `--ancestry-path` misses commits of a branch that has merges of its own. A
    merge that brought the commit in is searched again from its second parent, for a pull request merged inside the
    branch.
    """
    tip = os.environ.get("CLIFF_TIP") or "HEAD"
    pr = None
    while True:
        first_parent = git("rev-list", "--first-parent", f"{commit}..{tip}").split()
        ancestry = set(git("rev-list", "--ancestry-path", f"{commit}..{tip}").split())
        landed = next((rev.decode() for rev in reversed(first_parent) if rev in ancestry), None)
        if landed is None or git("rev-parse", f"{landed}^1").decode() == commit:
            return pr
        if match := MERGE.search(git("log", "-1", "--no-show-signature", "--format=%s", landed)):
            pr = match["number"] or match["titled"]
        tip = f"{landed}^2"


def preprocess(message: bytes) -> bytes:
    """Return the message with the number of the pull request that landed the commit appended to the subject."""
    subject, newline, rest = message.partition(b"\n")
    if NUMBERED.search(subject):
        return message
    commit = os.environ.get("COMMIT_SHA")
    if not commit:
        msg = "COMMIT_SHA is not set"
        raise UnchangedError(msg)
    try:
        pr = landed_pr(commit)
    except (OSError, subprocess.CalledProcessError) as e:
        msg = "a command failed"
        raise UnchangedError(msg) from e
    return subject + (b" (#" + pr + b")" if pr else b"") + newline + rest


def main() -> None:
    """Preprocess the message on stdin."""
    message = sys.stdin.buffer.read()
    try:
        result = preprocess(message)
    except UnchangedError as e:
        commit = os.environ.get("COMMIT_SHA") or "<no COMMIT_SHA>"
        print(f"cliff-merged-pr: {commit}: left unchanged: {e}", file=sys.stderr)
        result = message
    sys.stdout.buffer.write(result)


if __name__ == "__main__":
    main()
