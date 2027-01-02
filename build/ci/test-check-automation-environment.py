#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.5", "types-pyyaml==6.0.12.20261226"]
# ///
"""Exercise the check of the jobs that use the `automation` environment."""

import io
import json
import runpy
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import yaml

SCRIPT = Path(__file__).resolve().with_name("check-automation-environment.py")
PLAIN = "runs-on: ubuntu-latest"
USING = "environment: automation"
ELSEWHERE = "which this check cannot read"


def workflow(**jobs: str) -> str:
    """Write a workflow with a line for each job."""
    return "\n".join(["on: push", "jobs:", *(f"  {name}:\n    {line}" for name, line in jobs.items())])


def expect(actual: object, expected: object) -> None:
    """Raise an error with both values when a test expectation fails."""
    if actual != expected:
        msg = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(msg)


def expect_message(text: str, start: str, part: str = "") -> None:
    """Raise an error with the text when it does not start as expected, or lacks a part."""
    if not text.startswith(start) or part not in text:
        msg = f"Expected {start!r} and then {part!r}, got {text!r}"
        raise AssertionError(msg)


class AutomationEnvironmentTest(TestCase):
    """Check which jobs count as using the environment, and which of them pass."""

    def test_routing_trigger(self) -> None:
        """Screen every base on opening, then route master when screening passed or was skipped, as after reopening."""
        path = SCRIPT.parents[2] / ".github/workflows/retarget-opened-pr.yml"
        routing = yaml.load(path.read_bytes(), Loader=yaml.BaseLoader)
        expect(routing["on"]["pull_request_target"], {"types": ["opened", "reopened"]})
        screen = routing["jobs"]["screen"]
        expect(
            " ".join(screen["if"].split()),
            "github.event.action == 'opened' && github.event.pull_request.user.type == 'User' && "
            """!contains(fromJSON('["OWNER","MEMBER","COLLABORATOR","CONTRIBUTOR"]'), """
            "github.event.pull_request.author_association)",
        )
        expect(
            [step["run"] for step in screen["steps"] if "run" in step],
            ['bash build/ci/retarget-prs.sh "${REPO:?}" "${PR_NUMBER:?}" screen'],
        )
        job = routing["jobs"]["retarget"]
        expect(job["needs"], "screen")
        expect(
            " ".join(job["if"].split()),
            "!cancelled() && github.base_ref == 'master' && "
            "(needs.screen.result == 'success' || needs.screen.result == 'skipped')",
        )

    def run_check(self, files: dict[str, str], allowed: dict[str, list[str]] | None = None) -> tuple[object, str]:
        """Check workflows against a list, and return the status, or the message of the exit, and the errors."""
        with TemporaryDirectory() as directory, patch("sys.stderr", new_callable=io.StringIO) as errors:
            listed = Path(directory) / "list.json"
            listed.write_text(json.dumps(allowed or {}), encoding="utf-8")
            workflows = Path(directory) / "workflows"
            workflows.mkdir()
            for name, text in files.items():
                (workflows / name).write_text(text, encoding="utf-8")
            check = runpy.run_path(str(SCRIPT))["main"]
            with patch.dict(check.__globals__, ALLOWED=listed), patch.object(sys, "argv", ["check", str(workflows)]):
                try:
                    return check(), errors.getvalue()
                except SystemExit as error:
                    return error.code, errors.getvalue()

    def expect_refused(self, files: dict[str, str], *jobs: tuple[str, str, str]) -> None:
        """Expect a failure that names exactly these jobs, by file, name and how each uses the environment."""
        status, errors = self.run_check(files)
        expect(status, 1)
        for line, (file, name, how) in zip(errors.splitlines()[:-1], jobs, strict=True):
            expect_message(line, f"The job {name!r} of {file!r} ", how)

    def test_jobs_without_the_environment_pass(self) -> None:
        """No environment, another one, and calls of workflows that use none need no entry."""
        files = {
            "a.yml": workflow(plain=PLAIN, other="environment: {name: other}", call="uses: ./.github/workflows/b.yaml"),
            "b.yaml": workflow(plain=PLAIN),
            "notes.md": USING,
        }
        expect(self.run_check(files), (0, ""))

    def test_jobs_with_the_environment_are_named(self) -> None:
        """Each way to name the environment counts, in files with either extension."""
        for line in (
            USING,
            "environment: Automation",
            "environment: {name: automation, deployment: false}",
            'environment: "\\x61utomation"',
        ):
            for file in ("a.yml", "a.yaml"):
                with self.subTest(line=line, file=file):
                    files = {file: workflow(plain=PLAIN, publish=line)}
                    self.expect_refused(files, (file, "publish", "runs in the automation environment"))

    def test_names_that_cannot_be_read_are_refused(self) -> None:
        """An expression could give any name."""
        for line, how in (
            ("environment: ${{ inputs.name }}", "from an expression"),
            ('environment: {name: "auto${{ inputs.rest }}"}', "from an expression"),
            ("environment: [automation]", "cannot be read"),
        ):
            with self.subTest(line=line):
                self.expect_refused({"a.yml": workflow(publish=line)}, ("a.yml", "publish", how))

    def test_callers_of_workflows_with_the_environment_are_named(self) -> None:
        """A call counts through any number of workflows, also when they call each other."""
        files = {
            "a.yml": workflow(outer="uses: ./.github/workflows/b.yml"),
            "b.yml": workflow(inner="uses: ./.github/workflows/c.yml", back="uses: ./.github/workflows/a.yml"),
            "c.yml": workflow(publish=USING),
        }
        self.expect_refused(
            files,
            ("c.yml", "publish", "runs in the automation environment"),
            ("b.yml", "inner", "calls 'c.yml'"),
            ("a.yml", "outer", "calls 'b.yml'"),
            ("b.yml", "back", "calls 'a.yml'"),
        )

    def test_workflows_from_elsewhere_are_refused(self) -> None:
        """A called workflow of another repository or revision, or one that does not exist, cannot be checked."""
        for called in (
            "owner/repo/.github/workflows/b.yml@main",
            "./.github/workflows/missing.yml",
            "./.github/workflows/../workflows/b.yml",
        ):
            with self.subTest(called=called):
                files = {"a.yml": workflow(call=f"uses: {called}"), "b.yml": workflow(plain=PLAIN)}
                self.expect_refused(files, ("a.yml", "call", ELSEWHERE))

    def test_only_listed_jobs_pass(self) -> None:
        """An entry covers one job of one workflow, and may name a job that this branch does not have."""
        files = {"a.yml": workflow(publish=USING, more=USING), "b.yml": workflow(publish=USING)}
        allowed = {"a.yml": ["publish", "more"], "b.yml": ["publish"], "gone.yml": ["publish"]}
        expect(self.run_check(files, allowed), (0, ""))
        for file, name in (("a.yml", "more"), ("b.yml", "publish")):
            with self.subTest(file=file, name=name):
                left = {**allowed, file: [job for job in allowed[file] if job != name]}
                status, errors = self.run_check(files, left)
                expect(status, 1)
                expect_message(errors, f"The job {name!r} of {file!r} ")

    def test_only_two_workflows_may_use_the_trigger(self) -> None:
        """Every way to write the trigger counts, and other triggers do not."""
        target = "pull_request_target"
        for on in (
            target,
            f"[push, {target}]",
            f"{{{target}: {{branches: [master]}}}}",
            f'"{target}"',
            "Pull_Request_Target",
        ):
            text = workflow(plain="steps: [{run: a}]").replace("on: push", f"on: {on}")
            with self.subTest(on=on):
                expect(self.run_check({"ci-master-paths.yml": text, "retarget-opened-pr.yml": text}), (0, ""))
                status, errors = self.run_check({"a.yml": text})
                expect(status, 1)
                expect_message(errors, "The workflow 'a.yml' uses pull_request_target")
        text = workflow(plain=PLAIN).replace("on: push", "on: [pull_request, workflow_run]")
        expect(self.run_check({"a.yml": text}), (0, ""))

    def test_the_trigger_runs_only_code_of_the_default_branch(self) -> None:
        """A checkout of anything else, an action of the work tree and a called workflow are refused."""
        trusted = "ref: '${{ github.sha }}', persist-credentials: false"
        for line, accepted in (
            (f"steps: [{{uses: actions/checkout@a, with: {{{trusted}}}}}, {{run: a}}]", True),
            ("steps: [{uses: actions/create-github-app-token@a}]", True),
            ("steps: [{uses: actions/checkout@a}]", False),
            ("steps: [{uses: Actions/Checkout@a, with: {ref: '${{ github.event.pull_request.head.sha }}'}}]", False),
            (f"steps: [{{uses: actions/checkout@a, with: {{{trusted}, repository: fork/hl}}}}]", False),
            (f"steps: [{{uses: actions/checkout@a, with: {{{trusted}, allow-unsafe-pr-checkout: true}}}}]", False),
            ("steps: [{uses: ./.github/actions/a}]", False),
            ("uses: ./.github/workflows/b.yml", False),
            ("steps: a", False),
            ("steps: [{run: 'echo $TITLE', env: {TITLE: '${{ github.event.pull_request.title }}'}}]", True),
            ("steps: [{run: 'echo ${{ github.event.pull_request.title }}'}]", False),
            ("steps: [{uses: actions/github-script@a, with: {script: 'f(`${{ github.head_ref }}`)'}}]", False),
        ):
            text = workflow(check=line).replace("on: push", "on: pull_request_target")
            with self.subTest(line=line):
                status, errors = self.run_check({"ci-master-paths.yml": text, "b.yml": workflow(plain=PLAIN)})
                expect(status, 0 if accepted else 1)
                expect_message(errors, "" if accepted else "The job 'check' of 'ci-master-paths.yml' runs on ")

    def test_what_is_not_a_workflow_fails(self) -> None:
        """The check never passes a file it cannot read, or a directory without workflows."""
        for text in ("jobs: [", "jobs: [publish]", "jobs: {publish: automation}", "on: push", ""):
            with self.subTest(text=text):
                status, _ = self.run_check({"a.yml": text})
                expect_message(str(status), "Cannot read the ", "'a.yml'")
        status, _ = self.run_check({})
        expect_message(str(status), "There are no workflows")


if __name__ == "__main__":
    main()
