#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["markdown-it-py==4.4.0"]
# ///
"""Check that a pull request and its commit footers account for the same issues."""

import json
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from lib.cmd import output, warn
from lib.git import fields, is_ancestor
from markdown_it import MarkdownIt

ISSUE = re.compile(r"^Issue: (#(?:[1-9][0-9]*)|none)[ \t]*$", re.MULTILINE)
CLOSING = re.compile(r"^Closes: (#[1-9][0-9]*)[ \t]*$", re.MULTILINE)
REFERENCES = re.compile(r"^Refs: (#[1-9][0-9]*(?:,[ \t]*#[1-9][0-9]*)*)[ \t]*$", re.MULTILINE)
TASK = re.compile(r"^[ \t]*[-*+] \[ \] (#[1-9][0-9]*):[ \t]*\S", re.MULTILINE)
# The source, target and branches of each forward-merge pair.
PAIRS = Path(__file__).resolve().parent.parent / "build/ci/forward-merge-pairs.json"


def without_fenced_blocks(body: str) -> str:
    """Blank out the source lines belonging to Markdown code fences."""
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    lines = body.split("\n")
    for token in MarkdownIt().parse(body):
        if token.type == "fence" and token.map is not None:
            start, end = token.map
            lines[start:end] = [""] * (end - start)
    return "\n".join(lines)


def validate(body: str, trailers: Iterable[str]) -> list[str]:
    """Return errors in the PR declaration, commit footers, or follow-up checklist."""
    body = without_fenced_blocks(body)
    declared = set(ISSUE.findall(body))
    declared_closed = set(CLOSING.findall(body))
    declared.update(declared_closed)
    if not declared:
        return ["Add an Issue: #N line for each issue, or Issue: none for standalone work."]
    if "none" in declared and len(declared) > 1:
        return ["Use Issue: none only for standalone work."]

    declared.discard("none")
    closed: set[str] = set()
    referenced: set[str] = set()
    for block in trailers:
        closed.update(CLOSING.findall(block))
        for numbers in REFERENCES.findall(block):
            referenced.update(re.split(r",[ \t]*", numbers))

    recorded = closed | referenced
    tasks = set(TASK.findall(body))
    errors = [f"Add Closes: {issue} or Refs: {issue} to a commit footer." for issue in sorted(declared - recorded)]
    errors.extend(f"Add Issue: {issue} to the pull request description." for issue in sorted(recorded - declared))
    errors.extend(f"Use Closes: {issue} in the pull request description." for issue in sorted(closed - declared_closed))
    errors.extend(f"Add Closes: {issue} to a commit footer." for issue in sorted(declared_closed - closed))
    errors.extend(
        f"Add an unchecked follow-up item for {issue} using '- [ ] {issue}: action'."
        for issue in sorted((declared & referenced) - closed - tasks)
    )
    return errors


def revisions(pr: dict[str, Any], pairs: list[dict[str, str]], *, landed: bool) -> list[str]:
    """Select the commits whose footers the pull request must declare.

    Once it has landed by a merge commit, its own commits are on the target too.
    """
    base, head = pr["base"], pr["head"]
    # Issues from the source line were already declared in the pull requests to that line.
    sources = [
        f"^refs/remotes/origin/{pair['source']}"
        for pair in pairs
        if pair["target"] == base["ref"] and head["ref"].startswith(pair["manual"])
    ]
    # The event keeps the commit that the target had when the pull request was opened, and an update of the branch
    # brings newer ones.
    target = [] if landed else [f"^refs/remotes/origin/{base['ref']}"]
    return [f"{base['sha']}..{head['sha']}", *target, *sources]


def main() -> None:
    """Read the pull request event and check the commits it introduces."""
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    pairs = json.loads(PAIRS.read_text(encoding="utf-8"))
    pr = event["pull_request"]
    # A run that is started again has the event from before the merge, so only the target tells.
    target = f"refs/remotes/origin/{pr['base']['ref']}"
    landed = is_ancestor(pr["head"]["sha"], target)
    commits = revisions(pr, pairs, landed=landed)
    trailers = fields(output("git", "log", "-z", "--format=%(trailers:only,unfold)", *commits))
    errors = validate(pr["body"] or "", trailers)
    for error in errors:
        warn(error)
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
