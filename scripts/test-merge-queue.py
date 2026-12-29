#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.5", "types-pyyaml==6.0.12.20261217"]
# ///
"""Check which step the merge queue takes for a pull request, and which pull request gets its turn."""

import heapq
import json
import os
import runpy
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import count, product
from pathlib import Path
from typing import Any, ClassVar, override
from unittest import TestCase, main
from unittest.mock import Mock, patch
from urllib.parse import unquote

import yaml
from lib.git import isolated_env, run_git

SCRIPTS = Path(__file__).resolve().parent
queue = runpy.run_path(str(SCRIPTS / "merge-queue.py"))
Check, GitHub, Kind, PullRequest, Status = (
    queue[name] for name in ("Check", "GitHub", "Kind", "PullRequest", "Status")
)
REVIEW, SKIP = queue["REVIEW_LABEL"], queue["SKIP_LABEL"]
REVIEW_CHECK = queue["REVIEW"]
PAIRS = json.loads(queue["PAIRS"].read_text(encoding="utf-8"))

NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)
LONG_AGO = queue["LONG_AGO"]
LINT, BUILD = ("Lint", 1), ("Build", 1)
REQUIRED = frozenset({LINT, BUILD, REVIEW_CHECK})
PASSED = {LINT: Check("SUCCESS"), BUILD: Check("SUCCESS")}
REVIEWED = PASSED | {REVIEW_CHECK: Check("SUCCESS")}


def status(step: str, minutes: int = 1) -> Any:  # noqa: ANN401 - the class is from the script
    """Return the status of the queue that was set some minutes ago."""
    return Status(queue.get(step, step), NOW - timedelta(minutes=minutes))


ACCEPTED = status("ACCEPTED")
ENABLED = NOW - timedelta(days=1)


def pull_request(number: int = 1, **changes: Any) -> Any:  # noqa: ANN401 - the fields have different types
    """Return a pull request in the queue that is up to date and has a new head."""
    pr = PullRequest(number=number, target="stable", branch=f"fix/{number}", head=f"head{number}", enabled=ENABLED)
    return replace(pr, **changes)


def requested(minutes: int = 1, first: int | None = None, **changes: Any) -> dict[str, Any]:  # noqa: ANN401 - as pull_request
    """Return the fields of a pull request whose review was requested some minutes ago, and maybe before."""
    times = sorted({first or minutes, minutes}, reverse=True)
    fields = {
        "status": status("REVIEWING", minutes),
        "requests": tuple(NOW - timedelta(minutes=time) for time in times),
        "labels": frozenset({REVIEW}),
        "checks": PASSED,
    }
    return fields | changes


def expect(actual: object, expected: object) -> None:
    """Raise a failure showing the result and expectation."""
    if actual != expected:
        message = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(message)


def conversation(*pending: dict[str, Any], opinions: tuple[Any, ...] = (), threads: tuple[Any, ...] = ()) -> Any:  # noqa: ANN401 - a response of GitHub
    """Return the reviews of a pull request in the form of a response of GitHub."""
    return {
        "id": "PR1",
        "latestOpinionatedReviews": {"nodes": list(opinions)},
        "reviews": {"nodes": list(pending)},
        "reviewThreads": {"nodes": list(threads)},
        "timelineItems": {"nodes": []},
    }


def next_steps(
    prs: list[Any],
    *,
    runs: Iterable[tuple[tuple[str, int], str, int]] = (),
    events: tuple[tuple[str, int], ...] = (),
    opinions: Iterable[dict[str, Any]] = (),
    confirmed: bool = True,
) -> list[str]:
    """Return the kinds of the steps that the queue takes for pull requests, from what GitHub reports.

    Each has the same check runs and labels that the owner has added, all with their minutes ago. The owner has maybe
    confirmed the head of the first one.
    """

    def ago(minutes: int) -> str:
        return (NOW - timedelta(minutes=minutes)).isoformat()

    checks = [
        {
            "name": name,
            "app": {"id": app},
            "conclusion": conclusion,
            "output": {"title": None},
            "started_at": ago(minutes),
            "completed_at": ago(minutes),
        }
        for (name, app), conclusion, minutes in runs
    ]
    owner = {"__typename": "User", "login": "owner"}
    labeled = [
        {"__typename": "LabeledEvent", "label": {"name": label}, "actor": owner, "createdAt": ago(minutes)}
        for label, minutes in events
    ]
    asked = (thread("T1", warning(prs[0].head), by="owner" if confirmed else None),)
    found = conversation(opinions=tuple(opinions), threads=asked) | {"timelineItems": {"nodes": labeled}}
    page = {"pullRequest": found}
    github = GitHub("o/r", PAIRS)
    steps: list[str] = []

    def pages(path: str) -> list[Any]:
        return [{"check_runs": checks} if "check-runs" in path else []]

    def take(_pr: object, step: Any) -> bool:  # noqa: ANN401 - the class is from the script
        steps.append(step.kind.name)
        return step.kind is not Kind.LEAVE

    with (
        patch.object(github, "pull_requests", return_value=prs),
        patch.object(github, "required", return_value=REQUIRED | {queue["GATE"]}),
        patch.object(github, "outdated", return_value=None),
        patch.object(github, "query", return_value=[page]),
        patch.object(github, "pages", side_effect=pages),
        patch.object(github, "clean"),
        patch.object(github, "changes", return_value=raw_changes("src/a.rs")),
        patch.object(github, "ask_about"),
        patch.object(github, "may_write", side_effect=lambda login: login == "owner"),
        patch.object(github, "take", side_effect=take),
        patch("builtins.print"),
    ):
        queue["advance"](github, ["stable"], dry_run=False, now=NOW)
    return steps


WARNING_CALLS = ("START_WARNING", "ADD_WARNING", "SUBMIT_WARNING", "DELETE_WARNING", "RESOLVE", "UNRESOLVE", "REPLY")


def raw_changes(*paths: str, modes: str = "100644 100644") -> dict[str, str]:
    """Return changed files in the form of git, with their former and their new mode."""
    return dict.fromkeys(paths, f":{modes} {'0' * 40} {'1' * 40} M")


def warning(head: str, target: str = "stable", **changes: Any) -> dict[str, Any]:  # noqa: ANN401 - as in the response of GitHub
    """Return a review with warnings of the queue about a head and a target."""
    author = {"__typename": "Bot", "login": "missionis"}
    body = f"Look.\n\n{queue['WARNING_MARK'].format(target)}"
    return {"state": "COMMENTED", "body": body, "author": author, "commit": {"oid": head}} | changes


def thread(name: str, review: Any, by: str | None = None, replies: tuple[Any, ...] = ()) -> dict[str, Any]:  # noqa: ANN401 - as in the response of GitHub
    """Return a conversation of a review, and maybe who has resolved it."""
    comments = {"nodes": [{"pullRequestReview": review}]}
    resolved = {"isResolved": bool(by), "resolvedBy": by and {"login": by}}
    return {"id": name, "comments": comments, "replies": {"nodes": list(replies)}} | resolved


@dataclass
class FakeRepository:
    """Holds pull requests and records the steps that the queue takes."""

    prs: list[Any] = field(default_factory=list)
    reason: str | None = None
    """Why every pull request needs an update."""
    broken: int = 0
    """The number of a pull request whose steps fail."""
    changed: int = 0
    """The number of a pull request that changes just before its step."""
    taken: list[tuple[int, str]] = field(default_factory=list)
    tidied: list[str] = field(default_factory=list)
    """What was brought up to date or cleaned at the end."""

    def pull_requests(self) -> list[Any]:
        """Return the open pull requests."""
        return [queue["classify"](pr, PAIRS) for pr in self.prs]

    def required(self, _branch: str) -> frozenset[tuple[str, int]]:
        """Return the required checks."""
        return REQUIRED

    def outdated(self, _pr: object) -> str | None:
        """Return why every pull request needs an update."""
        return self.reason

    def details(self, pr: Any, now: datetime) -> Any:  # noqa: ANN401 - the class is from the script
        """Return a pull request, which has its checks already."""
        expect(now, NOW)
        return pr

    def route(self, branch: str) -> list[str]:
        """Return the lines after a branch, with one release line before and one after stable."""
        if branch == "release/0.38":
            return ["develop"]
        lines = ["release/0.36", "stable", "develop"]
        return ["stable", "develop"] if branch == "master" else lines[lines.index(branch) + 1 :]

    def take(self, pr: Any, step: Any) -> bool:  # noqa: ANN401 - the classes are from the script
        """Record a step."""
        if pr.number == self.broken:
            raise queue["QueueError"]
        self.taken.append((pr.number, step.kind.name))
        return pr.number == self.changed or step.kind not in {Kind.LEAVE, Kind.DROP}

    def ask_about(self, pr: Any) -> None:  # noqa: ANN401 - the class is from the script
        """Record the conversations about a fork."""
        if pr.number == self.broken:
            raise queue["QueueError"]
        self.tidied.append(f"ask {pr.number}")

    def refresh(self, pr: Any, now: datetime) -> None:  # noqa: ANN401 - the class is from the script
        """Record the update of a comment."""
        expect(now, NOW)
        if pr.number == self.broken:
            raise queue["QueueError"]
        self.tidied.append(f"refresh {pr.number}")

    def clean(self, prs: list[Any]) -> None:
        """Record the cleaning."""
        self.tidied.append(f"clean {len(prs)}")


class StepTest(TestCase):
    """Check the next step for the pull request at the front."""

    def check(self, kind: str, *, behind: bool = False, **changes: Any) -> None:  # noqa: ANN401 - as pull_request
        """Check the kind of the next step."""
        step = queue["next_step"](
            pull_request(**changes), FakeRepository(reason="it is behind" if behind else None), REQUIRED, NOW
        )
        expect(step.kind, Kind[kind])

    def test_order_of_the_steps(self) -> None:
        """The branch is updated first, then come the checks, then the review, then the status."""
        self.check("UPDATE", behind=True)
        self.check("START_CHECKS")
        self.check("WAIT", status=status("CHECKING"))
        self.check("START_REVIEW", status=status("CHECKING"), checks=PASSED)
        self.check("WAIT", **requested())
        self.check("WAIT", **requested(checks=PASSED | {REVIEW_CHECK: Check("")}))
        self.check("ACCEPT", status=status("REVIEWING"), checks=REVIEWED)
        self.check("WAIT", status=ACCEPTED, checks=REVIEWED)

    def test_checks_that_have_passed_before(self) -> None:
        """When all checks have passed before auto-merge is enabled, the first run already goes on."""
        self.check("START_REVIEW", checks=PASSED)
        self.check("ACCEPT", checks=REVIEWED)
        self.check("ACCEPT", checks=PASSED, unreviewed=True)
        self.check("START_CHECKS", checks={LINT: Check("SUCCESS")})
        self.check("START_CHECKS", checks=PASSED | {BUILD: Check("")})

    def test_falling_behind(self) -> None:
        """A pull request that falls behind is updated even when it has been through everything."""
        self.check("UPDATE", behind=True, status=ACCEPTED, checks=REVIEWED)

    def test_forward_merge_that_falls_behind(self) -> None:
        """The workflow makes its own forward merges again, and the queue those that a person has resolved."""
        self.check("PARK", behind=True, forward=True, remade=True)
        self.check("UPDATE", behind=True, forward=True)

    def test_obstacles(self) -> None:
        """A pull request that needs its author leaves the queue."""
        self.check("LEAVE", open_threads=True)
        self.check("LEAVE", behind=True, fork=True)
        # The queue never pushes to a release line.
        for line in ("stable", "develop", "master", "release/0.36", "release/0.36.11"):
            self.check("LEAVE", behind=True, branch=line)
        self.check("LEAVE", status=ACCEPTED, checks=REVIEWED, open_threads=True)
        for conclusion in ("FAILURE", "TIMED_OUT"):
            with self.subTest(conclusion):
                failed = PASSED | {BUILD: Check(conclusion)}
                self.check("LEAVE", checks=failed)
                # The target may have solved it, so the checks of an outdated branch do not count.
                self.check("UPDATE", behind=True, checks=failed)

    def test_checks_that_do_not_block(self) -> None:
        """Neither a check that is not required nor one that a newer run has replaced takes a pull request out."""
        self.check("START_CHECKS", checks={("Optional", 1): Check("FAILURE")})
        self.check("WAIT", status=status("CHECKING"), checks=PASSED | {BUILD: Check("CANCELLED")})

    def test_cancelled_check(self) -> None:
        """A cancelled check takes a pull request out unless a newer run replaces it soon."""

        def ago(minutes: int) -> datetime:
            return NOW - timedelta(minutes=minutes)

        cancelled = Check("CANCELLED", ago(50), "", ago(40))
        lint = Check("SUCCESS", ago(50), "", ago(45))
        for kind, since, checks in (
            ("LEAVE", 60, {LINT: lint, BUILD: cancelled}),
            # It was cancelled before it could start.
            ("LEAVE", 60, {LINT: lint, BUILD: Check("CANCELLED", ago(40), "", ago(40))}),
            ("LEAVE", 60, {LINT: lint, BUILD: Check("CANCELLED", queue["NEVER"], "", ago(40))}),
            ("WAIT", 60, {LINT: lint, BUILD: Check("CANCELLED", ago(50), "", ago(5))}),
            ("WAIT", 60, {LINT: Check(""), BUILD: cancelled}),
            ("WAIT", 60, {LINT: Check("SUCCESS", ago(30), "", ago(10)), BUILD: cancelled}),
            # Another check that has started later is no sign of a newer run, because the jobs of one run start in turn.
            ("LEAVE", 60, {LINT: Check("SUCCESS", ago(30), "", ago(20)), BUILD: cancelled}),
            # It was cancelled before the queue has started the checks.
            ("WAIT", 5, {LINT: lint, BUILD: cancelled}),
        ):
            with self.subTest(kind=kind, since=since, checks=checks):
                self.check(kind, status=status("CHECKING", since), checks=checks)
        self.check("START_CHECKS", checks={LINT: lint, BUILD: cancelled})

    def test_missing_check_never_passes(self) -> None:
        """A required check without a result of its app is waited for, and then the pull request leaves."""
        checks = {LINT: Check("SUCCESS"), ("Build", 2): Check("SUCCESS"), REVIEW_CHECK: REVIEWED[REVIEW_CHECK]}
        self.check("WAIT", status=status("CHECKING"), checks=checks)
        self.check("LEAVE", status=status("CHECKING", minutes=200), checks=checks)

    def test_checks_that_do_not_start(self) -> None:
        """The others go on while no check starts, such as when the workflows of a fork wait for an approval."""
        self.check("WAIT", status=status("CHECKING"))
        self.check("PARK", status=status("CHECKING", minutes=20))
        before, after = NOW - timedelta(hours=1), NOW - timedelta(minutes=15)
        self.check("PARK", status=status("CHECKING", minutes=20), checks={LINT: Check("SUCCESS", before)})
        self.check("WAIT", status=status("CHECKING", minutes=20), checks={LINT: Check("", before)})
        self.check("WAIT", status=status("CHECKING", minutes=20), checks={LINT: Check("SUCCESS", after)})

    def test_check_that_runs_again(self) -> None:
        """A check that has passed and runs again holds up only the merge, with limits of its own."""

        def again(minutes: int, review: str = "SUCCESS") -> dict[tuple[str, int], object]:
            started = NOW - timedelta(minutes=minutes)
            return PASSED | {BUILD: Check("", started), REVIEW_CHECK: Check(review, NOW)}

        for step in ("REVIEWING", "ACCEPTED"):
            with self.subTest(step):
                self.check("WAIT", **requested(240, status=status(step, 240), checks=again(1)))
                self.check("LEAVE", **requested(240, status=status(step, 240), checks=again(200)))
        self.check("HOLD", **requested(checks=again(1, "NEUTRAL")))
        # The limit also counts while the review is late, which can take forever.
        self.check("LEAVE", **requested(checks=again(200, "NEUTRAL")))
        self.check("LEAVE", **requested(checks=again(200, "")))
        self.check(
            "WAIT", **requested(checks=PASSED | {BUILD: Check("", queue["NEVER"]), REVIEW_CHECK: Check("SUCCESS")})
        )
        self.check("START_CHECKS", **requested(checks={LINT: Check("SUCCESS"), REVIEW_CHECK: Check("SUCCESS")}))
        # Auto-merge gets its time after the end of the check.
        ended = {BUILD: Check("SUCCESS", LONG_AGO, "", NOW - timedelta(minutes=5))}
        self.check("WAIT", **requested(240, status=status("ACCEPTED", 240), checks=REVIEWED | ended))

    def test_accepted_but_not_merged(self) -> None:
        """A pull request that auto-merge cannot merge does not hold up the queue forever."""
        self.check("LEAVE", status=status("ACCEPTED", 40), checks=REVIEWED)

    def test_acceptance_of_a_regression(self) -> None:
        """A gate that has to run again because of its label is waited for, whatever its result was before."""
        gate = queue["GATE"]
        for conclusion, kind in (("", "WAIT"), ("SUCCESS", "START_REVIEW"), ("FAILURE", "LEAVE")):
            with self.subTest(conclusion):
                pr = pull_request(status=status("CHECKING"), checks=PASSED | {gate: Check(conclusion)})
                step = queue["next_step"](pr, FakeRepository(), REQUIRED | {gate}, NOW)
                expect(step.kind, Kind[kind])
                expect("perf-regression-accepted" in step.comment(), conclusion == "FAILURE")

    def test_fork(self) -> None:
        """The checks of a fork wait for the approval of its workflows, and it leaves without one of its last commit."""
        policy = queue["APPROVED"]
        ready: dict[str, Any] = {"fork": True, "checks": {policy: Check("SUCCESS")}, "asked": True, "acceptable": True}
        for checks in ({}, {policy: Check("")}):
            with self.subTest(checks=checks):
                self.check("PARK", fork=True, checks=checks, approved=True, acceptable=True)
        self.check("LEAVE", **ready)
        self.check("PARK", **ready | {"asked": False}, approved=True)
        self.check("START_CHECKS", **ready, approved=True)
        # Also when somebody takes the approval back later.
        self.check("LEAVE", **ready | {"checks": REVIEWED | ready["checks"]}, status=ACCEPTED)
        self.check("START_CHECKS", checks={})
        # Nothing starts a cancelled check again.
        for minutes, step in ((5, "PARK"), (20, "LEAVE")):
            cancelled = Check("CANCELLED", ended=NOW - timedelta(minutes=minutes))
            self.check(step, fork=True, checks={policy: cancelled}, approved=True, acceptable=True)

    def test_fork_that_changes_workflows(self) -> None:
        """The queue starts nothing for such a fork, whatever has been approved, and does not invite it back."""
        ready: dict[str, Any] = {"fork": True, "approved": True, "asked": True}
        policy = {queue["APPROVED"]: Check("SUCCESS")}
        # A missing or cancelled check starts nothing either.
        for checks in ({}, policy, policy | {BUILD: Check("CANCELLED")}, policy | REVIEWED):
            for state in (None, status("CHECKING"), status("REVIEWING"), ACCEPTED):
                with self.subTest(checks=checks, state=state):
                    self.check("LEAVE", **ready, checks=checks, status=state)
        self.check("START_CHECKS", **ready, checks=policy, acceptable=True)
        pr = pull_request(**ready)
        step = queue["next_step"](pr, FakeRepository(), REQUIRED, NOW)
        github = GitHub("o/r", PAIRS)
        with (
            patch.object(github, "comment") as comment,
            patch.object(github, "unchanged", return_value=True),
            patch.object(github, "set_status"),
            patch.object(github, "take_out", return_value=False),
        ):
            expect(github.take(pr, step), expected=False)
        text = comment.call_args.args[1]
        expect(("bring them over" in text, queue["BACK"] in text), (True, False))

    def test_changes_of_workflows(self) -> None:
        """Any file under .github counts, in each spelling that some computers take for the same."""
        for changed, expected in (
            (("src/a.rs",), True),
            (("src/a.github", "docs/.github/a.yml"), True),
            (("src/a.rs", ".github/workflows/a.yml"), False),
            ((".github/actions/a/run.sh",), False),
            ((".GitHub/workflows/a.yml",), False),
            ((".github",), False),
            # The changes are not known.
            ((), False),
        ):
            with self.subTest(changed=changed):
                expect(queue["acceptable"](raw_changes(*changed)), expected)

    def test_entering_again(self) -> None:
        """A pull request starts from the first step when auto-merge was enabled after its last one."""
        self.check("START_CHECKS", status=status("CHECKING", minutes=300), enabled=NOW - timedelta(minutes=5))

    def test_unfinished_leaving(self) -> None:
        """A pull request whose auto-merge could not be disabled is still taken out."""
        self.check("LEAVE", status=status("LEFT"), checks=REVIEWED)

    def test_waiting_for_a_review(self) -> None:
        """CodeRabbit is asked again and again, a person is told once, and the pull request never leaves for that."""
        for kind, minutes, first, conclusion in (
            ("HOLD", 1, 1, "NEUTRAL"),
            ("START_REVIEW", 16, 16, "NEUTRAL"),
            ("NOTIFY", 16, 61, "NEUTRAL"),
            ("WAIT", 1, 1, None),
            ("HOLD", 1, 17, None),
            ("NOTIFY", 16, 16, None),
            ("WAIT", 90, 90, ""),
            ("NOTIFY", 200, 200, ""),
        ):
            with self.subTest(kind=kind, minutes=minutes, first=first, conclusion=conclusion):
                checks = PASSED if conclusion is None else PASSED | {REVIEW_CHECK: Check(conclusion, NOW)}
                self.check(kind, **requested(minutes, first, checks=checks))
                if kind == "NOTIFY":
                    known = {"status": status("DELAYED"), "notified": True}
                    again = "HOLD" if conclusion == "" else "START_REVIEW"
                    self.check(again, **requested(minutes, first, checks=checks, **known))

    def test_review_from_before_the_request(self) -> None:
        """An old result is not an answer to the review that was just requested, but a finished review still counts."""
        old = NOW - timedelta(hours=2)
        for conclusion in ("FAILURE", "NEUTRAL", "SKIPPED"):
            with self.subTest(conclusion):
                self.check("WAIT", **requested(checks=PASSED | {REVIEW_CHECK: Check(conclusion, old)}))
        self.check("ACCEPT", **requested(checks=PASSED | {REVIEW_CHECK: Check("SUCCESS", old)}))

    def test_review_without_the_label(self) -> None:
        """The review is requested again without the label, whose removal can give a result as well."""
        self.check("START_REVIEW", **requested(labels=frozenset()))
        checks = PASSED | {REVIEW_CHECK: Check("SKIPPED", NOW, "Review skipped")}
        self.check("START_REVIEW", **requested(checks=checks, labels=frozenset()))

    def test_every_result_of_a_review(self) -> None:
        """Only a finished review or one with nothing left to do lets a pull request go on."""
        for conclusion, title, kind in (
            ("SUCCESS", "Finished", "ACCEPT"),
            ("SKIPPED", "No files to review", "ACCEPT"),
            ("SKIPPED", "Too many files to review", "LEAVE"),
            ("SKIPPED", "Review paused", "LEAVE"),
            ("SKIPPED", "", "LEAVE"),
            ("FAILURE", "Review failed", "LEAVE"),
            ("NEUTRAL", "Review rate limited", "HOLD"),
            ("", "Review in progress", "WAIT"),
        ):
            with self.subTest(conclusion=conclusion, title=title):
                self.check(kind, **requested(checks=PASSED | {REVIEW_CHECK: Check(conclusion, NOW, title)}))

    def test_accepted_without_a_review(self) -> None:
        """A pull request with nothing to review stays accepted, and leaves when auto-merge cannot merge it."""
        checks = PASSED | {REVIEW_CHECK: Check("SKIPPED", LONG_AGO, "No files to review")}
        self.check("WAIT", status=ACCEPTED, checks=checks)
        self.check("LEAVE", status=status("ACCEPTED", 40), checks=checks)

    def test_authors_without_a_review(self) -> None:
        """The pull requests of the bots that CodeRabbit ignores need no review, and those of all others do."""
        self.check("ACCEPT", status=status("CHECKING"), checks=PASSED, unreviewed=True)
        config = yaml.safe_load((SCRIPTS.parent / ".coderabbit.yaml").read_text(encoding="utf-8"))
        settings = config["reviews"]["auto_review"]
        ignored = {name.removesuffix("[bot]") for name in settings["ignore_usernames"]}
        expect(queue["UNREVIEWED"], ignored | {"renovate"})
        # Without automatic reviews, only the label of the queue starts one.
        if not settings.get("enabled", True):
            expect(settings["labels"], [queue["REVIEW_LABEL"]])
        node = {
            "number": 1,
            "isDraft": False,
            "baseRefName": "stable",
            "headRefName": "x",
            "headRefOid": "head1",
            "headRepository": {"id": "R1"},
            "isCrossRepository": False,
            "autoMergeRequest": None,
            "labels": {"nodes": []},
            "commits": {"nodes": []},
        }
        for kind, login, expected in (("Bot", "renovate", True), ("Bot", "agent", False), ("User", "renovate", False)):
            with self.subTest(kind=kind, login=login):
                pr = queue["parse"](node | {"author": {"__typename": kind, "login": login}})
                expect(pr.unreviewed, expected)
        # Neither a pull request without commits nor one whose repository is gone stops the queues.
        bare = queue["parse"](node | {"author": None, "headRepository": None, "commits": {"nodes": []}})
        expect(bare.status, None)


class CommentTest(TestCase):
    """Check what the comment about a pull request that leaves says."""

    @staticmethod
    def comment(**changes: Any) -> str:  # noqa: ANN401 - as pull_request
        """Return the comment for the next step of a pull request."""
        return str(queue["next_step"](pull_request(**changes), FakeRepository(), REQUIRED, NOW).comment("Come back."))

    def test_failed_checks(self) -> None:
        """Each failed check is a link to its page, and the comment tells whether the list can grow."""
        failed = {LINT: Check("FAILURE", url="https://example.test/lint"), BUILD: Check("TIMED_OUT")}
        text = self.comment(checks=failed)
        expect(
            text.startswith(f"> [!CAUTION]\n> **{queue['LEFT_COMMENT']}**\n\n**These checks failed:**\n\n"),
            expected=True,
        )
        expect("\n* Build\n* [Lint](https://example.test/lint)\n" in text, expected=True)
        expect(text.endswith("\n2. Come back."), expected=True)
        note = queue["UPDATED_NOTE"]
        expect(note in text, expected=False)
        # A check that is missing was maybe never started.
        expect(note in self.comment(checks={LINT: failed[LINT]}), expected=False)
        expect(note in self.comment(checks=failed | {LINT: Check("")}), expected=True)

    def test_other_reasons(self) -> None:
        """A reason without checks is a sentence, and comes with what to do about it."""
        text = self.comment(open_threads=True)
        expect("**Reason:** It has unresolved review threads." in text, expected=True)
        expect("1. Resolve the review threads.\n2. Come back." in text, expected=True)

    def test_sensitive_files(self) -> None:
        """Files that can run code outside the program are sensitive, and ordinary code and docs are not."""
        for path, kind in (
            (".github/workflows/ci.yml", "workflows"),
            (".markdownlint-cli2.mjs", "workflows"),
            ("cliff.toml", "workflows"),
            (".cargo/config.toml", "build"),
            ("build.rs", "build"),
            ("crates/heapopt/build.rs", "build"),
            ("nix/package.nix", "build"),
            ("Cargo.toml", "Dependencies"),
            ("crates/heapopt/Cargo.toml", "Dependencies"),
            ("AGENTS.md", "agents"),
            ("CONTRIBUTING.md", "agents"),
            ("docs/guidelines/commits.md", "agents"),
            (".mcp.json", "agents"),
            ("crates/heapopt/.claude/settings.json", "agents"),
            (".gitmodules", "Dependencies"),
            ("crates/heapopt/.cargo/config.toml", "build"),
            (".vscode/tasks.json", "agents"),
            # Most computers with macOS or Windows take these names for the usual ones.
            ("Build.rs", "build"),
            (".Cargo/Config.toml", "build"),
            ("Claude.md", "agents"),
            ("Scripts/a.py", "workflows"),
            ("cargo.toml", "Dependencies"),
            ("src/main.rs", None),
            ("docs/build.rs.md", None),
            ("some/new/place.rs", "unusual"),
        ):
            with self.subTest(path):
                found = [name for name, paths in queue["sensitive"](raw_changes(path)).items() if paths == [path]]
                expect([kind in name for name in found], [True] if kind else [])

    def test_files_that_are_not_ordinary(self) -> None:
        """Whatever is not known to be ordinary needs a look, so that no name gets past the list of sensitive ones."""
        same, new, deleted = "100644 100644", "000000 100644", "100644 000000"
        for path, modes, ordinary in (
            ("src/main.rs", same, True),
            ("crates/heapopt/tests/a-b/c.rs", new, True),
            ("src/testing/assets/fixtures/@base.log", new, True),
            ("docs/a.md", same, True),
            ("docs/a.md", deleted, True),
            ("etc/defaults/config.toml", same, True),
            ("README.md", same, True),
            # Names that macOS takes for AGENTS.md and justfile.
            ("crates/x/AGENT\u017f.md", new, False),
            ("ju\ufb06file", new, False),
            # A link in place of a directory of settings, and one that looks like code.
            (".cursor", "000000 120000", False),
            ("src/a.rs", "100644 120000", False),
            ("src/a.rs", "100644 100755", False),
            ("extra2", "000000 160000", False),
            # Tools and agents look for such files in any directory, under names that nobody can list.
            ("src/GEMINI.md", new, False),
            ("docs/AGENT.md", new, False),
            ("docs/llms.txt", new, False),
            ("docs/package.json", new, False),
            ("src/rust-toolchain.toml", new, False),
            ("src/rustfmt.toml", new, False),
            ("tests/pyproject.toml", new, False),
            ("tests/a.yaml", new, False),
            ("crates/x/.cursor/rules/a.mdc", same, False),
            ("src/.hidden/a.rs", same, False),
            ("GNUmakefile", same, False),
            ("tests/conftest.py", same, False),
            ("build/git_info.rs", same, False),
            ("docs/a.svg\n", same, False),
        ):
            with self.subTest(path=path, modes=modes):
                expect(not queue["sensitive"](raw_changes(path, modes=modes)), ordinary)

    def test_text_of_the_warnings(self) -> None:
        """Each sensitive file gets a conversation, or each kind of them when there are many."""
        few = queue["sensitive"](raw_changes("Cargo.toml", "build.rs", "src/a.rs", "scripts/a.py"))
        expect([path for path, _ in queue["warnings"](few, "URL")], ["scripts/a.py", "build.rs", "Cargo.toml"])
        many = queue["sensitive"](raw_changes("build.rs", *(f"scripts/{n:02}.py" for n in range(30))))
        found = queue["warnings"](many, "URL")
        expect([path for path, _ in found], ["scripts/00.py", "build.rs"])
        expect("[`scripts/19.py`](URL#diff-" in found[0][1] and "and 10 more" in found[0][1], expected=True)
        # The author chooses the names, so nothing but a plain name gets into the text.
        names = ["scripts/`@someone`.py", "scripts/x\n# Title"]
        text = queue["summary"](queue["sensitive"](raw_changes(*names)), pull_request(head="abc"), 3, "URL")
        expect(any(part in text for part in ("@someone", "# Title")), expected=False)
        expect("Commit: abc" in text and "Other changed files: 3." in text, expected=True)
        expect("sensitive" in text, expected=True)
        text = queue["summary"]({}, pull_request(), 1, "URL")
        expect("Each commit" in text and "sensitive" not in text, expected=True)
        # GitHub refuses a long text, so a long name is not shown.
        text = queue["summary"](queue["sensitive"](raw_changes("scripts/" + "x" * 4000)), pull_request(), 0, "URL")
        expect("a file with an unusual name" in text and "xx" not in text, expected=True)


class ReadTest(TestCase):
    """Check what the queue reads from the response of GitHub."""

    def test_latest_attempt_that_ran(self) -> None:
        """A later attempt replaces the result, but one that was skipped does not."""

        def attempt(name: str, conclusion: str | None, minute: int, app: int = 1) -> dict[str, object]:
            started = f"2026-12-27T10:0{minute}:00Z" if minute else None
            return {
                "name": name,
                "conclusion": conclusion,
                "output": {"title": None},
                "started_at": started,
                "app": {"id": app},
            }

        checks = queue["latest"](
            [
                attempt("Build", "success", 2),
                attempt("Build", "cancelled", 2),
                attempt("Build", "failure", 1),
                attempt("Build", "skipped", 3),
                attempt("Build", "failure", 4, app=2),
                attempt("Lint", "success", 1),
                attempt("Lint", None, 0),
                attempt("Test", "skipped", 1),
                attempt("CodeRabbit", "skipped", 1, app=REVIEW_CHECK[1]),
            ]
        )
        found = {key: check.conclusion for key, check in checks.items()}
        expect(found, {BUILD: "SUCCESS", ("Build", 2): "FAILURE", LINT: "", REVIEW_CHECK: "SKIPPED"})

        # A result for a removed label can come late, and hides nothing.
        answer = attempt("CodeRabbit", "skipped", 1, app=REVIEW_CHECK[1]) | {"output": {"title": "No files to review"}}
        late = attempt("CodeRabbit", "skipped", 2, app=REVIEW_CHECK[1]) | {"output": {"title": Simulation.NOT_ASKED}}
        expect(queue["latest"]([late, answer])[REVIEW_CHECK].title, "No files to review")
        expect(queue["latest"]([late]), {})

        for attempts, expected in (
            ((("success", 1), ("skipped", 2)), "SUCCESS"),
            ((("skipped", 2), ("success", 1)), "SUCCESS"),
            ((("neutral", 1), ("skipped", 2)), "SKIPPED"),
            ((("skipped", 1), ("neutral", 2)), "NEUTRAL"),
            ((("success", 1), ("failure", 2), ("skipped", 3)), "SKIPPED"),
            ((("success", 1), ("failure", 2)), "FAILURE"),
            # The result for a removed label comes late, while the review runs.
            (((None, 1), ("skipped", 2)), ""),
        ):
            with self.subTest(attempts=attempts):
                runs = [attempt("CodeRabbit", result, minute, app=REVIEW_CHECK[1]) for result, minute in attempts]
                expect(queue["latest"](runs)[REVIEW_CHECK].conclusion, expected)

    def test_every_page_counts(self) -> None:
        """A failed check, a status that stands for a check and an open thread are found on any page."""

        def pages(*args: str, **_: object) -> str:
            expect("--paginate" in args, expected=True)
            if args[1] == "graphql":
                threads = [{"nodes": [{"isResolved": resolved}]} for resolved in (True, False)]
                found = [conversation() | {"reviewThreads": page, "timelineItems": {"nodes": []}} for page in threads]
                return json.dumps([{"data": {"repository": {"pullRequest": page}}} for page in found])
            if "/statuses" in args[-1]:
                creator = {"type": "Bot", "login": "codecov[bot]"}
                item = {"created_at": "2026-12-27T10:00:00Z", "description": "No testable files", "creator": creator}
                contexts = ("codecov/patch", queue["STATUS"])
                return json.dumps([[item | {"context": context, "state": "success"}] for context in contexts])
            run = {"output": {"title": None}, "started_at": "2026-12-27T10:00:00Z", "app": {"id": 1}}
            results = (("Lint", "success"), ("Build", "failure"))
            return json.dumps(
                [{"check_runs": [run | {"name": name, "conclusion": result}]} for name, result in results]
            )

        with patch.dict(GitHub.take.__globals__, {"gh": pages, "app_id": {"codecov": 254}.get}):
            pr = GitHub("o/r", PAIRS).details(pull_request(), NOW)
        expect(pr.open_threads, expected=True)
        expect(sorted(pr.checks), [BUILD, LINT, ("codecov/patch", 254)])
        expect(pr.checks["codecov/patch", 254].conclusion, "SUCCESS")

    def test_impossible_date(self) -> None:
        """The author of a commit chooses its date, also one that Python cannot read, which must not stop the queue."""
        for date, expected in (("10000-01-01T00:00:00Z", queue["NEVER"]), (NOW.isoformat(), NOW)):
            node = Simulation.node(Simulated(1, Course()))
            node["commits"]["nodes"][0]["commit"]["committedDate"] = date
            with self.subTest(date):
                expect(queue["parse"](node).changed, expected)

    def test_last_change(self) -> None:
        """A merge that only brings a branch up to date is no change of a pull request."""

        def commit(minutes: int, parents: int) -> dict[str, object]:
            when = (NOW - timedelta(minutes=minutes)).isoformat()
            return {"commit": {"committedDate": when, "parents": {"totalCount": parents}, "status": None}}

        node = Simulation.node(Simulated(1, Course()))
        for commits, expected in (
            ([commit(30, 1), commit(20, 1), commit(10, 2)], NOW - timedelta(minutes=20)),
            ([commit(10, 2)], LONG_AGO),
            ([], LONG_AGO),
        ):
            with self.subTest(commits=commits):
                expect(queue["parse"](node | {"commits": {"nodes": commits}}).changed, expected)

    def test_gate_from_before_its_label(self) -> None:
        """A result of the gate that is older than its label counts as one that is on its way, but not for long."""
        gate, label = queue["GATE"], queue["ACCEPTANCE_LABEL"]
        prs = [pull_request(1, status=status("CHECKING", 60)), pull_request(2)]
        passed = ((LINT, "success", 50), (BUILD, "success", 50))
        for started, labeled, expected in (
            (50, 5, ["WAIT"]),
            (50, 12, ["WAIT"]),
            # It has not started again, so those behind it can go on.
            (50, 20, ["LEAVE", "START_CHECKS"]),
            (1, 5, ["START_REVIEW"]),
            (50, None, ["START_REVIEW"]),
        ):
            with self.subTest(started=started, labeled=labeled):
                events = ((label, labeled),) if labeled else ()
                steps = next_steps(prs, runs=(*passed, (gate, "success", started)), events=events)
                expect(steps, expected)

    def test_app_that_cannot_be_read(self) -> None:
        """Only a missing app has no id. Any other error must not make a result look missing."""
        app_id = queue["app_id"]
        for code, out, expected in (
            (0, '{"id": 254}', 254),
            (1, '{"message": "Not Found", "status": "404"}', None),
            (1, '{"message": "Bad Gateway", "status": "502"}', queue["QueueError"]),
            (1, "", queue["QueueError"]),
        ):
            app_id.cache_clear()
            self.addCleanup(app_id.cache_clear)
            answer = subprocess.CompletedProcess((), code, out)
            with self.subTest(out=out), patch.object(subprocess, "run", return_value=answer):
                try:
                    found = app_id("codecov")
                except queue["QueueError"] as failure:
                    found = type(failure)
                expect(found, expected)

    def test_notes_of_others(self) -> None:
        """The status belongs to the commit, so only a note about the same pull request and target counts."""
        for number, target, expected in ((1, "stable", True), (2, "stable", False), (1, "develop", False)):
            with self.subTest(number=number, target=target):
                item = {"context": queue["STATUS"], "created_at": NOW.isoformat()}
                item["description"] = queue["note"](number, target, queue["REVIEWING"])
                expect(bool(queue["with_history"](pull_request(), [item]).requests), expected)
                pr = Simulation.node(Simulated(1, Course(), statuses=[item]))
                expect(queue["parse"](pr).step, queue["REVIEWING"] if expected else "")
        expect(queue["noted_step"]("#12 into stable: x", 1, "stable"), None)

    def test_history_of_the_review(self) -> None:
        """The requests and the comment count from the time when auto-merge was enabled."""

        def item(minutes: int, step: str, context: str = queue["STATUS"]) -> dict[str, str]:
            when = NOW - timedelta(minutes=minutes)
            text = queue["note"](1, "stable", queue[step])
            return {"context": context, "description": text, "created_at": when.isoformat()}

        before, first, second = item(90, "REVIEWING"), item(50, "REVIEWING"), item(20, "REVIEWING")
        pr = pull_request(enabled=NOW - timedelta(hours=1))
        others = [item(90, "DELAYED"), item(10, "REVIEWING", "Other"), item(5, "CHECKING")]
        found = queue["with_history"](pr, [second, first, before, *others])
        expect(found.requests, tuple(NOW - timedelta(minutes=minutes) for minutes in (50, 20)))
        expect(found.notified, expected=False)
        expect(queue["with_history"](pr, [first, item(5, "DELAYED")]).notified, expected=True)

    def test_who_may_skip_the_review(self) -> None:
        """Only a person with write access can decide to skip the review, and the last one to add the label counts."""

        def labeled(login: str, kind: str = "User", label: str = SKIP) -> dict[str, object]:
            actor = {"__typename": kind, "login": login}
            return {
                "__typename": "LabeledEvent",
                "createdAt": NOW.isoformat(),
                "label": {"name": label},
                "actor": actor,
            }

        roles = {"owner": "admin", "writer": "write", "reader": "read"}
        for events, expected in (
            ([labeled("owner")], True),
            ([labeled("reader"), labeled("writer")], True),
            ([labeled("writer"), labeled("reader")], False),
            ([labeled("reader"), labeled("owner", label=REVIEW)], False),
            ([labeled("owner", kind="Bot")], False),
            ([labeled("owner") | {"actor": None}], False),
            ([], False),
        ):
            with self.subTest(events=events):
                github = GitHub("o/r", PAIRS)
                removed = [event | {"__typename": "UnlabeledEvent", "actor": None} for event in events]

                def lookup(path: str) -> dict[str, str]:
                    return {"permission": roles[path.split("/")[-2]]}

                with patch.dict(GitHub.take.__globals__, {"lookup": lookup}):
                    expect(github.skipped([*events, *removed]), expected)

    def test_forward_merges(self) -> None:
        """Only the branches of forward merges into the target of the pull request are taken for such."""
        for branch, target, expected in (
            ("merge/master-into-stable", "stable", (True, True)),
            ("merge/conflict-master-into-stable-1-1", "stable", (True, False)),
            ("merge/manual-master-into-stable/name", "stable", (True, False)),
            ("merge/release-0.36-into-stable", "stable", (True, False)),
            ("merge/release-0.36-into-release-0.37", "release/0.37", (True, False)),
            ("merge/stable-into-develop", "develop", (True, True)),
            ("merge/stable-into-develop", "stable", (False, False)),
            ("merge/something", "stable", (False, False)),
        ):
            with self.subTest(branch=branch, target=target):
                pr = queue["classify"](pull_request(branch=branch, target=target), PAIRS)
                expect((pr.forward, pr.remade), expected)
        pr = queue["classify"](pull_request(branch="merge/master-into-stable", fork=True), PAIRS)
        expect(pr.forward, expected=False)


class AdvanceTest(TestCase):
    """Check which pull requests a run acts on."""

    def check(
        self, prs: list[Any], expected: list[tuple[int, str]], *, dry_run: bool = False, broken: int = 0, skip: int = 0
    ) -> None:
        """Check the steps that a run takes, and that it fails only when one of them does."""
        repository = FakeRepository(prs, broken=broken)
        with patch("builtins.print"):
            result = queue["advance"](repository, ["stable", "develop", "release/*"], dry_run=dry_run, now=NOW)
        expect(result.fine, not broken)
        expect([step for step in repository.taken if step[0] != skip], expected)

    def test_order_of_the_queue(self) -> None:
        """Only ready pull requests with auto-merge are queued, and the first one keeps the others waiting."""
        first = pull_request(3, enabled=ENABLED - timedelta(days=1))
        others = [pull_request(1, enabled=None), pull_request(2, draft=True), pull_request(4)]
        self.check([*others, first], [(3, "START_CHECKS")])
        self.check(others, [(4, "START_CHECKS")])

    def test_queue_of_each_branch(self) -> None:
        """The branches do not wait for each other, and only those that match have a queue."""
        targets = ("stable", "stable", "develop", "release/0.36.11", "feature/x")
        prs = [pull_request(number, target=target) for number, target in enumerate(targets, start=1)]
        self.check(prs, [(3, "START_CHECKS"), (4, "START_CHECKS"), (1, "START_CHECKS")])

    def test_next_one_after_leaving(self) -> None:
        """The next pull request gets its turn at once when the first one leaves."""
        self.check([pull_request(1, open_threads=True), pull_request(2)], [(1, "LEAVE"), (2, "START_CHECKS")])

    def test_rate_limit_lets_others_go_on(self) -> None:
        """Only pull requests that need no review go ahead of one that waits for CodeRabbit."""
        others = [pull_request(2), pull_request(3, unreviewed=True), pull_request(4, unreviewed=True)]
        refused = PASSED | {REVIEW_CHECK: Check("NEUTRAL", NOW)}
        for kind, minutes, first in (("HOLD", 1, 1), ("NOTIFY", 16, 70), ("START_REVIEW", 16, 16)):
            with self.subTest(kind):
                waiting = pull_request(1, **requested(minutes, first, checks=refused))
                self.check([waiting, *others], [(1, kind), (3, "START_CHECKS")])
        # A review that runs is not disturbed.
        self.check([pull_request(1, **requested()), *others], [(1, "WAIT")])

    def test_checks_that_do_not_start(self) -> None:
        """A pull request whose checks do not start lets all others go on."""
        parked = pull_request(1, status=status("CHECKING", 20))
        self.check([parked, pull_request(2)], [(1, "PARK"), (2, "START_CHECKS")])

    def test_same_commits_twice(self) -> None:
        """Only a pull request whose forward merges reach the targets of the others stays, and else none does."""
        for targets, expected in (
            (("develop", "stable"), [(1, "DROP"), (2, "START_CHECKS")]),
            (("develop", "stable", "release/0.36"), [(1, "DROP"), (2, "DROP"), (3, "START_CHECKS")]),
            # No forward merge connects these lines, so an update for one would bring its commits to the other.
            (("stable", "release/0.38"), [(1, "DROP"), (2, "DROP")]),
            (("release/0.38", "master"), [(1, "DROP")]),
        ):
            for branches in (("x",) * 3, ("a", "b", "c")):
                with self.subTest(targets=targets, branches=branches):
                    pairs = zip(targets, branches, strict=False)
                    prs = [
                        pull_request(number, target=target, branch=branch, head="same")
                        for number, (target, branch) in enumerate(pairs, 1)
                    ]
                    self.check(prs, expected)
        # Without auto-merge, the other one counts only when it has the same branch, which nobody else can use.
        first = pull_request(1, target="develop", branch="x", head="same")
        other = pull_request(2, branch="x", head="same", enabled=None)
        self.check([first, other], [(1, "DROP")])
        self.check([first, replace(other, repository="fork", fork=True)], [(1, "START_CHECKS")])
        # Of two into the same line, one stays.
        twins = [pull_request(number, branch=f"x{number}", head="same") for number in (1, 2)]
        self.check(twins, [(2, "DROP"), (1, "START_CHECKS")])

    def test_same_commits_that_stay(self) -> None:
        """While a pull request cannot be taken out, the one with the same commits does not go on, but others do."""
        rivals = [pull_request(1, target="develop", branch="x", head="same"), pull_request(2, branch="x", head="same")]
        for broken, changed in ((1, 0), (0, 1)):
            with self.subTest(broken=broken, changed=changed), patch("builtins.print"):
                repository = FakeRepository([*rivals, pull_request(3)], broken=broken, changed=changed)
                result = queue["advance"](repository, ["stable", "develop"], dry_run=False, now=NOW)
                expect([number for number, _ in repository.taken if number != 1], [3])
                expect(result.waiting, expected=True)

    def test_route_that_cannot_be_read(self) -> None:
        """A failure to compare two pull requests holds up only these."""
        prs = [pull_request(1, target="develop", branch="x"), pull_request(2, branch="x"), pull_request(3)]
        repository = FakeRepository(prs)
        with patch.object(repository, "route", side_effect=queue["GitError"]), patch("builtins.print"):
            result = queue["advance"](repository, ["stable", "develop"], dry_run=False, now=NOW)
        expect((repository.taken, result.fine, result.waiting), ([(3, "START_CHECKS")], False, True))

    def test_pull_request_that_changes(self) -> None:
        """A pull request that has just changed keeps its place, and a later run looks at it again."""
        repository = FakeRepository([pull_request(1, open_threads=True), pull_request(2)], changed=1)
        with patch("builtins.print"):
            result = queue["advance"](repository, ["stable"], dry_run=False, now=NOW)
        expect((repository.taken, result.waiting), ([(1, "LEAVE")], True))

    def test_need_for_a_later_run(self) -> None:
        """A later run is needed as long as a pull request is left, or when the run could not find out."""
        for prs, broken, expected in (
            ([], 0, False),
            ([pull_request(1, enabled=None)], 0, False),
            ([pull_request(1, open_threads=True)], 0, False),
            ([pull_request(1, open_threads=True)], 1, True),
            ([pull_request(1)], 0, True),
            ([pull_request(1, open_threads=True), pull_request(2)], 0, True),
        ):
            with self.subTest(prs=[pr.number for pr in prs], broken=broken), patch("builtins.print"):
                repository = FakeRepository(prs, broken=broken)
                result = queue["advance"](repository, ["stable"], dry_run=False, now=NOW)
                expect(result.waiting, expected)

    def test_forward_merge_goes_first(self) -> None:
        """A forward merge goes before the others, also when one of them has started already."""
        started = pull_request(1, status=status("CHECKING"), enabled=ENABLED - timedelta(days=1))
        merge = pull_request(2, branch="merge/manual-master-into-stable/name")
        self.check([started, merge], [(2, "START_CHECKS")])
        self.check([started, replace(merge, enabled=None)], [(1, "WAIT")])

    def test_new_commit_goes_last(self) -> None:
        """A pull request with a new commit goes behind those that were there before."""
        prs = [pull_request(1, changed=NOW), pull_request(2), pull_request(3, enabled=NOW - timedelta(hours=1))]
        self.check(prs, [(2, "START_CHECKS")])
        self.check([prs[0], replace(prs[2], draft=True)], [(1, "START_CHECKS")])

    def test_end_of_a_run(self) -> None:
        """Those that have left recently get a last look, and an error with one of them holds up nothing."""
        left = [
            pull_request(1, enabled=None, status=status("LEFT")),
            pull_request(2, enabled=None, status=status("LEFT", minutes=200)),
            pull_request(3, enabled=None, status=status("CHECKING")),
            pull_request(4, enabled=None, status=status("LEFT")),
        ]
        # The timer brings another try, because maybe no check is left whose end starts a run.
        for broken, expected, fine, waiting in (
            (0, ["refresh 1", "refresh 4", "clean 4"], True, False),
            (1, ["refresh 4", "clean 4"], False, True),
        ):
            repository = FakeRepository(left, broken=broken)
            with self.subTest(broken=broken), patch("builtins.print"):
                result = queue["advance"](repository, ["stable"], dry_run=False, now=NOW)
                expect((repository.tidied, result.fine, result.waiting), (expected, fine, waiting))
                queue["advance"](repository, ["stable"], dry_run=True, now=NOW)
                expect(repository.tidied, expected)

    def test_forks_are_looked_at_last(self) -> None:
        """All forks get their conversations, also outside a queue, but many of them do not hold up the queues."""
        prs = [pull_request(1, fork=True, target="master", enabled=None), pull_request(2, fork=True, draft=True)]
        for broken, expected in ((0, ["clean 3", "ask 1", "ask 2"]), (1, ["clean 3", "ask 2"])):
            repository = FakeRepository([*prs, pull_request(3)], broken=broken)
            with self.subTest(broken=broken), patch("builtins.print"):
                result = queue["advance"](repository, ["stable"], dry_run=False, now=NOW)
            expect((repository.tidied, result.fine), (expected, not broken))
            expect(repository.taken, [(3, "START_CHECKS")])

    def test_queues_come_before_forks(self) -> None:
        """The queues have taken their steps when the first fork is looked at, because a run has a time limit."""
        repository = FakeRepository([pull_request(1, fork=True, enabled=None), pull_request(2)])
        steps: list[list[tuple[int, str]]] = []
        with (
            patch("builtins.print"),
            patch.object(repository, "ask_about", side_effect=lambda _: steps.append([*repository.taken])),
        ):
            queue["advance"](repository, ["stable"], dry_run=False, now=NOW)
        expect(steps, [[(2, "START_CHECKS")]])

    def test_one_that_is_back_is_left_alone(self) -> None:
        """The comment about a pull request that somebody has put back is not updated any more."""
        repository = FakeRepository([pull_request(1, status=status("LEFT"), enabled=NOW)])
        with patch("builtins.print"):
            queue["advance"](repository, ["stable"], dry_run=False, now=NOW)
        expect(repository.tidied, ["clean 1"])

    def test_failed_step(self) -> None:
        """A pull request whose step fails does not hold up the others."""
        self.check([pull_request(1), pull_request(2)], [(2, "START_CHECKS")], broken=1)

    def test_coming_back(self) -> None:
        """A bot cannot put a pull request back that left, as Renovate would do again and again, but a person can."""
        left = pull_request(1, status=status("LEFT"), enabled=NOW)
        self.check([replace(left, enabled_by_bot=True)], [])
        self.check([replace(left, enabled_by_bot=True, status=None)], [(1, "START_CHECKS")])
        self.check([left], [(1, "START_CHECKS")])

    def test_dry_run(self) -> None:
        """A dry run changes nothing."""
        self.check([pull_request(1), pull_request(2, target="develop")], [], dry_run=True)


class WriteTest(TestCase):
    """Check what the queue writes to GitHub."""

    @staticmethod
    def calls(
        step: str,
        *,
        now: dict[str, object] | None = None,
        comments: list[dict[str, object]] | None = None,
        fail: str = "",
        **changes: Any,  # noqa: ANN401 - as pull_request
    ) -> list[str]:
        """Return the calls of a step that write, each shortened to its path and values, until one fails."""
        calls: list[str] = []

        def record(*args: str, env: dict[str, str] | None = None) -> str:
            if "graphql" in args:
                enabled = {"enabledAt": ENABLED.isoformat()}
                state = {"headRefOid": "head1", "baseRefName": "stable", "state": "OPEN", "autoMergeRequest": enabled}
                return json.dumps([{"data": {"repository": {"pullRequest": state | (now or {})}}}])
            if "--slurp" in args:
                return json.dumps([comments or []])
            suffix = " as the lander" if env and "lander" in env["GH_TOKEN"] else ""
            shown = [arg.removeprefix("repos/o/r/") for arg in args[1:] if arg not in {"api", "--silent", "-f"}]
            call = " ".join(shown) + suffix
            if fail and fail in call:
                raise SystemExit(1)
            calls.append(call)
            return ""

        github = GitHub("o/r", PAIRS)
        environment = patch.dict(os.environ, {"AUTOMERGE_TOKEN": "lander"})
        with (
            environment,
            patch.dict(GitHub.take.__globals__, {"output": record}),
            patch.object(github, "required", return_value=REQUIRED),
            patch.object(github, "start_branch", side_effect=lambda pr, again: calls.append(f"push {pr.head} {again}")),
            patch("builtins.print"),
        ):
            try:
                github.take(pull_request(**changes), queue["Step"](Kind[step], "it is red"))
            except queue["QueueError"]:
                expect(bool(fail), expected=True)
        return calls

    def test_starting_things_once(self) -> None:
        """Only missing or cancelled checks need a push, and a label has to go first for another review."""
        pending = "statuses/head1 state=pending context=PR / Queue description=#1 into stable: Waiting for the "
        # The status comes last, so that the next run starts the checks when this one could not.
        started = ["push head1 True", f"{pending}checks"]
        for checks, expected in (
            ({}, started),
            ({LINT: Check("SUCCESS")}, started),
            # The missing one can still come after the one that runs, which needs the branch.
            ({LINT: Check("")}, ["push head1 False", *started[1:]]),
            ({LINT: Check(""), BUILD: Check("CANCELLED")}, ["push head1 False", *started[1:]]),
            (PASSED | {BUILD: Check("CANCELLED")}, started),
            (PASSED | {BUILD: Check("")}, started[1:]),
            (PASSED | {BUILD: Check("FAILURE")}, started[1:]),
            (PASSED, started[1:]),
        ):
            with self.subTest(checks=checks):
                expect(self.calls("START_CHECKS", checks=checks), expected)
        expect(self.calls("START_CHECKS", now={"headRefOid": "newer"}), [])
        add = f"issues/1/labels labels[]={REVIEW}"
        expect(self.calls("START_REVIEW"), [f"{pending}review", add])
        remove = "issues/1/labels/queue%3A%20review --method DELETE"
        labels = frozenset({REVIEW})
        # The status from before auto-merge was enabled again could let the pull request merge without the review.
        for old in (None, status("ACCEPTED", 2 * 24 * 60), status("LEFT", 2 * 24 * 60)):
            with self.subTest(old=old):
                expect(self.calls("START_REVIEW", labels=labels, status=old), [f"{pending}checks", remove])
        expect(self.calls("START_REVIEW", labels=labels, status=status("CHECKING")), [remove])
        for labels in (frozenset(), frozenset({REVIEW})):
            running = self.calls("START_REVIEW", checks={REVIEW_CHECK: Check("")}, labels=labels)
            expect(running, [f"{pending}review"])

    def test_accepting(self) -> None:
        """The status that lets a pull request merge is set at the end."""
        accepted = "statuses/head1 state=success context=PR / Queue description=#1 into stable: "
        expect(self.calls("ACCEPT"), [accepted + queue["ACCEPTED"]])

    def test_pull_request_that_changed(self) -> None:
        """A pull request neither merges nor leaves because of what it was before somebody has changed it."""
        changes: list[dict[str, object]] = [
            {"headRefOid": "newer"},
            {"baseRefName": "develop"},
            {"state": "MERGED"},
            {"autoMergeRequest": None},
            # Somebody has put it back since.
            {"autoMergeRequest": {"enabledAt": NOW.isoformat()}},
        ]
        for step, now in product(("ACCEPT", "LEAVE", "DROP"), changes):
            with self.subTest(step=step, now=now):
                expect(self.calls(step, now=now), [])

    def test_leaving(self) -> None:
        """Auto-merge is disabled last, so that the next run finishes what a failed one could not."""
        labels = frozenset({REVIEW})
        remove, disable = "issues/1/labels/queue%3A%20review --method DELETE", "pr merge 1 --repo o/r --disable-auto"
        left, comment, *rest = self.calls("LEAVE", labels=labels)
        expect("**Reason:** It is red." in comment, expected=True)
        expect(left, f"statuses/head1 state=failure context=PR / Queue description=#1 into stable: {queue['LEFT']}")
        expect(rest, [remove, f"{disable} as the lander"])
        for fail in ("comments", "statuses", "DELETE"):
            with self.subTest(fail):
                expect(any(disable in call for call in self.calls("LEAVE", fail=fail, labels=labels)), expected=False)
        # Without the status, nothing says that it left.
        expect(self.calls("LEAVE", fail="statuses", labels=labels), [])
        # The next run writes the comment only when the one that set the status could not.
        by_bot: dict[str, object] = {"body": comment.partition("body=")[2], "user": {"login": "missionis[bot]"}}
        expect(self.calls("LEAVE", labels=labels, status=status("LEFT"), comments=[by_bot]), rest)
        late, *finished = self.calls("LEAVE", labels=labels, status=status("LEFT"))
        expect(("comments" in late, finished), (True, rest))
        # The other pull request with the same head keeps the status, whatever it says.
        comment, *others = self.calls("DROP", labels=labels, status=status("LEFT"))
        expect("comments" in comment, expected=True)
        expect(others, rest)
        # A comment whose run then failed is not repeated.
        for step, expected in (("LEAVE", [left, *rest]), ("DROP", rest)):
            text = next(call for call in self.calls(step, labels=labels) if "body=" in call).partition("body=")[2]
            found: list[dict[str, object]] = [{"body": text, "user": {"login": "missionis[bot]"}}]
            expect(self.calls(step, labels=labels, comments=found), expected)
            # Another reason needs another comment.
            found[0]["body"] = text.replace("It is red", "It is blue")
            expect(len(self.calls(step, labels=labels, comments=found)), len(expected) + 1)

    def test_list_that_grows(self) -> None:
        """The comment about a pull request that has left gets the checks that fail later, and only that comment."""
        first = {LINT: Check("FAILURE"), BUILD: Check("")}
        text = queue["next_step"](pull_request(checks=first), FakeRepository(), REQUIRED, NOW).comment(queue["BACK"])
        ours = {"id": 7, "body": text, "user": {"login": "missionis[bot]"}}
        for comment, checks, expected in (
            (ours, first | {BUILD: Check("FAILURE")}, 1),
            (ours, first | {BUILD: Check("SUCCESS")}, 1),
            (ours, first, 0),
            (ours, PASSED, 0),
            (ours | {"user": {"login": "other[bot]"}}, first | {BUILD: Check("FAILURE")}, 0),
            (ours | {"body": text.replace(queue["UPDATED_NOTE"], "")}, first | {BUILD: Check("FAILURE")}, 0),
        ):
            github = GitHub("o/r", PAIRS)
            pr = pull_request(enabled=None, status=status("LEFT"), checks=checks)
            with (
                self.subTest(comment=comment, checks=checks),
                patch.object(github, "pages", return_value=[[comment]]),
                patch.object(github, "checked", return_value=(pr, [])),
                patch.object(github, "required", return_value=REQUIRED),
                patch.object(github, "write") as write,
            ):
                github.refresh(pr, NOW)
                expect([call.args[0] for call in write.call_args_list], ["issues/comments/7"] * expected)
                failed = checks.get(BUILD, PASSED[BUILD]).conclusion == "FAILURE"
                expect(any("* Build" in str(call.args) for call in write.call_args_list), bool(expected) and failed)

    def test_late_review(self) -> None:
        """The person who enabled auto-merge is told once, and the owner when it was a bot."""
        github = GitHub("o/r", PAIRS)
        mark = {"body": queue["DELAYED_MARK"], "user": {"login": "missionis[bot]"}}
        for enabler, comments, person in (
            ({"enabled_by": "someone"}, [mark | {"body": "Other"}], "@someone "),
            ({"enabled_by": "lander", "enabled_by_bot": True}, [mark | {"user": {"login": "someone"}}], "@o "),
            ({"enabled_by": "someone"}, [mark], ""),
        ):
            pages = patch.dict(GitHub.take.__globals__, {"gh": lambda *_, found=comments: json.dumps([[], found])})
            with self.subTest(enabler=enabler, comments=comments), pages, patch.object(github, "write") as write:
                github.take(pull_request(**enabler), queue["Step"](Kind.NOTIFY, "it is late"))
                calls = [" ".join(call.args) for call in write.call_args_list]
                expect([call.split("body=")[1].startswith(person) for call in calls[:-1]], [True] if person else [])
                expect(queue["DELAYED"] in calls[-1], expected=True)


@dataclass
class Course:
    """What happens to a pull request in a simulation."""

    checks: str = "success"
    """The result of the checks, or what happens to them otherwise."""
    answers: tuple[str, ...] = ("success",)
    """How CodeRabbit answers each request. The last answer repeats."""
    moves: int = 0
    """How often the target moves while the queue works on the pull request."""
    skip: int | None = None
    """The number of minutes after which a maintainer decides to skip the review."""
    removal: float | None = 0.1
    """How many minutes after the removal of its label CodeRabbit reports a skipped review, if it does."""
    rerun: int | None = None
    """The number of minutes after which somebody starts a check again."""
    gate: bool = True
    """Whether each label starts a check again, as the performance gate does."""
    mergeable: bool = True
    """Whether auto-merge can merge the pull request once it is accepted."""


@dataclass
class Simulated:
    """A pull request in a simulation."""

    number: int
    course: Course
    author: str = "someone"
    labels: set[str] = field(default_factory=set)
    base: int = 0
    """The state of the target that the head contains."""
    head: int = 0
    asked: int = 0
    enabled: bool = True
    merged: bool = False
    runs: list[dict[str, Any]] = field(default_factory=list)
    """The checks of the head."""
    statuses: list[dict[str, Any]] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)

    @property
    def sha(self) -> str:
        """The name of the head."""
        return f"{self.number}-{self.head}"


# mypy cannot follow the base class, which is loaded from the script at run time.
class Simulation(GitHub):  # type: ignore[misc, valid-type]
    """Runs the queue against a model of GitHub, CodeRabbit and time.

    Only the calls to GitHub and git are replaced, so the queue itself runs as it is.
    """

    ANSWERS: ClassVar[dict[str, tuple[str, str]]] = {
        "success": ("success", "Review completed"),
        "nothing": ("skipped", queue["NOTHING_TO_REVIEW"]),
        "too many": ("skipped", "Too many files to review"),
        "error": ("failure", "Review failed"),
        "refused": ("neutral", "Review rate limited"),
    }
    NOT_ASKED = "Review skipped: excluded by label configuration"
    # Those after which the queue has to ask again.
    ENDLESS = ("refused", "silent", "stuck")
    # The hours that everything but an endless wait may take, unless something happens later. The results of an endless
    # wait pile up, so each further hour makes the tests much slower.
    HOURS = 10

    def __init__(self, *courses: Course, hours: int = HOURS) -> None:
        """Put a pull request of a person for each course into the queue, and one of Renovate behind them."""
        super().__init__("owner/repo", PAIRS)
        self.end = NOW + timedelta(hours=hours)
        self.now = NOW
        self.target = 0
        self.prs = {number: Simulated(number, course) for number, course in enumerate(courses, start=1)}
        self.renovate = Simulated(len(courses) + 1, Course(), author="renovate")
        self.prs[self.renovate.number] = self.renovate
        self.order = count()
        self.events: list[tuple[datetime, int, Callable[[], object]]] = []
        for pr in self.prs.values():
            if pr.course.skip is not None:
                self.after(pr.course.skip, partial(pr.labels.add, SKIP))
            if pr.course.rerun is not None:
                self.after(pr.course.rerun, partial(self.start_again, pr))
            for move in range(pr.course.moves):
                self.after(25 + 40 * move, self.move)

    def after(self, minutes: float, action: Callable[[], object]) -> None:
        """Let something happen later."""
        heapq.heappush(self.events, (self.now + timedelta(minutes=minutes), next(self.order), action))

    def move(self) -> None:
        """Let another pull request merge outside the queue."""
        self.target += 1

    def play(self) -> None:
        """Run the queue after each event and by its timer, until nothing is left or the time is over."""
        timer: datetime | None = self.now
        while timer or self.events:
            following = self.events[0][0] if self.events else None
            if following and (timer is None or following <= timer):
                self.now, _, action = heapq.heappop(self.events)
                action()
            elif timer:
                self.now, timer = timer, None
            if self.now > self.end:
                return
            result = queue["advance"](self, ["stable"], dry_run=False, now=self.now)
            expect(result.fine, expected=True)
            self.merge()
            if result.waiting and timer is None:
                timer = self.now + timedelta(minutes=15, seconds=20)

    def merge(self) -> None:
        """Merge what auto-merge can merge."""
        for pr in self.prs.values():
            accepted = pr.statuses and pr.statuses[-1]["state"] == "success"
            if pr.enabled and accepted and pr.base == self.target and pr.course.mergeable:
                pr.enabled, pr.merged = False, True
                self.move()
                self.after(1, lambda: None)

    def report(self, pr: Simulated, key: tuple[str, int], conclusion: str | None, title: str = "") -> dict[str, Any]:
        """Add a result of a check to the head of a pull request."""
        run = {
            "name": key[0],
            "app": {"id": key[1]},
            "conclusion": conclusion,
            "output": {"title": title},
            "started_at": self.now.isoformat(),
            "completed_at": self.now.isoformat() if conclusion else None,
        }
        # GitHub lists the newest first.
        pr.runs.insert(0, run)
        return run

    def finish(self, run: dict[str, Any], conclusion: str, title: str = "") -> None:
        """End a check that runs."""
        run.update(conclusion=conclusion, output={"title": title}, completed_at=self.now.isoformat())

    def start_checks_of(self, pr: Simulated) -> None:
        """Run the checks of the head as the course of the pull request says."""
        lint = self.report(pr, LINT, None)
        self.after(5, partial(self.finish, lint, "success"))
        if pr.course.checks == "missing":
            return
        build = self.report(pr, BUILD, None)
        if pr.course.checks != "replaced":
            self.after(30, partial(self.finish, build, pr.course.checks))
            return
        self.after(6, partial(self.finish, build, "cancelled"))

        def again() -> None:
            run = self.report(pr, BUILD, None)
            self.after(30, partial(self.finish, run, "success"))

        self.after(8, again)

    def pass_gate(self, pr: Simulated) -> None:
        """Start a quick check again because of a label."""
        if pr.course.gate and any(run["name"] == LINT[0] and run["conclusion"] for run in pr.runs):
            self.after(12, partial(self.finish, self.report(pr, LINT, None), "success"))

    def start_again(self, pr: Simulated) -> None:
        """Start a check again that has finished."""
        if pr.enabled and any(run["name"] == BUILD[0] and run["conclusion"] for run in pr.runs):
            self.after(30, partial(self.finish, self.report(pr, BUILD, None), "success"))

    def review(self, pr: Simulated) -> None:
        """Answer a request for a review as the course of the pull request says."""
        answer = pr.course.answers[min(pr.asked, len(pr.course.answers) - 1)]
        pr.asked += 1
        if answer == "silent":
            return
        run = self.report(pr, REVIEW_CHECK, None)
        if answer != "stuck":
            self.after(10 if answer == "success" else 0.5, partial(self.finish, run, *self.ANSWERS[answer]))

    @override
    def write(self, path: str, *args: str) -> None:
        """Change the state of a pull request."""
        kind, name, *rest = path.split("/")
        fields = dict(arg.split("=", 1) for arg in args if "=" in arg)
        if kind == "statuses":
            pr = next(pr for pr in self.prs.values() if pr.sha == name)
            pr.statuses.append(fields | {"created_at": self.now.isoformat(), "creator": {"type": "Bot"}})
            return
        pr = self.prs[int(name)]
        if rest == ["comments"]:
            pr.comments.append(fields["body"])
        elif "DELETE" in args:
            label = unquote(rest[1])
            pr.labels.remove(label)
            self.after(0.1, partial(self.pass_gate, pr))
            if label == REVIEW and pr.course.removal:
                self.after(pr.course.removal, partial(self.report, pr, REVIEW_CHECK, "skipped", self.NOT_ASKED))
        else:
            label = fields["labels[]"]
            expect(label in pr.labels, expected=False)
            pr.labels.add(label)
            self.after(0.1, partial(self.pass_gate, pr))
            self.after(0.1, partial(self.review, pr))

    @override
    def start_branch(self, pr: Any, *, again: bool) -> None:
        """Start the checks as a push to the branch of the queue does."""
        self.after(0.1, partial(self.start_checks_of, self.prs[pr.number]))

    @override
    def pages(self, path: str) -> list[Any]:
        """Return the checks, statuses or comments of a pull request."""
        kind, name, what = path.partition("?")[0].split("/")
        if kind == "issues":
            return [[{"body": body, "user": {"login": "missionis[bot]"}} for body in self.prs[int(name)].comments]]
        pr = next(pr for pr in self.prs.values() if pr.sha == name)
        return [{"check_runs": pr.runs}] if what == "check-runs" else [pr.statuses]

    @override
    def query(self, query: str, *fields: str) -> list[dict[str, Any]]:
        """Return the pull requests, their review threads or those who added a label."""
        if query == queue["CURRENT"]:
            pr = self.prs[int(fields[-1].removeprefix("number="))]
            request = {"enabledAt": ENABLED.isoformat()} if pr.enabled else None
            found = {"state": "OPEN", "headRefOid": pr.sha, "baseRefName": "stable", "autoMergeRequest": request}
            return [{"pullRequest": found}]
        if query == queue["REVIEWS"]:
            return [{"pullRequest": conversation()}]
        if query == queue["LABELED"]:
            event = {"__typename": "LabeledEvent", "createdAt": self.now.isoformat(), "label": {"name": SKIP}}
            event["actor"] = {"__typename": "User", "login": "owner"}
            return [{"pullRequest": {"timelineItems": {"nodes": [event]}}}]
        return [{"pullRequests": {"nodes": [self.node(pr) for pr in self.prs.values() if not pr.merged]}}]

    @staticmethod
    def node(pr: Simulated) -> dict[str, Any]:
        """Return a pull request in the form of a response of GitHub."""
        kind = "Bot" if pr.author == "renovate" else "User"
        last = pr.statuses[-1] if pr.statuses else None
        context = last and last | {"createdAt": last["created_at"]}
        enabled = {"enabledAt": ENABLED.isoformat(), "enabledBy": {"__typename": kind, "login": pr.author}}
        return {
            "number": pr.number,
            "isDraft": False,
            "author": {"__typename": kind, "login": pr.author},
            "baseRefName": "stable",
            "headRefName": f"fix/{pr.number}",
            "headRefOid": pr.sha,
            "headRepository": {"id": "R1"},
            "isCrossRepository": False,
            "autoMergeRequest": enabled if pr.enabled else None,
            "labels": {"nodes": [{"name": label} for label in pr.labels]},
            "commits": {
                "nodes": [
                    {
                        "commit": {
                            "committedDate": LONG_AGO.isoformat(),
                            "parents": {"totalCount": 1},
                            "status": last and {"context": context},
                        }
                    }
                ]
            },
        }

    @override
    def may_write(self, login: str) -> bool:
        """Tell whether a person may write, as the one who added a label may."""
        return login == "owner"

    @override
    def required(self, branch: str) -> frozenset[tuple[str, int]]:
        """Return the required checks."""
        return REQUIRED

    @override
    def outdated(self, pr: Any) -> str | None:
        """Tell whether the target has moved."""
        return None if self.prs[pr.number].base == self.target else "it is behind"

    @override
    def clean(self, prs: Any) -> None:
        """There are no branches."""

    @override
    def update(self, pr: Any) -> None:
        """Give a pull request a new head."""
        self.remove_labels(pr, REVIEW)
        found = self.prs[pr.number]
        found.base, found.head, found.runs, found.statuses = self.target, found.head + 1, [], []

    @override
    def disable_auto_merge(self, pr: Any) -> None:
        """Take a pull request out of the queue."""
        self.prs[pr.number].enabled = False


class SimulationTest(TestCase):
    """Check whole ways of pull requests through the queue, whatever GitHub and CodeRabbit do."""

    def check(self, *courses: Course, hours: int = Simulation.HOURS) -> None:
        """Play the courses together and check how each pull request ends."""
        simulation = Simulation(*courses, hours=hours)
        with patch("builtins.print"):
            simulation.play()
        expect(simulation.renovate.merged, expected=True)
        for number, course in enumerate(courses, start=1):
            self.check_end(simulation.prs[number], course, waiting=len(courses) == 1)

    @staticmethod
    def check_end(pr: Simulated, course: Course, *, waiting: bool) -> None:
        """Check that a pull request has merged, left or waits, as its course allows."""
        # A finished review is never asked for again, unless the target has moved.
        if course.answers == ("success",) and not course.moves and waiting:
            expect(pr.asked <= 1, expected=True)
        used = course.answers[: pr.asked] + course.answers[-1:] * (pr.asked - len(course.answers))
        late, left = (sum(text in body for body in pr.comments) for text in (queue["DELAYED_MARK"], "left the merge"))
        expect(late <= 1, expected=True)
        if pr.merged:
            expect(left, 0)
            expect(course.checks in {"success", "replaced"} and course.mergeable, expected=True)
            expect(course.skip is not None or used[-1] in {"success", "nothing"}, expected=True)
        elif not pr.enabled:
            expect(left, 1)
            bad = course.checks not in {"success", "replaced"} or not course.mergeable
            expect(bad or used[-1] in {"too many", "error"}, expected=True)
        elif waiting:
            # Only a review can take forever, unless a maintainer has decided to skip it, and somebody knows of it.
            expect((course.skip, used[-1] in Simulation.ENDLESS, late), (None, True, 1))

    @staticmethod
    def answers(depth: int) -> Iterator[tuple[str, ...]]:
        """Return all sequences of answers of CodeRabbit in which the queue has to ask again up to so many times."""
        for answer in Simulation.ANSWERS.keys() - set(Simulation.ENDLESS):
            yield (answer,)
        for answer in Simulation.ENDLESS:
            if depth == 0:
                yield (answer,)
            else:
                yield from ((answer, *rest) for rest in SimulationTest.answers(depth - 1))

    def test_every_course(self) -> None:
        """Each pull request merges only when it may, leaves for a reason, or waits for a review that is late."""
        for answers in self.answers(2):
            for moves, skip, removal, mergeable in product((0, 1, 3), (None, 20, 100), (None, 0.1, 5), (True, False)):
                course = Course("success", answers, moves, skip, removal, mergeable=mergeable)
                with self.subTest(course):
                    self.check(course)

    def test_check_that_runs_again(self) -> None:
        """A check that somebody starts again, however late, does not take a pull request out."""
        for answers, rerun in product(self.answers(1), (35, 45, 100, 300, 450, 700)):
            course = Course(answers=answers, rerun=rerun)
            with self.subTest(course):
                self.check(course, hours=16)

    def test_checks_of_every_kind(self) -> None:
        """Failed, cancelled and missing checks take a pull request out, and replaced ones do not."""
        for checks, moves in product(("failure", "timed_out", "cancelled", "replaced", "missing"), (0, 1, 3)):
            course = Course(checks, moves=moves)
            with self.subTest(course):
                self.check(course)

    def test_pull_requests_together(self) -> None:
        """Pull requests of any kind do not keep each other from merging."""
        kinds = [Course(answers=answers) for answers in self.answers(1)]
        kinds += [Course(checks) for checks in ("failure", "cancelled", "missing")]
        for first, second in product(kinds, repeat=2):
            with self.subTest(first=first, second=second):
                self.check(first, second)


class WorkflowTest(TestCase):
    """Check when the workflow starts a timer and the next run."""

    def run_step(self, job: str, name: str, gh: str, **variables: str) -> tuple[int, str, list[str]]:
        """Run a step with a stand-in for gh, and return its exit status, its output and the calls of gh."""
        workflow = yaml.safe_load((SCRIPTS.parent / ".github/workflows/merge-queue.yml").read_text(encoding="utf-8"))
        script = next(step["run"] for step in workflow["jobs"][job]["steps"] if step.get("name") == name)
        with tempfile.TemporaryDirectory() as temp:
            calls, result = Path(temp) / "calls", Path(temp) / "output"
            result.touch()
            for program, text in (("gh", f'echo "$@" >> "{calls}"\n{gh}'), ("sleep", "")):
                path = Path(temp) / program
                path.write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8")
                path.chmod(0o755)
            fixed = {"PATH": f"{temp}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(result), "CALLS": str(calls)}
            environment = os.environ | fixed | {"GITHUB_REPOSITORY": "o/r", "GITHUB_REF_NAME": "other"} | variables
            command = ["bash", "-e", "-c", script]
            proc = subprocess.run(command, check=False, env=environment, stdout=subprocess.DEVNULL)
            made = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
            return proc.returncode, result.read_text(encoding="utf-8"), made

    def test_timer(self) -> None:
        """No timer starts only when the queues are surely empty or another one waits surely."""
        for waiting, gh, expected in (
            ("false", "echo 0", "timer=none\n"),
            ("true", "echo 1", "timer=waits\n"),
            ("true", "echo 0", ""),
            ("true", "exit 1", ""),
            ("", "echo 0", ""),
        ):
            with self.subTest(waiting=waiting, gh=gh):
                code, result, _ = self.run_step("advance", "Check whether no timer is needed", gh, WAITING=waiting)
                expect((code, result), (0, expected))

    def test_step_that_hangs(self) -> None:
        """A step that hangs fails before the limit of the job cancels it, because no timer follows a cancelled job."""
        workflow = yaml.safe_load((SCRIPTS.parent / ".github/workflows/merge-queue.yml").read_text(encoding="utf-8"))
        job = workflow["jobs"]["advance"]
        # Without a limit, a step can take the six hours that GitHub allows. The job also needs some time of its own.
        limits = [step.get("timeout-minutes", 360) for step in job["steps"]]
        expect(sum(limits) + 5 <= job["timeout-minutes"], expected=True)

    def test_next_run(self) -> None:
        """The next run starts on the default branch, also after failed requests, but never without a wait timer."""
        first = """[ "$(wc -l < "$CALLS")" -gt 1 ] || { echo '{"status":"502"}'; exit 1; }"""
        for gh, code, runs in (
            ("echo 15", 0, 1),
            (f"{first}; echo 15", 0, 1),
            ("echo 0", 1, 0),
            (f"{first}; echo 0", 1, 0),
            ("exit 1", 1, 0),
            ('[ "$1" = api ] && echo 15 || [ "$(wc -l < "$CALLS")" -gt 3 ]', 0, 3),
        ):
            with self.subTest(gh=gh):
                found, _, calls = self.run_step("timer", "Start the next run", gh, DEFAULT_BRANCH="trunk")
                expect((found, sum(call.startswith("workflow run") for call in calls)), (code, runs))
                expect(sum("--ref trunk " in call for call in calls), runs)


class UpdateTest(TestCase):
    """Check the update of a branch, in a new repository."""

    @override
    def setUp(self) -> None:
        """Make a remote whose target branch has moved to the next version, and a shallow clone of it."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.remote, clone = Path(temp.name) / "remote", Path(temp.name) / "clone"
        self.remote.mkdir()
        run_git(self.remote, "init", "--quiet", "--initial-branch=stable")
        self.bump("0.1.0-alpha.3")
        run_git(self.remote, "switch", "--quiet", "--create", "fix/1")
        self.head = self.commit("src/change.rs")
        run_git(self.remote, "switch", "--quiet", "--create", "source", "stable")
        self.source = self.commit("source")
        run_git(self.remote, "switch", "--quiet", "stable")
        self.target = self.bump("0.1.0-alpha.4")
        run_git(self.remote, "clone", "--quiet", "--depth=1", self.remote.as_uri(), str(clone))
        environment = patch.dict(
            os.environ, isolated_env() | {"GIT_AUTHOR_NAME": "queue", "GIT_COMMITTER_NAME": "queue"}, clear=True
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(clone)
        self.clone = clone

    def commit(self, name: str, text: str = "") -> str:
        """Commit a file in the remote and return the commit."""
        path = self.remote / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text or f"{name}\n", encoding="utf-8")
        run_git(self.remote, "add", "--all")
        run_git(self.remote, "commit", "--quiet", "--message", name)
        return run_git(self.remote, "rev-parse", "HEAD").strip()

    def bump(self, version: str, dependencies: str = "") -> str:
        """Commit a version of the workspace in the remote and return the commit."""
        manifest = f'[workspace.package]\nedition = "2024"\nversion = "{version}"\n\n[dependencies]\n{dependencies}'
        lock = "".join(
            f'[[package]]\nname = "{name}"\nversion = "{number}"\n\n'
            for name, number in (("fswap", "0.1.0"), ("hl", version))
        )
        (self.remote / "Cargo.lock").write_text(lock, encoding="utf-8")
        return self.commit("Cargo.toml", manifest)

    def version(self, revision: str) -> list[str]:
        """Return the lines with a version of the manifest and the lock file at a revision of the remote."""
        files = (run_git(self.remote, "show", f"{revision}:{name}") for name in ("Cargo.toml", "Cargo.lock"))
        return [line.split('"')[1] for text in files for line in text.splitlines() if line.startswith("version")]

    @staticmethod
    def push(pr: Any, *, unchanged: bool = True) -> None:  # noqa: ANN401 - the class is from the script
        """Update the branch of a pull request, which GitHub shows as unchanged or not."""
        github = GitHub("o/r", PAIRS)
        with patch.object(github, "unchanged", return_value=unchanged):
            github.update(pr)

    def update(self, branch: str, head: str, **changes: Any) -> list[str]:  # noqa: ANN401 - as pull_request
        """Update a pull request until it is up to date, and return the reasons for which it leaves."""
        github = GitHub("o/r", PAIRS)
        pr = pull_request(branch=branch, head=head, **changes)
        with (
            patch.object(github, "leave") as leave,
            patch.object(github, "unchanged", return_value=True),
            patch("builtins.print"),
        ):
            step = queue["branch_step"](pr, github)
            if step:
                github.take(pr, step)
            if step and step.kind is Kind.UPDATE:
                # The update leaves nothing to do, so that the pull request goes on to its checks.
                updated = replace(pr, head=run_git(self.remote, "rev-parse", branch).strip())
                expect(queue["branch_step"](updated, github), None)
        return [call.args[1].reason for call in leave.call_args_list]

    def test_version_of_a_change(self) -> None:
        """A change of the program gets the next version of its target, unless it brings an allowed one."""
        for name, target, version, expected in (
            ("src/app.rs", "stable", "", "0.1.0-alpha.5"),
            ("src/app.rs", "stable", "0.1.0-alpha.5", "0.1.0-alpha.5"),
            ("src/app.rs", "stable", "0.1.0-alpha.7", "0.1.0-alpha.5"),
            ("src/app.rs", "stable", "0.1.0-alpha.3", "0.1.0-alpha.5"),
            ("src/app.rs", "develop", "0.2.0-alpha.1", "0.2.0-alpha.1"),
            ("src/app.rs", "develop", "1.0.0-alpha.1", "1.0.0-alpha.1"),
            ("src/testing/assets/index/golden.txt", "stable", "", "0.1.0-alpha.5"),
            ("src/app/tests.rs", "stable", "", "0.1.0-alpha.4"),
            ("docs/x.md", "stable", "", "0.1.0-alpha.4"),
            ("src/app.rs", "master", "", "0.1.0-alpha.4"),
        ):
            with self.subTest(name=name, target=target, version=version):
                for branch in ("master", "develop"):
                    run_git(self.remote, "branch", "--force", branch, self.target)
                run_git(self.remote, "switch", "--quiet", "--force-create", "topic", self.target)
                head = self.commit(name, f"{name} {target} {version}\n")
                if version:
                    head = self.bump(version)
                run_git(self.remote, "switch", "--quiet", "stable")
                expect(self.update("topic", head, target=target), [])
                expect(self.version("topic"), [expected, "0.1.0", expected])

    def test_versions_that_are_allowed(self) -> None:
        """A pull request can bring only the next version, and to develop also the first of a larger release."""
        bad = queue["ContentError"]
        for own, line, stable, develop in (
            ("0.36.9-alpha.9", "0.36.9-alpha.8", "0.36.9-alpha.9", "0.36.9-alpha.9"),
            ("0.36.9-alpha.12", "0.36.9-alpha.8", "0.36.9-alpha.9", "0.36.9-alpha.9"),
            ("0.36.9-alpha.1", "0.36.8", "0.36.9-alpha.1", "0.36.9-alpha.1"),
            ("0.36.9-alpha.4", "0.36.8", "0.36.9-alpha.1", "0.36.9-alpha.1"),
            ("0.37.0-alpha.1", "0.36.8", bad, "0.37.0-alpha.1"),
            ("0.37.0-alpha.1", "0.36.9-alpha.8", bad, "0.37.0-alpha.1"),
            ("1.0.0-alpha.1", "0.37.0-alpha.90", bad, "1.0.0-alpha.1"),
            ("2.0.0-alpha.1", "1.3.0-alpha.4", bad, "2.0.0-alpha.1"),
            # The release after one that is not out yet, a release, and steps that leave something out.
            ("0.36.10-alpha.1", "0.36.9-alpha.8", bad, bad),
            ("0.36.10-alpha.1", "0.36.8", bad, bad),
            ("0.36.9", "0.36.9-alpha.8", bad, bad),
            ("0.37.0-alpha.2", "0.36.9-alpha.8", bad, bad),
            ("0.37.1-alpha.1", "0.36.9-alpha.8", bad, bad),
            ("0.38.0-alpha.1", "0.36.9-alpha.8", bad, bad),
            ("99.0.0", "0.36.9-alpha.8", bad, bad),
        ):
            for target, expected in (("stable", stable), ("release/0.36", stable), ("develop", develop)):
                with self.subTest(own=own, line=line, target=target):
                    try:
                        found = queue["chosen_version"](own, line, target)
                    except bad:
                        found = bad
                    expect(found, expected)

    def test_version_that_is_not_allowed(self) -> None:
        """The pull request leaves, and the comment names the versions that it can have, but not its own."""
        run_git(self.remote, "branch", "--force", "develop", self.target)
        message = "its version is no next step from that of its target branch, which can be"
        for target, allowed in (
            ("stable", "0.1.0-alpha.5"),
            ("develop", "0.1.0-alpha.5 or 0.2.0-alpha.1 or 1.0.0-alpha.1"),
        ):
            with self.subTest(target=target):
                run_git(self.remote, "switch", "--quiet", "--force-create", "topic", self.target)
                head = self.bump("99.0.0")
                run_git(self.remote, "switch", "--quiet", "stable")
                expect(self.update("topic", head, target=target), [f"{message} {allowed}"])

    def test_reason_for_another_version(self) -> None:
        """The reason fits a pull request without a new version as well as one with a wrong number."""
        for version in ("", "0.1.0-alpha.7"):
            with self.subTest(version=version):
                run_git(self.remote, "switch", "--quiet", "--force-create", "topic", self.target)
                head = self.bump(version) if version else self.commit("src/app.rs")
                run_git(self.remote, "switch", "--quiet", "stable")
                reason = GitHub("o/r", PAIRS).outdated(pull_request(branch="topic", head=head))
                expect(reason, "it needs the next version of its target branch")

    def test_first_version_after_a_release(self) -> None:
        """After a release, a change gets the first pre-release of the next patch."""
        released = self.bump("0.1.0")
        run_git(self.remote, "switch", "--quiet", "--create", "topic")
        head = self.commit("build.rs")
        run_git(self.remote, "switch", "--quiet", "stable")
        expect(self.update("topic", head), [])
        expect(self.version("topic")[0], "0.1.1-alpha.1")
        # The merge keeps the change of the version out of the message of a squash merge.
        expect(run_git(self.remote, "log", "-1", "--format=%P", "topic").split(), [head, released])

    def test_equal_bumps(self) -> None:
        """A change whose bump the target has reached in the meantime gets another version."""
        run_git(self.remote, "switch", "--quiet", "fix/1")
        self.commit("src/app.rs")
        head = self.bump("0.1.0-alpha.4")
        run_git(self.remote, "switch", "--quiet", "stable")
        expect(self.update("fix/1", head), [])
        expect(self.version("fix/1")[0], "0.1.0-alpha.5")

    def test_coming_back_after_a_bump(self) -> None:
        """The version that the queue has set does not conflict when the target has moved on by more than one."""
        run_git(self.remote, "switch", "--quiet", "--create", "topic")
        head = self.commit("src/app.rs")
        run_git(self.remote, "switch", "--quiet", "stable")
        expect(self.update("topic", head), [])
        expect(self.version("topic")[0], "0.1.0-alpha.5")
        self.bump("0.1.0-alpha.6")
        expect(self.update("topic", run_git(self.remote, "rev-parse", "topic").strip()), [])
        expect(self.version("topic"), ["0.1.0-alpha.7", "0.1.0", "0.1.0-alpha.7"])

    def test_version_without_an_order(self) -> None:
        """A version that the queue cannot order takes only its pull request out, also when it is up to date."""
        run_git(self.remote, "switch", "--quiet", "--create", "topic")
        head = self.bump("0.1.0-rc.1")
        run_git(self.remote, "switch", "--quiet", "stable")
        expect(
            self.update("topic", head), ["the queue cannot tell the order of its version or that of its target branch"]
        )

    def test_manifest_that_no_parser_accepts(self) -> None:
        """A manifest that breaks the parser takes only its pull request out as well."""
        for line in ("a = " + "1" * 5000, "a = " + "[" * 100000):
            with self.subTest(line=line[:10]):
                run_git(self.remote, "switch", "--quiet", "--force-create", "topic", "stable")
                head = self.bump("0.1.0-alpha.5", line)
                run_git(self.remote, "switch", "--quiet", "stable")
                [reason] = self.update("topic", head)
                expect("Cargo.toml is not valid" in reason, expected=True)
        run_git(self.remote, "switch", "--quiet", "--force-create", "topic", "stable")
        head = self.bump("1" * 5000 + ".0.0")
        run_git(self.remote, "switch", "--quiet", "stable")
        [reason] = self.update("topic", head)
        expect("cannot tell the order" in reason, expected=True)

    def test_route(self) -> None:
        """The route of the forward merges comes from the pairs and the versions of the lines."""
        for branch, version in (("release/0.0", "0.0.3"), ("release/0.2", "0.2.0"), ("develop", "0.3.0-alpha.1")):
            run_git(self.remote, "switch", "--quiet", "--create", branch, "stable")
            self.bump(version)
        for branch, expected in (
            ("master", ["stable", "develop"]),
            ("stable", ["develop"]),
            ("develop", []),
            ("release/0.0", ["stable", "develop"]),
            ("release/0.2", ["develop"]),
            ("release/9.9", []),
            ("feature/x", []),
        ):
            with self.subTest(branch), patch("builtins.print"):
                expect(GitHub("o/r", PAIRS).route(branch), expected)
        # Without a version of stable, nothing tells where the forward merges of an older release go.
        run_git(self.remote, "switch", "--quiet", "stable")
        for manifest in ("[package]\n", 'workspace = "x"\n', "["):
            self.commit("Cargo.toml", manifest)
            with self.subTest(manifest), patch("builtins.print"):
                expect(GitHub("o/r", PAIRS).route("release/0.0"), [])

    def test_merges_of_the_workflow(self) -> None:
        """The queue leaves the merges of the forward-merge workflow alone, and only sees whether they are behind."""
        run_git(self.remote, "switch", "--quiet", "--create", "topic")
        head = self.commit("src/app.rs")
        run_git(self.remote, "switch", "--quiet", "stable")
        pr = pull_request(branch="topic", head=head, forward=True, remade=True)
        expect(GitHub("o/r", PAIRS).outdated(pr), None)
        self.commit("other")
        expect(GitHub("o/r", PAIRS).outdated(pr) is not None, expected=True)

    def test_manifest_that_does_not_merge(self) -> None:
        """A clean merge that gives an invalid manifest takes only its pull request out."""
        lines = 'a = "1"\n\n\n\n\n\nm = "1"\n'
        self.bump("0.1.0-alpha.4", lines)
        run_git(self.remote, "switch", "--quiet", "--create", "topic")
        head = self.bump("0.1.0-alpha.4", f'{lines}z = "1"\n')
        run_git(self.remote, "switch", "--quiet", "stable")
        self.bump("0.1.0-alpha.4", f'z = "1"\n{lines}')
        reasons = self.update("topic", head)
        expect(["not valid" in reason for reason in reasons], [True])
        expect(run_git(self.remote, "rev-parse", "topic").strip(), head)

    def test_update(self) -> None:
        """An update merges the target into the branch and leaves the work tree alone."""
        self.push(pull_request(1, head=self.head))
        expect(run_git(self.remote, "log", "-1", "--format=%P", "fix/1").split(), [self.head, self.target])
        expect(run_git(self.remote, "log", "-1", "--format=%an, %cn", "fix/1").strip(), "test, queue")
        files = run_git(self.remote, "ls-tree", "--name-only", "fix/1").split()
        expect(files, ["Cargo.lock", "Cargo.toml", "src"])
        expect((self.clone / "src/change.rs").exists(), expected=False)

    def test_pull_request_that_changed(self) -> None:
        """The branch of a pull request that has just left the queue, or has another target, is not updated."""
        self.push(pull_request(1, head=self.head), unchanged=False)
        expect(run_git(self.remote, "rev-parse", "fix/1").strip(), self.head)

    def branches(self) -> dict[str, str]:
        """Return the branches of the queue in the remote with their commits."""
        lines = run_git(self.remote, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads/queue/")
        return dict(line.split(" ") for line in lines.splitlines())

    def test_branch_of_the_queue(self) -> None:
        """The branch gets exactly the head that was found, and is made again for that head only when told so."""
        run_git(self.remote, "switch", "--quiet", "fix/1")
        newer = self.commit("later")
        github, pr = GitHub("o/r", PAIRS), pull_request(branch="fix/1", head=self.head)
        github.fetch(pr)
        github.start_branch(pr, again=False)
        expect(self.branches(), {"queue/stable/1": self.head})
        ref = "refs/heads/queue/stable/1"
        for again, expected in ((False, []), (True, [f":{ref}", f"{self.head}:{ref}"])):
            git = Mock(wraps=queue["checked_git"])
            with self.subTest(again=again), patch.dict(GitHub.take.__globals__, {"checked_git": git}):
                github.start_branch(pr, again=again)
                expect([call.args[-1] for call in git.call_args_list if call.args[0] == "push"], expected)
                expect(self.branches(), {"queue/stable/1": self.head})
        github.fetch(replace(pr, head=newer))
        github.start_branch(replace(pr, head=newer), again=False)
        expect(self.branches(), {"queue/stable/1": newer})

    def test_cleaning_leaves_other_branches(self) -> None:
        """Only names that the queue makes are its branches, so nobody loses one with another name."""
        names = ("queue/my-feature", "queue/2/3", "queue/stable/fix", "queue/release/0.36/4")
        for name in names:
            run_git(self.remote, "branch", "--force", name, self.head)
        github = GitHub("o/r", PAIRS)
        with patch.object(github, "check_runs", return_value=[]), patch("builtins.print"):
            github.clean([])
        expect(sorted(self.branches()), sorted(names[:-1]))

    def test_cleaning(self) -> None:
        """A branch of the queue stays while its pull request is open with that head, or while its checks run."""
        for prs, running, expected in (
            ([pull_request(head=self.head)], False, True),
            # Also after it has left, because somebody can start a check again.
            ([pull_request(head=self.head, enabled=None)], False, True),
            ([pull_request(head="newer")], False, False),
            ([pull_request(head=self.head, target="develop")], False, False),
            ([], False, False),
            ([], True, True),
        ):
            run_git(self.remote, "branch", "--force", "queue/stable/1", self.head)
            github = GitHub("o/r", PAIRS)
            with (
                self.subTest(prs=prs, running=running),
                patch.object(
                    github, "check_runs", return_value=[{"status": "in_progress" if running else "completed"}]
                ),
                patch("builtins.print"),
            ):
                github.clean(prs)
                expect("queue/stable/1" in self.branches(), expected)

    def fork(self, *names: str, **changes: Any) -> Any:  # noqa: ANN401 - the class is from the script
        """Return a pull request of a fork that changes some files."""
        run_git(self.remote, "switch", "--quiet", "fix/1")
        for name in names:
            self.commit(name)
        head = run_git(self.remote, "rev-parse", "HEAD").strip()
        return pull_request(head=head, fork=True, enabled=None, **changes)

    @staticmethod
    def ask_about(pr: Any, page: dict[str, Any], *, refused: tuple[str, ...] = ()) -> list[str]:  # noqa: ANN401 - the class is from the script
        """Return what the queue changes to bring the conversations about a pull request up to date."""
        github = GitHub("o/r", PAIRS)
        calls: list[str] = []

        def mutate(query: str, *, env: dict[str, str] | None = None, **variables: str) -> dict[str, Any]:
            name = next(name for name in WARNING_CALLS if queue[name] == query)
            # GitHub refuses these to the app of the queue, and a review has to come from it.
            expect((env or {}).get("GH_TOKEN"), "lander" if "RESOLVE" in name else None)
            about = "commit" if pr.head[:8] in variables.get("body", "") and name == "ADD_WARNING" else name
            shown = variables.get("path") or variables.get("id") or variables["head"]
            calls.append(f"{about} {shown}")
            added = None if variables.get("path") in refused else {"id": "T"}
            return {
                "addPullRequestReview": {"pullRequestReview": {"id": "new"}},
                "addPullRequestReviewThread": {"thread": added},
            }

        def lookup(path: str) -> dict[str, str] | None:
            login = path.split("/")[-2]
            return {"permission": "write" if login == "owner" else "read"} if login != "app" else None

        with (
            patch.object(github, "query", return_value=[{"pullRequest": page}]),
            patch.object(github, "pages", return_value=[]),
            patch.object(github, "mutate", side_effect=mutate),
            patch.object(github, "write", side_effect=lambda path, *_: calls.append(path)),
            patch.dict(GitHub.take.__globals__, {"lookup": lookup}),
            patch.dict(os.environ, {"AUTOMERGE_TOKEN": "lander"}),
            patch("builtins.print"),
        ):
            github.ask_about(pr)
            found = github.details(pr, NOW)
            calls.append(f"asked={found.asked} open={found.open_threads}")
        return calls

    def test_conversations_about_a_fork(self) -> None:
        """Each commit gets a conversation, and each sensitive file another one. They replace those of an old commit."""
        label = "issues/1/labels"
        pr = self.fork("src/a.rs")
        start = f"START_WARNING {pr.head}"
        expect(
            self.ask_about(pr, conversation()),
            [start, "commit src/a.rs", "SUBMIT_WARNING new", "asked=False open=False"],
        )
        pr = self.fork("build.rs", "scripts/a.py")
        start = f"START_WARNING {pr.head}"
        added = ["commit build.rs", "ADD_WARNING scripts/a.py", "ADD_WARNING build.rs", "SUBMIT_WARNING new"]
        expect(self.ask_about(pr, conversation()), [label, start, *added, "asked=False open=False"])
        labeled = replace(pr, labels=frozenset({queue["SENSITIVE_LABEL"]}))
        # What an interrupted run has left goes first, and nobody but the app can have started one.
        pending = conversation({"id": "R1"}, threads=(thread("T1", warning(pr.head, state="PENDING")),))
        expect(self.ask_about(labeled, pending)[:2], ["DELETE_WARNING R1", start])
        other = warning(pr.head, author={"__typename": "User", "login": "missionis"})
        by_other = conversation(threads=(thread("T1", other, by="owner"),))
        expect(self.ask_about(labeled, by_other), [start, *added, "asked=False open=False"])
        older = warning("older")
        old = conversation(threads=(thread("T1", older), thread("T2", older, by="owner")))
        expect(self.ask_about(labeled, old), [start, *added, "RESOLVE T1", "asked=False open=True"])
        # Nothing sensitive is left.
        clean = pull_request(head=self.head, fork=True, labels=labeled.labels)
        done = conversation(threads=(thread("T1", warning(self.head), by="owner"),))
        expect(self.ask_about(clean, done), [f"{label}/external%3A%20sensitive%20changes", "asked=True open=False"])

    def test_changes_that_the_queue_does_not_take(self) -> None:
        """The rule about workflows looks at all commits of a fork together, and counts a removed file too."""

        def acceptable(pr: Any) -> bool:  # noqa: ANN401 - the class is from the script
            github = GitHub("o/r", PAIRS)
            page = {"pullRequest": conversation()}
            with patch.object(github, "query", return_value=[page]), patch.object(github, "pages", return_value=[]):
                return bool(github.details(pr, NOW).acceptable)

        expect(acceptable(self.fork("src/a.rs")), expected=True)
        expect(acceptable(self.fork(".github/workflows/a.yml", "src/b.rs")), expected=False)
        run_git(self.remote, "switch", "--quiet", "stable")
        self.commit(".github/b.yml")
        run_git(self.remote, "switch", "--quiet", "--create", "removal")
        run_git(self.remote, "rm", "--quiet", ".github/b.yml")
        run_git(self.remote, "commit", "--quiet", "--message", "remove")
        head = run_git(self.remote, "rev-parse", "HEAD").strip()
        run_git(self.remote, "update-ref", "refs/heads/fix/1", head)
        expect(acceptable(pull_request(head=head, fork=True)), expected=False)

    def test_version_of_a_fork(self) -> None:
        """The next version alone is not sensitive, but any other change of the same files is."""

        def flagged(version: str, dependencies: str = "", lock: tuple[str, str] = ("", "")) -> list[str]:
            run_git(self.remote, "switch", "--quiet", "--force-create", "fix/1", self.head)
            head = self.bump(version, dependencies)
            if lock[0]:
                text = (self.remote / "Cargo.lock").read_text(encoding="utf-8")
                head = self.commit("Cargo.lock", text.replace(*lock))
            calls = self.ask_about(pull_request(head=head, fork=True, enabled=None), conversation())
            return [call.removeprefix("ADD_WARNING ") for call in calls if call.startswith("ADD_WARNING")]

        expect(flagged("0.1.0-alpha.4"), [])
        expect(flagged("0.1.0-alpha.4", 'serde = "1"\n'), ["Cargo.toml"])
        expect(flagged("0.1.0-alpha.3", 'serde = "1"\n'), ["Cargo.toml"])
        expect(flagged("0.1.0-alpha.4", lock=('"fswap"', '"other"')), ["Cargo.lock"])
        # The version of another package.
        expect(flagged("0.1.0-alpha.4", lock=('"0.1.0"', '"0.2.0"')), ["Cargo.lock"])
        # The lock file has another version than the manifest.
        expect(flagged("0.1.0-alpha.4", lock=("alpha.4", "alpha.9")), ["Cargo.lock"])
        # A jump, a release, the version before, and what is no version or uses the digits of other scripts.
        jumps = ("99.0.0", "0.1.0-alpha.5", "0.1.0-alpha.999999999", "0.1.0", "0.1.0-alpha.2", "00.1.0-alpha.04")
        for version in (*jumps, "0.1.0-x", "0.1", "", "0.1.\u0661", "1" * 5000 + ".0.0"):
            with self.subTest(version=version):
                expect(flagged(version), ["Cargo.lock", "Cargo.toml"])

    def test_manifests_that_cannot_be_read(self) -> None:
        """No content of a fork keeps the warnings about its other files away, or breaks the run."""
        labels = frozenset({queue["SENSITIVE_LABEL"]})

        def flagged(head: str) -> list[str]:
            pr = pull_request(head=head, fork=True, enabled=None, labels=labels)
            return [call for call in self.ask_about(pr, conversation()) if call.startswith("ADD_WARNING")]

        def removed() -> None:
            run_git(self.remote, "switch", "--quiet", "--force-create", "fix/1", self.head)
            self.commit("build.rs")
            run_git(self.remote, "rm", "--quiet", "Cargo.toml")

        for text in ("a = " + "1" * 5000, "a = " + "[" * 100000, "[", "\0"):
            with self.subTest(text=text[:10]):
                removed()
                expect(flagged(self.commit("Cargo.toml", text)), ["ADD_WARNING build.rs", "ADD_WARNING Cargo.toml"])
        removed()
        expect(
            flagged(self.commit("Cargo.toml/x")),
            ["ADD_WARNING build.rs", "ADD_WARNING Cargo.toml", "ADD_WARNING Cargo.toml/x"],
        )
        removed()
        (self.remote / "Cargo.toml").symlink_to("src")
        expect(flagged(self.commit("src/b.rs")), ["ADD_WARNING build.rs", "ADD_WARNING Cargo.toml"])
        removed()
        run_git(self.remote, "update-index", "--add", "--cacheinfo", f"160000,{self.head},Cargo.toml")
        run_git(self.remote, "commit", "--quiet", "--message", "module")
        head = run_git(self.remote, "rev-parse", "HEAD").strip()
        expect(flagged(head), ["ADD_WARNING build.rs", "ADD_WARNING Cargo.toml"])
        run_git(self.remote, "reset", "--quiet", "--hard")

    def test_approval_on_an_old_page(self) -> None:
        """GitHub stores an approval with the newest commit, but it counts only when somebody has confirmed that one."""
        policy = (queue["APPROVED"], "success", 60)
        opinion = {"state": "APPROVED", "author": {"__typename": "User"}, "commit": {"oid": "newer"}}
        pr = pull_request(head="newer", fork=True)
        for confirmed, expected in ((True, "START_CHECKS"), (False, "LEAVE")):
            with self.subTest(confirmed=confirmed):
                expect(next_steps([pr], runs=[policy], opinions=[opinion], confirmed=confirmed), [expected])

    def test_change_of_the_target(self) -> None:
        """The changes depend on the target, so the conversations are replaced, also for the same head."""
        pr = self.fork("src/a.rs")
        page = conversation(threads=(thread("T1", warning(pr.head, "master")),))
        started = [f"START_WARNING {pr.head}", "commit src/a.rs", "SUBMIT_WARNING new"]
        expect(self.ask_about(pr, page), [*started, "RESOLVE T1", "asked=False open=True"])

    def test_names_that_github_refuses(self) -> None:
        """The name of one file cannot keep the conversations about the others away, and none is lost."""
        pr = self.fork("build.rs", "scripts/a.py", labels=frozenset({queue["SENSITIVE_LABEL"]}))
        calls = self.ask_about(pr, conversation(), refused=("scripts/a.py",))
        added = ["commit build.rs", "ADD_WARNING scripts/a.py", "ADD_WARNING build.rs", "ADD_WARNING build.rs"]
        expect(calls[1:-1], [*added, "SUBMIT_WARNING new"])
        # Without any, nothing is submitted, so the queue does not take the pull request.
        calls = self.ask_about(pr, conversation(), refused=("scripts/a.py", "build.rs"))
        expect(("SUBMIT_WARNING new" in calls, calls[-1]), (False, "asked=False open=False"))

    def test_branch_without_a_common_history(self) -> None:
        """An outsider can push such a branch, which is no reason for a failed run."""
        run_git(self.remote, "switch", "--quiet", "--orphan", "other")
        pr = pull_request(head=self.commit("build.rs"), fork=True, enabled=None)
        run_git(self.remote, "update-ref", "refs/heads/fix/1", pr.head)
        expect(self.ask_about(pr, conversation()), ["asked=False open=False"])

    def test_who_resolves_a_conversation(self) -> None:
        """A conversation is settled only when somebody with write access has resolved it."""
        pr = self.fork("src/a.rs")
        for by, expected in (
            (None, ["asked=True open=True"]),
            ("owner", ["asked=True open=False"]),
            ("author", ["REPLY T1", "UNRESOLVE T1", "asked=True open=True"]),
            # Such as the queue itself, when the author has pushed an earlier commit again.
            ("app", ["REPLY T1", "UNRESOLVE T1", "asked=True open=True"]),
        ):
            with self.subTest(by=by):
                page = conversation(threads=(thread("T1", warning(pr.head), by=by),))
                expect(self.ask_about(pr, page), expected)
        # The author can resolve it again and again, but gets only one reply, which nobody else can write for the queue.
        for kind, expected in (("Bot", []), ("User", ["REPLY T1"])):
            reply = {"body": queue["REOPENED"], "author": {"__typename": kind, "login": "missionis"}}
            page = conversation(threads=(thread("T1", warning(pr.head), by="author", replies=(reply,)),))
            expect(self.ask_about(pr, page), [*expected, "UNRESOLVE T1", "asked=True open=True"])
        # Any other conversation is settled when it is resolved, whoever did it.
        others = (thread("T1", warning(pr.head), by="owner"), thread("T2", None, by="author"))
        page = conversation(threads=others)
        expect(self.ask_about(pr, page), ["asked=True open=False"])

    def test_who_approves(self) -> None:
        """Only the approval of the last commit by a person counts, and no other person may object."""
        for opinions, expected in (
            ([("User", "APPROVED", "head")], True),
            ([("User", "APPROVED", "older")], False),
            ([("Bot", "APPROVED", "head")], False),
            ([("User", "DISMISSED", "head")], False),
            ([("User", "APPROVED", "head"), ("User", "CHANGES_REQUESTED", "older")], False),
            ([("User", "APPROVED", "head"), ("Bot", "CHANGES_REQUESTED", "head")], True),
            ([], False),
        ):
            with self.subTest(opinions=opinions):
                reviews = [
                    {"state": state, "author": {"__typename": kind}, "commit": {"oid": head}}
                    for kind, state, head in opinions
                ]
                pr = pull_request(head="head", fork=True)
                steps = next_steps([pr], runs=((queue["APPROVED"], "success", 10),), opinions=reviews)
                expect(steps, ["START_CHECKS" if expected else "LEAVE"])

    def test_names_of_authors(self) -> None:
        """No name of an author breaks an update, and one that git does not accept is left out."""
        for number, (name, expected) in enumerate((("A\u2028B\u0085C\fD", None), ("Ä. Ö", None), (".", "queue"))):
            with self.subTest(name=name):
                branch = f"names/{number}"
                run_git(self.remote, "switch", "--quiet", "--create", branch, self.head)
                environment = isolated_env() | {"GIT_AUTHOR_NAME": name}
                tree = run_git(self.remote, "rev-parse", "HEAD^{tree}").strip()
                raw = f"tree {tree}\nparent {self.head}\nauthor {name} <a@example.invalid> 1 +0000\n"
                raw += "committer test <t@example.invalid> 1 +0000\n\nx\n"
                head = queue["checked_git"](
                    "-C", str(self.remote), "hash-object", "-t", "commit", "-w", "--stdin", text=raw
                )
                run_git(self.remote, "reset", "--quiet", "--hard", head.strip(), test_env=environment)
                run_git(self.remote, "switch", "--quiet", "stable")
                expect(self.update(branch, head.strip()), [])
                expect(run_git(self.remote, "log", "-1", "--format=%an", branch).rstrip("\n"), expected or name)

    def test_forward_merge(self) -> None:
        """A resolved forward merge is made again as a merge of the two lines, with its resolution."""
        run_git(self.remote, "switch", "--quiet", "--create", "resolution", self.head)
        run_git(self.remote, "merge", "--quiet", "--no-ff", "--no-commit", self.source)
        (self.remote / "source").write_text("resolved\n", encoding="utf-8")
        run_git(self.remote, "commit", "--quiet", "--all", "--message", "Resolve")
        head = run_git(self.remote, "rev-parse", "HEAD").strip()
        # The target has the first parent of the resolution, and has moved on.
        run_git(self.remote, "switch", "--quiet", "stable")
        run_git(self.remote, "merge", "--quiet", "--no-edit", self.head)
        target = run_git(self.remote, "rev-parse", "HEAD").strip()
        pr = pull_request(branch="resolution", head=head, forward=True)
        self.push(pr)
        expect(run_git(self.remote, "log", "-1", "--format=%P %s", "resolution"), f"{target} {self.source} Resolve\n")
        expect(run_git(self.remote, "show", "resolution:source"), "resolved\n")
        expect(self.version("resolution")[0], "0.1.0-alpha.4")

    def test_forward_merge_without_a_merge(self) -> None:
        """A forward merge whose last commit is not a merge of the two lines goes back to its author."""
        expect(len(self.update("fix/1", self.head, forward=True)), 1)
        expect(run_git(self.remote, "rev-parse", "fix/1").strip(), self.head)

    def test_conflict(self) -> None:
        """A target that has just moved into a conflict takes the pull request out."""
        self.commit("src/change.rs", "another\n")
        expect(self.update("fix/1", self.head), ["it has conflicts with its target branch"])
        expect(run_git(self.remote, "rev-parse", "fix/1").strip(), self.head)

    def test_conflict_without_files(self) -> None:
        """A conflict for which git lists no files, such as that of a split directory, is not a clean merge."""
        run_git(self.remote, "switch", "--quiet", "--create", "split", "stable")
        for name in ("old/a", "old/b"):
            self.commit(name)
        run_git(self.remote, "branch", "adds")
        for name in ("a", "b"):
            (self.remote / f"new-{name}").mkdir()
            run_git(self.remote, "mv", f"old/{name}", f"new-{name}/{name}")
        run_git(self.remote, "commit", "--quiet", "--message", "split")
        run_git(self.remote, "switch", "--quiet", "adds")
        head = self.commit("old/c")
        run_git(self.remote, "switch", "--quiet", "stable")
        expect(len(self.update("adds", head, target="split")), 1)
        expect(run_git(self.remote, "rev-parse", "adds").strip(), head)

    def test_branch_that_moved(self) -> None:
        """An update never replaces a commit that the queue has not seen, and leaves it to the next run."""
        run_git(self.remote, "switch", "--quiet", "fix/1")
        moved = self.commit("more")
        run_git(self.remote, "switch", "--quiet", "stable")
        with patch("builtins.print"):
            self.push(pull_request(1, head=self.head))
        expect(run_git(self.remote, "rev-parse", "fix/1").strip(), moved)


if __name__ == "__main__":
    main()
