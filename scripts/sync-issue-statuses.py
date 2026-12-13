#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Keeps the issue statuses of open issues in line with the label of resolved issues and with open pull requests.

- In review: the issue has the label, or a pull request that is ready for review closes it.
- In progress: only draft pull requests close it.
- Todo: none of the above applies, and the label has just been removed from it, or a pull request has just stopped
  closing it, by being closed without merging or by an edit of its description. Only an issue that is In review or In
  progress is moved back. An open issue with a status of closed issues, such as Done after it is reopened, is moved
  back as well.

The first two rules replace any status. Otherwise the status is left alone, so an issue keeps In review after its pull
request is merged into a feature branch.

A pull request closes an issue when its description or one of its commit messages has a closing keyword for it, or
when the issue is linked to it by hand. Issues are never set to Done, because that would close them before the
release; GitHub sets Done when the release closes them.

Usage: sync-issue-statuses.py <owner/repo>

Environment:
  LABEL          label of resolved issues (default: resolved)
  UNLABELED      numbers of the issues the label has just been removed from, separated by whitespace
  CLOSED_PR      number of a pull request that has just been closed
  EDITED_PR      number of a pull request whose description has just been edited
  PREVIOUS_BODY  description of EDITED_PR before the edit
  BODY           description of EDITED_PR after the edit
  RECONCILE_PRS  recover PR closures and description edits from GitHub when set to 1 in Actions
  ACTOR          login of the account that the token acts as, which an issue reopened by setting its status is closed
                 again for; such an issue is left open when this is not set
  DRY_RUN        print the changes instead of making them when set to 1

Issue statuses are in public preview and may change, so a failure here should not block the labeling.
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta
from typing import NotRequired, TypedDict, cast

from lib.cmd import line_buffered, output, try_output, warn
from lib.issues.edits import Edits, by_number
from lib.issues.keywords import closing_pattern, collect_closed
from lib.jsonl import records

# The fields of a pull request that tell which issues it closes. A pull request with more commits or linked issues than
# these limits has the rest ignored, the oldest commits first.
PR_FIELDS = """isDraft state body
    closingIssuesReferences(first: 50) { nodes { number repository { nameWithOwner } } }
    commits(last: 100) { nodes { commit { message } } }"""
STATUSES_QUERY = """
query($owner: String!, $name: String!) {
    repository(owner: $owner, name: $name) { planningStatuses(first: 100) { nodes { id name category { state } } } }
}"""
ISSUES_QUERY = """
query($owner: String!, $name: String!, $endCursor: String) {
    repository(owner: $owner, name: $name) {
        issues(states: OPEN, first: 100, after: $endCursor) {
            nodes { number id status { name } labels(first: 100) { nodes { name } } }
            pageInfo { hasNextPage endCursor }
        }
    }
}"""
PRS_QUERY = f"""
query($owner: String!, $name: String!, $endCursor: String) {{
    repository(owner: $owner, name: $name) {{
        pullRequests(states: OPEN, first: 20, after: $endCursor) {{
            nodes {{ {PR_FIELDS} }}
            pageInfo {{ hasNextPage endCursor }}
        }}
    }}
}}"""
PR_QUERY = f"""
query($owner: String!, $name: String!, $number: Int!) {{
    repository(owner: $owner, name: $name) {{ pullRequest(number: $number) {{ {PR_FIELDS} }} }}
}}"""
PR_ACTIVITY_QUERY = f"""
query($owner: String!, $name: String!, $number: Int!, $endCursor: String) {{
    repository(owner: $owner, name: $name) {{
        pullRequest(number: $number) {{
            {PR_FIELDS}
            closedAt
            userContentEdits(first: 100, after: $endCursor) {{
                nodes {{ diff editedAt deletedAt }}
                pageInfo {{ hasNextPage endCursor }}
            }}
        }}
    }}
}}"""
# The state of an issue, with the number of times it has been closed or reopened, and the last two of these events.
STATE_FIELDS = """state
    timelineItems(itemTypes: [CLOSED_EVENT, REOPENED_EVENT], last: 2) {
        totalCount
        nodes {
            __typename
            ... on ClosedEvent { stateReason duplicateOf { ... on Issue { id } } }
            ... on ReopenedEvent { actor { login } }
        }
    }"""
STATE_QUERY = f"query($issue: ID!) {{ node(id: $issue) {{ ... on Issue {{ {STATE_FIELDS} }} }} }}"
SET_STATUS_MUTATION = (
    "mutation($issue: ID!, $status: ID!) "
    f"{{ node: setIssueStatus(input: {{issueId: $issue, statusId: $status}}) {{ issue {{ {STATE_FIELDS} }} }} }}"
)
CLOSE_MUTATION = (
    "mutation($issue: ID!, $reason: IssueClosedStateReason, $duplicate: ID) "
    "{ closeIssue(input: {issueId: $issue, stateReason: $reason, duplicateIssueId: $duplicate}) { clientMutationId } }"
)
REQUIRED = ("In review", "In progress", "Todo")


class Category(TypedDict):
    """The category of an issue status."""

    state: str


class PlanningStatus(TypedDict):
    """An issue status of the repository."""

    id: str
    name: str
    category: Category


class Name(TypedDict):
    """A node with a name."""

    name: str


class Labels(TypedDict):
    """The labels of an issue."""

    nodes: list[Name]


class Issue(TypedDict):
    """An open issue."""

    number: int
    id: str
    status: Name | None
    labels: Labels


class Repository(TypedDict):
    """The repository of an issue linked to a pull request."""

    nameWithOwner: str


class Reference(TypedDict):
    """An issue linked to a pull request."""

    number: int
    repository: Repository


class References(TypedDict):
    """The issues linked to a pull request."""

    nodes: list[Reference]


class Message(TypedDict):
    """A commit."""

    message: str


class Commit(TypedDict):
    """A commit of a pull request."""

    commit: Message


class Commits(TypedDict):
    """The commits of a pull request."""

    nodes: list[Commit]


class PullRequest(TypedDict):
    """A pull request, with the fields that tell which issues it closes."""

    isDraft: bool
    state: str
    body: str | None
    closingIssuesReferences: References
    commits: Commits


class BodyRevision(TypedDict):
    """A GitHub pull request description revision."""

    diff: str | None
    editedAt: str
    deletedAt: str | None


class PageInfo(TypedDict):
    """Whether there is another GraphQL page and how to address it."""

    hasNextPage: bool
    endCursor: str | None


class BodyHistory(TypedDict):
    """One page of description revisions in reverse chronological order."""

    nodes: list[BodyRevision]
    pageInfo: PageInfo


class PullRequestActivity(PullRequest):
    """Pull request state and description history from GitHub."""

    closedAt: str | None
    userContentEdits: BodyHistory


class Duplicate(TypedDict):
    """The issue that a closed issue duplicates."""

    id: str


class Actor(TypedDict):
    """The account that made an event."""

    login: str


class Event(TypedDict):
    """An event that closed or reopened an issue, with the reason and the duplicate if it closed it, or the actor."""

    __typename: str
    stateReason: NotRequired[str | None]
    duplicateOf: NotRequired[Duplicate | None]
    actor: NotRequired[Actor | None]


class Events(TypedDict):
    """The last events that closed or reopened an issue, and the number of all of them."""

    totalCount: int
    nodes: list[Event]


class State(TypedDict):
    """The state of an issue, and the events that closed or reopened it."""

    state: str
    timelineItems: Events


class Sync:
    """Sets the statuses of the open issues of a repository."""

    def __init__(self, repo: str, label: str, edits: Edits, actor: str) -> None:
        """Read the statuses and the open issues of a repository, exiting if a status that the rules set is missing."""
        self.repo = repo
        self.label = label
        self.edits = edits
        self.actor = actor
        self.closing = closing_pattern(repo)

        # Statuses mapped to their node ID, and the statuses of closed issues.
        statuses = cast("list[PlanningStatus]", self.query(STATUSES_QUERY, ".repository.planningStatuses.nodes[]?"))
        self.status_id = {status["name"]: status["id"] for status in statuses}
        self.closed_status = {status["name"] for status in statuses if status["category"]["state"] == "CLOSED"}
        for name in REQUIRED:
            if name not in self.status_id:
                warn(f"{sys.argv[0]}: the repository has no issue status {name}")
                sys.exit(1)

        # Open issues, mapped to their node ID, their status and whether they have the label.
        issues = cast("list[Issue]", self.query(ISSUES_QUERY, ".repository.issues.nodes[]", "--paginate"))
        self.issue_id = {str(issue["number"]): issue["id"] for issue in issues}
        self.current = {str(issue["number"]): (issue["status"] or {"name": ""})["name"] for issue in issues}
        self.labeled = {
            str(issue["number"]) for issue in issues if any(node["name"] == label for node in issue["labels"]["nodes"])
        }

    def query(self, query: str, path: str, *args: str) -> list[object]:
        """Return the values at a path of the data of a GraphQL query on the repository.

        The owner and name of the repository are passed as variables. With `--paginate`, the values of all pages are
        returned.
        """
        owner, _, name = self.repo.partition("/")
        out = output(
            "gh",
            "api",
            "graphql",
            "-f",
            f"owner={owner}",
            "-f",
            f"name={name}",
            *args,
            "-f",
            f"query={query}",
            f"--jq=.data{path} | tojson",
        )
        return records(out)

    def pr_closed(self, pr: PullRequest) -> set[str]:
        """Return the issues that a pull request closes."""
        text = "\n".join([pr["body"] or "", *(node["commit"]["message"] for node in pr["commits"]["nodes"])])
        linked = {
            str(node["number"])
            for node in pr["closingIssuesReferences"]["nodes"]
            if node["repository"]["nameWithOwner"] == self.repo
        }
        return collect_closed(self.closing, text) | linked

    def open_prs(self) -> tuple[set[str], set[str]]:
        """Return the issues that open pull requests ready for review close, and those that draft ones close."""
        ready: set[str] = set()
        draft: set[str] = set()
        for pr in cast("list[PullRequest]", self.query(PRS_QUERY, ".repository.pullRequests.nodes[]", "--paginate")):
            (draft if pr["isDraft"] else ready).update(self.pr_closed(pr))
        return ready, draft

    def closed_pr(self, number: str) -> set[str]:
        """Return the issues that a pull request closes if it has been closed without merging."""
        path = '.repository.pullRequest | select(.state == "CLOSED")'
        prs = cast("list[PullRequest]", self.query(PR_QUERY, path, "-F", f"number={number}"))
        return set().union(*map(self.pr_closed, prs))

    def pr_activity(self, since: str, until: str) -> dict[str, str]:
        """Index issues dropped by a PR since the previous successful reconciliation."""
        # The issues API returns PRs too and can filter by update time. Its lower bound is exclusive.
        before = (datetime.fromisoformat(since) - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        numbers = output(
            "gh",
            "api",
            "--paginate",
            "--method",
            "GET",
            f"repos/{self.repo}/issues",
            "-f",
            "state=all",
            "-f",
            f"since={before}",
            "-F",
            "per_page=100",
            "--jq",
            ".[] | select(.pull_request != null) | .number",
        ).split()
        dropped: dict[str, str] = {}
        for number in numbers:
            for issue in self.pr_changes(number, since, until):
                dropped[issue] = number
        return dropped

    def pr_changes(self, number: str, since: str, until: str) -> set[str]:
        """Find closing references lost to a non-merge closure or an edited description."""
        query_args = ("-F", f"number={number}")
        revisions: list[BodyRevision] = []
        cursor: str | None = None
        while True:
            args = query_args if cursor is None else (*query_args, "-F", f"endCursor={cursor}")
            pages = cast(
                "list[PullRequestActivity]", self.query(PR_ACTIVITY_QUERY, ".repository.pullRequest // empty", *args)
            )
            if not pages:
                return set()
            pr = pages[0]
            if pr["state"] == "MERGED":
                return set()
            history = pr["userContentEdits"]
            revisions.extend(history["nodes"])
            if (
                any(revision["editedAt"] < since for revision in history["nodes"])
                or not history["pageInfo"]["hasNextPage"]
            ):
                dropped = removed_body_references(self.closing, revisions, since, until, pr["body"] or "")
                closed = pr["closedAt"]
                if pr["state"] == "CLOSED" and closed is not None and since <= closed < until:
                    dropped.update(self.pr_closed(pr))
                return dropped
            cursor = history["pageInfo"]["endCursor"]
            if cursor is None:
                sys.exit("GitHub returned another description history page without its cursor")

    def update(self, ready: set[str], draft: set[str], dropped: dict[str, str], unlabeled: set[str]) -> None:
        """Apply the rules to each open issue, given the issues that pull requests close and those that lost them."""
        for number in by_number(self.issue_id):
            current = self.current[number]
            if number in self.labeled:
                self.set_status(number, "In review", f"it has the {self.label} label")
            elif number in ready:
                self.set_status(number, "In review", "a pull request ready for review closes it")
            elif number in draft:
                self.set_status(number, "In progress", "a draft pull request closes it")
            elif current and current in self.closed_status:
                self.set_status(number, "Todo", "it is open, but has the status of closed issues")
            elif same(current, "In review") or same(current, "In progress"):
                if number in unlabeled:
                    self.set_status(number, "Todo", f"the {self.label} label has been removed")
                elif number in dropped:
                    self.set_status(number, "Todo", f"pull request #{dropped[number]} no longer closes it")

    def set_status(self, number: str, name: str, reason: str) -> None:
        """Set the status of an open issue unless it already has it.

        Setting a status of open issues reopens a closed issue, and the mutation cannot be made conditional on the
        state. So an issue closed since it was listed, for example by a release, is skipped, and one that is closed
        between that check and the mutation, which then reopens it, is closed again, as it was closed.
        """
        if same(self.current[number], name):
            return
        issue = self.issue_id[number]
        before = self.graphql(STATE_QUERY, issue=issue)
        if before is None:
            return
        if not same(before["state"], "OPEN"):
            print(f"Skipping #{number}: it has been closed")
            return
        print(f"Setting the status of #{number} to {name}: {reason}")
        if self.edits.dry_run:
            print(f"  (dry run) set the status of #{number} to {name}")
            return
        after = self.graphql(SET_STATUS_MUTATION, ".issue", issue=issue, status=self.status_id[name])
        closed = None if after is None or not self.actor else reopened_by(self.actor, before, after)
        if closed is None:
            return
        print(f"Closing #{number} again: it has been closed while its status was set, which reopened it")
        duplicate = closed.get("duplicateOf")
        self.graphql(
            CLOSE_MUTATION,
            issue=issue,
            reason=closed.get("stateReason"),
            duplicate=duplicate["id"] if duplicate else None,
        )

    def graphql(self, query: str, path: str = "", **fields: str | None) -> State | None:
        """Return the issue at a path of the data of a GraphQL query or mutation, with fields as its variables.

        Fields that are None are left out. If the request fails, None is returned and a failure is recorded.
        """
        args = [arg for key, value in fields.items() if value is not None for arg in ("-f", f"{key}={value}")]
        out = try_output("gh", "api", "graphql", *args, "-f", f"query={query}", f"--jq=.data.node{path} | tojson")
        if out is None:
            self.edits.failed = True
            return None
        return cast("State", json.loads(out))


def reopened_by(actor: str, before: State, after: State) -> Event | None:
    """Return the event that closed an issue, if the only events between two of its states are it and a reopen by actor.

    The actor is the account of this script, which reopens a closed issue when it sets its status. A reopen by anyone
    else is kept. The workflows of the repository share the account, but none of them reopens issues.
    """
    count = after["timelineItems"]["totalCount"] - before["timelineItems"]["totalCount"]
    nodes = after["timelineItems"]["nodes"]
    events = nodes[-count:] if 0 < count <= len(nodes) else []
    match events:
        case [
            {"__typename": "ClosedEvent"} as closed,
            {"__typename": "ReopenedEvent", "actor": {"login": login}},
        ] if login == actor:
            return closed
    return None


def same(a: str, b: str) -> bool:
    """Return whether two names are equal, ignoring case, as the statuses have always been compared."""
    return a.casefold() == b.casefold()


def removed_body_references(
    closing: re.Pattern[str], revisions: list[BodyRevision], since: str, until: str, body: str
) -> set[str]:
    """Compare description revisions from the reconciliation interval and its preceding body with the current body."""
    previous: set[str] = set()
    edited = False
    for revision in revisions:
        date = revision["editedAt"]
        if date >= until:
            continue
        if revision["deletedAt"] is None:
            previous.update(collect_closed(closing, revision["diff"] or ""))
        if date < since:
            break
        edited = True
    return previous - collect_closed(closing, body) if edited else set()


def reconciliation_window(repo: str, run: str) -> tuple[str, str]:
    """Find the interval since this workflow last reconciled PR changes successfully."""
    base = f"repos/{repo}/actions"
    runs = f"{base}/workflows/label-resolved-issues.yml/runs"
    until = output("gh", "api", f"{base}/runs/{run}", "--jq", ".created_at").strip()
    scheduled = output(
        "gh",
        "api",
        "--method",
        "GET",
        runs,
        "-f",
        "event=schedule",
        "-f",
        "status=success",
        "-F",
        "per_page=1",
        "--jq",
        ".workflow_runs[0].created_at // empty",
    ).strip()
    # Until there is a successful schedule, anchor the bootstrap lookback on the earliest attempt, even if it failed.
    # The workflow used neither of these triggers before reconciliation was introduced.
    since = scheduled or bootstrap_since(runs, until)
    candidates = output(
        "gh",
        "api",
        "--paginate",
        "--method",
        "GET",
        runs,
        "-f",
        "event=workflow_run",
        "-f",
        "status=success",
        "-f",
        f"created=>={since}",
        "-F",
        "per_page=100",
        "--jq",
        ".workflow_runs[] | [.id, .created_at] | @tsv",
    ).splitlines()
    for candidate in candidates:
        run_id, created = candidate.split("\t")
        # A skipped signal can have a successful workflow run. Its only job must also have succeeded.
        completed = output(
            "gh",
            "api",
            f"{base}/runs/{run_id}/jobs",
            "--jq",
            '.jobs[] | select(.conclusion == "success") | .id',
        )
        if completed.strip():
            return created, until
    return since, until


def bootstrap_since(runs: str, until: str) -> str:
    """Keep the first reconciliation's lookback stable across failed attempts."""
    dates = [until]
    for event in ("schedule", "workflow_run"):
        dates.extend(
            output(
                "gh",
                "api",
                "--paginate",
                "--method",
                "GET",
                runs,
                "-f",
                f"event={event}",
                "-F",
                "per_page=100",
                "--jq",
                ".workflow_runs[].created_at",
            ).splitlines()
        )
    return (datetime.fromisoformat(min(dates)) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> int:
    """Sync the statuses, and return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("repo", help="the repository, as <owner/repo>")
    repo = parser.parse_args().repo
    label = os.environ.get("LABEL") or "resolved"
    closed_pr = os.environ.get("CLOSED_PR", "")
    edited_pr = os.environ.get("EDITED_PR", "")
    edits = Edits(dry_run=os.environ.get("DRY_RUN") == "1")

    # An edit that keeps the issues that the description closes, such as a summary written by a bot, changes no status.
    # The issues that it no longer closes count as dropped; the rules check first whether a commit of the pull request
    # or another pull request still closes them.
    dropped: set[str] = set()
    if edited_pr:
        closing = closing_pattern(repo)
        before = collect_closed(closing, os.environ.get("PREVIOUS_BODY", ""))
        after = collect_closed(closing, os.environ.get("BODY", ""))
        if before == after:
            print(f"The description of pull request #{edited_pr} closes the same issues as before")
            return 0
        dropped = before - after

    sync = Sync(repo, label, edits, os.environ.get("ACTOR", ""))
    if closed_pr:
        dropped |= sync.closed_pr(closed_pr)
    sources = dict.fromkeys(dropped, closed_pr or edited_pr)
    if os.environ.get("RECONCILE_PRS") == "1":
        since, until = reconciliation_window(repo, os.environ["GITHUB_RUN_ID"])
        if since < until:
            sources.update(sync.pr_activity(since, until))
    ready, draft = sync.open_prs()
    unlabeled = set(os.environ.get("UNLABELED", "").split())
    sync.update(ready, draft, sources, unlabeled)
    return int(edits.failed)


if __name__ == "__main__":
    line_buffered()
    sys.exit(main())
