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
  DRY_RUN        print the changes instead of making them when set to 1

Issue statuses are in public preview and may change, so a failure here should not block the labeling.
"""

import argparse
import os
import sys
from typing import TypedDict, cast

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
SET_STATUS_MUTATION = (
    "mutation($issue: ID!, $status: ID!) "
    "{ setIssueStatus(input: {issueId: $issue, statusId: $status}) { clientMutationId } }"
)
STATE_QUERY = "query($issue: ID!) { node(id: $issue) { ... on Issue { state } } }"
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


class Sync:
    """Sets the statuses of the open issues of a repository."""

    def __init__(self, repo: str, label: str, edits: Edits) -> None:
        """Read the statuses and the open issues of a repository, exiting if a status that the rules set is missing."""
        self.repo = repo
        self.label = label
        self.edits = edits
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

    def update(self, ready: set[str], draft: set[str], dropped: set[str], unlabeled: set[str], pr: str) -> None:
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
                    self.set_status(number, "Todo", f"pull request #{pr} no longer closes it")

    def set_status(self, number: str, name: str, reason: str) -> None:
        """Set the status of an open issue unless it already has it.

        Setting a status of open issues reopens a closed issue, so an issue closed since it was listed, for example by a
        release, is skipped. This narrows the window without closing it, because the mutation cannot be made
        conditional on the state.
        """
        if same(self.current[number], name):
            return
        issue = f"issue={self.issue_id[number]}"
        state = try_output("gh", "api", "graphql", "-f", issue, "-f", f"query={STATE_QUERY}", "--jq=.data.node.state")
        if state is None:
            self.edits.failed = True
            return
        if not same(state.rstrip("\n"), "OPEN"):
            print(f"Skipping #{number}: it has been closed")
            return
        print(f"Setting the status of #{number} to {name}: {reason}")
        status = f"status={self.status_id[name]}"
        self.edits.apply(
            "gh", "api", "graphql", "--silent", "-f", issue, "-f", status, "-f", f"query={SET_STATUS_MUTATION}"
        )


def same(a: str, b: str) -> bool:
    """Return whether two names are equal, ignoring case, as the statuses have always been compared."""
    return a.casefold() == b.casefold()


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

    sync = Sync(repo, label, edits)
    ready, draft = sync.open_prs()
    if closed_pr:
        dropped |= sync.closed_pr(closed_pr)
    unlabeled = set(os.environ.get("UNLABELED", "").split())
    sync.update(ready, draft, dropped, unlabeled, closed_pr or edited_pr)
    return int(edits.failed)


if __name__ == "__main__":
    line_buffered()
    sys.exit(main())
