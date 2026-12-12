#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Test the pull request watcher's activity and merge-state decisions."""

import json
import re
import runpy
import subprocess
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

WATCHER = runpy.run_path(str(Path(__file__).with_name("wait-pr.py")))
Cursor = WATCHER["Cursor"]
MergeState = WATCHER["MergeState"]
check_activity = WATCHER["check_activity"]
discussion_activity = WATCHER["discussion_activity"]
inspect = WATCHER["inspect"]
main = WATCHER["main"]
Waiter = WATCHER["Waiter"]
WHEN = "2026-11-25T10:00:00Z"
COMMENT = {"id": "comment", "createdAt": WHEN}
REVIEW = {"id": "review", "submittedAt": WHEN}
CONFLICT = {"headRefOid": "head", "baseRefOid": "base", "mergeable": "CONFLICTING"}
PR = {"id": "pr", "url": "https://ghe.example/pull/1", "state": "OPEN", "baseRefName": "stable"}
CHECK = {"conclusion": "FAILURE", "completedAt": WHEN, "detailsUrl": "job", "name": "linux"}
EARLIER = "2026-11-25T09:59:59Z"


def expect(actual: object, expected: object) -> None:
    """Fail with both values when a watcher decision differs."""
    if actual != expected:
        message = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(message)


def run_merge_watch(state: str, responses_at: tuple[int, int, int, int]) -> tuple[str, int]:
    """Run two watcher observations with scripted PR and timeline response times."""
    snapshot = json.dumps(PR | CONFLICT | {"createdAt": EARLIER, "mergeable": state})
    results = iter(zip(responses_at, (snapshot, "[]", snapshot, "[]"), strict=True))
    clock = Mock(return_value=0)

    def respond(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        finished_at, response = next(results)
        clock.return_value = finished_at
        return subprocess.CompletedProcess([], 0, response)

    output = StringIO()
    with (
        patch("sys.argv", ["wait-pr.py", "1", "stable"]),
        patch("time.monotonic", clock),
        patch("subprocess.run", side_effect=respond),
        patch.object(Waiter, "wait", side_effect=[True, False]),
        redirect_stdout(output),
    ):
        status = main()
    return output.getvalue(), status


def test_equivalent_timestamps() -> None:
    """A bare timestamp excludes items at that instant in any ISO representation."""
    for since in ("2026-11-25T10:00:00.000Z", "2026-11-25T11:00:00+01:00"):
        expect(Cursor(since).advance(discussion_activity([COMMENT])), None)


def test_resume_same_second() -> None:
    """Resuming detects a new item at the boundary and remembers both items."""
    cursor = Cursor("2026-11-25T09:59:59Z").advance(discussion_activity([COMMENT]))
    expect(cursor, f"{WHEN}/comment")
    resumed = Cursor(cursor).advance(discussion_activity([COMMENT, REVIEW]))
    expect(resumed, f"{WHEN}/comment,review")
    expect(Cursor(resumed).advance(discussion_activity([COMMENT, REVIEW])), None)


def test_edits() -> None:
    """New edits to a submitted review and a comment count as activity."""
    later = "2026-11-25T10:00:01Z"
    items = [COMMENT | {"lastEditedAt": later}, REVIEW | {"lastEditedAt": later}]
    empty = sha256(b"").hexdigest()
    expect(Cursor(WHEN).advance(discussion_activity(items)), f"{later}/comment-{empty},review-{empty}")


def test_edit_within_same_second() -> None:
    """Both a first edit and another content version can advance at the same instant."""
    for item in (COMMENT, REVIEW):
        cursor = Cursor(EARLIER).advance(discussion_activity([item]))
        for body in ("first edit", "second edit"):
            edited = item | {"lastEditedAt": WHEN, "body": body}
            activity = discussion_activity([edited])
            cursor = Cursor(cursor).advance(activity)
            expect(cursor is not None, expected=True)
            expect(Cursor(cursor).advance(activity), None)


def test_edit_reverts_content_within_same_second() -> None:
    """Edit history distinguishes a reversion to a previously reported body."""
    for item in (COMMENT, REVIEW):
        cursor = Cursor(EARLIER).advance(discussion_activity([item]))
        for edit_id, body in (("first", "A"), ("second", "B"), ("third", "A")):
            edited = item | {"lastEditedAt": WHEN, "body": body, "userContentEdits": {"nodes": [{"id": edit_id}]}}
            activity = discussion_activity([edited])
            cursor = Cursor(cursor).advance(activity)
            expect(cursor is not None, expected=True)
            expect(Cursor(cursor).advance(activity), None)


def test_failed_check_at_boundary() -> None:
    """Another run with the same details URL and timestamp advances the check cursor."""
    first = check_activity([CHECK])
    cursor = Cursor(EARLIER).advance(first)
    other = CHECK | {"name": "macos"}
    expect(Cursor(cursor).advance(check_activity([other])) is not None, expected=True)
    for second in (other, CHECK):
        both = check_activity([CHECK, second])
        resumed = Cursor(cursor).advance(both)
        expect(resumed is not None, expected=True)
        expect(Cursor(resumed).advance(both), None)


def test_timeline_failure_preserves_discussion_cursor() -> None:
    """An unavailable timeline still reports new checks and retries discussion on resume."""
    query = Mock(return_value=None)
    info = PR | {"statusCheckRollup": [CHECK]}
    with patch.dict(inspect.__globals__, {"query": query}):
        result = inspect(info, EARLIER, 120)
        expect(result.startswith(f"activity {EARLIER}|{WHEN}/"), expected=True)
        arguments = query.call_args.args[1]
        expect(arguments[2:6], ["--hostname", "ghe.example", "--paginate", "--slurp"])
        graphql = arguments[-3]
        for item_type in ("IssueComment", "PullRequestReview"):
            fragment = (
                rf"\.\.\. on {item_type}\s*\{{[^}}]*\bbody\b[^}}]*"
                r"\buserContentEdits\(first: 1\)\s*\{\s*nodes\s*\{\s*id\s*\}"
            )
            expect(re.search(fragment, graphql) is not None, expected=True)
        older = {"id": "older", "createdAt": EARLIER}
        query.return_value = [{"data": {"node": {"timelineItems": {"nodes": [item]}}}} for item in (older, COMMENT)]
        resumed = inspect(info, result.removeprefix("activity "), 120)
    expect(resumed, result.replace(f"activity {EARLIER}|", f"activity {WHEN}/comment|"))


def test_slow_timeline_does_not_confirm_conflict() -> None:
    """A slow timeline cannot turn two close PR snapshots into conflict evidence."""
    # Query starts are 15 seconds apart, but the returned snapshots are one second apart.
    expect(run_merge_watch("CONFLICTING", (14, 15, 15, 30)), ("timeout\n", 2))


def test_pr_query_consumes_deadline() -> None:
    """The watcher skips the timeline request when the PR response exhausts the budget."""
    snapshot = json.dumps(PR | CONFLICT | {"createdAt": EARLIER})

    def run_case(snapshot_time: float, expected_timeouts: list[float]) -> None:
        clock = Mock(return_value=0)
        timeouts = []

        def respond(*args: list[str], timeout: float, **_kwargs: object) -> subprocess.CompletedProcess[str]:
            timeouts.append(timeout)
            if args[0][1] == "pr":
                clock.return_value = snapshot_time
                return subprocess.CompletedProcess([], 0, snapshot)
            clock.return_value = 1
            return subprocess.CompletedProcess([], 0, "[]")

        output = StringIO()
        with (
            patch("sys.argv", ["wait-pr.py", "1", "stable", "--timeout", "1"]),
            patch("time.monotonic", clock),
            patch("subprocess.run", side_effect=respond),
            redirect_stdout(output),
        ):
            expect(main(), 2)
        expect(output.getvalue(), "timeout\n")
        expect(timeouts, expected_timeouts)

    run_case(2, [1])
    run_case(0.75, [1, 0.25])


def test_listener_respects_deadline() -> None:
    """A stalled event listener receives at most the remaining wait time."""
    waiter = Waiter(10)
    waiter.url = PR["url"]
    result = subprocess.CompletedProcess([], 0, "")
    with patch("time.monotonic", return_value=0), patch("subprocess.run", return_value=result) as run:
        expect(waiter.wait(15), expected=True)
    expect(run.call_args.args[0][:3], ["gh", "event", "listen"])
    expect(run.call_args.kwargs["timeout"], 10)


def test_stale_conflict_after_ref_changes() -> None:
    """Changing either revision invalidates the previous conflict observation."""
    for changed_ref in ("headRefOid", "baseRefOid"):
        merge = MergeState()
        expect(merge.verdict(CONFLICT, 0), None)
        updated = CONFLICT | {changed_ref: "new-commit"}
        expect(merge.verdict(updated, 15), None)
        expect(merge.verdict(updated | {"mergeable": "MERGEABLE"}, 30), None)


def test_persistent_conflict() -> None:
    """A conflict is reported after 15 seconds on the same revisions."""
    expect(run_merge_watch("CONFLICTING", (0, 0, 15, 15)), ("conflict\n", 3))
    expect(run_merge_watch("CONFLICTING", (0, 0, 14, 14)), ("timeout\n", 2))


def test_persistent_unknown() -> None:
    """An unknown state reports an error once its grace period elapses."""
    expect(run_merge_watch("UNKNOWN", (0, 0, 120, 120)), ("mergeability unknown\n", 4))
    expect(run_merge_watch("UNKNOWN", (0, 0, 119, 119)), ("timeout\n", 2))


if __name__ == "__main__":
    test_equivalent_timestamps()
    test_resume_same_second()
    test_edits()
    test_edit_within_same_second()
    test_edit_reverts_content_within_same_second()
    test_failed_check_at_boundary()
    test_timeline_failure_preserves_discussion_cursor()
    test_slow_timeline_does_not_confirm_conflict()
    test_pr_query_consumes_deadline()
    test_listener_respects_deadline()
    test_stale_conflict_after_ref_changes()
    test_persistent_conflict()
    test_persistent_unknown()
