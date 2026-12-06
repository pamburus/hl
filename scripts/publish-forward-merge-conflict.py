#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Publish the forward-merge conflict report from the workflow's checkout."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TypedDict, cast

from lib.cmd import SHOWN, UTF8, output, try_output, warn


class Head(TypedDict):
    """The commit GitHub selected as the pull request head."""

    sha: str


class User(TypedDict):
    """The GitHub account that opened the pull request."""

    login: str


class PullRequest(TypedDict):
    """The fields used from the GitHub pull request response."""

    number: int
    draft: bool
    head: Head
    user: User
    auto_merge: object


def report(source: str, target: str, run_url: str, diagnostics: Path) -> str:
    """Describe the attempted merge without embedding diagnostics as Markdown."""
    source_sha = output("git", "rev-parse", f"origin/{source}").rstrip()
    target_sha = output("git", "rev-parse", f"origin/{target}").rstrip()
    lines = diagnostics.read_bytes().decode(**SHOWN).removesuffix("\n").split("\n")
    paths = "".join(f"    {line}\n" for line in lines)
    return (
        "The forward merge needs manual resolution.\n\n"
        f"* Source (`{source}`): `{source_sha}`\n"
        f"* Target (`{target}`): `{target_sha}`\n"
        f"* [Workflow run]({run_url})\n\n"
        f"#### Conflicted paths and merge diagnostics\n\n{paths}"
    )


def description(conflict_report: str, source: str, target: str, guidelines: str) -> str:
    """Add the maintainer handoff to the first report in the draft description."""
    return (
        f"{conflict_report}\n"
        "Later attempts appear in the draft's **Commits** tab, in the newest tracking commit.\n\n"
        "#### Resolve and submit for review\n\n"
        f"Use the [manual forward-merge instructions]({guidelines}). Start a separate branch from the current "
        f"`{target}`, merge `{source}`, resolve and stage the conflicts, and finish the merge with the forward-merge "
        "helper.\n\n"
        f"Open a pull request to `{target}` from your maintainer account. List the resolved files and explain the "
        "choices. Wait for CodeRabbit, CodeQL, CI, and **Repository Checks / Validation** to pass. "
        "Obtain approval of the current head from another maintainer and wait for the **Forward Merge / Approval** "
        "check. "
        "Land it as a merge commit, then close this tracking draft.\n"
    )


def tracking_only(head: str, target: str, subject: str, bot_email: str) -> bool:
    """A branch without an open draft can be reused only if its unique work is from the publisher."""
    revisions = (head, "--not", f"origin/{target}")
    commits = output("git", "log", "--format=%ae %ce %s", *revisions).splitlines()
    paths = output("git", "log", "--format=", "--name-only", "--diff-merges=first-parent", *revisions)
    return not paths.rstrip("\n") and all(line == f"{bot_email} {bot_email} {subject}" for line in commits)


def create_draft(repo: str, branch: str, target: str, title: str, body: str) -> PullRequest:
    """Return the snapshot of the draft as GitHub created it, including the selected head."""
    result = subprocess.run(
        (
            "gh",
            "api",
            "--method",
            "POST",
            f"repos/{repo}/pulls",
            "-f",
            f"head={branch}",
            "-f",
            f"base={target}",
            "-F",
            "draft=true",
            "-f",
            f"title={title}",
            "-F",
            "body=@-",
        ),
        input=body,
        stdout=subprocess.PIPE,
        check=True,
        **UTF8,
    )
    return cast("PullRequest", json.loads(result.stdout))


def main() -> None:
    """Publish or refresh the draft for the workflow's branch pair."""
    source = os.environ["SOURCE"]
    target = os.environ["TARGET"]
    branch = os.environ["CONFLICT_BRANCH"]
    repo = os.environ["REPO"]
    server = f"{os.environ['GITHUB_SERVER_URL']}/{repo}"
    workflow = os.environ["GITHUB_WORKFLOW_SHA"]
    run_url = f"{server}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    guidelines = f"{server}/blob/{workflow}/docs/guidelines/branches-and-versioning.md#fixes-for-released-lines"
    subject = f"Track conflicts merging {source} into {target}"
    conflict_report = report(source, target, run_url, Path(os.environ["RUNNER_TEMP"]) / "forward-merge-conflicts")

    # Qualify the head with its owner so a fork cannot stand in for the tracking draft.
    owner = repo.split("/", 1)[0]
    pulls = cast(
        "list[PullRequest]",
        json.loads(
            output(
                "gh",
                "api",
                "-X",
                "GET",
                f"repos/{repo}/pulls",
                "-f",
                "state=open",
                "-f",
                f"base={target}",
                "-f",
                f"head={owner}:{branch}",
            )
        ),
    )
    previous = (try_output("git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}") or "").rstrip()
    if pulls:
        pr = pulls[0]
        number = pr["number"]
        if pr["user"]["login"] != os.environ["BOT_NAME"]:
            warn(f"::warning::Tracking PR #{number} was not opened by the app.")
            return
        if pr.get("auto_merge") is not None:
            output("gh", "pr", "merge", str(number), "--repo", repo, "--disable-auto")
        if not pr["draft"] or pr["head"]["sha"] != previous:
            warn(f"::warning::Tracking PR #{number} is no longer an app draft at the fetched head.")
            return
    elif previous and not tracking_only(previous, target, subject, os.environ["BOT_EMAIL"]):
        warn(f"::warning::{branch} contains work outside the target. See the run summary for the conflict.")
        return

    # The draft description belongs to anyone editing it. Put updates in empty commits and lease the push.
    message = f"{subject}\n\n{conflict_report}".rstrip("\n")
    parent = previous or output("git", "rev-parse", f"origin/{target}").rstrip()
    head = parent
    if not previous or output("git", "log", "-1", "--format=%B", parent).rstrip("\n") != message:
        ref = f"refs/heads/{branch}"
        head = output("git", "commit-tree", f"{parent}^{{tree}}", "-p", parent, "-m", message).rstrip()
        output("git", "push", f"--force-with-lease={ref}:{previous}", "origin", f"{head}:{ref}")
    if pulls:
        return

    body = description(conflict_report, source, target, guidelines)
    created = create_draft(repo, branch, target, f"Resolve conflicts merging {source} into {target}", body)
    if created["head"]["sha"] != head:
        # A push can land after our lease check and before GitHub selects the PR head.
        number = created["number"]
        output("gh", "pr", "close", str(number), "--repo", repo)
        warn(
            "::warning::Tracking branch changed during publication. "
            f"Closed tracking PR #{number} and preserved the branch."
        )


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
