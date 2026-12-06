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
  3  when there is activity newer than TIME: a review, a comment or a failed or cancelled check, which prints
     "activity TIME"; or when the pull request has a merge conflict, which prints "conflict"
  4  on an error of the script itself, such as wrong arguments or a missing gh

TIME is in the ISO 8601 form GitHub uses, such as 2026-11-25T10:00:00Z. Without --since, the time the pull request was
created is used, so activity that came before the start counts too. To keep waiting after handling activity, run the
script again with --since and the time it printed, so that activity that came in meanwhile is not missed.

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
from typing import NoReturn, NotRequired, TypedDict, cast, override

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
EXIT_ERROR = 4


class Review(TypedDict):
    """A review of the pull request."""

    submittedAt: NotRequired[str | None]


class Comment(TypedDict):
    """A comment on the pull request."""

    createdAt: NotRequired[str | None]


class Check(TypedDict):
    """A check run or a commit status of the pull request."""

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
    reviews: NotRequired[list[Review] | None]
    comments: NotRequired[list[Comment] | None]
    statusCheckRollup: NotRequired[list[Check] | None]


class ArgumentParser(argparse.ArgumentParser):
    """Exits with EXIT_ERROR on wrong arguments, because the default exit code 2 means a timeout here."""

    @override
    def error(self, message: str) -> NoReturn:
        """Print the usage and the error, and exit with EXIT_ERROR."""
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        sys.exit(EXIT_ERROR)


def query(pr: str) -> Info | None:
    """Return the state of the pull request, or None if gh fails.

    The messages of gh, such as hints, are printed only when it fails, to keep the output of a long wait short.
    """
    fields = "url,state,baseRefName,createdAt,mergeable,reviews,comments,statusCheckRollup"
    try:
        # gh sets no timeout of its own, so a stalled request would keep the script past its deadline.
        result = subprocess.run(
            ["gh", "pr", "view", pr, f"--json={fields}"],
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=QUERY_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        result = None
    if result is not None and result.returncode == 0:
        try:
            return cast("Info", json.loads(result.stdout))
        except json.JSONDecodeError:
            pass
    if result is not None:
        sys.stderr.write(result.stderr)
    print(f"{sys.argv[0]}: cannot read pull request {pr}, retrying later", file=sys.stderr)
    return None


def latest_activity(info: Info) -> str:
    """Return the time of the latest review, comment or failed or cancelled check, or "" if there is none."""
    times = [review.get("submittedAt") for review in info.get("reviews") or []]
    times += [comment.get("createdAt") for comment in info.get("comments") or []]
    for check in info.get("statusCheckRollup") or []:
        if (check.get("conclusion") or check.get("state")) in FAILED:
            times.append(check.get("completedAt") or check.get("startedAt") or check.get("createdAt"))
    return max((t for t in times if t), default="")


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
                    timeout=seconds + 60,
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


def verdict(info: Info, target: str, since: str) -> tuple[str, int] | None:
    """Return what to print and the exit status when the wait is over, or None to keep waiting."""
    activity = latest_activity(info)
    base = info["baseRefName"]
    if info["state"] == "CLOSED":
        return "closed", 1
    if base != target:
        return f"retargeted {base}", 1
    if info["state"] == "MERGED":
        return "merged", 0
    if activity > since:
        return f"activity {activity}", 3
    if info["mergeable"] == "CONFLICTING":
        return "conflict", 3
    return None


def main() -> int:
    """Wait, and return the exit status."""
    parser = ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pr", help="number or URL of the pull request")
    parser.add_argument("target", help="branch the pull request must be merged into")
    parser.add_argument("--since", help="report only activity newer than this time")
    parser.add_argument("--timeout", type=int, default=24 * 60 * 60, help="seconds to wait in total")
    args = parser.parse_args()

    waiter = Waiter(time.monotonic() + args.timeout)
    since: str | None = args.since
    interval = MIN_INTERVAL
    next_check = time.monotonic()

    while True:
        started = time.monotonic()
        info = query(args.pr)
        if info is not None:
            waiter.url = info["url"]
            if since is None:
                since = info["createdAt"]
            if over := verdict(info, args.target, since):
                message, status = over
                print(message)
                return status

        # An event triggers an earlier check but does not move the schedule.
        if started >= next_check:
            next_check = time.monotonic() + interval
            interval = min(interval * 2, MAX_INTERVAL)
        if not waiter.wait(next_check):
            print("timeout")
            return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 # Any error of the script must exit with EXIT_ERROR, not with 1.
        traceback.print_exc()
        sys.exit(EXIT_ERROR)
