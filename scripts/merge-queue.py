#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Takes the pull requests with auto-merge enabled through their checks and the review one at a time.

Each target branch has a queue of its own. It holds the pull requests to the branch that have auto-merge enabled, in the
order in which it was enabled. Each run looks at the state on GitHub and takes the next step for the first of them:

1. Update the branch when it is behind its target, and give it the next version of the target when it changes the
   program. Pull requests do not have to bump the version themselves, and their versions never conflict. One that brings
   a higher version keeps it, and one to master never gets any.
2. Add the label that starts the expensive checks.
3. Add the label that starts the review of CodeRabbit, once every other required check has passed.
4. Set the status that lets auto-merge merge the pull request.

A pull request leaves the queue when it has a conflict, a failed check or an open review thread, or when its checks take
too long: a comment says why, the status fails, both labels are removed, and auto-merge is disabled. A person can put it
back by enabling auto-merge again, while a bot can do so only with a new commit. Failed checks count only once the
branch is up to date, because its target may have solved them. When the checks do not even start, the pull requests
behind it can go on.

A pull request waits for its review without a limit. While CodeRabbit is rate-limited or does not answer, the queue asks
again and again, but not while a review runs. Meanwhile, only pull requests that need no review can go ahead. If it
takes too long, one comment tells the person who enabled auto-merge. Someone with write access can add the label
"queue: skip review" to do without a review.

A pull request also leaves when another one has the same branch or the same commits, unless its own forward merges bring
the change to the target of the other one.

The labels only start things. GitHub counts a skipped check as passed, so the queue sets the status only after it has
seen that each required check ran and passed, and that CodeRabbit finished its review or has nothing to review. Until
then, the status is pending and names the step, so a new commit starts from the first step again. The status belongs to
the commit, so it also names the pull request and its target, and counts only for these.

The forward merges go first, because they have to be made again when another pull request merges before them. The
forward-merge workflow does so for its own merges. The queue does it for those that a person has resolved, as long as
the target merges into the resolution without a conflict: the PR policy accepts only a merge of the two lines, so the
new merge replaces the old one instead of following it.

The script never runs code of a pull request, and only reads and merges its commits.

Usage: merge-queue.py [--dry-run] <owner/repo> <branch>...

A branch can be a pattern, such as release/*.

Environment:
  GH_TOKEN         token of the app that writes the labels, comments and statuses
  AUTOMERGE_TOKEN  token of the app that lands the pull requests, the only one that may disable their auto-merge
  GITHUB_OUTPUT    file that gets "waiting=true" when a pull request is left in a queue, so that a later run is needed
"""

import argparse
import fnmatch
import functools
import json
import math
import os
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import Enum, auto
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

from lib.cmd import UTF8, output, warn
from lib.git import GitError, changed_files, checked_git, content, fields, is_ancestor
from lib.merge import route
from lib.merge.route import RELEASE, destinations, manifest_line, pair_branch

type Key = tuple[str, int]
"""The name of a check and the id of the app that reports it."""

# A ruleset has to require the status by this name.
STATUS = "PR / Queue"
CHECKS_LABEL = "queue: checks"
REVIEW_LABEL = "queue: review"
SKIP_LABEL = "queue: skip review"
# The check of CodeRabbit, see https://docs.coderabbit.ai/pr-reviews/status-check. It succeeds when a review has
# finished, is neutral when the rate limit or an error stops one, and is skipped when there is none. That page lists the
# titles of a skipped check. Only this one means that no change is left to review.
REVIEW: Key = ("CodeRabbit", 347564)
NOTHING_TO_REVIEW = "No files to review"
# How the title begins when CodeRabbit was not asked, which it also reports, maybe late, when its label is removed.
NOT_ASKED = "Review skipped"
# The bots whose pull requests CodeRabbit does not review, so that the queue does not ask for it: those that
# .coderabbit.yaml ignores, as the test checks, and Renovate, which CodeRabbit leaves out by itself.
UNREVIEWED = {"dependabot", "missionis", "renovate"}
PAIRS = Path(__file__).resolve().parents[1] / "build/ci/forward-merge-pairs.json"

# The steps in the description of the status.
CHECKING = "Waiting for the checks"
REVIEWING = "Waiting for the review"
DELAYED = "Still waiting for the review, see the comment"
ACCEPTED = "Checked and reviewed"
LEFT = "Left the queue, see the comment"
# Begins the comment about it.
LEFT_COMMENT = "This pull request left the merge queue"

# How long the checks may take before the pull request gives up its place, and a review before a person is told.
STEP_LIMIT = timedelta(hours=3)
# How long the checks may take to start before the other pull requests go on.
START_LIMIT = timedelta(minutes=10)
# How long a newer run may take to replace a cancelled check.
CANCELLED_LIMIT = timedelta(minutes=15)
# How long auto-merge may take to merge an accepted pull request.
MERGE_LIMIT = timedelta(minutes=30)
# How long CodeRabbit may take to answer, and how long to wait before asking it again.
REVIEW_RETRY = timedelta(minutes=15)
# How long CodeRabbit may refuse a review before a person is told.
REFUSED_LIMIT = timedelta(hours=1)
# Finds the comment about a late review, so that there is only one each time a pull request is in the queue.
DELAYED_MARK = "<!-- merge queue: late review -->"

SKIP_ADVICE = f"Someone with write access can add the label `{SKIP_LABEL}` to let it go on without a review"

LONG_AGO = datetime.min.replace(tzinfo=UTC)
NEVER = datetime.max.replace(tzinfo=UTC)

# The branches whose version only a release sets.
UNVERSIONED = {"master"}
# The files that the program is built from, where '*' also matches across directories, and those among them that only
# tests use. The version of the sort index comes from the golden file.
PROGRAM = (
    *("Cargo.toml", "Cargo.lock", "build.rs", "rust-toolchain.toml", ".cargo/*", ".build/*", "src/*", "etc/*"),
    *("schema/*", "crates/*/Cargo.toml", "crates/*/build.rs", "crates/*/src/*"),
)
TESTS = ("*/tests.rs", "*/tests/*", "*/testing/*", "*/testdata/*")
GOLDEN = "src/testing/assets/index/golden.txt"
VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:-alpha\.(\d+))?")

MERGE_PARENTS = 2

PASSED = {"SUCCESS", "NEUTRAL"}
# A cancelled check has usually been replaced by a newer run, so it is waited for as one that still runs.
UNFINISHED = {"", "CANCELLED"}
NOT_RUN = {"SKIPPED", "STALE"}

QUERY = """
query($owner: String!, $name: String!, $status: String!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 50, after: $endCursor) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number isDraft author { __typename login } baseRefName headRefName headRefOid isCrossRepository
        headRepository { id }
        autoMergeRequest { enabledAt enabledBy { __typename login } }
        labels(first: 100) { nodes { name } }
        commits(last: 1) {
          nodes { commit { status { context(name: $status) { description createdAt } } } }
        }
      }
    }
  }
}
"""

THREADS = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $endCursor) { pageInfo { hasNextPage endCursor } nodes { isResolved } }
    }
  }
}
"""

CURRENT = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) { state headRefOid baseRefName autoMergeRequest { enabledAt } }
  }
}
"""

LABELED = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      timelineItems(itemTypes: LABELED_EVENT, first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { ... on LabeledEvent { label { name } actor { __typename login } } }
      }
    }
  }
}
"""


class QueueError(Exception):
    """GitHub refused a request, or returned something that the queue cannot work with."""


class ContentError(Exception):
    """The content of a pull request keeps the queue from updating it, which its author has to solve."""


@dataclass(frozen=True)
class Check:
    """The latest attempt of a check."""

    conclusion: str
    """The conclusion in upper case, or an empty string while the check runs."""
    started: datetime = LONG_AGO
    title: str = ""
    ended: datetime = LONG_AGO


@dataclass(frozen=True)
class Status:
    """The status of the queue on the head of a pull request."""

    step: str
    since: datetime


@dataclass(frozen=True)
class PullRequest:
    """What the queue knows about a pull request."""

    number: int
    target: str
    branch: str
    head: str
    repository: str = ""
    """The id of the repository that has the branch."""
    fork: bool = False
    unreviewed: bool = False
    """Whether it needs no review: CodeRabbit does not review those of its author, or a maintainer has decided so."""
    forward: bool = False
    """Whether it is a forward merge."""
    remade: bool = False
    """Whether it is a forward merge that the workflow makes again whenever one of its branches moves."""
    draft: bool = False
    enabled: datetime | None = None
    """When auto-merge was enabled, or None when it is not."""
    enabled_by: str = ""
    enabled_by_bot: bool = False
    labels: frozenset[str] = frozenset()
    open_threads: bool = False
    status: Status | None = None
    checks: dict[Key, Check] = field(default_factory=dict)
    requests: tuple[datetime, ...] = ()
    """When the queue asked for a review of the head, in order."""
    notified: bool = False
    """Whether a person knows that the review is late."""

    @property
    def step(self) -> str:
        """The step that the head has reached, or an empty string when it has just entered the queue."""
        if self.status is None or (self.enabled and self.status.since < self.enabled):
            return ""
        return self.status.step

    @property
    def queued(self) -> bool:
        """Whether the pull request has a place in the queue."""
        # A bot, such as Renovate, may enable auto-merge again without anything having changed.
        returned = self.enabled_by_bot and self.status is not None and self.status.step == LEFT and not self.step
        return self.enabled is not None and not self.draft and not returned

    def waited(self, now: datetime, limit: timedelta) -> bool:
        """Return whether the current step has taken longer than the limit."""
        return self.status is not None and now - self.status.since > limit


class Kind(Enum):
    """What to do with a pull request."""

    WAIT = auto()
    """Nothing now. The pull request keeps its place."""
    PARK = auto()
    """Nothing now. The pull requests behind it may go on."""
    HOLD = auto()
    """Nothing now. Those behind it that need no review may go on."""
    NOTIFY = auto()
    """Tell a person that the review is late, and go on as with HOLD."""
    UPDATE = auto()
    START_CHECKS = auto()
    START_REVIEW = auto()
    ACCEPT = auto()
    LEAVE = auto()
    DROP = auto()
    """Leave because of another pull request with the same commits."""


@dataclass(frozen=True)
class Step:
    """The next step for a pull request, and why."""

    kind: Kind
    reason: str


class Repository(Protocol):
    """The repository with the pull requests, on GitHub or in a test."""

    def pull_requests(self) -> list[PullRequest]:
        """Return the open pull requests, without their checks and review threads."""

    def required(self, branch: str) -> frozenset[Key]:
        """Return the checks that the rulesets of a branch require, without the status of the queue."""

    def outdated(self, pr: PullRequest) -> str | None:
        """Return why the branch of a pull request needs an update, or None when it needs none.

        Raise `ContentError` when it needs one that cannot be made.
        """

    def details(self, pr: PullRequest) -> PullRequest:
        """Return a pull request with its checks and review threads."""

    def route(self, branch: str) -> list[str]:
        """Return the lines that the forward merges of a branch reach, in order."""

    def take(self, pr: PullRequest, step: Step) -> bool:
        """Take a step for a pull request, and return whether it is still in the queue."""


def latest(runs: Iterable[dict[str, Any]]) -> dict[Key, Check]:
    """Return the latest attempt of each check.

    Skipped attempts are left out. Every label starts the workflows again, and those that a label does not concern
    report their jobs as skipped next to the real results. A skipped review says why there is none, so it stays, unless
    the review has finished before or runs, or it was not asked for.
    """
    checks: dict[Key, Check] = {}
    skipped: Check | None = None
    for run in runs:
        key = (run["name"], run["app"]["id"])
        conclusion = (run["conclusion"] or "").upper()
        # A run that has not started yet is later than all that have.
        started = datetime.fromisoformat(run["started_at"]) if run["started_at"] else NEVER
        ended = datetime.fromisoformat(run["completed_at"]) if run.get("completed_at") else started
        check = Check(conclusion, started, run["output"]["title"] or "", ended)
        if conclusion in NOT_RUN:
            asked = key == REVIEW and not check.title.startswith(NOT_ASKED)
            if asked and (skipped is None or check.started > skipped.started):
                skipped = check
            continue
        # GitHub lists the newest attempts first, so of two that started in the same second, the first one counts.
        if key not in checks or check.started > checks[key].started:
            checks[key] = check
    review = checks.get(REVIEW)
    if skipped and (review is None or (review.conclusion not in {"SUCCESS", ""} and skipped.started > review.started)):
        checks[REVIEW] = skipped
    return checks


def noted_step(description: str | None, number: int, target: str) -> str | None:
    """Return the step in the description of a status, or None when it is about another pull request or target."""
    prefix = note(number, target, "")
    return description.removeprefix(prefix) if description and description.startswith(prefix) else None


def note(number: int, target: str, step: str) -> str:
    """Return the description of the status for a step of a pull request."""
    return f"#{number} into {target}: {step}"


def with_history(pr: PullRequest, statuses: Iterable[dict[str, Any]]) -> PullRequest:
    """Return a pull request with what the queue has done for the review of its head since auto-merge was enabled."""
    steps = [
        (since, noted_step(status["description"], pr.number, pr.target))
        for status in statuses
        if status["context"] == STATUS
        and (since := datetime.fromisoformat(status["created_at"])) >= (pr.enabled or LONG_AGO)
    ]
    requests = tuple(sorted(since for since, step in steps if step == REVIEWING))
    return replace(pr, requests=requests, notified=any(step == DELAYED for _, step in steps))


def names(keys: Iterable[Key]) -> str:
    """Return the names of checks for a message."""
    return ", ".join(sorted(name for name, _ in keys))


def next_step(pr: PullRequest, repository: Repository, required: frozenset[Key], now: datetime) -> Step:
    """Decide on the next step for the pull request at the front of the queue."""
    if pr.step == LEFT:
        return Step(Kind.LEAVE, "of a problem that only the log of an earlier run names, which was interrupted")
    branch = branch_step(pr, repository)
    if pr.open_threads and not (branch and branch.kind is Kind.PARK):
        return Step(Kind.LEAVE, "it has unresolved review threads")
    return (
        branch
        or failure_step(pr, required - {REVIEW}, now)
        or checks_step(pr, required - {REVIEW}, now)
        or review_step(pr, now)
        or accept_step(pr, required - {REVIEW}, now)
    )


def any_started(checks: Iterable[Check], since: datetime) -> bool:
    """Tell whether any of the checks still runs or has started since then."""
    return any(not check.conclusion or check.started >= since for check in checks)


def failure_step(pr: PullRequest, required: frozenset[Key], now: datetime) -> Step | None:
    """Return the step for a pull request with a failed or cancelled check, or None when it has none."""
    known = {key: pr.checks[key] for key in required & pr.checks.keys()}
    failed = [key for key, check in known.items() if check.conclusion not in PASSED | UNFINISHED]
    if failed:
        return Step(Kind.LEAVE, f"these checks failed: {names(failed)}")
    if not pr.step or pr.status is None:
        return None
    cancelled = {key: check for key, check in known.items() if check.conclusion == "CANCELLED"}
    since = max([pr.status.since, *(check.ended for check in cancelled.values())])
    # The jobs of a newer run start one after another, so the first of them tells that it exists. A cancelled one
    # does not: when it never ran, its start can be the time of its end, or missing.
    others = [check for key, check in known.items() if key not in cancelled]
    if cancelled and not any_started(others, since) and now - since > CANCELLED_LIMIT:
        return Step(Kind.LEAVE, f"these checks were cancelled and not started again: {names(cancelled)}")
    return None


def is_line(branch: str) -> bool:
    """Tell whether a branch is a release line, or master."""
    return branch in {"master", "stable", "develop"} or branch.startswith("release/")


def branch_step(pr: PullRequest, repository: Repository) -> Step | None:
    """Return the step that brings the branch up to date, or None when it is."""
    try:
        reason = repository.outdated(pr)
    except ContentError as error:
        return Step(Kind.LEAVE, str(error))
    if reason is None:
        return None
    if pr.remade:
        return Step(Kind.PARK, "the forward-merge workflow has to make it again")
    if pr.fork:
        return Step(Kind.LEAVE, f"{reason}, and the queue cannot update a branch of a fork")
    if is_line(pr.branch):
        return Step(Kind.LEAVE, f"{reason}, and the queue must not change {pr.branch}, which is a release line")
    return Step(Kind.UPDATE, reason)


def unfinished(pr: PullRequest, required: frozenset[Key]) -> list[Key]:
    """Return the required checks that have no result, or none that passes."""
    return [key for key in required if key not in pr.checks or pr.checks[key].conclusion not in PASSED]


def checks_step(pr: PullRequest, required: frozenset[Key], now: datetime) -> Step | None:
    """Return the step that gets the required checks done, or None when all but the review have run and passed."""
    if not pr.step or pr.status is None:
        return Step(Kind.START_CHECKS, "it is up to date")
    if not (waiting := unfinished(pr, required)):
        return None
    # Later, the checks have passed on this head once. One that runs again, as some do for every label, does not stop
    # the review, and has to pass only before the merge. It has a time limit of its own.
    checking = pr.step == CHECKING
    again = [max(pr.checks[key].started, pr.checks[key].ended) for key in waiting if key in pr.checks]
    since = [pr.status.since] if checking else [time for time in again if time != NEVER]
    if any(now - time > STEP_LIMIT for time in since):
        return Step(Kind.LEAVE, f"these checks did not finish in time: {names(waiting)}")
    if not checking:
        return None
    known = [pr.checks[key] for key in required & pr.checks.keys()]
    if pr.waited(now, START_LIMIT) and not any_started(known, pr.status.since):
        return Step(Kind.PARK, f"these checks do not start, maybe because they need an approval: {names(waiting)}")
    return Step(Kind.WAIT, f"waiting for {names(waiting)}")


def review_step(pr: PullRequest, now: datetime) -> Step | None:
    """Return the step that gets the changes reviewed, or None when there is nothing left to review."""
    review = pr.checks.get(REVIEW)
    # Once accepted, the head stays so. A result without a review does not say again that nothing was left to review.
    if pr.unreviewed or pr.step == ACCEPTED or (review and review.conclusion == "SUCCESS"):
        return None
    if pr.step not in {REVIEWING, DELAYED} or not pr.requests:
        return Step(Kind.START_REVIEW, "all other checks passed")
    if review and not review.conclusion:
        if now - pr.requests[-1] <= STEP_LIMIT:
            return Step(Kind.WAIT, "waiting for the review of CodeRabbit")
        return late_step(pr, "CodeRabbit does not finish its review")
    return answer_step(pr, review, now)


def answer_step(pr: PullRequest, review: Check | None, now: datetime) -> Step | None:
    """Return the step for the answer of CodeRabbit to the last request, or None when it has nothing to review."""
    first, last = pr.requests[0], pr.requests[-1]
    # A result from before the request is not an answer to it.
    answer = review if review and review.started >= last else None
    if answer and answer.conclusion == "SKIPPED" and answer.title == NOTHING_TO_REVIEW:
        return None
    if REVIEW_LABEL not in pr.labels:
        return Step(Kind.START_REVIEW, "CodeRabbit has not reviewed it yet")
    if answer and answer.conclusion != "NEUTRAL":
        why = answer.title or answer.conclusion.lower()
        return Step(Kind.LEAVE, f"CodeRabbit did not review it: {why}. {SKIP_ADVICE}")
    late = now - last > REVIEW_RETRY
    if not pr.notified and (now - first > REFUSED_LIMIT or (late and not answer)):
        return late_step(pr, "CodeRabbit refuses to review it" if answer else "CodeRabbit does not answer")
    if late:
        return Step(Kind.START_REVIEW, "CodeRabbit has not reviewed it yet")
    asked_again = answer or len(pr.requests) > 1
    return Step(Kind.HOLD if asked_again else Kind.WAIT, "waiting for CodeRabbit")


def late_step(pr: PullRequest, reason: str) -> Step:
    """Return the step for a review that is late, of which a person is told once."""
    return Step(Kind.HOLD if pr.notified else Kind.NOTIFY, reason)


def accept_step(pr: PullRequest, required: frozenset[Key], now: datetime) -> Step:
    """Return the step for a pull request that has been through everything, apart from checks that run again."""
    waiting = unfinished(pr, required)
    if any(key not in pr.checks for key in waiting):
        return Step(Kind.START_CHECKS, f"these checks are missing: {names(waiting)}")
    if waiting:
        return Step(Kind.WAIT, f"waiting for {names(waiting)}, which run again")
    if pr.step != ACCEPTED or pr.status is None:
        return Step(Kind.ACCEPT, ACCEPTED)
    if now - max([pr.status.since, *(pr.checks[key].ended for key in required)]) > MERGE_LIMIT:
        return Step(Kind.LEAVE, "auto-merge did not merge it, so something that the queue does not check blocks it")
    return Step(Kind.WAIT, "auto-merge can merge it")


def classify(pr: PullRequest, pairs: Iterable[dict[str, str]]) -> PullRequest:
    """Tell whether a pull request is a forward merge: one of a pair, or one of an older release."""
    if pr.fork:
        return pr
    target = re.escape(pr.target.replace("/", "-"))
    release = re.fullmatch(rf"merge/release-[\w.]+-into-{target}", pr.branch) is not None
    own = [pair for pair in pairs if pair["target"] == pr.target and pair_branch(pr.branch, pair)]
    return replace(pr, forward=release or bool(own), remade=any(pr.branch == pair["reserved"] for pair in own))


def rival_step(pr: PullRequest, prs: Iterable[PullRequest], repository: Repository) -> Step | None:
    """Return the step for a pull request that must not share its branch or its head, or None when nothing is wrong.

    An update for one target would bring its commits to the others, and the status of the queue belongs to the commit.
    So a pull request stays only when the others go where its own forward merges bring the change anyway. One with the
    same commits from another branch counts only in a queue, because anyone can open such a pull request.
    """
    for other in prs:
        same_branch = (other.repository, other.branch) == (pr.repository, pr.branch)
        if other.number == pr.number or not (same_branch or (other.head == pr.head and other.queued)):
            continue
        if other.target == pr.target and pr.number < other.number:
            continue
        if other.target in repository.route(pr.target):
            continue
        reason = (
            f"#{other.number} has the same commits, and its forward merges bring them to {pr.target}"
            if pr.target in repository.route(other.target)
            else f"#{other.number} into {other.target} has the same commits, and the queue cannot take both. Close one "
            "of them, or give it a branch with commits of its own"
        )
        return Step(Kind.DROP, reason)
    return None


def parse(node: dict[str, Any]) -> PullRequest:
    """Read a pull request from the response of GitHub."""
    # A pull request whose commits have reached the target by another way has none left.
    commits = node["commits"]["nodes"]
    status = commits and (commits[0]["commit"]["status"] or {}).get("context")
    step = noted_step(status["description"], node["number"], node["baseRefName"]) if status else None
    request, author = node["autoMergeRequest"], node["author"] or {}
    enabler = (request and request["enabledBy"]) or {}
    return PullRequest(
        number=node["number"],
        target=node["baseRefName"],
        branch=node["headRefName"],
        head=node["headRefOid"],
        repository=(node["headRepository"] or {}).get("id", f"deleted, of #{node['number']}"),
        fork=node["isCrossRepository"],
        unreviewed=author.get("__typename") == "Bot" and author["login"] in UNREVIEWED,
        draft=node["isDraft"],
        enabled=datetime.fromisoformat(request["enabledAt"]) if request else None,
        enabled_by=enabler.get("login", ""),
        enabled_by_bot=enabler.get("__typename") == "Bot",
        labels=frozenset(label["name"] for label in node["labels"]["nodes"]),
        status=Status(step, datetime.fromisoformat(status["createdAt"])) if status and step is not None else None,
    )


def merge_tree(ours: str, theirs: str) -> str:
    """Merge two commits without touching the work tree, and return the tree."""
    # Only the exit status tells of every conflict. Some, such as those of a split directory, list no files.
    args = ["git", "merge-tree", "--write-tree", "--no-messages", ours, theirs]
    proc = subprocess.run(args, check=False, stdout=subprocess.PIPE, **UTF8)
    if proc.returncode == 1:
        msg = "it has conflicts with its target branch"
        raise ContentError(msg)
    if proc.returncode != 0:
        msg = f"`git merge-tree` failed for {ours} and {theirs}"
        raise GitError(msg)
    return proc.stdout.strip()


def affects_program(paths: Iterable[str]) -> bool:
    """Tell whether any of the files can change the program."""

    def matches(path: str, patterns: Iterable[str]) -> bool:
        return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)

    return any(path == GOLDEN or (matches(path, PROGRAM) and not matches(path, TESTS)) for path in paths)


def workspace_version(manifest: str) -> str:
    """Return the version of the workspace from its manifest."""
    try:
        return route.workspace_version(manifest)
    except (tomllib.TOMLDecodeError, KeyError, TypeError) as error:
        msg = "its Cargo.toml is not valid or has no version, by itself or merged with that of its target branch"
        raise ContentError(msg) from error


def version_order(version: str) -> tuple[float, ...]:
    """Return the parts of a version, by which versions compare. A release comes after all its pre-releases."""
    match = VERSION.fullmatch(version)
    if match is None:
        # The version is a text of the author, which must not get into the log and the comments.
        msg = "the queue cannot tell the order of its version or that of its target branch"
        raise ContentError(msg)
    return tuple(math.inf if part is None else int(part) for part in match.groups())


def next_version(version: str) -> str:
    """Return the version after that of a release line: its next pre-release, or the first one of the next patch."""
    major, minor, patch, alpha = version_order(version)
    return (
        f"{major}.{minor}.{int(patch) + 1}-alpha.1"
        if alpha == math.inf
        else f"{major}.{minor}.{patch}-alpha.{int(alpha) + 1}"
    )


def with_version(tree: str, version: str) -> str:
    """Return a tree in which the workspace has another version."""
    manifest, lock = content(tree, "Cargo.toml"), content(tree, "Cargo.lock")
    current = workspace_version(manifest)
    if version == current:
        return tree
    old = re.escape(current)
    files = {}
    for path, text, line in (
        ("Cargo.toml", manifest, rf'(?m)(^\[workspace\.package\]\n(?:[^\[\n].*\n|\n)*?version = "){old}"'),
        ("Cargo.lock", lock, rf'(?m)(^\[\[package\]\]\nname = "hl"\nversion = "){old}"'),
    ):
        files[path], count = re.subn(line, rf'\g<1>{version}"', text)
        if count != 1:
            msg = f"the queue cannot set the version in its {path}"
            raise ContentError(msg)
    return with_files(tree, files)


def with_files(tree: str, files: dict[str, str]) -> str:
    """Return a tree in which files of its top directory have another content."""
    entries = []
    for entry in fields(checked_git("ls-tree", "-z", tree)):
        metadata, path = entry.split("\t", 1)
        if path in files:
            mode, kind, _ = metadata.split()
            blob = checked_git("hash-object", "-w", "--stdin", text=files[path]).strip()
            metadata = f"{mode} {kind} {blob}"
        entries.append(f"{metadata}\t{path}\0")
    return checked_git("mktree", "-z", text="".join(entries)).strip()


@functools.cache
def app_id(slug: str) -> int | None:
    """Return the id of a public app, or None for another one."""
    msg = f"`gh api apps/{slug}` failed"
    proc = subprocess.run(["gh", "api", f"apps/{slug}"], check=False, stdout=subprocess.PIPE, **UTF8)
    try:
        # An error has a JSON document of its own, with the status of the response.
        found = json.loads(proc.stdout)
    except json.JSONDecodeError as error:
        raise QueueError(msg) from error
    if proc.returncode == 0:
        return int(found["id"])
    if found.get("status") == "404":
        return None
    raise QueueError(msg)


def gh(*args: str, env: dict[str, str] | None = None) -> str:
    """Return the output of the GitHub CLI."""
    try:
        return output("gh", *args, env=env)
    except SystemExit as error:
        msg = f"`gh {' '.join(args[:3])}` failed"
        raise QueueError(msg) from error


class GitHub:
    """The pull requests of a repository on GitHub, and the steps that change them."""

    def __init__(self, repo: str, pairs: list[dict[str, str]]) -> None:
        """Work on the pull requests of a repository, in a clone of it, with its pairs of forward merges."""
        self.repo = repo
        self.pairs = pairs

    def read(self, path: str) -> Any:  # noqa: ANN401 - each path has its own response
        """Read from the REST API of the repository."""
        return json.loads(gh("api", f"repos/{self.repo}/{path}"))

    def pages(self, path: str) -> list[Any]:
        """Return each page of a list from the REST API of the repository."""
        return list(json.loads(gh("api", "--paginate", "--slurp", f"repos/{self.repo}/{path}")))

    def write(self, path: str, *args: str) -> None:
        """Write to the REST API of the repository."""
        gh("api", "--silent", f"repos/{self.repo}/{path}", *args)

    def query(self, query: str, *variables: str) -> list[dict[str, Any]]:
        """Return the repository from each page of a GraphQL query."""
        owner, name = self.repo.split("/")
        args = ("-f", f"owner={owner}", "-f", f"name={name}", *variables, "-f", f"query={query}")
        return [page["data"]["repository"] for page in json.loads(gh("api", "graphql", "--paginate", "--slurp", *args))]

    def pull_requests(self) -> list[PullRequest]:
        """Return the open pull requests, without their checks and review threads."""
        return [
            classify(parse(node), self.pairs)
            for page in self.query(QUERY, "-f", f"status={STATUS}")
            for node in page["pullRequests"]["nodes"]
        ]

    def details(self, pr: PullRequest) -> PullRequest:
        """Return a pull request with its checks and review threads."""
        found = self.pages(f"commits/{pr.head}/check-runs?per_page=100")
        runs = [run for page in found for run in page["check_runs"]]
        statuses = self.statuses(pr)
        runs += self.checks_from(statuses)
        pages = self.query(THREADS, "-F", f"number={pr.number}")
        threads = [thread for page in pages for thread in page["pullRequest"]["reviewThreads"]["nodes"]]
        return replace(
            with_history(pr, statuses),
            checks=latest(runs),
            open_threads=any(not thread["isResolved"] for thread in threads),
            unreviewed=pr.unreviewed or (SKIP_LABEL in pr.labels and self.may_skip(pr)),
        )

    def may_skip(self, pr: PullRequest) -> bool:
        """Tell whether a person who may write to the repository has decided to do without a review."""
        pages = self.query(LABELED, "-F", f"number={pr.number}")
        events = [event for page in pages for event in page["pullRequest"]["timelineItems"]["nodes"]]
        actors = [event["actor"] or {} for event in events if event["label"]["name"] == SKIP_LABEL]
        # Also roles without write access can add a label. The app itself must never decide this.
        if not actors or actors[-1].get("__typename") != "User":
            return False
        permission = self.read(f"collaborators/{actors[-1]['login']}/permission")["permission"]
        return permission in {"admin", "write"}

    def required(self, branch: str) -> frozenset[Key]:
        """Return the checks that the rulesets of a branch require, without the status of the queue."""
        checks = [
            check
            for rule in self.read(f"rules/branches/{branch}")
            if rule["type"] == "required_status_checks"
            for check in rule["parameters"]["required_status_checks"]
            if check["context"] != STATUS
        ]
        if not checks or any("integration_id" not in check for check in checks):
            msg = f"The rulesets of {branch} must require checks and name the app of each"
            raise QueueError(msg)
        return frozenset((check["context"], check["integration_id"]) for check in checks)

    def statuses(self, pr: PullRequest) -> list[dict[str, Any]]:
        """Return all commit statuses of the head of a pull request."""
        return [status for page in self.pages(f"commits/{pr.head}/statuses?per_page=100") for status in page]

    @staticmethod
    def checks_from(statuses: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return the commit statuses that apps have set, in the form of check runs.

        Codecov reports a change without testable files as a status, which counts for a required check as well.
        """
        return [
            {
                "name": status["context"],
                "app": {"id": app},
                "conclusion": None if status["state"] == "pending" else status["state"],
                "output": {"title": status["description"]},
                "started_at": status["created_at"],
            }
            for status in statuses
            if status["context"] != STATUS
            and (status["creator"] or {}).get("type") == "Bot"
            and (app := app_id(status["creator"]["login"].removesuffix("[bot]"))) is not None
        ]

    def route(self, branch: str) -> list[str]:
        """Return the lines that the forward merges of a branch reach, in order.

        Those of the pairs are automatic. An older release goes the way that check-forward-merge.py rehearses.
        """
        for pair in self.pairs:
            if pair["source"] == branch:
                return [pair["target"], *self.route(pair["target"])]
        if not RELEASE.fullmatch(branch):
            return []
        prefix = "refs/remotes/origin/"
        heads = (f"+refs/heads/{name}:{prefix}{name}" for name in ("stable", "develop", "release/*"))
        checked_git("fetch", "--quiet", "--no-tags", "origin", *heads)
        releases = checked_git("for-each-ref", "--format=%(refname:lstrip=3)", f"{prefix}release/").split()
        try:
            return destinations(branch, releases, lambda name: manifest_line(content(prefix + name, "Cargo.toml")))
        except (ValueError, KeyError, TypeError) as error:
            # The branch is no maintained line, or a line has no valid version.
            print(f"{branch} has no forward merges: {error!r}")
            return []

    def outdated(self, pr: PullRequest) -> str | None:
        """Return why the branch of a pull request needs an update, or None when it needs none.

        Raise `ContentError` when it needs one that cannot be made.
        """
        target = self.fetch(pr)
        reason = "it is behind its target branch" if not is_ancestor(target, pr.head) else None
        # The forward-merge workflow updates its own merges.
        if pr.remade:
            return reason
        if self.updated_tree(pr, target) != checked_git("rev-parse", f"{pr.head}^{{tree}}").strip():
            reason = reason or "it changes the program and needs a version"
        if reason and pr.forward:
            self.source(pr, target)
        return reason

    @staticmethod
    def fetch(pr: PullRequest) -> str:
        """Fetch the head and the target of a pull request with their history, and return the ref of the target."""
        target = f"refs/remotes/origin/{pr.target}"
        # The largest depth fetches the whole history, also into a shallow clone.
        heads = (f"+refs/heads/{pr.target}:{target}", pr.head)
        checked_git("fetch", "--quiet", "--no-tags", "--depth=2147483647", "origin", *heads)
        return target

    def update(self, pr: PullRequest) -> None:
        """Bring the branch of a pull request up to date and give it a version, without touching the work tree."""
        commit = self.updated(pr, self.fetch(pr))
        if not self.unchanged(pr):
            return
        # The labels come back once the updated branch is at the front, so that they start its checks.
        self.remove_labels(pr, CHECKS_LABEL, REVIEW_LABEL)
        ref = f"refs/heads/{pr.branch}"
        try:
            checked_git("push", "--quiet", f"--force-with-lease={ref}:{pr.head}", "origin", f"{commit}:{ref}")
        except GitError:
            if checked_git("ls-remote", "origin", ref).split("\t")[0] == pr.head:
                raise
            print(f"#{pr.number}: its branch has just moved, so the next run looks at it again")

    @staticmethod
    def updated_tree(pr: PullRequest, target: str) -> str:
        """Return the tree of a pull request on top of its target, with the version that it has to have."""
        if pr.target in UNVERSIONED:
            return merge_tree(pr.head, target)
        own, line = (workspace_version(content(revision, "Cargo.toml")) for revision in (pr.head, target))
        # With the version of the target on both sides, the versions cannot conflict.
        versioned = with_version(f"{pr.head}^{{tree}}", line)
        neutral = checked_git("commit-tree", versioned, "-p", pr.head, text="").strip()
        tree = merge_tree(neutral, target)
        # The merge can break a manifest that is valid on both sides.
        workspace_version(content(tree, "Cargo.toml"))
        if version_order(own) > version_order(line):
            return with_version(tree, own)
        changed = affects_program(changed_files(f"{target}^{{tree}}", tree))
        return with_version(tree, next_version(line)) if changed else tree

    def updated(self, pr: PullRequest, target: str) -> str:
        """Return a commit with the changes of a pull request on top of its target."""
        # A merge of two parents, also when it only sets the version: GitHub leaves such commits out of the message of a
        # squash merge. It names the author of each commit there, so the author stays the same.
        parents, message = (pr.head, target), f"merge: {pr.target} into {pr.branch}"
        if pr.forward:
            parents, message = (target, self.source(pr, target)), checked_git("log", "-1", "--format=%B", pr.head)
        # The author chooses the name, which can hold any character but NUL and a line feed, or be empty.
        name, email = checked_git("log", "-1", "--format=%an%x00%ae", pr.head).removesuffix("\n").split("\0")
        author = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email} if re.search(r"\w", name) else {}
        tree = self.updated_tree(pr, target)
        merge = ("commit-tree", tree, "-p", parents[0], "-p", parents[1])
        return checked_git(*merge, text=message, extra=author).strip()

    @staticmethod
    def source(pr: PullRequest, target: str) -> str:
        """Return the commit that a forward merge brings into its target."""
        parents = checked_git("log", "-1", "--format=%P", pr.head).split()
        new = [parent for parent in parents if not is_ancestor(parent, target)]
        if len(parents) != MERGE_PARENTS or len(new) != 1:
            msg = "it needs an update, and its last commit is not a merge that the queue can make again"
            raise ContentError(msg)
        return new[0]

    def set_status(self, pr: PullRequest, state: str, step: str) -> None:
        """Set the status of the queue on the head of a pull request."""
        values = {"state": state, "context": STATUS, "description": note(pr.number, pr.target, step)}
        self.write(f"statuses/{pr.head}", *(arg for name, value in values.items() for arg in ("-f", f"{name}={value}")))

    def accept(self, pr: PullRequest) -> None:
        """Let auto-merge merge a pull request, unless somebody has just changed it."""
        if self.unchanged(pr):
            self.set_status(pr, "success", ACCEPTED)

    def add_label(self, pr: PullRequest, label: str) -> None:
        """Add a label to a pull request."""
        self.write(f"issues/{pr.number}/labels", "-f", f"labels[]={label}")

    def remove_labels(self, pr: PullRequest, *labels: str) -> None:
        """Remove those of the labels that a pull request has."""
        for label in labels:
            if label in pr.labels:
                self.write(f"issues/{pr.number}/labels/{quote(label, safe='')}", "--method", "DELETE")

    def start_checks(self, pr: PullRequest) -> None:
        """Start the expensive checks, unless a new pull request already has the label, which has started them."""
        # Later, one of them is missing in spite of the label, and only adding it starts them.
        if pr.step or CHECKS_LABEL not in pr.labels:
            self.remove_labels(pr, CHECKS_LABEL)
            self.add_label(pr, CHECKS_LABEL)
        self.set_status(pr, "pending", CHECKING)

    def start_review(self, pr: PullRequest) -> None:
        """Start the review, unless it already runs."""
        review = pr.checks.get(REVIEW)
        running = review is not None and not review.conclusion
        # Only adding the label starts it. CodeRabbit can report the removal of an old one as a skipped review, which
        # must not look like an answer to the request, so the next run adds it again.
        if REVIEW_LABEL in pr.labels and not running:
            self.remove_labels(pr, REVIEW_LABEL)
            return
        # The status comes first, so that a result from before the request can be told from an answer to it.
        self.set_status(pr, "pending", REVIEWING)
        if not running:
            self.add_label(pr, REVIEW_LABEL)

    def comment(self, pr: PullRequest, text: str, mark: str = "", since: datetime | None = None) -> None:
        """Comment on a pull request, unless a comment since then has the mark, or else the text.

        Without a time, the comments since auto-merge was enabled count.
        """
        start = (since or pr.enabled or LONG_AGO).strftime("%Y-%m-%dT%H:%M:%SZ")
        pages = self.pages(f"issues/{pr.number}/comments?per_page=100&since={start}")
        comments = [comment for page in pages for comment in page if comment["user"]["type"] == "Bot"]
        if not any((mark or text) in comment["body"] for comment in comments):
            self.write(f"issues/{pr.number}/comments", "-f", f"body={text}")

    def leave(self, pr: PullRequest, reason: str) -> bool:
        """Take a pull request out of the queue and say why, unless somebody has just changed or merged it.

        The status goes first, so that no comment tells of it when the pull request goes on after all. Auto-merge goes
        last. While it is enabled, the next run finishes what this one could not. Return whether the pull request is
        still in the queue.
        """
        if not self.unchanged(pr):
            return True
        advice = "Once that is solved, for example by a new commit or a rerun of the failed check, enable auto-merge"
        text = f"{LEFT_COMMENT} because {reason}.\n\n{advice} again to put it back."
        if pr.step == LEFT and pr.status:
            # The run that has set the status knew the reason, so its comment stays the only one.
            self.comment(pr, text, LEFT_COMMENT, pr.status.since)
        else:
            self.set_status(pr, "failure", LEFT)
            self.comment(pr, text)
        return self.take_out(pr)

    def drop(self, pr: PullRequest, reason: str) -> bool:
        """Take a pull request out as `leave` does, but keep the status, which another one shares."""
        if not self.unchanged(pr):
            return True
        self.comment(pr, f"{LEFT_COMMENT}: {reason}.")
        return self.take_out(pr)

    def take_out(self, pr: PullRequest) -> bool:
        """Remove what keeps a pull request in the queue, and return that it is no longer there."""
        self.remove_labels(pr, CHECKS_LABEL, REVIEW_LABEL)
        self.disable_auto_merge(pr)
        return False

    def unchanged(self, pr: PullRequest) -> bool:
        """Tell whether a pull request is still in the queue as it was found, and has not left it in the meantime."""
        now = self.query(CURRENT, "-F", f"number={pr.number}")[0]["pullRequest"]
        enabled = now["autoMergeRequest"] and datetime.fromisoformat(now["autoMergeRequest"]["enabledAt"])
        if (now["state"], now["headRefOid"], now["baseRefName"], enabled) == ("OPEN", pr.head, pr.target, pr.enabled):
            return True
        print(f"#{pr.number}: it has just changed, so the next run looks at it again")
        return False

    def notify(self, pr: PullRequest, reason: str) -> None:
        """Tell the person who enabled auto-merge that the review is late, once while it is in the queue."""
        person = self.repo.split("/")[0] if pr.enabled_by_bot or not pr.enabled_by else pr.enabled_by
        text = (
            f"@{person} The merge queue is still waiting for the review of this pull request: {reason}.\n\n"
            f"The pull request keeps its place. {SKIP_ADVICE}.\n\n{DELAYED_MARK}"
        )
        self.comment(pr, text, DELAYED_MARK)
        self.set_status(pr, "pending", DELAYED)

    def disable_auto_merge(self, pr: PullRequest) -> None:
        """Disable auto-merge, as the app that may do so."""
        automerge = os.environ | {"GH_TOKEN": os.environ["AUTOMERGE_TOKEN"]}
        gh("pr", "merge", str(pr.number), "--repo", self.repo, "--disable-auto", env=automerge)

    def take(self, pr: PullRequest, step: Step) -> bool:
        """Take a step for a pull request, and return whether it is still in the queue."""
        match step.kind:
            case Kind.UPDATE:
                try:
                    self.update(pr)
                except ContentError as error:
                    return self.leave(pr, str(error))
            case Kind.START_CHECKS:
                self.start_checks(pr)
            case Kind.START_REVIEW:
                self.start_review(pr)
            case Kind.ACCEPT:
                self.accept(pr)
            case Kind.LEAVE:
                return self.leave(pr, step.reason)
            case Kind.DROP:
                return self.drop(pr, step.reason)
            case Kind.NOTIFY:
                self.notify(pr, step.reason)
            case Kind.WAIT | Kind.PARK | Kind.HOLD:
                pass
        return True


@dataclass(frozen=True)
class Result:
    """What a run leaves behind."""

    fine: bool = True
    """Whether every step went well."""
    waiting: bool = False
    """Whether a pull request is left in a queue, so that a later run has to look at it again."""

    def __and__(self, other: "Result") -> "Result":
        """Return the result of two parts of a run."""
        return Result(self.fine and other.fine, self.waiting or other.waiting)


FAILED = Result(fine=False, waiting=True)


def advance(repository: Repository, branches: list[str], *, dry_run: bool, now: datetime) -> Result:
    """Take the next step of each queue.

    The branches are patterns of those that have a queue.
    """
    queues: dict[str, list[PullRequest]] = {}
    # The heads of the pull requests that could not be taken out. The status would let these merge as well.
    shared = set()
    result = Result()
    prs = repository.pull_requests()
    for pr in prs:
        if not pr.queued or not any(fnmatch.fnmatchcase(pr.target, branch) for branch in branches):
            continue
        # It leaves before the other one takes a step, because they share the status.
        try:
            step = rival_step(pr, prs, repository)
        except (GitError, QueueError) as error:
            warn(f"❌ #{pr.number}: {error}")
            result &= FAILED
            shared.add(pr.head)
            continue
        if step:
            dropped = attempt(repository, pr, step, dry_run=dry_run)
            result &= dropped
            if dropped.waiting:
                shared.add(pr.head)
        else:
            queues.setdefault(pr.target, []).append(pr)

    for target, queue in sorted(queues.items()):
        try:
            required = repository.required(target)
        except QueueError as error:
            warn(f"❌ {error}")
            result &= FAILED
            continue
        ready = [pr for pr in queue if pr.head not in shared]
        ready.sort(key=lambda pr: (not pr.forward, pr.enabled or now, pr.number))
        result &= advance_queue(repository, ready, required, dry_run=dry_run, now=now)
    return result


def attempt(repository: Repository, pr: PullRequest, step: Step, *, dry_run: bool) -> Result:
    """Take a step, unless in a dry run."""
    print(f"#{pr.number} into {pr.target}: {step.kind.name.lower().replace('_', ' ')}, {step.reason}")
    waiting = step.kind not in {Kind.LEAVE, Kind.DROP}
    if not dry_run:
        try:
            waiting = repository.take(pr, step)
        except (GitError, QueueError) as error:
            warn(f"❌ #{pr.number}: {error}")
            return FAILED
    return Result(waiting=waiting)


def advance_queue(
    repository: Repository, queue: list[PullRequest], required: frozenset[Key], *, dry_run: bool, now: datetime
) -> Result:
    """Take the next step of a queue. A pull request whose step fails does not hold up the others."""
    result = Result()
    # Whether a pull request waits for CodeRabbit, so that only those that need no review can go ahead.
    held = False
    for candidate in queue:
        if held and not candidate.unreviewed and SKIP_LABEL not in candidate.labels:
            continue
        try:
            pr = repository.details(candidate)
            if held and not pr.unreviewed:
                continue
            step = next_step(pr, repository, required, now)
        except (GitError, QueueError) as error:
            warn(f"❌ #{candidate.number}: {error}")
            result &= FAILED
            continue
        taken = attempt(repository, pr, step, dry_run=dry_run)
        result &= taken
        if not taken.fine:
            continue
        # The next pull request gets its turn when this one has left or cannot go on for now.
        if step.kind in {Kind.HOLD, Kind.NOTIFY} or (step.kind is Kind.START_REVIEW and pr.requests):
            held = True
        elif taken.waiting and step.kind is not Kind.PARK:
            break
    return result


def report(*, waiting: bool) -> None:
    """Tell the workflow whether a later run is needed. The last report counts."""
    if path := os.environ.get("GITHUB_OUTPUT"):
        with Path(path).open("a", encoding="utf-8") as file:
            file.write(f"waiting={str(waiting).lower()}\n")


def main() -> int:
    """Take the next step of the queues."""
    parser = argparse.ArgumentParser(description="Take the next step of the merge queues.")
    parser.add_argument("--dry-run", action="store_true", help="show the next step without taking it")
    parser.add_argument("repo", help="repository as owner/name")
    parser.add_argument("branches", nargs="+", help="branches that have a queue, or patterns of them")
    args = parser.parse_args()
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", args.repo):
        parser.error("the repository must be given as owner/name")
    pairs = json.loads(PAIRS.read_text(encoding="utf-8"))
    # Until the queues are known, one of them may hold a pull request.
    report(waiting=True)
    try:
        result = advance(GitHub(args.repo, pairs), args.branches, dry_run=args.dry_run, now=datetime.now(UTC))
    except (GitError, QueueError) as error:
        warn(f"❌ {error}")
        return 1
    report(waiting=result.waiting)
    return 0 if result.fine else 1


if __name__ == "__main__":
    sys.exit(main())
