#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Takes the pull requests with auto-merge enabled through their checks and the review one at a time.

Each target branch has a queue of its own. It holds the pull requests to the branch that have auto-merge enabled, in the
order in which it was enabled. A new commit puts a pull request at the end again. Each run looks at the state on GitHub
and takes the next step for the first of them:

1. Update the branch when it is behind its target, and give it the next version of the target when it changes the
   program. Pull requests do not have to bump the version themselves, and their versions never conflict. One that brings
   an allowed next version keeps it. To develop, that can also be the first pre-release of the next minor or major
   version. One to master never gets any.
2. Start another attempt of the run of the extended checks. The first one, which each push starts, leaves them out. For
   a fork, the approval of a maintainer is another attempt already.
3. Add the label that starts the review of CodeRabbit, once every other required check has passed.
4. Set the status that lets auto-merge merge the pull request.

A pull request leaves the queue when it has a conflict, a failed check or an open review thread, or when its checks take
too long: a comment says why and what to do, the status fails, and auto-merge is disabled. The comment is updated while
other checks still fail. A person can put it back by enabling auto-merge again, while a bot can do so only with a new
commit. The queue then hides the comment. An update of Renovate that changes the minimum Rust version also leaves,
unless a person has enabled auto-merge since its last change and so has accepted it. Failed checks count only once the
branch is up to date, because its target may have solved them. When the checks do not even start, the pull requests
behind it can go on.

A pull request waits for its review without a limit. While CodeRabbit is rate-limited or does not answer, the queue asks
again and again, but not while a review runs. Meanwhile, only pull requests that need no review can go ahead. If it
takes too long, one comment tells the person who enabled auto-merge. Someone with write access can add the label
"queue: skip review" to do without a review.

A pull request also leaves when another one has the same branch or the same commits, unless its own forward merges bring
the change to the target of the other one.

For a fork, the checks start only once a maintainer has approved the workflows of exactly that commit, which GitHub asks
for with each push. This needs the setting of the repository that all external contributors need an approval. Another
attempt needs none, so the queue never starts one before. One that changes files under .github/ leaves the queue at
once: a maintainer brings such changes over into a branch of the repository. While something is left to do for a
maintainer, one comment lists it, and those behind it can go on.

GitHub stores a review with the newest commit, even if the reviewer has an older one on the screen. So the queue also
asks which commit was reviewed: the app adds a review of its own to each new commit of a fork, with a conversation
that names the commit and links to its changes. Somebody with write access resolves it to confirm the commit. This
happens for all pull requests of forks, whether they are in a queue or not.

There is a label and another conversation on each sensitive file, such as a build script, and on any file that is not
surely an ordinary one of the program. When somebody without write access resolves a conversation of the app, it does
not count, and the next run opens it again.

A result of the performance gate counts only when it is newer than the last change of the label that accepts a
regression. The gate runs again after such a change. If it does not start soon, it counts as cancelled.

GitHub counts a skipped check as passed, so the queue sets the status only after it has seen that each required check
ran and passed, and that CodeRabbit finished its review or has nothing to review. Until then, the status is pending and
names the step, so a new commit starts from the first step again. The status belongs to the commit, so it also names the
pull request and its target, and counts only for these.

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
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from enum import Enum, auto
from pathlib import Path
from typing import Any, Protocol, override
from urllib.parse import quote

from lib.cargo import RUST_VERSION
from lib.cmd import UTF8, output, warn
from lib.git import GitError, changed_files, checked_git, content, fields, is_ancestor
from lib.merge import route
from lib.merge.route import RELEASE, destinations, manifest_line, pair_branch

type Key = tuple[str, int]
"""The name of a check and the id of the app that reports it."""

# A ruleset has to require the status by this name.
STATUS = "PR / Queue"
# The workflow whose run for a pull request starts the extended checks in its second attempt.
EXTENDED = ".github/workflows/ci-extended.yml"
# It runs for each pull request, on every line, as the one before does.
POLICY = ".github/workflows/ci-pr-policy.yml"
ACTIONS = 15368
# The title that a run must have to count, with the number of the pull request and the target. By default a run has the
# title of the pull request, which starts with a type and a colon.
TITLE = re.compile(r"[^:]+ for #([0-9]+) into (\S+)")
RUN_URL = re.compile(r"/actions/runs/([0-9]+)/")
# A result of the gate counts only for the acceptance that it was made with.
GATE: Key = ("Performance / Gate", ACTIONS)
# The conclusion of a run that waits for the approval of a maintainer.
HELD = "action_required"
ACCEPTANCE_LABEL = "perf-regression-accepted"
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
# A pull request of a fork, before the first of these steps.
AWAITING = "Waiting for a maintainer, see the comment"
LEFT = "Left the queue, see the comment"
# Begins the comment about it.
LEFT_COMMENT = "This pull request left the merge queue"
# A check that runs with each pull request, and so for a fork only after a maintainer has approved its workflows.
APPROVED: Key = ("PR / Policy", ACTIONS)
APP = "missionis"
# The files that need a careful look in a pull request of a fork, by their kind. The first match wins. Any other file
# that is not ordinary needs a look as well.
SENSITIVE = {
    "⚙️ Run by the workflows": (
        *(".github/*", ".coderabbit.yaml", "codecov.yml", "build/ci/*", "build/docker/*", "scripts/*", "contrib/*"),
        *("justfile", "Makefile", ".markdownlint*", "cliff.toml"),
    ),
    "🔨 Run by the build": (
        *("build.rs", "*/build.rs", ".build/*", ".cargo/*", "*/.cargo/*", "rust-toolchain*", "Cross.toml"),
        *("*.nix", "flake.lock"),
    ),
    "📦 Dependencies": (
        *("Cargo.toml", "*/Cargo.toml", "Cargo.lock", "*/Cargo.lock", "pyproject.toml", "*requirements*.txt"),
        *("uv.lock", ".gitmodules", "extra"),
    ),
    "🤖 Read by AI agents, or run on the computer of a maintainer": (
        # AGENTS.md tells the agents to follow the contribution guide and the guidelines.
        *("AGENTS*.md", "*/AGENTS*.md", "CLAUDE*.md", "*/CLAUDE*.md", "GEMINI.md"),
        *("CONTRIBUTING.md", "docs/guidelines/*"),
        *(".agents/*", ".claude/*", "*/.claude/*", ".codex/*", ".cursor/*", ".specify/*", ".mcp.json", "*/.mcp.json"),
        *("greptile.json", ".envrc", ".vscode/*", ".gitattributes", "*/.gitattributes"),
    ),
}
REOPENED = (
    "🔒 **Opened again:** only somebody with write access can resolve this conversation. "
    "A maintainer has to do the review first."
)
REFUSED = "This is about another file than this one: GitHub accepts no conversation on it because of its name."
OTHER = "❓ Could be read by a tool, or is unusual by its name, place or type"
# An ordinary file has a plain name without a leading dot in any part, is in a known place, and is of a known type. In
# files of some of these types, tools and agents look for settings and instructions, under names that nobody can list.
# So a new file of such a type is not ordinary. The present ones that matter are above.
ORDINARY = re.compile(
    r"""README\.md | LICENSE
    | (?: (?:crates/[\w-]+/)? (?:src|tests|benches) | docs | diagram | etc | sample | schema | specs )
      (?: / [\w@+-][\w.@+-]* )* / [\w@+-][\w.@+-]*
      \. (?: rs | pest | capnp | svg | mmd | jsonl | log | (?P<settings> md | txt | toml | yaml | json ) )""",
    re.ASCII | re.VERBOSE,
)
# The modes of a regular file, which is not executable, and of a deleted one.
ORDINARY_MODES = {"100644", "000000"}
# The former mode of a new file.
NEW = ":000000"
SENSITIVE_LABEL = "external: sensitive changes"
# Marks the review with the conversations, which only counts from the app of the queue. The target decides the changes.
WARNING_MARK = "<!-- merge queue: review of a commit into {} -->"
# With more files than this, the files of a kind share a conversation.
WARNINGS = 10
LISTED_FILES = 20
PLAIN_PATH = re.compile(r"[\w./+-]{1,200}", re.ASCII)
FORK_ADVICE = "Bring the branch up to date, with a new version if the change needs one, or ask the author to."
NEW_RUN_ADVICE = "Push a new commit, or close the pull request and open it again."
WAITING_MARK = "<!-- merge-queue: waits for a maintainer -->"
BACK = "Enable auto-merge again, which puts this pull request back into the queue."
FOREIGN_ADVICE = "Review the changes, and bring them over into a branch of this repository."
UPDATED_NOTE = "Other checks are still running. This list is updated when they finish."
UPDATE_ADVICE = "Merge the target branch into the branch of this pull request, solve the problem there, and push."

# How long the checks may take before the pull request gives up its place, and a review before a person is told.
STEP_LIMIT = timedelta(hours=3)
# How long the checks may take to start before the other pull requests go on.
START_LIMIT = timedelta(minutes=10)
# How long a newer run may take to replace a cancelled check.
CANCELLED_LIMIT = timedelta(minutes=15)
# How long auto-merge may take to merge an accepted pull request.
MERGE_LIMIT = timedelta(minutes=30)
# GitHub starts no other attempt of a run that is 30 days old.
RUN_LIMIT = timedelta(days=30) - timedelta(hours=1)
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
VERSION = re.compile(r"(\d{1,9})\.(\d{1,9})\.(\d{1,9})(?:-alpha\.(\d{1,9}))?", re.ASCII)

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
        commits(last: 20) {
          nodes {
            commit {
              committedDate parents { totalCount }
              status { context(name: $status) { description createdAt } }
            }
          }
        }
      }
    }
  }
}
"""

REVIEWS = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      id
      latestOpinionatedReviews(first: 100, writersOnly: true) {
        nodes { state author { __typename } }
      }
      reviews(states: PENDING, first: 1) { nodes { id } }
      reviewThreads(first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id isResolved resolvedBy { login }
          comments(first: 1) {
            nodes { pullRequestReview { state body author { __typename login } commit { oid } } }
          }
          replies: comments(last: 100) { nodes { body author { __typename login } } }
        }
      }
    }
  }
}
"""

START_WARNING = """
mutation($pr: ID!, $head: GitObjectID!, $body: String!) {
  addPullRequestReview(input: { pullRequestId: $pr, commitOID: $head, body: $body }) { pullRequestReview { id } }
}
"""
ADD_WARNING = """
mutation($id: ID!, $path: String!, $body: String!) {
  addPullRequestReviewThread(
    input: { pullRequestReviewId: $id, path: $path, body: $body, subjectType: FILE }
  ) { thread { id } }
}
"""
SUBMIT_WARNING = """
mutation($id: ID!) {
  submitPullRequestReview(input: { pullRequestReviewId: $id, event: COMMENT }) { pullRequestReview { id } }
}
"""
DELETE_WARNING = """
mutation($id: ID!) { deletePullRequestReview(input: { pullRequestReviewId: $id }) { pullRequestReview { id } } }
"""
REPLY = """
mutation($id: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: { pullRequestReviewThreadId: $id, body: $body }) { comment { id } }
}
"""
RESOLVE = "mutation($id: ID!) { resolveReviewThread(input: { threadId: $id }) { thread { id } } }"
UNRESOLVE = "mutation($id: ID!) { unresolveReviewThread(input: { threadId: $id }) { thread { id } } }"

CURRENT = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) { state headRefOid baseRefName autoMergeRequest { enabledAt } }
  }
}
"""

COMMENTS = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      comments(first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { id body createdAt isMinimized author { __typename login } }
      }
    }
  }
}
"""
HIDE = """
mutation($id: ID!) {
  minimizeComment(input: { subjectId: $id, classifier: RESOLVED }) { minimizedComment { isMinimized } }
}
"""

LABELED = """
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      timelineItems(
        itemTypes: [LABELED_EVENT, UNLABELED_EVENT], first: 100, after: $endCursor
      ) {
        pageInfo { hasNextPage endCursor }
        nodes {
          __typename
          ... on LabeledEvent { createdAt label { name } actor { __typename login } }
          ... on UnlabeledEvent { createdAt label { name } actor { __typename login } }
        }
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
    url: str = ""
    """The page of the job, or of the report of another app."""


@dataclass(frozen=True)
class Status:
    """The status of the queue on the head of a pull request."""

    step: str
    since: datetime


@dataclass(frozen=True)
class Run:
    """The latest run of the extended checks for the target of a pull request, whose first attempt leaves them out."""

    number: int
    attempt: int
    ended: bool
    good: bool = False
    """Whether its last attempt has succeeded."""
    created: datetime = NEVER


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
    deleted: bool = False
    """Whether the repository with the branch is gone, so that nobody can push to it any more."""
    unreviewed: bool = False
    """Whether it needs no review: CodeRabbit does not review those of its author, or a maintainer has decided so."""
    renovate: bool = False
    """Whether it is a dependency update of Renovate."""
    forward: bool = False
    """Whether it is a forward merge."""
    remade: bool = False
    """Whether it is a forward merge that the workflow makes again whenever one of its branches moves."""
    draft: bool = False
    enabled: datetime | None = None
    """When auto-merge was enabled, or None when it is not."""
    changed: datetime = LONG_AGO
    """When its last commit was made that is no merge.

    The author can choose it, so it decides only on the order, and for Renovate on what a person has accepted. There, it
    can be earlier than the push only when somebody with write access has made the commit by hand.
    """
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
    run: Run | None = None
    moved: bool = False
    """Whether checks that depend on the target have run, but not for this pull request and its target."""
    held: bool = False
    """Whether workflows wait until a maintainer approves them."""
    objected: bool = False
    """Whether somebody with write access has requested changes."""
    asked: bool = False
    """Whether the conversations about this head of a fork are there."""
    confirmed: bool = False
    """Whether somebody with write access has resolved these conversations."""
    acceptable: bool = False
    """Whether the queue takes the changes of a fork at all."""

    @property
    def step(self) -> str:
        """The step that the head has reached, or an empty string when it has just entered the queue."""
        if self.status is None or (self.enabled and self.status.since < self.enabled) or self.status.step == AWAITING:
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
    APPROVE = auto()
    """Approve the workflows of a fork, for a commit that a maintainer has confirmed."""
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
    checks: tuple[tuple[str, str], ...] = ()
    """The names of the checks that the reason is about, and their pages, which a comment lists."""
    actions: tuple[str, ...] = ()
    """What a person can do about it, one of which is enough."""
    running: bool = False
    """Whether other checks still run, so that the list can grow."""
    final: bool = False
    """Whether the pull request cannot come back into the queue as it is."""
    missing: tuple[str, ...] = ()
    """What a maintainer still has to do, which a comment lists while the pull request keeps its place."""

    @override
    def __str__(self) -> str:
        """Return the reason in one line, for the log."""
        return f"{self.reason}: {', '.join(name for name, _ in self.checks)}" if self.checks else self.reason

    def comment(self, *last: str) -> str:
        """Return a comment with a caption, the reason and what to do, which ends with the last steps."""
        reason = f"{self.reason[0].upper()}{self.reason[1:]}"
        items = [f"* [{name}]({url})" if url else f"* {name}" for name, url in self.checks]
        reasons = [f"**{reason}:**", "", *items] if items else [f"**Reason:** {reason}."]
        if self.running:
            reasons += ["", UPDATED_NOTE]
        first = self.actions or ("Solve the problem above.",)
        # Several ways to solve it are nested under one step.
        solve = [f"1. {first[0]}"] if len(first) == 1 else ["1. Do one of these:", *(f"   * {way}" for way in first)]
        steps = [*solve, *(f"{number}. {step}" for number, step in enumerate(last, 2))]
        return "\n".join((f"> [!CAUTION]\n> **{LEFT_COMMENT}**", "", *reasons, "", "**What to do:**", "", *steps))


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

    def details(self, pr: PullRequest, now: datetime) -> PullRequest:
        """Return a pull request with its checks and review threads."""

    def changes_rust(self, pr: PullRequest) -> bool:
        """Tell whether a pull request that is up to date changes the minimum Rust version of its target."""

    def route(self, branch: str) -> list[str]:
        """Return the lines that the forward merges of a branch reach, in order."""

    def take(self, pr: PullRequest, step: Step) -> bool:
        """Take a step for a pull request, and return whether it is still in the queue."""

    def ask_about(self, pr: PullRequest) -> None:
        """Bring the conversations about the head of a fork and its sensitive files up to date."""

    def refresh(self, pr: PullRequest, now: datetime) -> None:
        """Bring the comment about a pull request that has left the queue up to date."""

    def hide_old(self, pr: PullRequest) -> None:
        """Hide the comments that say why a pull request had left the queue, now that it is back."""


def latest(runs: Iterable[dict[str, Any]]) -> dict[Key, Check]:
    """Return the latest attempt of each check.

    Skipped attempts are left out, because GitHub counts them as passed. A skipped review says why there is none, so it
    stays, unless the review has finished before or runs, or it was not asked for.
    """
    checks: dict[Key, Check] = {}
    skipped: Check | None = None
    for run in runs:
        key = (run["name"], run["app"]["id"])
        conclusion = (run["conclusion"] or "").upper()
        # A run that has not started yet is later than all that have.
        started = datetime.fromisoformat(run["started_at"]) if run["started_at"] else NEVER
        ended = datetime.fromisoformat(run["completed_at"]) if run.get("completed_at") else started
        check = Check(conclusion, started, run["output"]["title"] or "", ended, run.get("html_url") or "")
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


def labels_of(timeline: Iterable[dict[str, Any]], label: str) -> list[dict[str, Any]]:
    """Return the events of a timeline in which a label was added or removed."""
    return [event for event in timeline if (event.get("label") or {}).get("name") == label]


def workflow(run: dict[str, Any]) -> str:
    """Return the path of the workflow of a run."""
    return str(run["path"]).split("@")[0]


def is_from(run: dict[str, Any], pr: PullRequest) -> bool:
    """Tell whether a run is for the branch of a pull request."""
    return ((run["head_repository"] or {}).get("node_id"), run["head_branch"]) == (pr.repository, pr.branch)


def belongs(run: dict[str, Any], pr: PullRequest) -> bool:
    """Tell whether a run for the head of a pull request is one of its own.

    Anyone can open another pull request with the same commit, and a branch can have one to each of several targets. The
    checks run on the merge with the target, so the title of a run tells which of them it is for. While a run waits for
    an approval, GitHub does not tell its title yet, and for a fork never its pull request.
    """
    numbers = {found["number"] for found in run.get("pull_requests") or ()}
    if not is_from(run, pr) or (numbers and pr.number not in numbers):
        return False
    if run["conclusion"] == HELD:
        return True
    title = TITLE.fullmatch(run["display_title"])
    return title is not None and title.groups() == (str(pr.number), pr.target)


def own_runs(runs: Iterable[dict[str, Any]], pr: PullRequest) -> dict[str, dict[str, Any]]:
    """Return the latest run of each workflow for a pull request, from the runs for its head in order."""
    return {workflow(run): run for run in runs if belongs(run, pr)}


def extended_run(own: dict[str, dict[str, Any]]) -> Run | None:
    """Return the run of the extended checks among those of a pull request."""
    if (run := own.get(EXTENDED)) is None:
        return None
    ended, good = run["status"] == "completed", run["conclusion"] == "success"
    return Run(run["id"], run["run_attempt"], ended, good, datetime.fromisoformat(run["created_at"]))


def own_checks(
    checks: Iterable[dict[str, Any]], runs: Iterable[dict[str, Any]], pr: PullRequest
) -> list[dict[str, Any]]:
    """Return the checks of a commit that count for a pull request.

    GitHub shows them all on each pull request with the commit. One of GitHub Actions counts only when it comes from a
    run that is known to belong to this one, and of the extended checks only the latest run counts, as for GitHub. What
    other apps report is about the commit.
    """
    runs = list(runs)
    extended = own_runs(runs, pr).get(EXTENDED)
    own = {run["id"] for run in runs if belongs(run, pr) and (workflow(run) != EXTENDED or run == extended)}

    def counts(check: dict[str, Any]) -> bool:
        found = RUN_URL.search(check.get("html_url") or "")
        return check["app"]["id"] != ACTIONS or (found is not None and int(found[1]) in own)

    return [check for check in checks if counts(check)]


def objects(reviews: Iterable[dict[str, Any]]) -> bool:
    """Tell whether a person requests changes. A review of a bot does not count."""
    return any(
        review["state"] == "CHANGES_REQUESTED" and (review["author"] or {}).get("__typename") == "User"
        for review in reviews
    )


def is_own(entry: dict[str, Any], mark: str) -> bool:
    """Tell whether a review or a comment is from the app of the queue and has a mark."""
    author = entry["author"] or {}
    return (author.get("__typename"), author.get("login")) == ("Bot", APP) and mark in entry["body"]


def sensitive(changes: dict[str, str]) -> dict[str, list[str]]:
    """Return the changed files that are sensitive or not ordinary by their kind, from the raw lines of git.

    The case does not matter for the sensitive ones, as on most computers with macOS or Windows. Other names that such a
    computer takes for the same are never ordinary.
    """
    lower = {kind: [pattern.lower() for pattern in patterns] for kind, patterns in SENSITIVE.items()}
    found: dict[str, list[str]] = {kind: [] for kind in (*SENSITIVE, OTHER)}
    for path, change in sorted(changes.items()):
        before, after, *_ = change.split(" ")
        known = ORDINARY.fullmatch(path)
        ordinary = known and after in ORDINARY_MODES and not (known["settings"] and before == NEW)
        kind = next((kind for kind, patterns in lower.items() if matches(path.lower(), patterns)), None)
        if kind or not ordinary:
            found[kind or OTHER].append(path)
    return {kind: files for kind, files in found.items() if files}


def acceptable(paths: Iterable[str]) -> bool:
    """Tell whether the queue takes a pull request of a fork that changes these files. None means they are unknown."""
    folders = {path.split("/")[0].casefold() for path in paths}
    return bool(folders) and ".github" not in folders


def asked_in(conversations: Iterable[dict[str, Any]], pr: PullRequest) -> list[tuple[bool, dict[str, Any]]]:
    """Return the conversations that the queue has started, and whether they are about this head and target."""
    own, current = WARNING_MARK.partition("{}")[0], WARNING_MARK.format(pr.target)
    found = []
    for thread in conversations:
        for comment in thread["comments"]["nodes"]:
            review = comment["pullRequestReview"]
            if review and review["state"] != "PENDING" and is_own(review, own):
                same = (review["commit"] or {}).get("oid") == pr.head and current in review["body"]
                found.append((same, thread))
    return found


def listed(paths: list[str], files: str) -> str:
    """Return a list of files with links to their changes.

    The author chooses the names, so an unusual one must not get into a comment.
    """
    lines = []
    for path in paths[:LISTED_FILES]:
        name = f"`{path}`" if PLAIN_PATH.fullmatch(path) else "a file with an unusual name"
        lines.append(f"* [{name}]({files}#diff-{hashlib.sha256(path.encode(**UTF8)).hexdigest()})")
    more = len(paths) - LISTED_FILES
    return "\n".join([*lines, f"* and {more} more"] if more > 0 else lines)


def warnings(kinds: dict[str, list[str]], files: str) -> list[tuple[str, str]]:
    """Return the conversations about sensitive files: the file that each one is on, and its text."""
    if sum(map(len, kinds.values())) <= WARNINGS:
        text = "Check this change carefully, then resolve this conversation."
        return [(path, f"⚠️ **{kind}.** {text}") for kind, paths in kinds.items() for path in paths]
    text = "Check the changes of all these files carefully, then resolve this conversation."
    return [(paths[0], f"⚠️ **{kind}.** {text}\n\n{listed(paths, files)}") for kind, paths in kinds.items()]


def commit_question(pr: PullRequest, files: str) -> str:
    """Return the text of the conversation that confirms which commit was reviewed."""
    return (
        f"👀 **Is commit {pr.head[:8]} fine to merge?** Look at [exactly its changes]({files}/{pr.head}). "
        "Resolve this conversation only if you have reviewed them and agree. This also lets the checks run."
    )


def summary(kinds: dict[str, list[str]], pr: PullRequest, others: int, files: str) -> str:
    """Return the text of the review that has the conversations about a commit."""
    caption = (
        "> [!WARNING]\n> **This external pull request changes sensitive files**"
        if kinds
        else "> [!NOTE]\n> **Each commit of this external pull request needs a review**"
    )
    rule = "Only somebody with write access can resolve them: the queue opens them again otherwise."
    parts = [
        caption,
        f"Look at the changes before you approve anything. Commit: {pr.head}",
        *(f"**{kind}**\n{listed(paths, files)}" for kind, paths in kinds.items()),
        f"The conversations are in [Files changed]({files}). {rule}",
        f"Other changed files: {others}. Look at them as well.",
    ]
    return "\n\n".join([*parts, WARNING_MARK.format(pr.target)])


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


def links(pr: PullRequest, keys: Iterable[Key]) -> tuple[tuple[str, str], ...]:
    """Return the names of checks with their pages, in order."""
    return tuple(sorted((key[0], pr.checks[key].url if key in pr.checks else "") for key in keys))


def names(keys: Iterable[Key]) -> str:
    """Return the names of checks for a message."""
    return ", ".join(sorted(name for name, _ in keys))


def next_step(pr: PullRequest, repository: Repository, required: frozenset[Key], now: datetime) -> Step:
    """Decide on the next step for the pull request at the front of the queue."""
    if pr.step == LEFT:
        return Step(Kind.LEAVE, "only the log of an earlier run names the problem, because that run was interrupted")
    if pr.deleted:
        # GitHub does not tell which runs are its own, and it could not be updated either.
        return Step(Kind.LEAVE, "its fork was deleted", actions=(FOREIGN_ADVICE,), final=True)
    if pr.fork and not pr.acceptable:
        reason = "it comes from a fork and changes files under `.github/`, or its changes cannot be determined"
        return Step(Kind.LEAVE, reason, actions=(FOREIGN_ADVICE,), final=True)
    branch = branch_step(pr, repository)
    # A fork waits for a maintainer, whatever is missing.
    if pr.open_threads and not pr.fork and not (branch and branch.kind is Kind.PARK):
        return Step(Kind.LEAVE, "it has unresolved review threads", actions=("Resolve the review threads.",))
    # Once the branch is up to date, a version that the target has got meanwhile is no change any more.
    seen = not pr.enabled_by_bot and pr.enabled is not None and pr.enabled > pr.changed
    if not branch and pr.renovate and not seen and repository.changes_rust(pr):
        reason = "it changes the minimum Rust version, which a maintainer has to decide on"
        return Step(Kind.LEAVE, reason, actions=("Check whether the update is worth a newer Rust.",))
    return (
        branch
        or approval_step(pr, now)
        or target_step(pr, now)
        or failure_step(pr, required - {REVIEW}, now)
        or checks_step(pr, required - {REVIEW}, now)
        or review_step(pr, now)
        or accept_step(pr, required - {REVIEW}, now)
    )


def approval_step(pr: PullRequest, now: datetime) -> Step | None:
    """Return the step for a head that a maintainer has not approved, or None when nothing is missing."""
    if not pr.fork:
        # Such as those of some bots.
        advice = "Approve the workflows, in the box with the checks."
        return Step(Kind.LEAVE, "its workflows wait for an approval", actions=(advice,)) if pr.held else None
    if not pr.asked:
        return Step(Kind.PARK, "the conversations about this commit are missing, which the next run adds")
    if missing := unconfirmed(pr):
        return Step(Kind.PARK, "a maintainer has to look at this commit", missing=missing)
    if pr.held:
        return Step(Kind.APPROVE, "a maintainer has confirmed this commit")
    check = pr.checks.get(APPROVED)
    if check and check.conclusion == "CANCELLED" and now - check.ended > CANCELLED_LIMIT:
        return cancelled_step(pr, [APPROVED])
    return None if check and check.conclusion not in UNFINISHED else unstarted_step(pr, now)


def unstarted_step(pr: PullRequest, now: datetime) -> Step:
    """Return the step for a fork whose commit is confirmed, while the check that each push starts has no result."""
    if APPROVED not in pr.checks and not pr.step:
        # Nothing waits for an approval, but its status starts the clock.
        return Step(Kind.APPROVE, "a maintainer has confirmed this commit")
    if APPROVED not in pr.checks and pr.waited(now, STEP_LIMIT):
        # Such as when GitHub has given up the runs that waited, after 30 days.
        return Step(Kind.LEAVE, "its workflows have not started", actions=(NEW_RUN_ADVICE,))
    return Step(Kind.PARK, "its workflows still run, or have not started")


def unconfirmed(pr: PullRequest) -> tuple[str, ...]:
    """Return what a maintainer still has to do before anything of a fork may run."""
    steps = {
        "Look at the changes, and resolve the conversations of the queue. This starts the checks as well.": (
            not pr.confirmed
        ),
        "Resolve the other review threads.": pr.open_threads,
        "Settle the review that requests changes.": pr.objected,
    }
    return tuple(step for step, needed in steps.items() if needed)


def target_step(pr: PullRequest, now: datetime) -> Step | None:
    """Return the step for a pull request whose checks have run for another target, or None when they have not."""
    if not pr.moved:
        return None
    # GitHub can take a moment to list a new run, so its status starts the clock.
    if pr.step != CHECKING:
        return Step(Kind.START_CHECKS, "its run for this target is not there yet")
    if not pr.waited(now, START_LIMIT):
        return Step(Kind.PARK, "its run for this target is not there yet")
    reason = "its checks have not run for this pull request and target, only for the same branch"
    return Step(Kind.LEAVE, reason, actions=(NEW_RUN_ADVICE,))


def cancelled_step(pr: PullRequest, keys: Iterable[Key]) -> Step:
    """Return the step for a pull request with cancelled checks that nothing has replaced."""
    return Step(
        Kind.LEAVE,
        "these checks were cancelled and not started again",
        links(pr, keys),
        ("Rerun these checks.",),
    )


def any_started(checks: Iterable[Check], since: datetime) -> bool:
    """Tell whether any of the checks still runs or has started since then."""
    return any(not check.conclusion or check.started >= since for check in checks)


def failure_step(pr: PullRequest, required: frozenset[Key], now: datetime) -> Step | None:
    """Return the step for a pull request with a failed or cancelled check, or None when it has none."""
    known = {key: pr.checks[key] for key in required & pr.checks.keys()}
    failed = [key for key, check in known.items() if check.conclusion not in PASSED | UNFINISHED]
    if failed:
        actions = ["Push a fix.", "Rerun the failed jobs, if the failure has nothing to do with the change."]
        if failed == [APPROVED]:
            actions = ["Do what its log says, such as adding a line `Issue: none` to the description."]
        if GATE in failed:
            actions.append(
                f"If the slowdown is intended, add the label `{ACCEPTANCE_LABEL}`. It starts the gate again."
            )
        # A missing check was maybe never started, so nothing is known to come.
        running = any(not check.conclusion for check in known.values())
        return Step(Kind.LEAVE, "these checks failed", links(pr, failed), tuple(actions), running)
    if not pr.step or pr.status is None:
        return None
    cancelled = {key: check for key, check in known.items() if check.conclusion == "CANCELLED"}
    # A newer run may still replace a cancelled check while any other runs, and for a while after the last one.
    running = any(not check.conclusion for check in known.values())
    since = max([pr.status.since, *(check.ended for check in known.values())])
    if cancelled and not running and now - since > CANCELLED_LIMIT:
        return cancelled_step(pr, cancelled)
    return None


def is_line(branch: str) -> bool:
    """Tell whether a branch is a release line, or master."""
    return branch in {"master", "stable", "develop"} or branch.startswith("release/")


def branch_step(pr: PullRequest, repository: Repository) -> Step | None:
    """Return the step that brings the branch up to date, or None when it is."""
    try:
        reason = repository.outdated(pr)
    except ContentError as error:
        return Step(Kind.LEAVE, str(error), actions=(UPDATE_ADVICE,))
    if reason is None:
        return None
    if pr.remade:
        return Step(Kind.PARK, "the forward-merge workflow has to make it again")
    if pr.fork:
        return Step(Kind.LEAVE, f"{reason}, and the queue cannot update a branch of a fork", actions=(FORK_ADVICE,))
    if is_line(pr.branch):
        return Step(Kind.LEAVE, f"{reason}, and the queue must not change {pr.branch}, which is a release line")
    return Step(Kind.UPDATE, reason)


def unfinished(pr: PullRequest, required: frozenset[Key]) -> list[Key]:
    """Return the required checks that have no result, or none that passes."""
    return [key for key in required if key not in pr.checks or pr.checks[key].conclusion not in PASSED]


def checks_step(pr: PullRequest, required: frozenset[Key], now: datetime) -> Step | None:
    """Return the step that gets the required checks done, or None when all but the review have run and passed."""
    # When all have passed before auto-merge was enabled, none is left whose end starts the next run.
    if not (waiting := unfinished(pr, required)):
        return None
    if not pr.step or pr.status is None:
        return start_step(pr, required, now)
    # Later, the checks have passed on this head once. One that runs again, as some do for every label, does not stop
    # the review, and has to pass only before the merge. It has a time limit of its own.
    checking = pr.step == CHECKING
    again = [max(pr.checks[key].started, pr.checks[key].ended) for key in waiting if key in pr.checks]
    since = [pr.status.since] if checking else [time for time in again if time != NEVER]
    if any(now - time > STEP_LIMIT for time in since):
        return Step(
            Kind.LEAVE,
            "these checks did not finish in time",
            links(pr, waiting),
            ("Find out why they hang, then rerun them.",),
        )
    # The first attempt can still have run when the queue looked before, so that it could not start the next one.
    if pr.run and pr.run.attempt == 1 and needs_attempt(pr, required):
        return start_step(pr, required, now)
    if not checking:
        return None
    known = [pr.checks[key] for key in required & pr.checks.keys()]
    idle = pr.waited(now, START_LIMIT) and not any_started(known, pr.status.since)
    reason = "these checks do not start, maybe because they need an approval:" if idle else "waiting for"
    return Step(Kind.PARK if idle else Kind.WAIT, f"{reason} {names(waiting)}")


def needs_attempt(pr: PullRequest, required: frozenset[Key]) -> bool:
    """Tell whether another attempt of the run of the extended checks can bring what is missing.

    GitHub refuses one while the last attempt runs. What other apps report comes by itself, and a cancelled check of a
    run that has succeeded is from elsewhere, apart from the gate, whose result a label can take back.
    """
    if pr.run is None or not pr.run.ended:
        return False
    missing = any(key not in pr.checks for key in required if key[1] == ACTIONS)
    cancelled = {key for key in required & pr.checks.keys() if pr.checks[key].conclusion == "CANCELLED"}
    return missing or GATE in cancelled or (bool(cancelled) and not pr.run.good)


def start_step(pr: PullRequest, required: frozenset[Key], now: datetime) -> Step:
    """Return the step that starts the checks, if GitHub still allows it."""
    if pr.run and now - pr.run.created > RUN_LIMIT and needs_attempt(pr, required):
        return Step(Kind.LEAVE, "its last run is too old to start the checks", actions=(NEW_RUN_ADVICE,))
    return Step(Kind.START_CHECKS, "it is up to date")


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
        return Step(Kind.LEAVE, f"CodeRabbit did not review it: {why}", actions=(f"{SKIP_ADVICE}.",))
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
        return start_step(pr, required, now)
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
            else f"#{other.number} into {other.target} has the same commits, and the queue cannot take both"
        )
        return Step(
            Kind.DROP, reason, actions=("Close one of them.", "Give one of them a branch with commits of its own.")
        )
    return None


def commit_date(text: str) -> datetime:
    """Read the date of a commit. Its author chooses it, so it can be one that Python does not know."""
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return NEVER


def parse(node: dict[str, Any]) -> PullRequest:
    """Read a pull request from the response of GitHub."""
    # A pull request whose commits have reached the target by another way has none left.
    commits = node["commits"]["nodes"]
    status = commits and (commits[-1]["commit"]["status"] or {}).get("context")
    step = noted_step(status["description"], node["number"], node["baseRefName"]) if status else None
    # The merges that bring the branch up to date, by the queue or by a person, do not cost a pull request its place.
    changes = [entry["commit"] for entry in commits if entry["commit"]["parents"]["totalCount"] == 1]
    request, author = node["autoMergeRequest"], node["author"] or {}
    enabler = (request and request["enabledBy"]) or {}
    return PullRequest(
        number=node["number"],
        target=node["baseRefName"],
        branch=node["headRefName"],
        head=node["headRefOid"],
        repository=(node["headRepository"] or {}).get("id", f"deleted, of #{node['number']}"),
        fork=node["isCrossRepository"],
        deleted=node["headRepository"] is None,
        unreviewed=author.get("__typename") == "Bot" and author["login"] in UNREVIEWED,
        renovate=author.get("__typename") == "Bot" and author["login"] == "renovate",
        draft=node["isDraft"],
        enabled=datetime.fromisoformat(request["enabledAt"]) if request else None,
        changed=commit_date(changes[-1]["committedDate"]) if changes else LONG_AGO,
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


def matches(path: str, patterns: Iterable[str]) -> bool:
    """Tell whether a path matches any of the patterns, where '*' also matches across directories."""
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def affects_program(paths: Iterable[str]) -> bool:
    """Tell whether any of the files can change the program."""
    return any(path == GOLDEN or (matches(path, PROGRAM) and not matches(path, TESTS)) for path in paths)


def workspace_version(manifest: str) -> str:
    """Return the version of the workspace from its manifest."""
    try:
        return route.workspace_version(manifest)
    except (ValueError, RecursionError, KeyError, TypeError) as error:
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


def chosen_version(own: str, line: str, target: str) -> str:
    """Return the version for a pull request that brings a higher one than that of its target."""
    following = next_version(line)
    major, minor, *_ = version_order(line)
    # Only a person can tell that a change needs a new minor or major version, and only develop takes such changes.
    larger = [f"{major}.{int(minor) + 1}.0-alpha.1", f"{int(major) + 1}.0.0-alpha.1"] if target == "develop" else []
    if own in larger:
        return own
    *release, alpha = version_order(own)
    if alpha != math.inf and release == list(version_order(following)[:-1]):
        return following
    msg = (
        f"its version is no next step from that of its target branch, which can be {' or '.join([following, *larger])}"
    )
    raise ContentError(msg)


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


def only_versioned(base: str, head: str) -> set[str]:
    """Return the files with the version of the workspace that have the next one since a commit, and no other change."""
    try:
        version = next_version(workspace_version(content(base, "Cargo.toml")))
        expected = with_version(f"{base}^{{tree}}", version)
    except ContentError:
        return set()
    return {"Cargo.toml", "Cargo.lock"} - changed_files(expected, f"{head}^{{tree}}").keys()


def remote_head(ref: str) -> str:
    """Return the commit of a branch on GitHub, or an empty string when it does not exist."""
    return checked_git("ls-remote", "origin", ref).split("\t")[0]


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


def lookup(path: str) -> dict[str, Any] | None:
    """Return an object from the REST API, or None when there is no such one."""
    msg = f"`gh api {path}` failed"
    proc = subprocess.run(["gh", "api", path], check=False, stdout=subprocess.PIPE, **UTF8)
    try:
        # An error has a JSON document of its own, with the status of the response.
        found: dict[str, Any] = json.loads(proc.stdout)
    except json.JSONDecodeError as error:
        raise QueueError(msg) from error
    if proc.returncode == 0:
        return found
    if found.get("status") == "404":
        return None
    raise QueueError(msg)


@functools.cache
def app_id(slug: str) -> int | None:
    """Return the id of a public app, or None for another one."""
    found = lookup(f"apps/{slug}")
    return int(found["id"]) if found else None


def gh(*args: str, env: dict[str, str] | None = None) -> str:
    """Return the output of the GitHub CLI."""
    try:
        return output("gh", *args, env=env)
    except SystemExit as error:
        msg = f"`gh {' '.join(args[:3])}` failed"
        raise QueueError(msg) from error


def lander() -> dict[str, str]:
    """Return the environment for what only the app that lands the pull requests may do.

    GitHub lets an app resolve a conversation, or open it again, only when it may write to the repository.
    """
    return os.environ | {"GH_TOKEN": os.environ["AUTOMERGE_TOKEN"]}


class GitHub:
    """The pull requests of a repository on GitHub, and the steps that change them."""

    def __init__(self, repo: str, pairs: list[dict[str, str]]) -> None:
        """Work on the pull requests of a repository, in a clone of it, with its pairs of forward merges."""
        self.repo = repo
        self.pairs = pairs
        # What does not have to be read twice in a run.
        self.writers: dict[str, bool] = {}
        self.rules: dict[str, frozenset[Key]] = {}
        self.fetched: set[tuple[str, str]] = set()

    def read(self, path: str) -> Any:  # noqa: ANN401 - each path has its own response
        """Read from the REST API of the repository."""
        return json.loads(gh("api", f"repos/{self.repo}/{path}"))

    def pages(self, path: str) -> list[Any]:
        """Return each page of a list from the REST API of the repository."""
        return list(json.loads(gh("api", "--paginate", "--slurp", f"repos/{self.repo}/{path}")))

    def write(self, path: str, *args: str, env: dict[str, str] | None = None) -> None:
        """Write to the REST API of the repository."""
        gh("api", "--silent", f"repos/{self.repo}/{path}", *args, env=env)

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

    def check_runs(self, head: str) -> list[dict[str, Any]]:
        """Return all check runs of a commit."""
        return [run for page in self.pages(f"commits/{head}/check-runs?per_page=100") for run in page["check_runs"]]

    def comments(self, pr: PullRequest, since: datetime | None = None) -> list[dict[str, Any]]:
        """Return the comments that the app of the queue has written on a pull request, optionally only since a time.

        Those of other apps do not count, because they can quote the author.
        """
        after = since.strftime("&since=%Y-%m-%dT%H:%M:%SZ") if since else ""
        pages = self.pages(f"issues/{pr.number}/comments?per_page=100{after}")
        found = (comment for page in pages for comment in page)
        own = [comment for comment in found if (comment["user"] or {}).get("login") == f"{APP}[bot]"]
        # GitHub goes by the last update, and hiding an old comment is one.
        return [comment for comment in own if not since or datetime.fromisoformat(comment["created_at"]) >= since]

    def timeline(self, pr: PullRequest) -> list[dict[str, Any]]:
        """Return when labels were added to a pull request or removed."""
        pages = self.query(LABELED, "-F", f"number={pr.number}")
        return [event for page in pages for event in page["pullRequest"]["timelineItems"]["nodes"]]

    def checked(self, pr: PullRequest, now: datetime) -> tuple[PullRequest, list[dict[str, Any]]]:
        """Return a pull request with its checks, and its timeline, which is empty when nothing depends on it."""
        statuses = self.statuses(pr)
        runs = self.runs(pr)
        own = own_runs(runs, pr)
        checks = latest([*own_checks(self.check_runs(pr.head), runs, pr), *self.checks_from(statuses)])
        needed = GATE in checks or SKIP_LABEL in pr.labels
        timeline = self.timeline(pr) if needed else []
        times = [datetime.fromisoformat(event["createdAt"]) for event in labels_of(timeline, ACCEPTANCE_LABEL)]
        if GATE in checks and times and checks[GATE].started < max(times):
            # The gate runs again because of its label. Until then, it counts as one that runs since the change. If it
            # does not start, it counts as cancelled, so that the queue starts it or does not wait long. For a fork, the
            # label cannot start it, because the token of its workflows can only read.
            due = not pr.fork and now - max(times) <= START_LIMIT
            conclusion = "" if due or not checks[GATE].conclusion else "CANCELLED"
            checks[GATE] = replace(checks[GATE], conclusion=conclusion, started=max(times), ended=max(times))
        pr = replace(
            pr,
            run=extended_run(own),
            moved=any(workflow(run) in {EXTENDED, POLICY} - own.keys() and is_from(run, pr) for run in runs),
            held=any(run["conclusion"] == HELD for run in own.values()),
        )
        return replace(with_history(pr, statuses), checks=checks), timeline

    def details(self, pr: PullRequest, now: datetime) -> PullRequest:
        """Return a pull request with its checks and review threads."""
        pr, timeline = self.checked(pr, now)
        found = self.reviews(pr)
        threads = found["reviewThreads"]["nodes"]
        pr = replace(
            pr,
            open_threads=any(not thread["isResolved"] for thread in threads),
            unreviewed=pr.unreviewed or (SKIP_LABEL in pr.labels and self.skipped(timeline)),
        )
        return replace(self.judged(pr, found), acceptable=acceptable(self.changes(pr))) if pr.fork else pr

    def still_confirmed(self, pr: PullRequest) -> bool:
        """Tell whether a maintainer has not taken back the confirmation of a fork since the queue has looked."""
        if not pr.fork:
            return True
        now = self.judged(pr, self.reviews(pr))
        if now.asked and not unconfirmed(now):
            return True
        print(f"#{pr.number}: its commit is not confirmed any more, so the next run looks at it again")
        return False

    def judged(self, pr: PullRequest, found: dict[str, Any]) -> PullRequest:
        """Return a pull request of a fork with what maintainers have decided about it."""
        threads = found["reviewThreads"]["nodes"]
        current = [thread for same, thread in asked_in(threads, pr) if same]
        return replace(
            pr,
            open_threads=any(not thread["isResolved"] for thread in threads if thread not in current),
            # GitHub gives the last opinion of each person who may write to the repository.
            objected=objects(found["latestOpinionatedReviews"]["nodes"]),
            asked=bool(current),
            confirmed=bool(current) and all(self.settled(thread) for thread in current),
        )

    def reviews(self, pr: PullRequest) -> dict[str, Any]:
        """Return the reviews of a pull request, with all its conversations."""
        pages = [page["pullRequest"] for page in self.query(REVIEWS, "-F", f"number={pr.number}")]
        threads = [thread for page in pages for thread in page["reviewThreads"]["nodes"]]
        return {**pages[0], "reviewThreads": {"nodes": threads}}

    def settled(self, thread: dict[str, Any]) -> bool:
        """Tell whether somebody with write access has resolved a conversation. The author can do so as well."""
        login = (thread["resolvedBy"] or {}).get("login")
        return bool(thread["isResolved"] and login and self.may_write(login))

    def may_write(self, login: str) -> bool:
        """Tell whether a person may write to the repository. An app is no such person."""
        if login not in self.writers:
            found = lookup(f"repos/{self.repo}/collaborators/{quote(login)}/permission")
            self.writers[login] = found is not None and found["permission"] in {"admin", "write"}
        return self.writers[login]

    def base(self, pr: PullRequest) -> str:
        """Return the commit that a pull request starts from, or an empty string without a common history."""
        return checked_git("merge-base", self.fetch(pr), pr.head, statuses=(0, 1)).strip()

    def changes(self, pr: PullRequest) -> dict[str, str]:
        """Return the files that a pull request changes."""
        base = self.base(pr)
        # Without a common history, GitHub shows no changes and refuses to merge them.
        return changed_files(base, pr.head) if base else {}

    def ask_about(self, pr: PullRequest) -> None:
        """Bring the conversations about the head of a fork and its sensitive files up to date."""
        if not pr.queued:
            # GitHub disables auto-merge when the author pushes, and then nothing goes on by itself.
            self.remind(pr, ())
        paths = self.changes(pr)
        if not paths:
            return
        # Nearly each change of the program comes with the next version, which needs no special look.
        versioned = only_versioned(self.base(pr), pr.head)
        kinds = sensitive({path: change for path, change in paths.items() if path not in versioned})
        if not kinds:
            self.remove_labels(pr, SENSITIVE_LABEL)
        elif SENSITIVE_LABEL not in pr.labels:
            self.add_label(pr, SENSITIVE_LABEL)
        found = self.reviews(pr)
        asked = asked_in(found["reviewThreads"]["nodes"], pr)
        if not any(same for same, _ in asked):
            self.start_conversations(pr, kinds, paths, found)
        for same, thread in asked:
            if not same and not thread["isResolved"]:
                self.mutate(RESOLVE, env=lander(), id=thread["id"])
            elif same and thread["isResolved"] and not self.settled(thread):
                self.reopen(thread)

    def reopen(self, thread: dict[str, Any]) -> None:
        """Open a conversation again that somebody without write access has resolved, and say why the first time."""
        # The reply comes first, because a later run does not look at an open one again.
        if not any(is_own(reply, REOPENED) for reply in thread["replies"]["nodes"]):
            self.mutate(REPLY, id=thread["id"], body=REOPENED)
        self.mutate(UNRESOLVE, env=lander(), id=thread["id"])

    def start_conversations(
        self, pr: PullRequest, kinds: dict[str, list[str]], paths: Iterable[str], found: dict[str, Any]
    ) -> None:
        """Ask about the head of a fork and its sensitive files, all at once, so that no conversation is missing."""
        # A run that was interrupted can have left a review that nobody else sees, and there can be only one.
        for review in found["reviews"]["nodes"]:
            self.mutate(DELETE_WARNING, id=review["id"])
        files = f"https://github.com/{self.repo}/pull/{pr.number}/files"
        # GitHub does not take each name, so the first question goes on a file with a plain one, if possible.
        ordered = sorted(paths, key=lambda path: (PLAIN_PATH.fullmatch(path) is None, path))
        body = summary(kinds, pr, len(ordered) - sum(map(len, kinds.values())), files)
        started = self.mutate(START_WARNING, pr=found["id"], head=pr.head, body=body)
        review_id = started["addPullRequestReview"]["pullRequestReview"]["id"]
        accepted: list[str] = []
        refused: list[str] = []
        for path, text in [(ordered[0], commit_question(pr, files)), *warnings(kinds, files)]:
            if self.add_warning(review_id, path, text):
                accepted.append(path)
            else:
                refused.append(text)
        # The author chooses the names, and one that GitHub does not take must not keep the other conversations away.
        if accepted and all(self.add_warning(review_id, accepted[0], f"{text}\n\n{REFUSED}") for text in refused):
            self.mutate(SUBMIT_WARNING, id=review_id)
        else:
            print(f"#{pr.number}: GitHub accepts no conversation on its files, so the queue cannot take it")

    def add_warning(self, review_id: str, path: str, text: str) -> bool:
        """Add a conversation on a file, and tell whether GitHub has done so, because it reports no error."""
        added = self.mutate(ADD_WARNING, id=review_id, path=path, body=text)
        return added["addPullRequestReviewThread"]["thread"] is not None

    @staticmethod
    def mutate(query: str, *, env: dict[str, str] | None = None, **variables: str) -> dict[str, Any]:
        """Change something through the GraphQL API, and return the result."""
        args = (part for name, value in variables.items() for part in ("-f", f"{name}={value}"))
        result: dict[str, Any] = json.loads(gh("api", "graphql", *args, "-f", f"query={query}", env=env))
        return dict(result["data"])

    def skipped(self, events: Iterable[dict[str, Any]]) -> bool:
        """Tell whether the last one to add the label that skips the review may write to the repository."""
        found = [event for event in labels_of(events, SKIP_LABEL) if event["__typename"] == "LabeledEvent"]
        # Also roles without write access can add a label. The app itself must never decide this.
        if not found or (found[-1]["actor"] or {}).get("__typename") != "User":
            return False
        return self.may_write(found[-1]["actor"]["login"])

    def required(self, branch: str) -> frozenset[Key]:
        """Return the checks that the rulesets of a branch require, without the status of the queue."""
        if branch in self.rules:
            return self.rules[branch]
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
        self.rules[branch] = frozenset((check["context"], check["integration_id"]) for check in checks)
        return self.rules[branch]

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
                "html_url": status.get("target_url"),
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
            reason = reason or "it needs the next version of its target branch"
        if reason and pr.forward:
            self.source(pr, target)
        return reason

    def changes_rust(self, pr: PullRequest) -> bool:
        """Tell whether a pull request that is up to date changes the minimum Rust version of its target."""
        before, after = (RUST_VERSION.findall(content(ref, "Cargo.toml")) for ref in (self.fetch(pr), pr.head))
        return bool(before != after)

    def fetch(self, pr: PullRequest, *, again: bool = False) -> str:
        """Fetch the head and the target of a pull request with their history, and return the ref of the target.

        A run fetches them once, unless it needs the newest target.
        """
        target = f"refs/remotes/origin/{pr.target}"
        if again or (pr.target, pr.head) not in self.fetched:
            # The largest depth fetches the whole history, also into a shallow clone.
            heads = (f"+refs/heads/{pr.target}:{target}", pr.head)
            checked_git("fetch", "--quiet", "--no-tags", "--depth=2147483647", "origin", *heads)
            self.fetched.add((pr.target, pr.head))
        return target

    def update(self, pr: PullRequest) -> None:
        """Bring the branch of a pull request up to date and give it a version, without touching the work tree."""
        commit = self.updated(pr, self.fetch(pr, again=True))
        if not self.unchanged(pr):
            return
        # The label comes back once the checks of the updated branch have passed, so that it starts a review.
        self.remove_labels(pr, REVIEW_LABEL)
        ref = f"refs/heads/{pr.branch}"
        try:
            checked_git("push", "--quiet", f"--force-with-lease={ref}:{pr.head}", "origin", f"{commit}:{ref}")
        except GitError:
            if remote_head(ref) == pr.head:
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
            return with_version(tree, chosen_version(own, line, pr.target))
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
        if self.unchanged(pr) and self.still_confirmed(pr):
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
        """Start the checks, unless all have a result or run already."""
        if not self.unchanged(pr) or not self.still_confirmed(pr):
            return
        # Another attempt needs no approval, so the queue must never start one for a commit that nobody has approved.
        # `approval_step` makes sure of it, and this looks once more right before.
        runs = own_runs(self.runs(pr), pr)
        if any(run["conclusion"] == HELD for run in runs.values()):
            print(f"#{pr.number}: a maintainer has to approve its workflows first")
            return
        # The status comes first, because the time limits count from it, also when GitHub refuses the attempt. While it
        # stays the same, it is not set again, so that they end.
        if pr.step != CHECKING:
            self.set_status(pr, "pending", CHECKING)
        run = extended_run(runs)
        if run and needs_attempt(replace(pr, run=run), self.required(pr.target) - {REVIEW}):
            self.write(f"actions/runs/{run.number}/rerun", "--method", "POST", env=lander())

    def approve(self, pr: PullRequest) -> None:
        """Approve the workflows that wait for the branch and the head of a fork, and for no other commit.

        If the branch has another pull request with this commit, its workflows can be among them.
        """
        if not self.unchanged(pr) or not self.still_confirmed(pr):
            return
        for run in own_runs(self.runs(pr), pr).values():
            # The runs are those of the head, which this makes sure of once more.
            if run["conclusion"] == HELD and run["head_sha"] == pr.head:
                self.write(f"actions/runs/{run['id']}/approve", "--method", "POST", env=lander())
        # GitHub holds back runs at any time, such as after a label, and then the pull request keeps its step.
        if not pr.step:
            self.set_status(pr, "pending", CHECKING)

    def runs(self, pr: PullRequest) -> list[dict[str, Any]]:
        """Return the runs of all pull requests with the head of this one, the latest last."""
        pages = self.pages(f"actions/runs?head_sha={pr.head}&event=pull_request&per_page=100")
        return sorted((run for page in pages for run in page["workflow_runs"]), key=lambda run: int(run["run_number"]))

    def remind(self, pr: PullRequest, missing: tuple[str, ...]) -> None:
        """Tell in one comment what a maintainer still has to do, and remove it when nothing is left."""
        found = self.marked(pr, WAITING_MARK)
        if not missing:
            for comment in found:
                self.write(f"issues/comments/{comment['id']}", "--method", "DELETE")
            return
        steps = "\n".join(f"* {step}" for step in missing)
        text = (
            f"> [!NOTE]\n> **This pull request is in the merge queue and waits for a maintainer**\n\n"
            f"**Still to do for commit {pr.head[:8]}:**\n\n{steps}\n\n"
            f"@{self.person(pr)} It goes on by itself afterwards, as long as auto-merge stays enabled. GitHub "
            f"disables it when the author pushes a commit.\n\n{WAITING_MARK}"
        )
        awaiting = pr.status is not None and pr.status.step == AWAITING
        if (awaiting and found and found[-1]["body"] == text) or not self.unchanged(pr):
            return
        # The status comes first, so that nothing merges when the comment fails. The next run adds it.
        if not awaiting:
            self.set_status(pr, "pending", AWAITING)
        if found:
            self.replace_comment(found[-1], text)
        else:
            self.write(f"issues/{pr.number}/comments", "-f", f"body={text}")

    def marked(self, pr: PullRequest, mark: str, since: datetime | None = None) -> list[dict[str, Any]]:
        """Return the comments of the queue that have a mark."""
        return [comment for comment in self.comments(pr, since) if mark in comment["body"]]

    def replace_comment(self, comment: dict[str, Any], text: str) -> None:
        """Give a comment another text."""
        if comment["body"] != text:
            self.write(f"issues/comments/{comment['id']}", "--method", "PATCH", "-f", f"body={text}")

    def person(self, pr: PullRequest) -> str:
        """Return who has to know about a pull request: the one who enabled auto-merge, or the owner."""
        return self.repo.split("/")[0] if pr.enabled_by_bot or not pr.enabled_by else pr.enabled_by

    def refresh(self, pr: PullRequest, now: datetime) -> None:
        """Bring the list of failed checks up to date in the comment about a pull request that has left the queue."""
        since = pr.status.since if pr.status else None
        found = self.marked(pr, LEFT_COMMENT, since)
        if not found or UPDATED_NOTE not in found[-1]["body"]:
            return
        checked, _ = self.checked(pr, now)
        step = failure_step(checked, self.required(pr.target) - {REVIEW}, now)
        # A check that has passed in the meantime was started again, which the comment does not tell about.
        if step and step.checks:
            self.replace_comment(found[-1], step.comment(BACK))

    def hide_old(self, pr: PullRequest) -> None:
        """Hide the comments that say why a pull request had left the queue, now that it is back."""
        pages = self.query(COMMENTS, "-F", f"number={pr.number}")
        for comment in (comment for page in pages for comment in page["pullRequest"]["comments"]["nodes"]):
            # A newer one is about a pull request that could not be taken out completely, which the next run does.
            old = pr.enabled is not None and datetime.fromisoformat(comment["createdAt"]) < pr.enabled
            if old and not comment["isMinimized"] and is_own(comment, LEFT_COMMENT):
                self.mutate(HIDE, id=comment["id"])

    def start_review(self, pr: PullRequest) -> None:
        """Start the review, unless it already runs."""
        review = pr.checks.get(REVIEW)
        running = review is not None and not review.conclusion
        # Only adding the label starts it. CodeRabbit can report the removal of an old one as a skipped review, which
        # must not look like an answer to the request, so the next run adds it again.
        if REVIEW_LABEL in pr.labels and not running:
            # A status from before the pull request entered the queue must not let it merge until then.
            if not pr.step:
                self.set_status(pr, "pending", CHECKING)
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
        if not any((mark or text) in comment["body"] for comment in self.comments(pr, since or pr.enabled)):
            self.write(f"issues/{pr.number}/comments", "-f", f"body={text}")

    def leave(self, pr: PullRequest, step: Step) -> bool:
        """Take a pull request out of the queue and say why, unless somebody has just changed or merged it.

        The status goes first, so that no comment tells of it when the pull request goes on after all. Auto-merge goes
        last. While it is enabled, the next run finishes what this one could not. Return whether the pull request is
        still in the queue.
        """
        if not self.unchanged(pr):
            return True
        text = step.comment() if step.final else step.comment(BACK)
        if pr.step == LEFT and pr.status:
            # The run that has set the status knew the reason, so its comment stays the only one.
            self.comment(pr, text, LEFT_COMMENT, pr.status.since)
        else:
            self.set_status(pr, "failure", LEFT)
            self.comment(pr, text)
        return self.take_out(pr)

    def drop(self, pr: PullRequest, step: Step) -> bool:
        """Take a pull request out as `leave` does, but keep the status, which another one shares."""
        if not self.unchanged(pr):
            return True
        self.comment(pr, step.comment())
        return self.take_out(pr)

    def take_out(self, pr: PullRequest) -> bool:
        """Remove what keeps a pull request in the queue, and return that it is no longer there."""
        self.remove_labels(pr, REVIEW_LABEL)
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
        text = (
            f"@{self.person(pr)} The merge queue is still waiting for the review of this pull request: {reason}.\n\n"
            f"The pull request keeps its place. {SKIP_ADVICE}.\n\n{DELAYED_MARK}"
        )
        self.comment(pr, text, DELAYED_MARK)
        self.set_status(pr, "pending", DELAYED)

    def disable_auto_merge(self, pr: PullRequest) -> None:
        """Disable auto-merge, as the app that may do so."""
        gh("pr", "merge", str(pr.number), "--repo", self.repo, "--disable-auto", env=lander())

    def take(self, pr: PullRequest, step: Step) -> bool:
        """Take a step for a pull request, and return whether it is still in the queue."""
        if pr.fork:
            self.remind(pr, step.missing)
        # Those that never take it out.
        actions = {
            Kind.APPROVE: self.approve,
            Kind.START_CHECKS: self.start_checks,
            Kind.START_REVIEW: self.start_review,
            Kind.ACCEPT: self.accept,
        }
        if action := actions.get(step.kind):
            action(pr)
            return True
        match step.kind:
            case Kind.UPDATE:
                try:
                    self.update(pr)
                except ContentError as error:
                    return self.leave(pr, Step(Kind.LEAVE, str(error), actions=(UPDATE_ADVICE,)))
            case Kind.LEAVE:
                return self.leave(pr, step)
            case Kind.DROP:
                return self.drop(pr, step)
            case Kind.NOTIFY:
                self.notify(pr, step.reason)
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
        ready.sort(key=lambda pr: (not pr.forward, max(pr.enabled or now, pr.changed), pr.number))
        result &= advance_queue(repository, ready, required, dry_run=dry_run, now=now)
    # The next run looks at those that have left in this one.
    return result if dry_run else result & tidy(repository, prs, now)


def tidy(repository: Repository, prs: list[PullRequest], now: datetime) -> Result:
    """Bring the comments about those that have left or are back up to date, and ask about forks.

    An error holds up nothing else. A comment needs another run then, because maybe no check is left to start one.
    """
    left = [pr for pr in prs if pr.step == LEFT and not pr.queued and not pr.waited(now, STEP_LIMIT)]
    tasks = [(f"#{pr.number}", functools.partial(repository.refresh, pr, now), FAILED) for pr in left]
    back = [pr for pr in prs if pr.queued]
    hiding = [(f"#{pr.number}", functools.partial(repository.hide_old, pr), FAILED) for pr in back]
    # The forks come after the queues, so that many of them do not hold these up. A failure is no reason for another run
    # soon, because it can come from the content of a fork.
    forks = [pr for pr in prs if pr.fork]
    asking = [(f"#{pr.number}", functools.partial(repository.ask_about, pr), Result(fine=False)) for pr in forks]
    return perform([*tasks, *hiding, *asking])


def perform(tasks: Iterable[tuple[str, Callable[[], None], Result]]) -> Result:
    """Do some tasks, each with its name and the result of a failure, which does not hold up the others."""
    result = Result()
    for name, task, failed in tasks:
        try:
            task()
        except (GitError, QueueError) as error:
            warn(f"❌ {name}: {error}")
            result &= failed
    return result


def attempt(repository: Repository, pr: PullRequest, step: Step, *, dry_run: bool) -> Result:
    """Take a step, unless in a dry run."""
    print(f"#{pr.number} into {pr.target}: {step.kind.name.lower().replace('_', ' ')}, {step}")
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
            pr = repository.details(candidate, now)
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
