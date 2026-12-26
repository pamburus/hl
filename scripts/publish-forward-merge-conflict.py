#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Publish the forward-merge conflict report from the workflow's checkout."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TypedDict, cast

from lib.cmd import SHOWN, UTF8, output, succeeds, try_output, warn
from lib.merge.route import conflict_branches

WITHDRAWAL = "Withdrawn because the branch changed during publication. The branch was preserved."
REPORT_LOCATION = "See the forward-merge workflow run summaries for later attempts."


class Repository(TypedDict):
    """The repository that owns a pull request's head branch."""

    full_name: str


class Head(TypedDict):
    """The commit GitHub selected as the pull request head."""

    sha: str
    ref: str
    repo: Repository | None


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
    state: str
    created_at: str
    merged_at: str | None
    closed_at: str | None
    body: str | None


def report(source: str, source_sha: str, target: str, run_url: str, diagnostics: Path) -> str:
    """Describe the attempted merge without embedding diagnostics as Markdown."""
    target_sha = output("git", "rev-parse", f"origin/{target}").rstrip()
    lines = diagnostics.read_bytes().decode(**SHOWN).removesuffix("\n").split("\n")
    paths = "".join(f"    {line}\n" for line in lines)
    return (
        f"[View the workflow run]({run_url})\n\n"
        "<details>\n<summary>Merge diagnostics</summary>\n\n"
        f"{paths}\n"
        f"* Source commit for `{source}` is `{source_sha}`.\n"
        f"* Target commit for `{target}` is `{target_sha}`.\n\n"
        "</details>\n"
    )


def description(conflict_report: str, source: str, target: str, guidelines: str) -> str:
    """Put the maintainer's next steps before the technical details."""
    return (
        f"Changes from `{source}` need a manual merge into `{target}`.\n\n"
        "### Resolve the conflicts\n\n"
        f"1. Start a local branch from `{target}` and merge `{source}` using the "
        f"[manual forward-merge instructions]({guidelines}). Push the resolution to this draft's branch.\n"
        "2. Explain how you resolved the conflicts and mark this PR ready.\n"
        "3. Review the resolution, and merge it with **Create a merge commit** once CodeQL and CI pass.\n\n"
        f"{REPORT_LOCATION}\n\n"
        f"{conflict_report}"
    )


def legacy_tracking_only(head: str, target: str, subject: str, bot_email: str) -> bool:
    """Recognize old tracking branches whose unique commits are empty reports."""
    revisions = (head, "--not", f"origin/{target}")
    commits = output("git", "log", "--format=%ae %ce %s", *revisions).splitlines()
    paths = output("git", "log", "--format=", "--name-only", "--diff-merges=first-parent", *revisions)
    identity = f"{bot_email} {bot_email} {subject}"
    return bool(commits) and not paths.rstrip("\n") and all(line == identity for line in commits)


def branch_can_advance(branch: str, previous: str, head: str, source: str, target: str) -> bool:
    """Keep independent work and allow migration of legacy empty reports."""
    if not previous or succeeds("git", "merge-base", "--is-ancestor", previous, head):
        return True
    subject = f"Track conflicts merging {source} into {target}"
    if legacy_tracking_only(previous, target, subject, os.environ["BOT_EMAIL"]):
        return True
    warn(f"::warning::{branch} contains work outside the source. See the run summary for the conflict.")
    return False


def target_pulls(repo: str, target: str) -> list[PullRequest]:
    """Find this repository's current and historical pull requests into the target."""
    pages = cast(
        "list[list[PullRequest]]",
        json.loads(
            output(
                "gh",
                "api",
                "--paginate",
                "--slurp",
                "-X",
                "GET",
                f"repos/{repo}/pulls",
                "-f",
                f"base={target}",
                "-f",
                "state=all",
                "-F",
                "per_page=100",
            )
        ),
    )
    return [pr for page in pages for pr in page if (owner := pr["head"]["repo"]) and owner["full_name"] == repo]


def conflict_drafts(pulls: list[PullRequest], prefix: str) -> list[PullRequest]:
    """Select the conflict drafts of the branch pair."""
    names = conflict_branches(prefix)
    return [pr for pr in pulls if names.fullmatch(pr["head"]["ref"])]


def latest_landing(pulls: list[PullRequest], drafts: list[PullRequest], manual_prefix: str) -> str:
    """Return when an incident last ended: the latest merge of a conflict draft or a manual forward merge."""
    manual = [pr for pr in pulls if pr["head"]["ref"].startswith(manual_prefix)]
    return max((merged for pr in [*drafts, *manual] if (merged := pr["merged_at"]) is not None), default="")


def app_pr_at_fetched_head(repo: str, pr: PullRequest, previous: str) -> bool:
    """Disarm an app draft and check that its fetched branch still matches.

    Once a maintainer marks the pull request ready, its auto-merge setting is theirs.
    """
    number = pr["number"]
    if pr["user"]["login"] != os.environ["BOT_NAME"]:
        warn(f"::warning::Tracking PR #{number} was not opened by the app.")
        return False
    if pr["draft"] and pr.get("auto_merge") is not None:
        # Only the app that lands the pull requests may change their auto-merge.
        automerge = os.environ | {"GH_TOKEN": os.environ["AUTOMERGE_TOKEN"]}
        output("gh", "pr", "merge", str(number), "--repo", repo, "--disable-auto", env=automerge)
    if pr["head"]["sha"] != previous:
        warn(f"::warning::Tracking PR #{number} no longer matches the fetched head.")
        return False
    return True


def closed_drafts(drafts: list[PullRequest]) -> list[PullRequest]:
    """List the app's closed, unmerged PRs, most recently closed first.

    Times order the drafts because a maintainer can reopen and merge an older draft.
    GitHub reports them in UTC with a fixed ISO 8601 layout, so they compare as strings.
    """
    bot = os.environ["BOT_NAME"]
    closed = [pr for pr in drafts if pr["state"] == "closed" and pr["merged_at"] is None and pr["user"]["login"] == bot]
    return sorted(closed, key=lambda pr: pr["closed_at"] or "", reverse=True)


def retired_drafts(landed: str, closed: list[PullRequest]) -> list[int]:
    """Select the closed drafts a new draft may supersede, most recently closed first.

    A landing resolves every conflict that existed before it, so drafts opened before it get no successor,
    even when a maintainer closes them after the landing.
    """
    return [pr["number"] for pr in closed if pr["created_at"] > landed]


def app_comments(repo: str, number: int) -> set[str]:
    """Read the publisher's earlier comments on this pull request."""
    endpoint = f"repos/{repo}/issues/{number}/comments"
    pages = json.loads(output("gh", "api", "--paginate", "--slurp", endpoint))
    bot = os.environ["BOT_NAME"]
    return {comment["body"] for page in pages for comment in page if comment["user"]["login"] == bot}


def previous_incident(repo: str, retired: list[int]) -> int | None:
    """Select the most recently closed incident, skipping withdrawn publication attempts."""
    return next((number for number in retired if WITHDRAWAL not in app_comments(repo, number)), None)


def announce_manual_landing(repo: str, pr: PullRequest, target: str, guidelines: str) -> None:
    """Correct the old generated instructions while preserving the edited description."""
    body = pr["body"] or ""
    old_instructions = (
        f"Open a pull request to `{target}` from your maintainer account.",
        f"Open a PR into `{target}` from your maintainer account.",
        "Get approval from another maintainer for the latest commit",
        "Review the resolution and wait for `PR / Approve`.",
    )
    if not any(instruction in body for instruction in old_instructions):
        return
    number = pr["number"]
    message = (
        "Use this pull request to land the conflict resolution. Follow the "
        f"[current manual forward-merge instructions]({guidelines}). "
        "This supersedes the landing steps in the draft description."
    )
    if message not in app_comments(repo, number):
        output("gh", "api", "--method", "POST", f"repos/{repo}/issues/{number}/comments", "-f", f"body={message}")


def link_predecessor(repo: str, pr: PullRequest, linkable: set[int]) -> None:
    """Link back from the old PR once, including after a failed publication retry.

    A repair accepts any closed draft, since a merge after publication can end the incident.
    """
    if pr["user"]["login"] != os.environ["BOT_NAME"]:
        return
    references = re.findall(r"(?m)^Supersedes #([0-9]+)\.$", pr["body"] or "")
    if len(references) != 1 or (number := int(references[0])) not in linkable:
        return
    message = f"Superseded by #{pr['number']}."
    comments = app_comments(repo, number)
    if WITHDRAWAL not in comments and message not in comments:
        output("gh", "api", "--method", "POST", f"repos/{repo}/issues/{number}/comments", "-f", f"body={message}")


def refreshable_draft(repo: str, pr: PullRequest, previous: str, linkable: set[int]) -> bool:
    """Disarm the draft, finish any pending withdrawal, and repair its backlink."""
    at_fetched_head = app_pr_at_fetched_head(repo, pr, previous)
    number = pr["number"]
    if pr["user"]["login"] == os.environ["BOT_NAME"] and WITHDRAWAL in app_comments(repo, number):
        # The close command posts the comment before closing the draft.
        if at_fetched_head:
            output("gh", "pr", "close", str(number), "--repo", repo)
        return False
    link_predecessor(repo, pr, linkable)
    return at_fetched_head and pr["draft"]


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
    prefix = os.environ["CONFLICT_BRANCH_PREFIX"]
    manual_prefix = os.environ["MANUAL_BRANCH_PREFIX"]
    repo = os.environ["REPO"]
    server = f"{os.environ['GITHUB_SERVER_URL']}/{repo}"
    # The revision of the tools, which differs from the workflow revision when master calls the workflow from stable.
    tools = os.environ["TOOLS_REVISION"]
    run_id = os.environ["GITHUB_RUN_ID"]
    run_url = f"{server}/actions/runs/{run_id}"
    guidelines_path = "docs/guidelines/branches-and-versioning.md#landing-an-app-created-conflict-pr"
    guidelines = f"{server}/blob/{tools}/{guidelines_path}"
    head = output("git", "rev-parse", f"refs/remotes/origin/{source}").rstrip()
    pulls = target_pulls(repo, target)
    drafts = conflict_drafts(pulls, prefix)
    active = [pr for pr in drafts if pr["state"] == "open"]
    if len(active) > 1:
        warn("::warning::Multiple conflict PRs are open for this branch pair.")
        return
    branch = active[0]["head"]["ref"] if active else f"{prefix}-{run_id}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    if not active and any(pr["head"]["ref"] == branch for pr in drafts):
        warn(f"::warning::{branch} already has a closed PR. Start a new workflow run to open a new draft.")
        return
    previous = (try_output("git", "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}") or "").rstrip()
    closed = closed_drafts(drafts)
    linkable = {pr["number"] for pr in closed}
    if active and not refreshable_draft(repo, active[0], previous, linkable):
        return
    if active:
        announce_manual_landing(repo, active[0], target, f"{server}/blob/{source}/{guidelines_path}")
    if not branch_can_advance(branch, previous, head, source, target):
        return

    if head != previous:
        ref = f"refs/heads/{branch}"
        output("git", "push", f"--force-with-lease={ref}:{previous}", "origin", f"{head}:{ref}")
    if active:
        return

    conflict_report = report(
        source, head, target, run_url, Path(os.environ["RUNNER_TEMP"], "forward-merge", "conflicts")
    )
    body = description(conflict_report, source, target, guidelines)
    retired = retired_drafts(latest_landing(pulls, drafts, manual_prefix), closed)
    if (predecessor := previous_incident(repo, retired)) is not None:
        body = f"Supersedes #{predecessor}.\n\n{body}"
    created = create_draft(repo, branch, target, f"Resolve conflicts merging {source} into {target}", body)
    if created["head"]["sha"] != head:
        # A push can land after our lease check and before GitHub selects the PR head.
        number = created["number"]
        warn(
            f"::warning::Tracking branch {branch} changed during publication of PR #{number}. "
            "If the PR stays open without the withdrawal comment, close it and keep the branch."
        )
        output("gh", "pr", "close", str(number), "--repo", repo, "--comment", WITHDRAWAL)
        return
    link_predecessor(repo, created, linkable)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
