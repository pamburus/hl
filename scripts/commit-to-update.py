#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Commits files to the branch of a dependency update, as the last step of a write-back workflow.

It commits only while the pull request of the update is open, comes from a bot that makes updates, and still has the
head that the files were made for. Otherwise there is nothing to commit: a new head starts its own run, and a closed
pull request needs no commit.

The script never runs code of the branch. Its caller must have checked the files.

Usage:
  commit-to-update.py --target <regex> --message <text> <branch> <head> <path>=<file>...

The first line of the message is the headline, and the rest after an empty line is the body. Each file is committed to
its path in the repository.

Environment:
  GITHUB_REPOSITORY  the repository, as owner/name
  GITHUB_SERVER_URL  the address of GitHub
  GH_TOKEN           token that may read the pull requests
  WRITE_TOKEN        token of the app that commits
"""

import argparse
import base64
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from lib.cmd import output, passes

# The bots that open the pull requests of updates, from branches of this repository.
UPDATERS = {"renovate[bot]", "missionis[bot]"}
MUTATION = """mutation($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { url } }
}"""


def is_current(repo: str, branch: str, head: str, target: str) -> bool:
    """Tell whether the pull request of the update is open and still has the head."""
    query = ("-f", "state=open", "-f", f"head={repo.partition('/')[0]}:{branch}")
    pulls: list[dict[str, Any]] = json.loads(output("gh", "api", "--method", "GET", f"repos/{repo}/pulls", *query))
    return any(
        pull["user"]["login"] in UPDATERS
        and (pull["head"]["repo"] or {}).get("full_name") == repo
        and pull["head"]["sha"] == head
        and re.fullmatch(target, pull["base"]["ref"])
        for pull in pulls
    )


def request(repo: str, branch: str, head: str, message: str, files: dict[str, bytes]) -> str:
    """Return the request that commits the files on top of the head, and that GitHub refuses for any other head."""
    headline, _, body = message.strip().partition("\n")
    additions = [{"path": path, "contents": base64.b64encode(data).decode()} for path, data in files.items()]
    commit = {
        "branch": {"repositoryNameWithOwner": repo, "branchName": branch},
        "expectedHeadOid": head,
        "message": {"headline": headline, "body": body.strip()},
        "fileChanges": {"additions": additions},
    }
    return json.dumps({"query": MUTATION, "variables": {"input": commit}})


def main() -> int:
    """Commit the files, unless the update has changed."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    parser.add_argument("--message", required=True)
    parser.add_argument("branch")
    parser.add_argument("head")
    parser.add_argument("files", nargs="+")
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    files = {path: Path(file).read_bytes() for path, _, file in (entry.partition("=") for entry in args.files)}
    commit = request(repo, args.branch, args.head, args.message, files)

    if not is_current(repo, args.branch, args.head, args.target):
        print("The pull request of the update is closed or has a new head, so there is nothing to commit.")
        return 0

    env = os.environ | {"GH_TOKEN": os.environ["WRITE_TOKEN"]}
    command = ("gh", "api", "graphql", "--input", "-", "--jq", ".data.createCommitOnBranch.commit.url")
    if passes(*command, cwd=Path.cwd(), stdin=commit, env=env):
        return 0
    # GitHub refuses the commit when the branch moved after the check above. Ask git for its head, because the pull
    # request may show the new one later.
    remote = f"{os.environ['GITHUB_SERVER_URL']}/{repo}"
    if output("git", "ls-remote", remote, f"refs/heads/{args.branch}").partition("\t")[0] == args.head:
        print("::error::GitHub refused the commit.")
        return 1
    print("The branch of the update changed meanwhile, so there is nothing to commit.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
