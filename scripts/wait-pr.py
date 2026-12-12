#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Waits until a pull request is merged, or until something on it needs attention.

Usage:
  wait-pr.py PR TARGET-BRANCH [--since TIME] [--timeout SECONDS]

Lets an agent wait for a pull request in the background without polling by itself. Checks the pull request with gh
right away, then after 15 seconds and at doubling intervals up to 15 minutes, for at most 24 hours by default, and
exits:

  0  when it is merged into TARGET-BRANCH; prints "merged"
  1  when it is closed without being merged, or moved to another target branch; prints "closed" or "retargeted BRANCH"
  2  when the timeout expires; prints "timeout"
  3  when there is activity newer than TIME: a new or edited review or comment, or a failed or cancelled
     check, which prints "activity CURSOR"; or when a merge conflict persists, which prints "conflict"
  4  on an error of the script itself, such as wrong arguments or a missing gh

TIME is an ISO 8601 timestamp with a timezone, such as 2026-11-25T10:00:00Z. Without --since, the time the pull
request was created is used. After handling activity through the printed cursor, pass that entire cursor as --since.
It tracks the latest timestamps and items already reported for PR discussion and checks independently.

A conflict must persist for 15 seconds on the same head and base before it is reported. If GitHub keeps reporting
UNKNOWN for the same head and base for two minutes, the script reports the unavailable state and exits with 4.

Between the checks, it waits with `gh event listen` and checks right away when a review is submitted, the state of
the pull request changes, a check suite completes or a merge conflict appears. An event only triggers a check sooner;
the checks still run on schedule, because there are no events for comments and events are lost while the stream
reconnects. Event subscriptions are a preview of gh, so when `gh event listen` fails, the script sleeps until the
next check instead, and tries to listen again after it.

Failures of gh, for example network errors or a request that takes over 2 minutes, are reported to stderr and retried
at the next check.
"""

import argparse
import json
import subprocess
import sys
import time
import traceback
from datetime import UTC, datetime
from hashlib import sha256
from typing import NoReturn, NotRequired, TypedDict, cast, override
from urllib.parse import urlsplit

# Nothing comes from scripts/lib, such as its decoding of command output: an import that fails would exit with 1, which
# means closed, before any error can be mapped to EXIT_ERROR.

MIN_INTERVAL = 15
MAX_INTERVAL = 15 * 60
FAILED = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
EVENTS = ",".join(
    f"com.github.pull_request.{event}.v1"
    for event in ["review.submitted", "state.changed", "check_suite.status.changed", "merge_conflict"]
)
LISTEN_TIMED_OUT = 8
QUERY_TIMEOUT = 120
MERGE_UNKNOWN_TIMEOUT = 120
EXIT_ERROR = 4


TIMELINE_QUERY = """
query($id: ID!, $endCursor: String) {
  node(id: $id) {
    ... on PullRequest {
      timelineItems(first: 100, after: $endCursor, itemTypes: [ISSUE_COMMENT, PULL_REQUEST_REVIEW]) {
        pageInfo { hasNextPage endCursor }
        nodes {
          ... on IssueComment {
            id createdAt lastEditedAt body
            userContentEdits(first: 1) { nodes { id } }
          }
          ... on PullRequestReview {
            id submittedAt lastEditedAt body
            userContentEdits(first: 1) { nodes { id } }
          }
        }
      }
    }
  }
}
"""


class ContentEdit(TypedDict):
    """The identity of an edit in GitHub's content history."""

    id: str


class EditHistory(TypedDict):
    """The latest visible edit in GitHub's content history."""

    nodes: list[ContentEdit] | None


class Item(TypedDict):
    """A review or comment on the pull request."""

    id: str
    submittedAt: NotRequired[str | None]
    createdAt: NotRequired[str]
    lastEditedAt: NotRequired[str | None]
    body: NotRequired[str]
    userContentEdits: NotRequired[EditHistory | None]


class Timeline(TypedDict):
    """The result of GitHub CLI's paginated GraphQL query."""

    data: dict[str, dict[str, dict[str, list[Item]]]]


class Check(TypedDict):
    """A check run or a commit status of the pull request."""

    detailsUrl: NotRequired[str]
    targetUrl: NotRequired[str]
    name: NotRequired[str]
    workflowName: NotRequired[str]
    context: NotRequired[str]
    conclusion: NotRequired[str | None]
    state: NotRequired[str | None]
    completedAt: NotRequired[str | None]
    startedAt: NotRequired[str | None]
    createdAt: NotRequired[str | None]


class Info(TypedDict):
    """The state of the pull request."""

    url: str
    state: str
    baseRefName: str
    createdAt: str
    mergeable: str
    id: str
    headRefOid: str
    baseRefOid: str
    statusCheckRollup: NotRequired[list[Check] | None]


class ArgumentParser(argparse.ArgumentParser):
    """Exits with EXIT_ERROR on wrong arguments, because the default exit code 2 means a timeout here."""

    @override
    def error(self, message: str) -> NoReturn:
        """Print the usage and the error, and exit with EXIT_ERROR."""
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        sys.exit(EXIT_ERROR)


def query(pr: str, command: list[str], deadline: float) -> object:
    """Decode a successful query within the remaining wait budget."""
    timeout = min(QUERY_TIMEOUT, deadline - time.monotonic())
    if timeout <= 0:
        return None
    try:
        result = subprocess.run(
            ["gh", *command],
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        result = None
    if result is not None and result.returncode == 0:
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError:
            pass
    if result is not None:
        sys.stderr.write(result.stderr)
    print(f"{sys.argv[0]}: cannot read pull request {pr}, retrying later", file=sys.stderr)
    return None


def timestamp(value: str) -> datetime:
    """Parse a timezone-aware timestamp and normalize it to UTC."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        msg = "timestamp must include a timezone"
        raise ValueError(msg)
    return parsed.astimezone(UTC)


class Cursor:
    """Track the latest timestamp and the items already reported at that instant."""

    def __init__(self, value: str) -> None:
        """Accept either a bare timestamp or a cursor produced by the watcher."""
        time_part, separator, items = value.partition("/")
        self.time = timestamp(time_part)
        self.seen = set(items.split(",")) if separator else None

    def advance(self, activity: list[tuple[datetime, str]]) -> str | None:
        """Return the next cursor if any item is new."""
        newest = max((when for when, _ in activity), default=self.time)
        if newest < self.time or (newest == self.time and self.seen is None):
            return None
        ids = {identity for when, identity in activity if when == newest}
        if newest == self.time:
            seen = self.seen or set()
            if ids <= seen:
                return None
            ids |= seen
        return f"{newest.isoformat().replace('+00:00', 'Z')}/{','.join(sorted(ids))}"


def discussion_activity(items: list[Item]) -> list[tuple[datetime, str]]:
    """Use the latest creation or edit timestamp for each submitted item."""
    activity = []
    for item in items:
        created = item.get("submittedAt") or item.get("createdAt")
        if created:
            edited = item.get("lastEditedAt")
            when = max(timestamp(created), timestamp(edited or created))
            identity = item["id"]
            if edited:
                history = item.get("userContentEdits")
                edits = history.get("nodes") if history else None
                version = edits[0]["id"] if edits else sha256(item.get("body", "").encode()).hexdigest()
                identity = f"{identity}-{version}"
            activity.append((when, identity))
    return activity


def check_activity(checks: list[Check]) -> list[tuple[datetime, str]]:
    """Use the check run or status fields that gh exposes to distinguish failures."""
    activity = []
    counts: dict[tuple[datetime, str], int] = {}
    for check in checks:
        when = check.get("completedAt") or check.get("startedAt") or check.get("createdAt")
        if when and (check.get("conclusion") or check.get("state")) in FAILED:
            identity = (
                check.get("workflowName"),
                check.get("name"),
                check.get("detailsUrl"),
                check.get("startedAt"),
                check.get("context"),
                check.get("targetUrl"),
                check.get("createdAt"),
            )
            fingerprint = sha256(json.dumps(identity).encode()).hexdigest()
            # Even identical rows can represent distinct jobs in a matrix.
            when_at = timestamp(when)
            key = when_at, fingerprint
            counts[key] = counts.get(key, 0) + 1
            activity.append((when_at, f"{fingerprint}-{counts[key]}"))
    return activity


class MergeState:
    """Allow GitHub time to recompute mergeability for each pair of revisions."""

    def __init__(self) -> None:
        """Start without an observation."""
        self.observation: tuple[str, str, str] | None = None
        self.since = 0.0

    def verdict(self, info: Info, now: float) -> tuple[str, int] | None:
        """Report a persistent conflict or an unavailable merge state."""
        state = info["mergeable"]
        observation = info["headRefOid"], info["baseRefOid"], state
        if observation != self.observation:
            self.observation = observation
            self.since = now
        if state == "CONFLICTING" and now - self.since >= MIN_INTERVAL:
            return "conflict", 3
        if state == "UNKNOWN" and now - self.since >= MERGE_UNKNOWN_TIMEOUT:
            return "mergeability unknown", EXIT_ERROR
        return None


class Waiter:
    """Waits until a given time or until an event on the pull request, whichever comes first."""

    def __init__(self, deadline: float) -> None:
        """Wait at most until a deadline, on the monotonic clock."""
        self.deadline = deadline
        self.url: str | None = None
        self.warned = False

    def wait(self, until: float) -> bool:
        """Wait until a time or an event, and return False when the total deadline has passed."""
        until = min(until, self.deadline)
        seconds = int(until - time.monotonic())
        if seconds <= 0:
            return time.monotonic() < self.deadline
        if self.url:
            command = ["gh", "event", "listen", f"--resource={self.url}", f"--event={EVENTS}", f"--timeout={seconds}s"]
            try:
                result = subprocess.run(
                    command,
                    check=False,
                    capture_output=True,
                    encoding="utf-8",
                    errors="surrogateescape",
                    timeout=min(seconds + 60, self.deadline - time.monotonic()),
                )
            except subprocess.TimeoutExpired:
                result = None
            if result is not None and result.returncode in (0, LISTEN_TIMED_OUT):
                return True
            # A failure may be transient, so listening is tried again after the next check; warn only once.
            if not self.warned:
                if result is not None:
                    sys.stderr.write(result.stderr)
                print(f"{sys.argv[0]}: cannot listen to events, sleeping until the next check", file=sys.stderr)
                self.warned = True
        time.sleep(max(0, until - time.monotonic()))
        return True


def terminal_verdict(info: Info, target: str) -> tuple[str, int] | None:
    """Return the result when the pull request is closed, retargeted or merged."""
    base = info["baseRefName"]
    if info["state"] == "CLOSED":
        return "closed", 1
    if base != target:
        return f"retargeted {base}", 1
    if info["state"] == "MERGED":
        return "merged", 0
    return None


def inspect(info: Info, since: str, deadline: float) -> str | None:
    """Read discussion and check activity without advancing an unread source."""
    discussion, separator, checks = since.partition("|")
    checks = checks if separator else discussion
    host = urlsplit(info["url"]).netloc
    pages = cast(
        "list[Timeline] | None",
        query(
            info["url"],
            [
                "api",
                "graphql",
                "--hostname",
                host,
                "--paginate",
                "--slurp",
                "-f",
                f"query={TIMELINE_QUERY}",
                "-f",
                f"id={info['id']}",
            ],
            deadline,
        ),
    )
    next_discussion = None
    if pages is not None:
        items = [item for page in pages for item in page["data"]["node"]["timelineItems"]["nodes"]]
        next_discussion = Cursor(discussion).advance(discussion_activity(items))
    next_checks = Cursor(checks).advance(check_activity(info.get("statusCheckRollup") or []))
    if next_discussion is None and next_checks is None:
        return None
    return f"activity {next_discussion or discussion}|{next_checks or checks}"


def open_verdict(info: Info, since: str, merge: MergeState, now: float, deadline: float) -> tuple[str, int] | None:
    """Report activity or mergeability for an open pull request."""
    if activity := inspect(info, since, deadline):
        return activity, 3
    return merge.verdict(info, now)


def parse_since(since: str) -> str:
    """Validate the timestamps in a resume argument."""
    try:
        for part in since.split("|", maxsplit=1):
            Cursor(part)
    except ValueError as exc:
        message = "expected ISO 8601 timestamps with a timezone"
        raise argparse.ArgumentTypeError(message) from exc
    return since


def main() -> int:
    """Wait, and return the exit status."""
    parser = ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pr", help="number or URL of the pull request")
    parser.add_argument("target", help="branch the pull request must be merged into")
    parser.add_argument("--since", type=parse_since, help="timestamp or activity cursor printed by a previous run")
    parser.add_argument("--timeout", type=int, default=24 * 60 * 60, help="seconds to wait in total")
    args = parser.parse_args()

    deadline = time.monotonic() + args.timeout
    waiter = Waiter(deadline)
    since: str | None = args.since
    merge = MergeState()
    fields = "id,url,state,baseRefName,createdAt,headRefOid,baseRefOid,mergeable,statusCheckRollup"
    interval = MIN_INTERVAL
    next_check = time.monotonic()

    while True:
        started = time.monotonic()
        info = cast("Info | None", query(args.pr, ["pr", "view", args.pr, f"--json={fields}"], deadline))
        if info is not None:
            observed_at = time.monotonic()
            waiter.url = info["url"]
            if since is None:
                since = info["createdAt"]
            if over := terminal_verdict(info, args.target) or open_verdict(info, since, merge, observed_at, deadline):
                message, status = over
                print(message)
                return status

        # An event triggers an earlier check but does not move the schedule.
        if started >= next_check:
            next_check = time.monotonic() + interval
            interval = min(interval * 2, MAX_INTERVAL)
        until = next_check
        if info is not None and info["mergeable"] in {"CONFLICTING", "UNKNOWN"}:
            until = min(until, time.monotonic() + MIN_INTERVAL)
        if not waiter.wait(until):
            print("timeout")
            return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 # Any error of the script must exit with EXIT_ERROR, not with 1.
        traceback.print_exc()
        sys.exit(EXIT_ERROR)
