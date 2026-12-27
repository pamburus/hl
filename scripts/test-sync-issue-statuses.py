#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Exercise recovery of pull request events using GitHub's recorded state."""

import io
import os
import runpy
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import Mock, patch

from lib.issues.keywords import closing_pattern

path = Path(__file__).with_name("sync-issue-statuses.py")
script = runpy.run_path(str(path))
removed_body_references = script["removed_body_references"]
reconciliation_window = script["reconciliation_window"]
Sync = script["Sync"]
sync_main = script["main"]

SINCE = "2026-12-13T11:00:00Z"
UNTIL = "2026-12-13T12:00:00Z"
BEFORE = "2026-12-13T10:59:00Z"


def revision(edited: str, body: str, *, deleted: bool = False) -> dict[str, str | None]:
    """Construct an edit with a snapshot of the PR description."""
    return {"editedAt": edited, "diff": body, "deletedAt": edited if deleted else None}


def expect(actual: object, expected: object) -> None:
    """Raise a failure showing the result and expectation."""
    if actual != expected:
        message = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(message)


class ReconciliationTest(TestCase):
    """Check closure, body edit and checkpoint boundaries."""

    def test_removed_references_in_window(self) -> None:
        """Only references lost in the window can be removed, and current references win."""
        revisions = [
            revision(UNTIL, "Closes #1"),
            revision("2026-12-13T11:40:00Z", "Closes #2", deleted=True),
            revision(SINCE, "Closes #1\nCloses #3"),
            revision(BEFORE, "Closes #4"),
            revision("2026-12-13T10:00:00Z", "Closes #5"),
        ]
        dropped = removed_body_references(closing_pattern("o/r"), revisions, SINCE, UNTIL, "Closes #1")
        expect(dropped, {"3", "4"})

    def test_edit_after_window(self) -> None:
        """Leave a later edit for the next run."""
        revisions = [revision(UNTIL, ""), revision(BEFORE, "Closes #4")]
        expect(removed_body_references(closing_pattern("o/r"), revisions, SINCE, UNTIL, ""), set())

    def test_closed_and_merged(self) -> None:
        """Recover both the closure and preceding edit in the same window."""
        sync = Sync.__new__(Sync)
        sync.repo = "o/r"
        sync.closing = closing_pattern(sync.repo)
        pr = {
            "body": "Closes #4",
            "commits": {"nodes": [{"commit": {"message": "Closes #5"}}]},
            "closingIssuesReferences": {"nodes": []},
            "userContentEdits": {
                "nodes": [revision(SINCE, "Closes #4"), revision(BEFORE, "Closes #8")],
                "pageInfo": {"hasNextPage": False, "endCursor": None},
            },
        }
        for state, closed, expected in (
            ("CLOSED", SINCE, {"4", "5", "8"}),
            ("CLOSED", UNTIL, {"8"}),
            ("CLOSED", BEFORE, {"8"}),
            ("MERGED", SINCE, set()),
            ("OPEN", None, {"8"}),
        ):
            with self.subTest(state=state, closed=closed):
                sync.query = Mock(return_value=[pr | {"state": state, "closedAt": closed}])
                expect(sync.pr_changes("123", SINCE, UNTIL), expected)

    def test_entry_point_reconciles_only_unreferenced_issues(self) -> None:
        """The sync entry point sends recovered activity through the existing status rules."""
        sync = Sync.__new__(Sync)
        sync.repo = "o/r"
        sync.closing = closing_pattern(sync.repo)
        sync.issue_id = {"4": "issue-4", "5": "issue-5"}
        sync.current = dict.fromkeys(sync.issue_id, "In review")
        sync.labeled = set()
        sync.closed_status = set()
        sync.edits = script["Edits"](dry_run=True)
        sync.graphql = Mock(return_value={"state": "OPEN"})
        sync.open_prs = Mock(return_value=({"5"}, set()))
        sync.query = Mock(
            return_value=[
                {
                    "state": "CLOSED",
                    "closedAt": SINCE,
                    "body": "Closes #4\nCloses #5",
                    "commits": {"nodes": []},
                    "closingIssuesReferences": {"nodes": []},
                    "userContentEdits": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}},
                }
            ]
        )

        def list_updated_prs(*args: str) -> str:
            """The REST endpoint returns this closed PR only when queried for all states."""
            return "123\n" if "state=all" in args else ""

        out = io.StringIO()
        boundary = {
            "Sync": Mock(return_value=sync),
            "reconciliation_window": Mock(return_value=(SINCE, UNTIL)),
            "output": list_updated_prs,
        }
        with (
            patch.dict(sync_main.__globals__, boundary),
            patch.dict(os.environ, {"RECONCILE_PRS": "1", "GITHUB_RUN_ID": "93", "DRY_RUN": "1"}, clear=True),
            patch.object(sys, "argv", ["sync-issue-statuses.py", "o/r"]),
            redirect_stdout(out),
        ):
            expect(sync_main(), 0)
        expect(
            out.getvalue().splitlines(),
            [
                "Setting the status of #4 to Todo: pull request #123 no longer closes it",
                "  (dry run) set the status of #4 to Todo",
            ],
        )

    def test_skipped_signals_do_not_advance_checkpoint(self) -> None:
        """Require success of the only job before using a signal-triggered run as a checkpoint."""
        candidates = f"92\t{UNTIL}\n91\t{SINCE}\n"
        responses = [UNTIL, BEFORE, candidates, "", "102"]
        with patch.dict(reconciliation_window.__globals__, {"output": Mock(side_effect=responses)}):
            expect(reconciliation_window("o/r", "93"), (SINCE, UNTIL))

    def test_failed_first_run_preserves_bootstrap_window(self) -> None:
        """Begin an hour before the first attempt, even after the first attempt failed."""
        next_attempt = "2026-12-13T13:00:00Z"
        responses = [next_attempt, "", f"{next_attempt}\n{UNTIL}\n", "", ""]
        with patch.dict(reconciliation_window.__globals__, {"output": Mock(side_effect=responses)}):
            expect(reconciliation_window("o/r", "93"), (SINCE, next_attempt))

    def test_signal_can_checkpoint_before_first_successful_schedule(self) -> None:
        """An older successful signal remains eligible after failed scheduled attempts."""
        next_attempt = "2026-12-13T13:00:00Z"
        responses = [next_attempt, "", f"{next_attempt}\n{UNTIL}\n", f"{SINCE}\n", f"91\t{SINCE}\n", "102"]
        api = Mock(side_effect=responses)
        with patch.dict(reconciliation_window.__globals__, {"output": api}):
            expect(reconciliation_window("o/r", "93"), (SINCE, next_attempt))
        expect("created=>=2026-12-13T10:00:00Z" in api.call_args_list[4].args, expected=True)


if __name__ == "__main__":
    main()
