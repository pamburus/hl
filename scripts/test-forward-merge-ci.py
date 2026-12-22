#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.5", "types-pyyaml==6.0.12.20261206"]
# ///
"""Run the forward-merge fixtures and check the workflow policy against local Git repositories."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from lib.git import isolated_env

ROOT = Path(__file__).resolve().parent.parent
BRANCH = "merge/stable-into-develop"
REF = f"refs/heads/{BRANCH}"
CONFLICT_PREFIX = "merge/conflict-stable-into-develop"
CONFLICT_BRANCH = f"{CONFLICT_PREFIX}-10-1"
CONFLICT_REF = f"refs/heads/{CONFLICT_BRANCH}"
LIST_CONFLICT_DRAFTS = "gh api --paginate --slurp -X GET repos/owner/test/pulls -f base=develop -f state=all"
BOT_EMAIL = "bot@example.org"
PERSON_EMAIL = "person@example.org"
PERFORMANCE_REPORT = "<!-- perf-gate -->\nFixture report\n"
BOT_PERFORMANCE_COMMENT = {"id": 12, "user": {"login": "github-actions[bot]"}, "body": PERFORMANCE_REPORT}
REPORT_ARTIFACT = 7
ACCEPTED = "Perf-Regression-Accepted"
REPORT_ATTEMPT = "2"
REPORT_STARTED = "2026-01-01T10:00:00Z"


def require(condition: bool, message: str) -> None:  # noqa: FBT001 - the condition is the assertion under test
    """Fail with the violated fixture expectation."""
    if not condition:
        raise AssertionError(message)


def run(
    *args: str, cwd: Path, env: dict[str, str] | None = None, stdin: str | None = None, success: bool = True
) -> str:
    """Run one fixture command and include its output if the result differs from the expectation."""
    result = subprocess.run(args, cwd=cwd, env=env, input=stdin, capture_output=True, text=True, check=False)
    if (result.returncode == 0) != success:
        message = f"{args}: unexpected exit {result.returncode}\n{result.stdout}{result.stderr}"
        raise RuntimeError(message)
    return result.stdout.strip()


def check_review_triggers() -> None:
    """Preserve each CI workflow's dispatch scope and the approval queue."""
    workflows = ROOT / ".github/workflows"
    policy = yaml.load((workflows / "ci-pr-policy.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    ci = yaml.load((workflows / "ci-basic.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    approval = yaml.load((workflows / "ci-pr-approval.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    require("pull_request_review" not in policy["on"], "reviews must not rerun PR policy")
    require("pull_request_review" not in ci["on"], "reviews must not rerun the forward-merge tests")
    require(
        set(approval["on"]["pull_request_review"]["types"]) >= {"submitted", "dismissed"},
        "the approval workflow must observe both a submitted review and a dismissed approval",
    )
    lifecycle = {"opened", "reopened", "synchronize", "edited", "ready_for_review"}
    require(
        set(policy["on"]["pull_request"]["types"]) >= lifecycle,
        "PR policy must run on PR edits and ready-for-review events as well as commits",
    )
    require(ci["on"]["pull_request"] == {}, "basic CI must run on PRs to all branches with the default events")
    other = ci["jobs"]["other"]
    require(
        other.get("if") == "${{ !cancelled() }}" and not other.get("needs"),
        "Test / Other must run independently of release-only jobs",
    )
    pull_request = approval["on"]["pull_request"]
    require(pull_request["branches"] == ["develop"], "approval must only run on PRs targeting develop")
    require(
        set(pull_request["types"]) >= lifecycle | {"auto_merge_enabled", "auto_merge_disabled"},
        "approval must run on PR changes, including retargeting and auto-merge changes",
    )
    job = approval["jobs"]["approval"]
    require(
        job.get("if") == "github.event.pull_request.base.ref == 'develop'", "approval must skip non-develop reviews"
    )
    require(
        job["name"] == "${{ 'PR / Approve' }}",
        "a skipped check must have a different label from PR / Approve",
    )
    guard = job["steps"][0]
    require(
        guard["name"] == "Confirm approval still applies" and guard["if"] == "github.run_attempt != '1'",
        "the first approval step must validate every rerun before checkout",
    )
    concurrency = job["concurrency"]
    require(
        concurrency["group"]
        == "${{ github.workflow_ref }}-pr-${{ github.event.pull_request.number }}-${{ github.sha }}",
        "each PR revision must have its own approval queue",
    )
    require(concurrency.get("queue", "single") == "single", "keep at most one pending approval check per revision")
    require(
        concurrency.get("cancel-in-progress", "false") == "false", "approval checks must not interrupt running checks"
    )

    publisher = yaml.load((workflows / "forward-merge.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    check_forward_routes(publisher, workflows)
    steps = {step["id"]: step for step in publisher["jobs"]["forward-merge"]["steps"] if "id" in step}
    require(steps["conflict"]["if"] == "steps.merge.outputs.conflict == 'true'", "only conflicts open a tracking draft")
    require(steps["publish"]["if"] == "steps.merge.outputs.merged == 'true'", "only a clean merge is attested")
    require(
        steps["pr"]["env"]["NUMBER"] == "${{ steps.check.outputs.number }}",
        "the publish step must receive the pull request number found by the check step",
    )


def check_forward_routes(publisher: dict[str, Any], workflows: Path) -> None:
    """Check the actual dispatch expressions and branch pairs for each entry point."""
    leaf = yaml.load((workflows / "sync-master-automation.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    require(leaf["on"]["push"]["branches"] == ["master"], "master pushes must trigger the automation sync")
    require(
        leaf["jobs"]["sync"]["uses"] == "pamburus/hl/.github/workflows/forward-merge.yml@stable",
        "the master trigger must call the stable workflow",
    )
    require("stable" in publisher["on"]["push"]["branches"], "stable pushes must refresh the sync")
    include = publisher["jobs"]["forward-merge"]["strategy"]["matrix"]["include"]
    choices = " ".join(include.removeprefix("${{ fromJSON(").removesuffix(") }}").split())
    stable, master, fallback = choices.split("]' || ")
    stable_condition, _, stable_routes = stable.partition(" && '")
    master_condition, _, master_routes = master.partition(" && '")
    require(stable_condition == "github.ref_name == 'stable'", "stable must select the two-route matrix")
    require(
        master_condition == "(github.ref_name == 'master' || github.ref_name == 'merge/master-into-stable')",
        "master and its reserved head must select the sync route",
    )
    sync = {"source": "master", "target": "stable"}
    forward = {"source": "stable", "target": "develop"}
    require(json.loads(stable_routes + "]") == [forward, sync], "stable pushes must refresh both routes")
    require(json.loads(master_routes + "]") == [sync], "master pushes must sync only to stable")
    require(json.loads(fallback.removeprefix("'").removesuffix("'")) == [forward], "develop must forward from stable")


def check_release_ci_dispatch() -> None:
    """Keep the heavy CI workflows release-only and route reports from the performance workflow."""
    workflows = ROOT / ".github/workflows"
    for workflow in ("ci-stress-test.yml", "ci-perf-gate.yml", "ci-coverage.yml"):
        release_ci = yaml.load((workflows / workflow).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        require(release_ci["name"] == "CI", f"{workflow} must appear under CI")
        require(
            release_ci["on"]["pull_request"]["branches"] == ["master", "develop", "stable", "release/*"],
            f"{workflow} must run only on PRs targeting release lines or master",
        )
    reporter = yaml.load((workflows / "perf-gate-report.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    performance = yaml.load((workflows / "ci-perf-gate.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    performance_events = set(performance["on"]["pull_request"]["types"])
    require(
        performance_events == {"opened", "reopened", "synchronize", "labeled", "unlabeled", "edited"},
        "the performance gate must observe default PR events, acceptance-label changes and retargets",
    )
    gate = performance["jobs"]["perf-gate"]
    require(
        "if" not in gate and "strategy" not in gate and gate["name"] == "Performance / Gate",
        "always publish the fixed-name gate job",
    )
    upload = next(step for step in gate["steps"] if step.get("name") == "Upload instruction count report")
    require(
        upload["with"]["name"] == "perf-gate-report",
        "the producer must publish the artifact the reporter downloads",
    )
    events_to_evaluate = """
        contains(fromJSON('["opened","reopened","synchronize"]'), github.event.action) ||
        (github.event.action == 'edited' && github.event.changes.base.ref.from != '') ||
        ((github.event.action == 'labeled' || github.event.action == 'unlabeled') &&
        github.event.pull_request.state == 'open' && github.event.label.name == 'perf-regression-accepted')
    """
    event_filter = " ".join(events_to_evaluate.split())
    require(
        gate["env"]["EVALUATE"] == "${{ github.event_name == 'push' || " + event_filter + " }}"
        and next(step for step in gate["steps"] if step.get("id") == "verdict")["if"] == "env.EVALUATE == 'false'",
        "eligible events and their reruns must evaluate, while unrelated events and their reruns reuse a verdict",
    )
    require(
        "concurrency" not in performance
        and gate["concurrency"]
        == {
            "group": "${{ github.event_name == 'pull_request' && (" + event_filter + ") "
            "&& format('perf-gate-pr-{0}-{1}-{2}', github.event.pull_request.number, "
            "github.event.pull_request.head.sha, github.event.pull_request.base.sha) "
            "|| format('perf-gate-run-{0}', github.run_id) }}",
            "cancel-in-progress": "true",
        },
        "only a gate job for the same PR evaluation can cancel a running gate",
    )
    require(
        reporter["on"]["workflow_run"] == {"workflows": ["CI"], "types": ["completed"]},
        "the performance reporter must observe completed CI workflows",
    )
    require(
        reporter["jobs"]["find-report"]["if"] == "github.event.workflow_run.event == 'pull_request' && "
        "github.event.workflow_run.path == '.github/workflows/ci-perf-gate.yml'",
        "only PR runs of the performance workflow can publish reports",
    )
    report = reporter["jobs"]["report"]
    require(
        report["needs"] == "find-report" and "if" not in report,
        "a run without a report must be able to reconcile a stale comment",
    )
    require(
        report["concurrency"].get("queue") == "max" and "cancel-in-progress" not in report["concurrency"],
        "a run without a report must not evict a pending report",
    )


def check_coverage_routing() -> None:
    """Preserve the fork fallback and fail the aggregate when a required report is missing."""
    workflow = ROOT / ".github/workflows/ci-coverage.yml"
    jobs = yaml.load(workflow.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)["jobs"]
    platform = jobs["coverage-platform"]
    aggregate = jobs["coverage"]
    steps = {step["name"]: step for step in aggregate["steps"]}
    platform_steps = {step["name"]: step for step in platform["steps"]}
    same_repo_pr = (
        "github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository"
    )
    require(platform_steps["Detect changed inputs"]["if"] == same_repo_pr, "forks must generate coverage")
    require(
        platform_steps["Generate code coverage"]["if"] == "${{ steps.inputs.outputs.changed-coverage != 'false' }}",
        "coverage must run unless detection confirms its inputs are unchanged",
    )
    require(
        steps["Upload coverage to codecov.io"]["if"] == "steps.results.outputs.unchanged == 'false'",
        "only complete coverage reports can take the regular upload path",
    )
    empty_upload = steps["Notify Codecov that coverage inputs are unchanged"]
    require(
        empty_upload["if"] == "steps.results.outputs.unchanged == 'true'"
        and empty_upload["with"]["run_command"] == "empty-upload",
        "a confirmed unchanged result must use an empty upload",
    )
    upload = platform_steps["Upload coverage result"]["with"]
    require(
        upload["name"] == "coverage-${{ runner.os }}"
        and steps["Download coverage results"]["with"]["pattern"] == "coverage-*",
        "the aggregate must download each platform's result",
    )
    require(
        upload["path"]
        == "${{ steps.unchanged.outcome == 'success' && 'target/coverage-unchanged' || 'target/lcov.info' }}",
        "each platform must upload the file the aggregate expects for its result",
    )
    result_check = steps["Check coverage results"]
    require(result_check["env"]["ALLOW_EMPTY"] == f"${{{{ {same_repo_pr} }}}}", "forks must supply coverage reports")
    check_coverage_results(result_check["run"])


def check_coverage_results(script: str) -> None:
    """Exercise the aggregate step with the artifacts it downloads."""
    report = "lcov.info"
    marker = "coverage-unchanged"
    contents = {report: "TN:\n", marker: "Coverage inputs are unchanged\n"}
    cases = (
        ("changed inputs", "true", (report, report, report), "false"),
        ("unchanged inputs", "true", (marker, marker, marker), "true"),
        ("mixed results", "true", (report, marker, report), "true"),
        ("fork reports", "false", (report, report, report), "false"),
        ("fork marker", "false", (report, report, marker), None),
        ("missing Windows result", "true", (report, report, None), None),
    )
    for case, allow_empty, artifacts, unchanged in cases:
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            output = root / "output"
            env = {**os.environ, "REPORTS": str(root), "ALLOW_EMPTY": allow_empty, "GITHUB_OUTPUT": str(output)}
            for name, artifact in zip(("Linux", "macOS", "Windows"), artifacts, strict=True):
                if artifact is not None:
                    result = root / f"coverage-{name}" / artifact
                    result.parent.mkdir()
                    result.write_text(contents[artifact], encoding="utf-8")
            message = run("bash", "-euo", "pipefail", cwd=root, env=env, stdin=script, success=unchanged is not None)
            if unchanged is None:
                require("coverage result for Windows is missing" in message, f"{case}: expected a missing result")
                require(not output.exists(), f"{case}: rejected artifacts must not select an upload")
            else:
                require(output.read_text(encoding="utf-8") == f"unchanged={unchanged}\n", f"{case}: wrong upload")


def workflow_step(workflow: str, job: str, selector: str, value: str) -> str:
    """Extract the exact command GitHub Actions runs."""
    path = ROOT / ".github/workflows" / f"{workflow}.yml"
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    script: str = next(step["run"] for step in steps if step.get(selector) == value)
    return script


def check_performance_verdict_reuse() -> None:
    """Run the metadata update step with past passing, failing, unfinished, and unavailable verdicts."""
    reuse = workflow_step("ci-perf-gate", "perf-gate", "id", "verdict")
    # Run 300 is listed with PREVIOUS_STATUS and reports LATER_STATUS when polled. Its gate job reports
    # PREVIOUS_JOB_STATUS on the first read and has completed on later reads.
    stub = """
function sleep { echo slept >> "$POLLS"; }
function gh {
    if [[ "$1" == pr ]]; then
      printf '%s\\n' "$LIVE_LABEL"
      return
    fi
    case "$2" in
      */workflows/*)
        printf '{"workflow_runs":[{"id":400,"run_number":4,"status":"in_progress"},%s,%s,%s]}\\n' \
          '{"id":300,"run_number":3,"status":"'"$PREVIOUS_STATUS"'"}' \
          '{"id":200,"run_number":2,"status":"completed"}' \
          '{"id":100,"run_number":1,"status":"completed"}' ;;
      */runs/300)
        printf '{"status":"%s"}\\n' "$LATER_STATUS" ;;
      */runs/300/jobs)
        job_status=completed
        if [[ ! -e "$POLLS.jobs" ]]; then
          job_status=$PREVIOUS_JOB_STATUS
          touch "$POLLS.jobs"
        fi
        printf '{"jobs":[{"name":"Performance / Gate","status":"%s","conclusion":"%s","steps":[%s]}]}\\n' \
          "$job_status" "$PREVIOUS_VERDICT" "$PREVIOUS_STEP" ;;
      */runs/200/jobs)
        printf '{"jobs":[{"name":"Performance / Gate","status":"completed","conclusion":"%s","steps":[%s]}]}\\n' \
          "$VERDICT" '{"name":"test verdict","conclusion":"success"}' ;;
      */runs/100/jobs)
        printf '{"jobs":[{"name":"Performance / Gate","status":"completed","conclusion":"success","steps":[%s]}]}\\n' \
          '{"name":"different verdict","conclusion":"success"}' ;;
      *) return 2 ;;
    esac | jq -r "$4"
}
"""
    copied = {"name": "test verdict", "conclusion": "skipped"}
    wrong_scope = {"name": "different verdict", "conclusion": "success"}
    measured = {"name": "test verdict", "conclusion": "success"}
    # The listed status of run 300, its status when polled, the status of its gate job when first read, its verdict,
    # its marker step, the verdict of run 200, the time to wait, the live acceptance label, the exit status, the
    # output, and the number of polls.
    cases: tuple[tuple[str, str, str, str, dict[str, str], str, str, str, int, str, int], ...] = (
        ("completed", "completed", "completed", "failure", copied, "success", "2400", "", 0, "reuse=true\n", 0),
        ("completed", "completed", "completed", "success", wrong_scope, "failure", "2400", "", 1, "reuse=true\n", 0),
        ("completed", "completed", "completed", "failure", copied, "cancelled", "2400", "", 0, "", 0),
        # An earlier evaluation that is still running supplies the verdict once it finishes.
        ("queued", "completed", "completed", "failure", measured, "success", "2400", "", 1, "reuse=true\n", 1),
        # So does one that was re-run after it had been listed as finished.
        ("completed", "completed", "in_progress", "success", measured, "failure", "2400", "", 0, "reuse=true\n", 1),
        # The verdict of an earlier run that does not finish in time is not considered, but older verdicts are.
        ("queued", "queued", "completed", "failure", measured, "success", "0", "", 0, "reuse=true\n", 0),
        ("queued", "queued", "completed", "failure", measured, "cancelled", "0", "", 0, "", 0),
        # A re-run after the acceptance label was added evaluates, although its event predates the label.
        ("completed", "completed", "completed", "failure", measured, "failure", "2400", ACCEPTED, 0, "", 0),
    )
    with tempfile.TemporaryDirectory() as directory:
        output = Path(directory) / "output"
        polls = Path(directory) / "polls"
        for case in cases:
            (status, later, job, previous, step, verdict, wait, label, expected_status, expected_output, polled) = case
            output.write_text("", encoding="utf-8")
            polls.write_text("", encoding="utf-8")
            polls.with_suffix(".jobs").unlink(missing_ok=True)
            result = subprocess.run(
                ["bash", "-euo", "pipefail", "-c", stub + reuse],
                env=isolated_env()
                | {
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_REPOSITORY": "owner/test",
                    "ACCEPTED": "false",
                    "GITHUB_RUN_NUMBER": "4",
                    "LATER_STATUS": later,
                    "LIVE_LABEL": label,
                    "PR": "1",
                    "POLLS": str(polls),
                    "PREVIOUS_JOB_STATUS": job,
                    "PREVIOUS_STATUS": status,
                    "PREVIOUS_STEP": json.dumps(step),
                    "PREVIOUS_VERDICT": previous,
                    "PR_HEAD": "head",
                    "VERDICT": verdict,
                    "VERDICT_KEY": "test verdict",
                    "WAIT_SECONDS": wait,
                },
                capture_output=True,
                check=False,
            )
            actual = (
                result.returncode,
                output.read_text(encoding="utf-8"),
                len(polls.read_text(encoding="utf-8").splitlines()),
            )
            require(
                actual == (expected_status, expected_output, polled),
                f"unexpected disposition {actual} for {case}",
            )


class Repo:
    """An isolated checkout, bare remote and mocked GitHub CLI."""

    def __init__(self, path: Path, mode: str) -> None:
        """Set up a fixture without using the caller's Git or GitHub configuration."""
        self.path = path
        self.output = path / "output"
        self.env = isolated_env()
        for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            self.env.pop(key)
        python_bin = Path(sys.executable).parent
        self.env.update(
            PATH=os.pathsep.join((str(path), str(python_bin), self.env["PATH"])),
            MOCK_MODE=mode,
            GITHUB_EVENT_PATH=str(path / "event.json"),
            GITHUB_OUTPUT=str(self.output),
            GITHUB_REPOSITORY="owner/test",
            GITHUB_SERVER_URL="https://github.com",
            REPO="owner/test",
            BRANCH=BRANCH,
            SOURCE="stable",
            TARGET="develop",
            BOT_EMAIL=BOT_EMAIL,
            BOT_NAME="test[bot]",
            EVENT_REF="",
            EVENT_HEAD="",
        )
        launcher = path / "gh"
        mock = (
            "import runpy; import sys; "
            f"sys.path.insert(0, {str(ROOT / 'scripts')!r}); "
            f"runpy.run_path({__file__!r})['mock_gh']()"
        )
        # The publisher's uv environment can prepend a different Python to PATH.
        launcher.write_text(
            f'#!/usr/bin/env bash\nexec {shlex.join((sys.executable, "-c", mock))} "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.email(BOT_EMAIL)
        self.git("config", "commit.gpgSign", "false")
        self.git("init", "-q", "--bare", "remote.git")
        self.git("remote", "add", "origin", str(path / "remote.git"))

    def git(self, *args: str, success: bool = True) -> str:
        """Run Git in the fixture checkout."""
        return run("git", *args, cwd=self.path, env=self.env, success=success)

    def rev(self, ref: str = "HEAD") -> str:
        """Resolve a local revision."""
        return self.git("rev-parse", ref)

    def remote_head(self) -> str:
        """Read the branch from the bare repository without refreshing the tracking ref."""
        return self.git("--git-dir=remote.git", "rev-parse", REF)

    def email(self, address: str) -> None:
        """Set the fixture committer email."""
        self.git("config", "user.email", address)

    def commit(self, message: str) -> None:
        """Commit the fixture's changes or create an empty commit."""
        self.git("commit", "-qm", message, "--allow-empty")

    def push(self, target: str, source: str = "HEAD", remote: str = "origin") -> None:
        """Push a fixture revision, including rewinds used in tests."""
        self.git("push", "-q", remote, f"+{source}:{target}")

    def bash(self, script: str, *, success: bool = True, **env: str) -> str:
        """Execute production Bash through the same options the workflow uses."""
        return run("bash", "-euo", "pipefail", cwd=self.path, env=self.env | env, stdin=script, success=success)

    def write(self, path: str, value: object) -> None:
        """Write a response for the mock CLI."""
        (self.path / path).write_text(json.dumps(value), encoding="utf-8")

    def touch(self, path: str) -> None:
        """Record a mock CLI action."""
        (self.path / path).touch()

    def exists(self, path: str) -> bool:
        """Return whether a fixture marker exists."""
        return (self.path / path).exists()

    def routing(self, check: str, expected: str) -> set[str]:
        """Check the forward-merge workflow classification and return its outputs."""
        self.output.write_text("", encoding="utf-8")
        self.bash(check)
        outputs = set(self.output.read_text(encoding="utf-8").splitlines())
        require(f"{expected}=true" in outputs, 'f"{expected}=true" in outputs')
        require(
            outputs.isdisjoint({f"{route}=true" for route in ("merge", "cleanup", "manual") if route != expected}),
            'outputs.isdisjoint({f"{route}=true" for route in ("merge", "cleanup", "manual") if route != expected})',
        )
        return outputs


def check_performance_reports(repo: Repo) -> None:
    """Keep a stale comparison from overwriting the PR comment."""
    discover = workflow_step("perf-gate-report", "find-report", "id", "artifact")
    during = {"created_at": "2026-01-01T10:04:00Z", "expired": False}
    # Only the artifact that the completed attempt uploaded is its report.
    for artifacts, output in (
        ([dict(during, name="unrelated"), dict(during, name="perf-gate-report")], "id=2\n"),
        ([dict(during, name="unrelated")], "id=\n"),
        ([dict(during, name="perf-gate-report", created_at="2026-01-01T09:59:59Z")], "id=\n"),
        ([dict(during, name="perf-gate-report", created_at="2026-01-01T10:05:01Z")], "id=\n"),
        ([dict(during, name="perf-gate-report", expired=True)], "id=\n"),
        ([dict(during, name="perf-gate-report"), dict(during, name="perf-gate-report")], "id=\n"),
    ):
        repo.write("artifacts.json", {"artifacts": [dict(a, id=n) for n, a in enumerate(artifacts, 1)]})
        repo.output.write_text("", encoding="utf-8")
        repo.bash(discover, RUN_ID="1", RUN_STARTED=REPORT_STARTED, RUN_FINISHED="2026-01-01T10:05:00Z")
        require(repo.output.read_text(encoding="utf-8") == output, f"unexpected report discovery for {artifacts}")
    repo.write("artifacts.json", {"artifacts": [dict(during, id=REPORT_ARTIFACT, name="perf-gate-report")]})

    compare = workflow_step("ci-perf-gate", "perf-gate", "id", "compare")
    stage = workflow_step("ci-perf-gate", "perf-gate", "name", "Report instruction counts")
    post = workflow_step("perf-gate-report", "report", "name", "Post the report")
    artifact = repo.path / "perf-gate-report"
    summary = repo.path / "summary"
    comment = repo.path / "report-posted"
    head = "1" * 40

    comparator = repo.path / "scripts/perf-gate.py"
    comparator.parent.mkdir()
    comparator.write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > compare-args\n'
        f"printf %s {shlex.quote(PERFORMANCE_REPORT)} > perf-gate.md\n"
        "grep -Fxq -- --report-only compare-args\n",
        encoding="utf-8",
    )
    comparator.chmod(0o755)

    for mode, labels, live_head, existing_mode, publishes, deletes in (
        ("enforce", [], head, "enforce", True, False),
        ("report-only", ["Perf-Regression-Accepted"], head, "enforce", True, False),
        ("enforce", ["perf-regression-accepted"], head, "enforce", False, True),
        ("enforce", ["perf-regression-accepted"], head, "report-only", False, False),
        ("report-only", [], head, "report-only", False, True),
        ("enforce", [], "2" * 40, "enforce", False, False),
        (None, [], head, None, True, False),
    ):
        if mode is None:
            artifact.mkdir()
            (artifact / "pr").write_text("1\n", encoding="utf-8")
            (artifact / "perf-gate.md").write_text(PERFORMANCE_REPORT, encoding="utf-8")
        else:
            repo.write("gate-labels.json", ["Perf-Regression-Accepted"] if mode == "report-only" else [])
            repo.output.write_text("", encoding="utf-8")
            repo.bash(compare, success=mode == "report-only", PR="1", BASE="base", PR_HEAD=head)
            output = repo.output.read_text(encoding="utf-8").strip()
            require(output == f"mode={mode}", "the comparison must publish the evaluated mode")
            args = (repo.path / "compare-args").read_text(encoding="utf-8").splitlines()
            require(
                ("--report-only" in args) == (mode == "report-only"), "the mode must match the comparison arguments"
            )
            repo.bash(stage, PR="1", BASE="base", MODE=output.removeprefix("mode="), GITHUB_STEP_SUMMARY=str(summary))
            require(
                (artifact / "base").read_text(encoding="utf-8").strip() == "base",
                "a current producer must record the evaluated base",
            )
        comment.unlink(missing_ok=True)
        (repo.path / "report-deleted").unlink(missing_ok=True)
        previous = f"<!-- perf-gate -->\n<!-- perf-gate: base {head} {existing_mode} -->"
        repo.write("comments.json", [[dict(BOT_PERFORMANCE_COMMENT, body=previous)] if existing_mode else []])
        repo.write(
            "live-pr.json",
            {
                "state": "open",
                "head": {"sha": live_head, "repo": {"full_name": "owner/test"}, "ref": "topic"},
                "base": {"sha": "base"},
                "labels": [{"name": label} for label in labels],
            },
        )
        repo.bash(
            post,
            RUN_ID="1",
            HEAD_SHA=head,
            HEAD_REPO="owner/test",
            HEAD_OWNER="owner",
            HEAD_BRANCH="topic",
            RUN_PRS="1",
            RUN_CREATED="2026-01-01T00:00:00Z",
            DIR=str(artifact),
            RUNNER_TEMP=str(repo.path),
            RUN_ATTEMPT=REPORT_ATTEMPT,
            RUN_STARTED=REPORT_STARTED,
            ARTIFACT=str(REPORT_ARTIFACT),
            EXPECTED_MODE=mode or "",
            EXISTING_COMMENT="12" if existing_mode else "",
        )
        require(comment.exists() == publishes, f"unexpected comment update for {mode=}, {labels=}, {live_head=}")
        require(
            repo.exists("report-deleted") == deletes, f"unexpected cleanup for {mode=}, {labels=}, {existing_mode=}"
        )
        shutil.rmtree(artifact)


def check_performance_report_targets(repo: Repo) -> None:
    """Tie a report to a unique PR that existed when the run started."""
    post = workflow_step("perf-gate-report", "report", "name", "Post the report")
    artifact = repo.path / "perf-gate-report"
    artifact.mkdir()
    (artifact / "pr").write_text("1\n", encoding="utf-8")
    (artifact / "base").write_text("base\n", encoding="utf-8")
    (artifact / "perf-gate.md").write_text(PERFORMANCE_REPORT, encoding="utf-8")
    comment = repo.path / "report-posted"
    head_sha = "1" * 40
    head = {"sha": head_sha, "repo": {"full_name": "fork/test"}, "ref": "topic"}
    match = {"number": 1, "head": head, "created_at": "2025-12-01T00:00:00Z"}
    prior = f"<!-- perf-gate -->\n<!-- perf-gate: base {head_sha} enforce -->"
    repo.write("comments.json", [[dict(BOT_PERFORMANCE_COMMENT, body=prior)]])
    cases: tuple[tuple[str, str, list[dict[str, object]], bool], ...] = (
        ("1", "retargeted", [], False),
        ("2", "base", [], False),
        ("1,2", "base", [], False),
        ("", "base", [match], True),
        ("", "base", [match, dict(match, number=2)], False),
        ("", "base", [dict(match, created_at="2026-02-01T00:00:00Z")], False),
    )

    def run_report(found: str, associated: str) -> None:
        repo.bash(
            post,
            RUN_ID="1",
            HEAD_SHA=head_sha,
            HEAD_REPO="fork/test",
            HEAD_OWNER="fork",
            HEAD_BRANCH="topic",
            RUN_PRS=associated,
            RUN_CREATED="2026-01-01T00:00:00Z",
            DIR=str(artifact),
            RUNNER_TEMP=str(repo.path),
            RUN_ATTEMPT=REPORT_ATTEMPT,
            RUN_STARTED=REPORT_STARTED,
            ARTIFACT=found,
            EXISTING_COMMENT="12",
        )

    for associated, live_base, matches, publishes in cases:
        comment.unlink(missing_ok=True)
        (repo.path / "report-deleted").unlink(missing_ok=True)
        repo.write("live-pr.json", {"state": "open", "head": head, "base": {"sha": live_base}, "labels": []})
        repo.write("matching-prs.json", matches)
        run_report(str(REPORT_ARTIFACT), associated)
        require(comment.exists() == publishes, f"unexpected comment update for {associated=}, {live_base=}, {matches=}")
        require(repo.exists("report-deleted") == (live_base == "retargeted"), "stale base must clear its report")

    # Forks may lack an associated PR in the workflow event even when cleanup is needed.
    repo.write("live-pr.json", {"state": "open", "head": head, "base": {"sha": "next"}, "labels": []})
    for matches, deletes in (([match], True), ([match, dict(match, number=2)], False)):
        (repo.path / "report-deleted").unlink(missing_ok=True)
        repo.write("matching-prs.json", matches)
        run_report("", "")
        require(repo.exists("report-deleted") == deletes, "only a unique fork PR may have its report cleared")


def check_performance_report_order(repo: Repo) -> None:
    """Keep the measurement of a later attempt, and leave a replaced artifact to the attempt that replaced it."""
    post = workflow_step("perf-gate-report", "report", "name", "Post the report")
    artifact = repo.path / "perf-gate-report"
    artifact.mkdir(exist_ok=True)
    for name, value in (("pr", "1"), ("base", "base"), ("mode", "enforce"), ("perf-gate.md", PERFORMANCE_REPORT)):
        (artifact / name).write_text(f"{value}\n" if name != "perf-gate.md" else value, encoding="utf-8")
    head = "1" * 40
    scope = f"<!-- perf-gate -->\n<!-- perf-gate: base {head} enforce -->"
    started = REPORT_STARTED
    repo.write(
        "live-pr.json",
        {
            "state": "open",
            "head": {"sha": head, "repo": {"full_name": "owner/test"}, "ref": "topic"},
            "base": {"sha": "base"},
            "labels": [],
        },
    )
    # The measurement shown, as its start, run and attempt, the artifact of the run, and whether the report replaces it.
    for shown, artifact_id, publishes in (
        (("2026-01-01T10:00:01Z", 1, 1), REPORT_ARTIFACT, False),
        (("2026-01-01T09:59:59Z", 1, 3), REPORT_ARTIFACT, True),
        ((started, 2, 1), REPORT_ARTIFACT, False),
        ((started, 0, 1), REPORT_ARTIFACT, True),
        ((started, 1, 2), REPORT_ARTIFACT, True),
        (("2026-01-01T09:59:59Z", 1, 1), REPORT_ARTIFACT + 1, False),
    ):
        (repo.path / "report-posted").unlink(missing_ok=True)
        (repo.path / "report-deleted").unlink(missing_ok=True)
        body = f"{scope}\n<!-- perf-gate-run: {' '.join(map(str, shown))} -->\nolder report"
        repo.write("comments.json", [[dict(BOT_PERFORMANCE_COMMENT, body=body)]])
        repo.write("artifacts.json", {"artifacts": [{"id": artifact_id, "name": "perf-gate-report"}]})
        repo.bash(
            post,
            RUN_ID="1",
            HEAD_SHA=head,
            HEAD_REPO="owner/test",
            HEAD_OWNER="owner",
            HEAD_BRANCH="topic",
            RUN_PRS="1",
            RUN_CREATED="2026-01-01T00:00:00Z",
            DIR=str(artifact),
            RUNNER_TEMP=str(repo.path),
            RUN_ATTEMPT=REPORT_ATTEMPT,
            RUN_STARTED=REPORT_STARTED,
            ARTIFACT=str(REPORT_ARTIFACT),
            EXPECTED_MODE="enforce",
            EXISTING_COMMENT="12",
        )
        require(repo.exists("report-posted") == publishes, f"unexpected comment update over {shown}, {artifact_id}")
        require(not repo.exists("report-deleted"), "a report of the current scope must not remove the comment")
    shutil.rmtree(artifact)


def check_performance_report_cleanup(repo: Repo) -> None:
    """Clear obsolete reports after a run without an artifact and preserve a current report."""
    post = workflow_step("perf-gate-report", "report", "name", "Post the report")
    head = "1" * 40
    old_head = "2" * 40
    enforce = f"<!-- perf-gate -->\n<!-- perf-gate: base {head} enforce -->"
    accepted = f"<!-- perf-gate -->\n<!-- perf-gate: base {head} report-only -->"
    legacy_regression = f"<!-- perf-gate -->\n❌ **Regression**\nBase base, head {head}."
    passing = f"<!-- perf-gate -->\n✅ **Within threshold**\nBase base, head {head}."
    for body, author, run_head, labels, label_second, deleted in (
        (f"<!-- perf-gate -->\nBase base, head {old_head}.", "github-actions[bot]", head, [], None, True),
        (legacy_regression, "github-actions[bot]", head, ["Perf-Regression-Accepted"], None, True),
        (passing, "github-actions[bot]", head, ["perf-regression-accepted"], 1, True),
        (passing, "github-actions[bot]", head, ["perf-regression-accepted"], 0, False),
        (passing, "github-actions[bot]", head, ["perf-regression-accepted"], None, False),
        (enforce, "github-actions[bot]", head, ["perf-regression-accepted"], None, True),
        (accepted, "github-actions[bot]", head, [], None, False),
        (passing, "github-actions[bot]", head, [], None, False),
        (enforce, "contributor", head, ["perf-regression-accepted"], None, False),
        (enforce, "github-actions[bot]", old_head, ["perf-regression-accepted"], None, False),
    ):
        (repo.path / "report-deleted").unlink(missing_ok=True)
        (repo.path / "report-posted").unlink(missing_ok=True)
        updated = "2026-01-01T00:00:00Z"
        comment = dict(BOT_PERFORMANCE_COMMENT, body=body, user={"login": author}, updated_at=updated)
        repo.write("comments.json", [[comment]])
        label_event = {
            "event": "labeled",
            "label": {"name": "unrelated" if label_second is None else "perf-regression-accepted"},
            "created_at": "2026-01-01T00:00:01Z",
        }
        events = [label_event]
        if label_second == 0:
            events.insert(0, dict(label_event, event="unlabeled", created_at=updated))
        repo.write("report-events.json", [events])
        repo.write(
            "live-pr.json",
            {
                "state": "open",
                "head": {"sha": head, "repo": {"full_name": "owner/test"}, "ref": "topic"},
                "base": {"sha": "base"},
                "labels": [{"name": label} for label in labels],
            },
        )
        repo.bash(
            post,
            RUN_ID="1",
            HEAD_SHA=run_head,
            HEAD_REPO="owner/test",
            HEAD_OWNER="owner",
            HEAD_BRANCH="topic",
            RUN_PRS="1",
            RUN_ATTEMPT=REPORT_ATTEMPT,
            RUN_STARTED=REPORT_STARTED,
            ARTIFACT="",
            LABEL_DURING_COMMENTS="perf-regression-accepted" if body == accepted else "",
        )
        require(repo.exists("report-deleted") == deleted, f"unexpected cleanup for {body=}, {labels=}")
        require(not repo.exists("report-posted"), "cleanup must not publish a report")


def mock_performance_report(args: list[str]) -> None:
    """Simulate a downloaded report and verify how the reporter publishes it."""
    match args:
        case ["api", "repos/owner/test/actions/runs/1/artifacts?name=perf-gate-report&per_page=100", "-q", query]:
            artifacts = json.loads(Path("artifacts.json").read_text(encoding="utf-8"))["artifacts"]
            named = json.dumps({"artifacts": [a for a in artifacts if a["name"] == "perf-gate-report"]})
            result = subprocess.run(["jq", "-r", query], input=named, check=True, capture_output=True, text=True)
            print(result.stdout, end="")
        case ["pr", "view", "1", "--json", "labels", "-q", ".labels[].name"]:
            print("\n".join(json.loads(Path("gate-labels.json").read_text(encoding="utf-8"))))
        case ["run", "download", "1", "--repo", "owner/test", "--name", "perf-gate-report", "--dir", _]:
            pass
        case [
            "api",
            "--paginate",
            "--method",
            "GET",
            "repos/owner/test/pulls",
            "-f",
            "state=all",
            "-f",
            "head=fork:topic",
        ]:
            print(Path("matching-prs.json").read_text(encoding="utf-8"))
        case ["api", "repos/owner/test/pulls/1"]:
            print(Path("live-pr.json").read_text(encoding="utf-8"))
        case ["api", "--paginate", "--slurp", endpoint]:
            performance_issue_data(endpoint)
        case ["api", "-X", "DELETE", "repos/owner/test/issues/comments/12"]:
            Path("report-deleted").touch()
        case ["pr", "comment", "1", "--repo", "owner/test", "--body-file", body]:
            require(not os.environ["EXISTING_COMMENT"], "the reporter must update an existing comment")
            record_performance_comment(body)
        case ["api", "-X", "PATCH", "repos/owner/test/issues/comments/12", "-F", body]:
            require(os.environ["EXISTING_COMMENT"] == "12", "the reporter must create a missing comment")
            require(body.startswith("body=@"), "the report comment must read its body from the artifact")
            record_performance_comment(body.removeprefix("body=@"))
        case _:
            sys.exit(f"unexpected performance report command: {args}")


def performance_issue_data(endpoint: str) -> None:
    """Return paginated issue data and simulate a label changing during comment pagination."""
    fixtures = {
        "repos/owner/test/issues/1/comments": "comments.json",
        "repos/owner/test/issues/1/events": "report-events.json",
    }
    print(Path(fixtures[endpoint]).read_text(encoding="utf-8"))
    label = os.environ.get("LABEL_DURING_COMMENTS")
    if label and endpoint.endswith("/comments"):
        live = Path("live-pr.json")
        pull = json.loads(live.read_text(encoding="utf-8"))
        pull["labels"] = [{"name": label}]
        live.write_text(json.dumps(pull), encoding="utf-8")


def record_performance_comment(body: str) -> None:
    """Record a comment only after validating the report it submits."""
    report = Path(body)
    contents = report.read_text(encoding="utf-8")
    if report.name == "perf-gate-comment.md":
        scope, measured = contents.splitlines()[1:3]
        require(
            scope == f"<!-- perf-gate: base {'1' * 40} {os.environ['EXPECTED_MODE']} -->",
            "the published report must record its evaluated scope",
        )
        attempt = f"{os.environ['RUN_ID']}, attempt {os.environ['RUN_ATTEMPT']}"
        link = f"https://github.com/owner/test/actions/runs/{os.environ['RUN_ID']}/attempts/{os.environ['RUN_ATTEMPT']}"
        require(
            measured == f"<!-- perf-gate-run: {os.environ['RUN_STARTED']} {os.environ['RUN_ID']} "
            f"{os.environ['RUN_ATTEMPT']} -->",
            "the published report must record the run attempt that measured it",
        )
        footer = f"\nMeasured by [workflow run {attempt}]({link}).\n"
        require(contents.endswith(footer), "the published report must link the run attempt that measured it")
        contents = contents.replace(f"{scope}\n{measured}\n", "", 1).removesuffix(footer)
    else:
        require(report == Path("perf-gate-report").resolve() / "perf-gate.md", "use the downloaded report")
    require(contents == PERFORMANCE_REPORT, "the report comment must use the downloaded report contents")
    Path("report-posted").touch()


def mock_review(args: list[str]) -> None:
    """Reply to the approval policy with the current fixture responses."""
    match args:
        case ["api", "--paginate", "--slurp", endpoint] if endpoint.endswith("/statuses"):
            if endpoint.split("/")[-2] == "2" * 40:
                print(Path("statuses.json").read_text(encoding="utf-8"))
            else:
                print("[[]]")
        case ["api", "--paginate", "--slurp", endpoint] if endpoint.endswith("/pulls/1/reviews"):
            print(Path("reviews.json").read_text(encoding="utf-8"))
        case ["api", "--paginate", "--slurp", "repos/owner/test/collaborators?affiliation=direct&permission=push"]:
            print(Path("collaborators.json").read_text(encoding="utf-8"))
        case ["api", "repos/owner/test/pulls/1", "--jq", expression]:
            print(run("jq", expression, "live-pr.json", cwd=Path.cwd()))
        case ["api", endpoint] if "/commits/" in endpoint:
            expected = json.loads(Path("resolution-head.json").read_text(encoding="utf-8"))
            require(endpoint == f"repos/owner/test/commits/{expected}", "the resolution lookup must use the PR head")
            print(Path("resolution.json").read_text(encoding="utf-8"))
        case ["api", endpoint, "--jq", expression] if endpoint.endswith("/collaborators/reviewer/permission"):
            print(run("jq", expression, "permission.json", cwd=Path.cwd()))
        case _:
            sys.exit(1)


def mock_attestation(args: list[str]) -> None:
    """Check the staging push and the attestation payload."""
    cwd = Path.cwd()
    match args:
        case ["api", "--paginate", "--slurp", endpoint] if endpoint.endswith("/statuses"):
            approved = Path("approved").read_text(encoding="utf-8").splitlines()
            statuses = (
                [
                    {
                        "context": "forward-merge/automatic",
                        "state": "success",
                        "creator": {"id": 234988995},
                        "description": f"develop:{run('git', 'rev-parse', endpoint.split('/')[-2] + '^1', cwd=cwd)}",
                    }
                ]
                if endpoint.split("/")[-2] in approved
                else []
            )
            print(json.dumps([statuses]))
        case ["api", "--method", "POST", endpoint, *fields]:
            require("context=forward-merge/automatic" in fields, '"context=forward-merge/automatic" in fields')
            require(
                f"description=develop:{os.environ['EXPECTED_BASE']}" in fields,
                "f\"description=develop:{os.environ['expected_base']}\" in fields",
            )
            run("git", "--git-dir=remote.git", "cat-file", "-e", f"{endpoint.split('/')[-1]}^{{commit}}", cwd=cwd)
            require(
                run("git", "--git-dir=remote.git", "rev-parse", REF, cwd=cwd) == os.environ["PREVIOUS"],
                'run("git", "--git-dir=remote.git", "rev-parse", REF, cwd=cwd) == os.environ["PREVIOUS"]',
            )
            Path("attested").touch()
        case _:
            sys.exit(1)


def mock_publish(args: list[str]) -> None:
    """Mock PR operations and require the status to be published before the branch changes."""
    cwd = Path.cwd()
    match args:
        case ["pr", "create", *options]:
            require(options[options.index("--head") + 1] == BRANCH, "clean publication must use the automatic branch")
            require("--draft" not in options, "automatic merges must not be drafts")
            require(not Path("automatic-pr").exists(), "a rerun must reuse the open automatic PR")
            Path("automatic-pr").touch()
            print("https://example.org/pull/3")
        case ["pr", "edit", "3", *_]:
            Path("automatic-pr-edited").touch()
        case ["pr", "view", *options]:
            if "state" not in options:
                print("true")
                return
            if Path("recreate").exists():
                run("git", "--git-dir=remote.git", "show-ref", "--verify", "--quiet", REF, cwd=cwd, success=False)
                run("git", "push", "-q", "./remote.git", f"HEAD:{BRANCH}", cwd=cwd)
            print("OPEN")
        case ["pr", "merge", *options] if "--disable-auto" in options:
            Path("disarmed").touch()
        case ["pr", "comment", *_]:
            if not Path("recreate").exists():
                require(Path("disarmed").exists(), 'Path("disarmed").exists()')
                run("git", "push", "-q", "./remote.git", f"HEAD:{BRANCH}", cwd=cwd)
        case ["pr", "close", *_]:
            Path("closed").touch()
        case _:
            sys.exit(1)


def mock_automatic_prs(fields: list[str]) -> None:
    """Serve distractors followed by the new app PR on the next page."""
    require(
        {f"head=owner:{BRANCH}", "base=develop", "state=open"}.issubset(fields),
        "automatic PR lookup must specify the exact open branch pair",
    )
    head = {"ref": BRANCH, "repo": {"full_name": "owner/test"}}
    base = {"ref": "develop"}
    automatic = {"number": 3, "head": head, "base": base, "user": {"login": "test[bot]"}}
    human = {**automatic, "number": 1, "user": {"login": "maintainer"}}
    fork = {**automatic, "number": 2, "head": {**head, "repo": {"full_name": "fork/test"}}}
    pages = [[human, fork], [automatic] if Path("automatic-pr").exists() else []]
    print(json.dumps(pages))


def mock_conflict(args: list[str]) -> None:
    """Model the draft API and its races against the real fixture remote."""
    cwd = Path.cwd()
    draft = cwd / "draft.md"
    match args:
        case ["api", "--paginate", "--slurp", "-X", "GET", "repos/owner/test/pulls", *fields]:
            require("base=develop" in fields and "state=all" in fields, "draft lookup must scope the base")
            pulls = []
            if draft.exists():
                branch = (cwd / "draft-branch").read_text(encoding="utf-8")
                number = int((cwd / "draft-number").read_text(encoding="utf-8"))
                pulls.append(conflict_pr(branch, number, state="open"))
            closed = cwd / "closed-drafts.json"
            print(json.dumps([json.loads(closed.read_text(encoding="utf-8")) if closed.exists() else [], pulls]))
        case ["api", "--method", "POST", "repos/owner/test/pulls", *fields]:
            branch = next(field.removeprefix("head=") for field in fields if field.startswith("head="))
            require(not draft.exists(), "publication must not create a second open draft")
            require(
                {"base=develop", "draft=true", "body=@-"}.issubset(fields) and branch.startswith(f"{CONFLICT_PREFIX}-"),
                "draft publication must use an incident branch and the develop base",
            )
            if (cwd / "fail-create").exists():
                (cwd / "fail-create").unlink()
                sys.exit(1)
            ref = f"refs/heads/{branch}"
            head = run("git", "--git-dir=remote.git", "rev-parse", ref, cwd=cwd)
            if (cwd / "race-create").exists():
                head = run(
                    "git",
                    "-c",
                    f"user.email={PERSON_EMAIL}",
                    "commit-tree",
                    f"{head}^{{tree}}",
                    "-p",
                    head,
                    "-m",
                    "concurrent draft creation work",
                    cwd=cwd,
                )
                run("git", "push", "-q", "./remote.git", f"{head}:{ref}", cwd=cwd)
                (cwd / "created-race-head").write_text(head, encoding="utf-8")
            number = int(os.environ["GITHUB_RUN_ID"]) - 8
            draft.write_text(sys.stdin.read(), encoding="utf-8")
            (cwd / "draft-branch").write_text(branch, encoding="utf-8")
            (cwd / "draft-number").write_text(str(number), encoding="utf-8")
            print(json.dumps(conflict_pr(branch, number, state="open")))
        case ["pr", "merge", _, *options] if "--disable-auto" in options:
            (cwd / "draft-disarmed").touch()
            with draft.open("a", encoding="utf-8") as body:
                body.write("\nMaintainer notes\n")
            race = cwd / "race-push"
            if race.exists():
                run("git", "push", "-q", "./remote.git", f"{race.read_text(encoding='utf-8')}:{CONFLICT_REF}", cwd=cwd)
        case ["pr", "close", number, "--repo", "owner/test", *options]:
            mock_conflict_close(cwd, draft, number, options)
        case _:
            mock_conflict_links(args)


def mock_conflict_close(cwd: Path, draft: Path, number: str, options: list[str]) -> None:
    """Record the withdrawal comment before attempting to close the draft."""
    if options:
        fail_comment = cwd / "fail-withdrawal-comment"
        if fail_comment.exists():
            fail_comment.unlink()
            sys.exit(1)
        flag, reason = options
        require(flag == "--comment", "unexpected draft close option")
        (cwd / f"withdrawal-{number}").write_text(reason, encoding="utf-8")
    if (cwd / "fail-close").exists():
        (cwd / "fail-close").unlink()
        sys.exit(1)
    branch = (cwd / "draft-branch").read_text(encoding="utf-8")
    closed = cwd / "closed-drafts.json"
    pulls = json.loads(closed.read_text(encoding="utf-8"))
    pulls.append(conflict_pr(branch, int(number), state="closed"))
    closed.write_text(json.dumps(pulls), encoding="utf-8")
    draft.rename(cwd / "withdrawn-draft.md")


def conflict_pr(branch: str, number: int, *, state: str) -> dict[str, object]:
    """Read a fixture pull request using the bare remote's current branch tip."""
    cwd = Path.cwd()
    head = run("git", "--git-dir=remote.git", "rev-parse", f"refs/heads/{branch}", cwd=cwd)
    return {
        "number": number,
        "draft": os.environ.get("DRAFT_STATE", "draft") == "draft",
        "user": {"login": os.environ.get("DRAFT_AUTHOR", "test[bot]")},
        "head": {"sha": head, "ref": branch, "repo": {"full_name": "owner/test"}},
        "auto_merge": None if os.environ.get("DRAFT_DISARMED") else {},
        "state": state,
        "created_at": "2026-01-02T00:00:00Z",
        "merged_at": None,
        "closed_at": None if state == "open" else "2026-01-15T00:00:00Z",
        "body": (cwd / "draft.md").read_text(encoding="utf-8"),
    }


def mock_conflict_links(args: list[str]) -> None:
    """Serve the old draft's comments and allow a failed first attempt."""
    comments = Path("superseded-comments.json")
    match args:
        case ["api", "--paginate", "--slurp", endpoint] if endpoint.startswith("repos/owner/test/issues/"):
            number = endpoint.split("/")[4]
            withdrawal = Path(f"withdrawal-{number}")
            instructions = Path(f"landing-instructions-{number}.json")
            if withdrawal.exists():
                print(json.dumps([[{"user": {"login": "test[bot]"}, "body": withdrawal.read_text(encoding="utf-8")}]]))
            elif instructions.exists():
                print(instructions.read_text(encoding="utf-8"))
            elif number == "2" and comments.exists():
                print(json.dumps([json.loads(comments.read_text(encoding="utf-8"))]))
            else:
                print("[]")
        case ["api", "--method", "POST", endpoint, "-f", body] if endpoint in (
            "repos/owner/test/issues/17/comments",
            "repos/owner/test/issues/18/comments",
            "repos/owner/test/issues/19/comments",
        ):
            instructions = Path(f"landing-instructions-{endpoint.split('/')[4]}.json")
            require(not instructions.exists(), "refresh must not duplicate the landing instructions")
            instructions.write_text(
                json.dumps([[{"user": {"login": "test[bot]"}, "body": body.removeprefix("body=")}]]), encoding="utf-8"
            )
        case ["api", "--method", "POST", "repos/owner/test/issues/2/comments", "-f", body]:
            require(body == "body=Superseded by #9.", "the former draft must link to its replacement")
            failure = Path("fail-link")
            if failure.exists():
                failure.unlink()
                sys.exit(1)
            require(not comments.exists(), "refresh must not duplicate a supersession link")
            comments.write_text(
                json.dumps([{"user": {"login": "test[bot]"}, "body": body.removeprefix("body=")}]), encoding="utf-8"
            )
        case _:
            mock_publish(args)


def mock_verify_approval_retarget(args: list[str]) -> None:
    """Return GitHub's PR candidates and base-ref history."""
    match args:
        case [
            "api",
            "--paginate",
            "--slurp",
            "--method",
            "GET",
            "repos/owner/test/pulls",
            "-f",
            "state=all",
            "-f",
            "head=contributor:feature",
        ]:
            print(Path("retarget-pulls.json").read_text(encoding="utf-8"))
        case ["api", "graphql", "-f", query, "-f", "owner=owner", "-f", "repo=test", "-F", "pr=9"]:
            require("timelineItems(last: 1, itemTypes: [BASE_REF_CHANGED_EVENT])" in query, "read the latest retarget")
            nodes = json.loads(Path("retarget-events.json").read_text(encoding="utf-8"))
            print(json.dumps({"data": {"repository": {"pullRequest": {"timelineItems": {"nodes": nodes}}}}}))
        case ["api", endpoint] if endpoint.startswith("repos/owner/test/git/commits/"):
            commit = endpoint.rsplit("/", 1)[-1]
            require(commit in {"b" * 40, "e" * 40, "f" * 40}, "verify only the expected test merge candidates")
            if os.environ.get("FAIL_GIT_LOOKUP") and commit == "f" * 40:
                Path("commit-lookup-failed").touch()
                sys.exit(1)
            base, head = {"b": ("c", "a"), "e": ("c", "d"), "f": ("d", "a")}[commit[0]]
            print(json.dumps({"parents": [{"sha": base * 40}, {"sha": head * 40}]}))
        case _:
            raise AssertionError(args)


def mock_retarget_approval(args: list[str]) -> None:
    """Return the live PR and model the original workflow run and its new attempt."""
    match args:
        case ["api", "repos/owner/test/pulls/9"]:
            print(Path("current-pr.json").read_text(encoding="utf-8"))
        case [
            "api",
            "--paginate",
            "--slurp",
            "--method",
            "GET",
            "repos/owner/test/actions/workflows/ci-pr-approval.yml/runs",
            "-f",
            "branch=feature",
            "-f",
            "created=<=2026-01-01T12:00:00Z",
        ]:
            print(Path("approval-runs.json").read_text(encoding="utf-8"))
        case [
            "api",
            "repos/owner/test/actions/runs/101/attempts/1/jobs"
            | "repos/owner/test/actions/runs/107/attempts/1/jobs"
            | "repos/owner/test/actions/runs/108/attempts/51/jobs",
        ]:
            print(
                json.dumps({"jobs": [{"name": "PR / Approve", "steps": [{"name": "Confirm approval still applies"}]}]})
            )
        case ["api", "repos/owner/test/actions/runs/106"]:
            require(Path("cancel").exists(), "retire the known failure before polling an unfinished run")
            print(json.dumps({"status": "completed", "conclusion": "success", "run_attempt": 1}))
        case [
            "api",
            (
                "repos/owner/test/actions/runs/105"
                | "repos/owner/test/actions/runs/107"
                | "repos/owner/test/actions/runs/108"
            ) as endpoint,
        ]:
            recent = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            attempt, created_at = {
                "105": (1, recent),
                "107": (1, "2000-01-01T00:00:00Z"),
                "108": (51, recent),
            }[endpoint.rsplit("/", 1)[-1]]
            print(
                json.dumps(
                    {
                        "status": "completed",
                        "conclusion": "failure",
                        "run_attempt": attempt,
                        "created_at": created_at,
                    }
                )
            )
        case ["api", "repos/owner/test/actions/runs/105/attempts/1/jobs"]:
            print(json.dumps({"jobs": [{"name": "PR / Approve", "steps": []}]}))
        case ["api", "repos/owner/test/actions/runs/101"]:
            rerun = Path("rerun").exists()
            cancelled = Path("cancel").exists()
            print(
                json.dumps(
                    {
                        "status": "queued" if rerun and not cancelled else "completed",
                        "conclusion": "cancelled" if cancelled else "failure",
                        "run_attempt": 2 if rerun else 1,
                        "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                )
            )
        case ["api", "--method", "POST", "repos/owner/test/actions/runs/101/rerun", "--silent"]:
            Path("rerun").touch()
        case ["api", "--method", "POST", "repos/owner/test/actions/runs/101/cancel", "--silent"]:
            require(Path("rerun").exists(), "the workflow must cancel the new attempt")
            Path("cancel").touch()
        case _:
            mock_verify_approval_retarget(args)


def mock_gh() -> None:
    """Dispatch the fake GitHub CLI installed in the fixture's PATH."""
    if os.environ["MOCK_MODE"] == "review":
        mock_review(sys.argv[1:])
    elif os.environ["MOCK_MODE"] == "retarget-approval":
        mock_retarget_approval(sys.argv[1:])
    elif os.environ["MOCK_MODE"] == "conflict":
        mock_conflict(sys.argv[1:])
    elif os.environ["MOCK_MODE"] == "performance-report":
        mock_performance_report(sys.argv[1:])
    elif sys.argv[1:7] == ["api", "--paginate", "--slurp", "-X", "GET", "repos/owner/test/pulls"]:
        mock_automatic_prs(sys.argv[7:])
    elif sys.argv[1] == "api":
        mock_attestation(sys.argv[1:])
    else:
        mock_publish(sys.argv[1:])


def close_forward_merge(repo: Repo) -> None:
    """Check cleanup leases, manual work detection, and the attestation order."""
    check = workflow_step("forward-merge", "forward-merge", "id", "check")
    cleanup = workflow_step("forward-merge", "forward-merge", "id", "cleanup")
    publish = workflow_step("forward-merge", "forward-merge", "id", "publish")
    repo.commit("base")
    repo.push("develop")
    repo.commit("merge")
    repo.push(BRANCH)
    repo.email(PERSON_EMAIL)
    repo.commit("fix")

    # A push between inspection and deletion must survive the failed lease.
    repo.bash(cleanup, success=False, number="1", head=repo.rev(f"origin/{BRANCH}"))
    require(repo.exists("disarmed") and not repo.exists("closed"), "automatic merge was disarmed and PR stayed open")
    require(repo.remote_head() == repo.rev(), "remote kept the expected fixture commit")

    # As long as the PR is open, its branch may reappear even after a successful deletion.
    repo.push(REF, "HEAD^", "./remote.git")
    repo.touch("recreate")
    require(
        "::warning::Pull request #1 is still open" in repo.bash(cleanup, number="1", head=repo.rev(f"origin/{BRANCH}")),
        "cleanup must report that the recreated PR is still open",
    )
    require(not repo.exists("closed"), 'not repo.exists("closed")')
    require(repo.remote_head() == repo.rev(), "remote kept the expected fixture commit")

    # A human source commit belongs to the normal bot merge. Only unique work needs protection.
    check_branch_routing(repo, check)
    check_publish(repo, publish)


def check_branch_routing(repo: Repo, check: str) -> None:
    """Classify automatic and manual changes, including old stable ancestry."""
    repo.git("switch", "-qc", "source", "origin/develop")
    repo.commit("source")
    repo.push("stable")
    repo.git("switch", "-qc", "candidate", "origin/develop")
    repo.email(BOT_EMAIL)
    repo.git("merge", "-q", "--no-ff", "-m", "merge", "source")
    repo.push(BRANCH)
    approved = repo.rev()
    (repo.path / "approved").write_text(f"{approved}\n")
    check_automatic_pr_reuse(repo, check)

    repo.email(PERSON_EMAIL)
    repo.commit("fix")
    repo.push(BRANCH)
    repo.routing(check, "manual")
    repo.git("switch", "-qc", "target", "origin/develop")
    repo.commit("advance")
    repo.push("develop")
    repo.git("switch", "-q", "candidate")
    repo.routing(check, "manual")
    repo.email(BOT_EMAIL)
    repo.commit("follow-up")
    repo.push(BRANCH)
    repo.routing(check, "manual")

    # Rebuilding the original bot merge is safe even after the target advances.
    repo.push(REF, "HEAD~2")
    repo.routing(check, "merge")

    repo.git("switch", "-q", "--detach", f"origin/{BRANCH}")
    repo.git("-c", "user.email=", "commit", "-q", "--amend", "--no-edit")
    repo.push(BRANCH)
    repo.routing(check, "manual")

    # A push from a person is manual even with bot metadata or a previous attestation.
    repo.git("-c", f"user.email={BOT_EMAIL}", "commit", "-qm", "manual edit with bot email", "--allow-empty")
    repo.push(BRANCH)
    (repo.path / "approved").write_text(f"{approved}\n{repo.rev()}\n")
    repo.env.update(EVENT_REF=REF, EVENT_HEAD=repo.rev())
    repo.routing(check, "manual")
    repo.env.update(EVENT_REF="", EVENT_HEAD="")
    (repo.path / "approved").write_text(f"{approved}\n")
    repo.routing(check, "manual")

    repo.git("switch", "-q", "target")
    repo.git("merge", "-q", "--no-ff", "-m", "land source", "source")
    repo.push("develop")
    repo.routing(check, "manual")

    repo.push(REF, approved)
    require(
        f"head={approved}" in repo.routing(check, "cleanup"), 'f"head={approved}" in repo.routing(check, "cleanup")'
    )


def check_automatic_pr_reuse(repo: Repo, check: str) -> None:
    """Find the app's open PR on a rerun and update it by number."""
    pr = workflow_step("forward-merge", "forward-merge", "id", "pr")
    for expected in ("", "3"):
        outputs = repo.routing(check, "merge")
        number = next(output.removeprefix("number=") for output in outputs if output.startswith("number="))
        require(number == expected, "only the same-repository app PR can be reused")
        repo.output.write_text("", encoding="utf-8")
        repo.bash(pr, NUMBER=number)
        require(repo.output.read_text(encoding="utf-8").splitlines() == ["number=3"], "PR number must be stable")
    require(repo.exists("automatic-pr-edited"), "the second run must update the existing PR")


def check_publish(repo: Repo, publish: str) -> None:
    """Check the order of the attestation and the branch update."""
    repo.git("switch", "-qC", BRANCH, "origin/develop")
    repo.commit("advance target again")
    expected_base = repo.rev()
    repo.git("merge", "-q", "--no-ff", "-m", "rebuild forward merge", f"origin/{BRANCH}")
    candidate = repo.rev()
    repo.git("switch", "--detach", "origin/stable")
    repo.output.write_text("", encoding="utf-8")
    env = {
        "EXPECTED_BASE": expected_base,
        "GITHUB_RUN_ID": "10",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SERVER_URL": "https://example.org",
    }
    repo.bash(publish, success=True, PREVIOUS=repo.rev(f"origin/{BRANCH}"), **env)
    require(repo.exists("attested"), 'repo.exists("attested")')
    require(
        f"head={candidate}" in repo.output.read_text(encoding="utf-8").splitlines(),
        "attestation must select the merge candidate from the separate checkout",
    )
    require(repo.remote_head() == candidate, "remote must receive the merge candidate")
    repo.git(
        "--git-dir=remote.git",
        "show-ref",
        "--verify",
        "--quiet",
        "refs/heads/attest/forward-merge-stable-develop-10-1",
        success=False,
    )

    # Rebuilding the same tree and parents can produce a different commit ID.
    repo.git("switch", BRANCH)
    repo.git("commit", "-q", "--amend", "-m", "rebuild the same merge")
    repo.git("switch", "--detach", "origin/stable")
    repo.output.write_text("", encoding="utf-8")
    repo.bash(publish, success=True, PREVIOUS=candidate, **env)
    require(
        f"head={candidate}" in repo.output.read_text(encoding="utf-8").splitlines(),
        "equivalent merges must reuse the previously published head",
    )
    require(repo.remote_head() == candidate, "equivalent merges must preserve the remote branch tip")


def conflicting_release_lines(repo: Repo) -> None:
    """Create source and target branches that both change the same manifest line."""
    path = repo.path / "Cargo.toml"
    path.write_text('version = "0.1.0"\n', encoding="utf-8")
    repo.git("add", path.name)
    repo.commit("common base")
    common = repo.rev()
    path.write_text('version = "0.2.0"\n', encoding="utf-8")
    repo.git("add", path.name)
    repo.commit("target")
    repo.push("develop")
    repo.git("switch", "--detach", common)
    path.write_text('version = "0.1.1"\n', encoding="utf-8")
    repo.git("add", path.name)
    repo.commit("source")
    repo.push("refs/heads/stable")


def check_conflict_publication(repo: Repo) -> None:
    """Exercise the workflow's conflict and clean routes using the archived publisher."""
    merge = workflow_step("forward-merge", "forward-merge", "id", "merge")
    publish = workflow_step("forward-merge", "forward-merge", "id", "conflict")
    conflicting_release_lines(repo)

    tools = repo.path / "scripts"
    (tools / "lib").mkdir(parents=True)
    for file in ("__init__.py", "cmd.py"):
        shutil.copy2(ROOT / "scripts/lib" / file, tools / "lib")
    shutil.copy2(ROOT / "scripts/publish-forward-merge-conflict.py", tools)
    helper = tools / "forward-merge.py"
    helper.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        '[[ "$(git symbolic-ref --short HEAD)" == "${BRANCH}" ]]\n'
        '[[ "$(git rev-parse HEAD)" == "$(git rev-parse "origin/${TARGET}")" ]]\n'
        'if [[ "${SIMULATE_CONFLICT}" == true ]]; then\n'
        "  printf 'error: resolve and add these files:\\n  Cargo.toml\\n' >&2\n  exit 3\nfi\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    repo.git("add", "scripts")
    repo.commit("fixture workflow tools")
    repo.env.update(
        CONFLICT_BRANCH_PREFIX=CONFLICT_PREFIX,
        MANUAL_BRANCH_PREFIX="merge/manual-stable-into-develop/",
        GITHUB_RUN_ATTEMPT="1",
        GITHUB_SERVER_URL="https://example.org",
        GITHUB_RUN_ID="10",
        GITHUB_STEP_SUMMARY=str(repo.path / "summary"),
        GITHUB_WORKFLOW_SHA=repo.rev(),
        RUNNER_TEMP=str(repo.path),
    )

    repo.bash(merge, SIMULATE_CONFLICT="true")
    require(repo.rev() == repo.env["GITHUB_WORKFLOW_SHA"], "the merge must leave the workflow checkout at its revision")
    require(len(repo.git("worktree", "list").splitlines()) == 1, "the merge worktree must be removed")
    require(repo.output.read_text(encoding="utf-8").splitlines() == ["conflict=true"], "conflicts take the draft route")
    repo.touch("fail-create")
    repo.bash(publish, success=False)
    tracking = f"origin/{CONFLICT_BRANCH}"
    source = repo.rev("origin/stable")
    target = repo.rev("origin/develop")
    require(repo.rev(tracking) == source, "published draft branch must point directly to the source commit")
    repo.bash(publish)
    require(repo.rev(tracking) == source, "retry must reuse the already published source commit")
    conflict = repo.git("merge-tree", "--write-tree", target, tracking, success=False)
    require("CONFLICT (content): Merge conflict in Cargo.toml" in conflict, "draft must expose the branch conflict")
    draft = repo.path / "draft.md"
    report = draft.read_text(encoding="utf-8")
    for expected in (
        repo.rev("origin/stable"),
        target,
        "Cargo.toml",
        "/actions/runs/10",
        "/docs/guidelines/branches-and-versioning.md#fixes-for-released-lines",
        "Push the signed resolution to this draft's branch",
        "keep auto-merge off",
        "Wait for CodeQL and CI, including `Test / Other`, to pass.",
        "Review the resolution and wait for `PR / Approve`",
    ):
        require(expected in report, f"draft report must include {expected}")

    require(
        report.index("### Resolve the conflicts") < report.index("<details>") < report.index("Cargo.toml"),
        "the draft must show the resolution steps before the collapsible diagnostics",
    )
    require(
        report.index("Review the resolution") < report.index("`PR / Approve`") < report.index("Create a merge commit"),
        "the draft must place the approval check between the review and the merge",
    )
    check_conflict_ownership(repo, publish, tracking, report)
    check_conflict_refresh(repo, merge, publish, tracking)
    repo.output.write_text("", encoding="utf-8")
    checkout = repo.rev()
    repo.bash(merge, SIMULATE_CONFLICT="false")
    require(
        repo.output.read_text(encoding="utf-8").splitlines() == ["merged=true"], "clean merges take the usual route"
    )
    require(repo.rev() == checkout, "a clean merge must also preserve the workflow checkout")
    require(repo.rev(REF) == repo.rev("origin/develop"), "the clean merge must start from the target revision")
    repo.push(BRANCH, REF)
    pr = workflow_step("forward-merge", "forward-merge", "id", "pr")
    repo.output.write_text("", encoding="utf-8")
    repo.bash(pr, NUMBER="")
    require(repo.output.read_text(encoding="utf-8").splitlines() == ["number=3"], "clean publication opens a normal PR")


def check_conflict_ownership(repo: Repo, publish: str, tracking: str, report: str) -> None:
    """Preserve the prior head if the PR is ready or was created by a maintainer."""
    source = repo.rev(tracking)
    draft = repo.path / "draft.md"
    repo.git("switch", "--detach", "origin/stable")
    repo.commit("stable advances before the next publication")
    repo.push("stable")
    for state, author, disarmed in (("ready", "test[bot]", "true"), ("draft", "maintainer", "")):
        repo.bash(publish, GITHUB_RUN_ID="11", DRAFT_STATE=state, DRAFT_AUTHOR=author, DRAFT_DISARMED=disarmed)
        require(repo.rev(tracking) == source, f"publication must preserve the head of a {state} PR by {author}")
        require(draft.read_text(encoding="utf-8") == report, "publication must preserve the existing PR description")
        require(not repo.exists("draft-disarmed"), "publication must preserve maintainer-owned auto-merge settings")


def check_legacy_migration(repo: Repo, publish: str, tracking: str) -> None:
    """Replace empty legacy reports while preserving commits that change files."""
    draft = repo.path / "draft.md"
    draft_branch = repo.path / "draft-branch"
    draft_number = repo.path / "draft-number"
    original_number = draft_number.read_text(encoding="utf-8")
    original_body = draft.read_text(encoding="utf-8")
    legacy_body = "Open a pull request to `develop` from your maintainer account.\n\nMaintainer notes\n"
    draft.write_text(legacy_body, encoding="utf-8")
    draft_number.write_text("17", encoding="utf-8")
    draft_branch.write_text(CONFLICT_PREFIX, encoding="utf-8")
    original_head = repo.rev(tracking)
    legacy_ref = f"refs/heads/{CONFLICT_PREFIX}"
    legacy_tracking = f"origin/{CONFLICT_PREFIX}"
    repo.git("switch", "--detach", "origin/develop")
    subject = "Track conflicts merging stable into develop"
    path = repo.path / "Cargo.toml"
    path.write_text('version = "0.2.1"\n', encoding="utf-8")
    repo.git("add", path.name)
    repo.commit(subject)
    repo.push(legacy_ref)
    nonempty = repo.rev()
    repo.bash(publish, GITHUB_RUN_ID="11", DRAFT_DISARMED="true")
    require(repo.rev(legacy_tracking) == nonempty, "legacy report metadata must not authorize rewriting file changes")

    repo.git("switch", "--detach", "origin/develop")
    repo.commit(subject)
    repo.push(legacy_ref)
    repo.bash(publish, GITHUB_RUN_ID="11")
    require(repo.rev(legacy_tracking) == repo.rev("origin/stable"), "the fixed-name draft must migrate in place")
    require(repo.exists("draft-disarmed"), "publication must disable auto-merge")
    repo.bash(publish, GITHUB_RUN_ID="12", DRAFT_DISARMED="true")
    require(
        draft.read_text(encoding="utf-8") == legacy_body + "\nMaintainer notes\n",
        "migration must preserve the edited description and concurrent notes",
    )
    check_landing_instructions(repo, 17)

    require(repo.rev(tracking) == original_head, "refresh must not move the separate incident branch")
    draft_branch.write_text(CONFLICT_BRANCH, encoding="utf-8")
    for number, obsolete in (
        (18, "Open a PR into `develop` from your maintainer account."),
        (19, "Get approval from another maintainer for the latest commit and wait for `PR / Approve`."),
    ):
        draft_number.write_text(str(number), encoding="utf-8")
        previous_body = f"{obsolete}\n\nMaintainer notes\n"
        draft.write_text(previous_body, encoding="utf-8")
        repo.bash(publish, GITHUB_RUN_ID="12", DRAFT_DISARMED="true")
        check_landing_instructions(repo, number)
        require(draft.read_text(encoding="utf-8") == previous_body, "refresh must preserve the edited description")

    draft.write_text(original_body, encoding="utf-8")
    draft_number.write_text(original_number, encoding="utf-8")


def check_landing_instructions(repo: Repo, number: int) -> None:
    """Verify the correction points to current instructions for the original PR."""
    comment = repo.path / f"landing-instructions-{number}.json"
    instructions = json.loads(comment.read_text(encoding="utf-8"))[0][0]["body"]
    for expected in ("Use this pull request", "Keep auto-merge off", "/blob/stable/"):
        require(expected in instructions, f"the existing draft's correction must include {expected}")


def check_conflict_refresh(repo: Repo, merge: str, publish: str, tracking: str) -> None:
    """Protect maintainer files, description edits, and concurrent work."""
    draft = repo.path / "draft.md"
    check_legacy_migration(repo, publish, tracking)

    repo.git("switch", "--detach", "origin/stable")
    repo.commit("new source change")
    repo.push("stable")
    body = draft.read_text(encoding="utf-8")
    summary = Path(repo.env["GITHUB_STEP_SUMMARY"])
    summary.write_text("", encoding="utf-8")
    repo.bash(merge, SIMULATE_CONFLICT="true")
    require(
        "error: resolve and add these files:\n  Cargo.toml" in summary.read_text(encoding="utf-8"),
        "later conflicts must publish their diagnostics in the workflow run summary",
    )
    repo.bash(publish, GITHUB_RUN_ID="12", DRAFT_DISARMED="true")
    require(repo.rev(tracking) == repo.rev("origin/stable"), "draft must advance directly to the latest source")
    require(draft.read_text(encoding="utf-8") == body, "refresh must preserve the draft description")

    repo.git("switch", "--detach", "origin/develop")
    repo.email(PERSON_EMAIL)
    repo.git("merge", "--no-commit", "--no-ff", tracking, success=False)
    repo.git("checkout", "--ours", "--", "Cargo.toml")
    repo.git("add", "Cargo.toml")
    repo.commit("resolve the forward merge")
    concurrent = repo.rev()
    repo.git("switch", "--detach", "origin/stable")
    repo.commit("another source change")
    repo.push("stable")
    repo.email(BOT_EMAIL)
    race = repo.path / "race-push"
    race.write_text(concurrent, encoding="utf-8")
    repo.bash(publish, success=False, GITHUB_RUN_ID="13")
    require(
        repo.git("--git-dir=remote.git", "rev-parse", CONFLICT_REF) == concurrent,
        "the stale lease must preserve the concurrent push",
    )
    race.unlink()
    repo.git("fetch", "-q", "origin")
    repo.bash(publish, GITHUB_RUN_ID="14", DRAFT_DISARMED="true")
    require(repo.rev(tracking) == concurrent, "an open draft must preserve independent maintainer work")
    repo.push("develop", concurrent)
    repo.bash(publish, GITHUB_RUN_ID="15", DRAFT_DISARMED="true")
    require(repo.rev(tracking) == concurrent, "migration must preserve a resolution that already reached develop")
    check_conflict_replacement(repo, publish, tracking, concurrent)


def check_conflict_replacement(repo: Repo, publish: str, tracking: str, resolution: str) -> None:
    """Keep closed branches and link a replacement draft in both directions."""
    draft = repo.path / "draft.md"
    pages = json.loads(repo.bash(LIST_CONFLICT_DRAFTS))
    old = pages[1][0]
    old["state"] = "closed"
    old["closed_at"] = "2026-01-10T00:00:00Z"
    fork = {**old, "number": 3, "head": {**old["head"], "repo": {"full_name": "fork/test"}}}
    merged = {**old, "number": 1, "merged_at": "2026-01-01T00:00:00Z", "closed_at": "2026-01-01T00:00:00Z"}
    earlier = {**old, "number": 5, "closed_at": "2026-01-05T00:00:00Z"}
    repo.write("closed-drafts.json", [fork, merged, earlier, old])
    draft.rename(repo.path / "closed-draft.md")

    check_conflict_withdrawal(repo, publish, draft)

    repo.touch("fail-link")
    repo.bash(publish, GITHUB_RUN_ID="17", success=False)
    replacement = f"origin/{CONFLICT_PREFIX}-17-1"
    require(repo.rev(replacement) == repo.rev("origin/stable"), "replacement must get a fresh source-based branch")
    require(repo.rev(tracking) == resolution, "replacement must preserve the retired branch")
    require(
        "Supersedes #2." in draft.read_text(encoding="utf-8"),
        "replacement must reference the most recently closed draft, not the highest-numbered one",
    )
    body = "Maintainer notes above the link.\n\n" + draft.read_text(encoding="utf-8")
    draft.write_text(body, encoding="utf-8")
    repo.git("switch", "--detach", replacement)
    repo.email(PERSON_EMAIL)
    repo.commit("maintainer work on the replacement")
    maintainer = repo.rev()
    repo.push(f"refs/heads/{CONFLICT_PREFIX}-17-1")
    (repo.path / "draft-disarmed").unlink()
    repo.touch("fail-link")
    repo.bash(publish, success=False, GITHUB_RUN_ID="18")
    require(repo.exists("draft-disarmed"), "auto-merge must be disabled even if the backlink request fails")
    body += "\nMaintainer notes\n"
    reopened = "2026-01-12T00:00:00Z"
    repo.write(
        "closed-drafts.json",
        [
            {**pr, "merged_at": reopened, "closed_at": reopened} if pr["number"] == 1 else pr
            for pr in json.loads((repo.path / "closed-drafts.json").read_text(encoding="utf-8"))
        ],
    )
    repo.bash(publish, GITHUB_RUN_ID="18", DRAFT_DISARMED="true")
    require(repo.rev(replacement) == maintainer, "backlink repair must preserve commits")
    require(draft.read_text(encoding="utf-8") == body, "backlink repair must preserve notes above the link")
    require(
        repo.exists("superseded-comments.json"),
        "retry must backfill the link from the former draft, even after an older draft merged",
    )
    repo.bash(publish, GITHUB_RUN_ID="19", DRAFT_DISARMED="true")
    check_conflict_after_merged_draft(repo, publish, draft)


def check_conflict_after_merged_draft(repo: Repo, publish: str, draft: Path) -> None:
    """Open a draft without a predecessor once a merged draft followed every closed one."""
    closed, (current,) = json.loads(repo.bash(LIST_CONFLICT_DRAFTS))
    time = "2026-02-01T00:00:00Z"
    landed = {**current, "state": "closed", "merged_at": time, "closed_at": time}
    repo.write("closed-drafts.json", [*closed, landed])
    draft.rename(repo.path / "merged-draft.md")
    repo.bash(publish, GITHUB_RUN_ID="20")
    require(draft.exists(), "a new incident must open a draft")
    require(
        "Supersedes #" not in draft.read_text(encoding="utf-8"),
        "a draft must not reference drafts closed before the last merged one",
    )
    check_conflict_after_reopened_draft(repo, publish, draft)


def check_conflict_after_reopened_draft(repo: Repo, publish: str, draft: Path) -> None:
    """Order drafts by time when a maintainer merges a reopened draft with a lower number."""
    closed, (current,) = json.loads(repo.bash(LIST_CONFLICT_DRAFTS))
    later = {**current, "state": "closed", "closed_at": "2026-03-01T00:00:00Z"}
    time = "2026-03-02T00:00:00Z"
    reopened = {**current, "number": current["number"] - 1, "state": "closed", "merged_at": time, "closed_at": time}
    repo.write("closed-drafts.json", [*closed, reopened, later])
    draft.rename(repo.path / "closed-before-merge-draft.md")
    repo.bash(publish, GITHUB_RUN_ID="21")
    require(draft.exists(), "a new incident must open a draft")
    require(
        "Supersedes #" not in draft.read_text(encoding="utf-8"),
        "a draft must not reference drafts closed before a later merge of a lower-numbered draft",
    )
    check_conflict_after_manual_merge(repo, publish, draft)


def check_conflict_after_manual_merge(repo: Repo, publish: str, draft: Path) -> None:
    """End the incident when a maintainer lands the resolution from a manual forward-merge branch."""
    closed, (current,) = json.loads(repo.bash(LIST_CONFLICT_DRAFTS))
    time = "2026-04-01T00:00:00Z"
    # Opened after the March draft merge, so only the April manual landing retires it.
    abandoned = {
        **current,
        "state": "closed",
        "created_at": "2026-03-03T00:00:00Z",
        "closed_at": "2026-04-02T00:00:00Z",
    }
    head = {**current["head"], "ref": "merge/manual-stable-into-develop/resolution"}
    landed = {
        **current,
        "number": 30,
        "user": {"login": "maintainer"},
        "head": head,
        "state": "closed",
        "merged_at": time,
        "closed_at": time,
    }
    repo.write("closed-drafts.json", [*closed, abandoned, landed])
    draft.rename(repo.path / "closed-before-manual-merge-draft.md")
    repo.bash(publish, GITHUB_RUN_ID="22")
    require(draft.exists(), "a new incident must open a draft")
    require(
        "Supersedes #" not in draft.read_text(encoding="utf-8"),
        "a draft must not reference drafts opened before a manual forward merge landed",
    )


def check_conflict_withdrawal(repo: Repo, publish: str, draft: Path) -> None:
    """Recover interrupted withdrawals without moving the branch."""
    repo.touch("race-create")
    repo.touch("fail-withdrawal-comment")
    branch = f"{CONFLICT_PREFIX}-16-1"
    failed = repo.bash(f"{{\n{publish}\n}} 2>&1", GITHUB_RUN_ID="16", success=False)
    created = (repo.path / "created-race-head").read_text(encoding="utf-8")
    raced_ref = f"refs/heads/{branch}"
    require(repo.git("--git-dir=remote.git", "rev-parse", raced_ref) == created, "preserve the raced head")
    require(draft.exists() and not repo.exists("withdrawal-8"), "a failed comment leaves the PR open without a marker")
    require(
        f"Tracking branch {branch} changed during publication of PR #8." in failed
        and "close it and keep the branch" in failed,
        "the workflow must identify the PR and branch to recover after a failed comment",
    )
    repo.touch("fail-close")
    repo.bash(
        "gh pr close 8 --repo owner/test --comment "
        '"Withdrawn because the branch changed during publication. The branch was preserved."',
        success=False,
    )
    require(draft.exists() and repo.exists("withdrawal-8"), "the withdrawal comment must survive a failed close")
    repo.bash(publish, GITHUB_RUN_ID="16", DRAFT_STATE="ready", DRAFT_DISARMED="true")
    require(draft.exists(), "a withdrawal retry needs the current pull request head")
    repo.git("fetch", "-q", "origin")
    repo.bash(publish, GITHUB_RUN_ID="16", DRAFT_STATE="ready")
    require(not repo.exists("superseded-comments.json"), "a withdrawn draft must not receive a supersession link")
    require(
        not draft.exists() and repo.exists("withdrawn-draft.md"),
        "a pending withdrawal must close the PR even after it is marked ready",
    )
    require(repo.git("--git-dir=remote.git", "rev-parse", raced_ref) == created, "preserve the raced head")
    (repo.path / "race-create").unlink()


def event(repo: Repo, head: str, base: str, branch: str, *, bot: bool = False, fork: bool = False) -> None:  # noqa: PLR0913 - event varies both actor and source repository
    """Write a develop PR event for the policy scripts."""
    repo.write(
        "event.json",
        {
            "pull_request": {
                "number": 1,
                "author_association": "OWNER",
                "head": {"sha": head, "ref": branch, "repo": {"full_name": "fork/test" if fork else "owner/test"}},
                "base": {
                    "sha": base,
                    "ref": "develop",
                    "repo": {"owner": {"id": 123, "type": "User"}},
                },
                "user": {
                    "id": 234988995 if bot else 123,
                    "login": "missionis[bot]" if bot else "maintainer",
                    "type": "Bot" if bot else "User",
                },
            }
        },
    )


def attest(repo: Repo, base: str, creator: int) -> None:
    """Publish a mocked automatic forward-merge attestation."""
    repo.write(
        "statuses.json",
        [
            [],
            [
                {
                    "context": "forward-merge/automatic",
                    "state": "success",
                    "description": f"develop:{base}",
                    "creator": {"id": creator},
                }
            ],
        ],
    )


def review(repo: Repo, head: str, state: str = "APPROVED", user_type: str = "User") -> None:
    """Set the latest review of the fixture's second user."""
    repo.write(
        "reviews.json",
        [
            [
                {
                    "id": 1,
                    "state": state,
                    "commit_id": head,
                    "author_association": "COLLABORATOR",
                    "user": {"id": 456, "login": "reviewer", "type": user_type},
                }
            ]
        ],
    )


def write_collaborators(repo: Repo, *ids: int) -> None:
    """Return each writer on a separate page."""
    repo.write(
        "collaborators.json", [[{"id": user_id, "type": "User", "permissions": {"push": True}}] for user_id in ids]
    )


def check_review_policy(repo: Repo, approval_step: str) -> None:
    """Check the attestation, reviewer permissions, dismissal, and stable ancestry policy."""
    scripts = ROOT / "build/ci"
    verified = f'bash "{scripts / "verified-forward-merge.sh"}"'
    policy = f'bash "{scripts / "check-forward-merge-review.sh"}"'
    base, head, edited = "1" * 40, "2" * 40, "3" * 40
    event(repo, head, base, BRANCH, bot=True)
    attest(repo, base, 234988995)
    repo.bash(verified)
    repo.bash(policy)
    event(repo, head, edited, BRANCH, bot=True)
    repo.bash(verified, success=False)
    event(repo, edited, base, BRANCH, bot=True)
    repo.bash(verified, success=False)
    repo.bash(policy, success=False)
    event(repo, head, base, BRANCH, bot=True)
    attest(repo, base, 123)
    repo.bash(verified, success=False)
    repo.bash(policy, success=False)

    event(repo, edited, base, "merge/manual-stable-into-develop/conflict")
    repo.bash(verified, success=False)
    repo.write("reviews.json", [[]])
    write_collaborators(repo, 123, 456)
    repo.bash(policy, success=False)
    review(repo, head)
    repo.bash(policy, success=False)
    review(repo, edited)
    repo.write("permission.json", {"permission": "read"})
    repo.bash(policy, success=False)
    repo.write("permission.json", {"permission": "write"})
    repo.bash(policy)
    review(repo, edited, "DISMISSED")
    repo.bash(policy, success=False)
    review(repo, edited, user_type="Bot")
    repo.bash(policy, success=False)

    check_protected_checkout(repo, approval_step, scripts)


def check_protected_checkout(repo: Repo, approval_step: str, scripts: Path) -> None:
    """Prove the real workflow steps load protected policy even with a permissive PR checkout."""
    codeql = workflow_step("code-scanning", "analyze", "name", "Check for a verified automatic forward merge")
    policy_dir = repo.path / "build/ci"
    policy_dir.mkdir(parents=True)
    names = ("verified-forward-merge.sh", "check-forward-merge-review.sh")
    for name in names:
        shutil.copyfile(scripts / name, policy_dir / name)
    repo.git("add", "build")
    repo.commit("protected policy")
    repo.push("stable")
    for name in names:
        (policy_dir / name).write_text("exit 0\n", encoding="utf-8")
    repo.output.write_text("", encoding="utf-8")

    base, head, edited = "1" * 40, "2" * 40, "3" * 40
    event(repo, edited, base, BRANCH, bot=True)
    repo.bash(codeql)
    require(repo.output.read_text(encoding="utf-8") == "", 'repo.output.read_text(encoding="utf-8") == ""')
    repo.bash(approval_step, success=False)
    event(repo, head, base, BRANCH, bot=True)
    attest(repo, base, 234988995)
    repo.bash(codeql)
    require(
        "verified=true" in repo.output.read_text(encoding="utf-8").splitlines(),
        '"verified=true" in repo.output.read_text(encoding="utf-8").splitlines()',
    )
    repo.bash(approval_step)

    common = repo.rev()
    repo.commit("develop")
    develop = repo.rev()
    repo.commit("feature")
    for branch in ("feature", BRANCH, "merge/manual-stable-into-develop/conflict"):
        event(repo, repo.rev(), develop, branch, fork=True)
        repo.bash(approval_step)

    repo.git("switch", "--detach", "-q", common)
    repo.commit("stable")
    older_stable = repo.rev()
    repo.commit("stable advances")
    repo.push("stable")
    repo.git("switch", "--detach", "-q", develop)
    repo.git("merge", "-q", "--no-ff", older_stable, "-m", "Merge older stable")
    manual = repo.rev()
    event(repo, manual, develop, "resolve/stable-conflict")
    review(repo, develop)
    repo.bash(approval_step, success=False)
    review(repo, manual)
    repo.bash(approval_step)
    review(repo, manual, "DISMISSED")
    repo.bash(approval_step, success=False)

    check_sole_maintainer_approval(repo, approval_step, develop, older_stable, manual)
    check_conflict_approval(repo, approval_step, develop, older_stable, manual)


def check_sole_maintainer_approval(repo: Repo, approval_step: str, base: str, stable: str, head: str) -> None:
    """Only a signed merge by the sole maintainer can land without a review."""
    branch = "merge/manual-stable-into-develop/conflict"
    event(repo, head, base, branch)
    repo.write("reviews.json", [[]])
    repo.write("live-pr.json", {"auto_merge": None})
    repo.write("resolution-head.json", head)
    author = {"id": 123, "type": "User", "permissions": {"push": True}}
    reviewer = {**author, "id": 456}
    resolution = {
        "commit": {"verification": {"verified": True}},
        "committer": author,
    }
    repo.write("resolution.json", resolution)
    write_collaborators(repo, 123, 456)
    failure = repo.bash(approval_step, success=False)
    require("A second person" in failure, "a reviewer on a later page must count")
    review(repo, head)
    repo.bash(approval_step)
    repo.write("reviews.json", [[]])
    repo.write("collaborators.json", [[]])
    repo.bash(approval_step, success=False)

    repo.write("collaborators.json", [[author, {**reviewer, "type": "Bot"}]])
    repo.bash(approval_step)
    event(repo, head, base, "resolve/stable-conflict")
    repo.bash(approval_step)
    event_data = json.loads((repo.path / "event.json").read_text(encoding="utf-8"))
    event_data["pull_request"]["base"]["repo"]["owner"]["type"] = "Organization"
    repo.write("event.json", event_data)
    failure = repo.bash(approval_step, success=False)
    require("A second person" in failure, "the exception must be limited to personal repositories")
    event(repo, head, base, branch)
    repo.write("resolution.json", {**resolution, "committer": reviewer})
    repo.bash(approval_step, success=False)
    repo.write("resolution.json", {**resolution, "commit": {"verification": {"verified": False}}})
    repo.bash(approval_step, success=False)
    repo.write("resolution.json", resolution)

    repo.write("live-pr.json", {"auto_merge": {"merge_method": "merge"}})
    repo.bash(approval_step, success=False)
    repo.write("live-pr.json", {"auto_merge": None})
    event(repo, stable, base, branch)
    repo.bash(approval_step, success=False)
    event(repo, head, base, branch, fork=True)
    repo.bash(approval_step, success=False)


def check_conflict_approval(repo: Repo, approval_step: str, base: str, stable: str, head: str) -> None:
    """The original app PR can land a signed resolution with auto-merge off and no reviews."""
    repo.write("live-pr.json", {"auto_merge": None})
    repo.write("resolution-head.json", head)
    resolution = {
        "commit": {"verification": {"verified": True}},
        "author": {"id": 123, "type": "User"},
        "committer": {"id": 789, "type": "User"},
    }
    repo.write("resolution.json", resolution)
    repo.write("reviews.json", [[]])
    check_conflict_merge_heads(repo, approval_step, base, stable, head)

    event(repo, head, base, CONFLICT_BRANCH, bot=True)
    repo.write("resolution-head.json", head)
    repo.write("resolution.json", {**resolution, "commit": {"verification": {"verified": False}}})
    failure = repo.bash(approval_step, success=False)
    require("GitHub-verified signed resolution" in failure, "approval must reject an unverified resolution")
    repo.write("resolution.json", {**resolution, "committer": {"id": 789, "type": "Bot"}})
    failure = repo.bash(approval_step, success=False)
    require("GitHub-verified signed resolution" in failure, "approval must reject a bot committer")
    repo.write("resolution.json", resolution)
    repo.write("live-pr.json", {"auto_merge": {"merge_method": "merge"}})
    failure = repo.bash(approval_step, success=False)
    require("Disable auto-merge" in failure, "approval must reject auto-merge enabled after the event")
    repo.write("live-pr.json", {"auto_merge": None})
    repo.bash(approval_step)


def check_conflict_merge_heads(repo: Repo, approval_step: str, base: str, stable: str, head: str) -> None:
    """Recognize the resolution merge in either parent order, on either app conflict branch."""
    event(repo, head, base, CONFLICT_BRANCH, bot=True)
    repo.bash(approval_step)

    # The legacy PR joined the lines in the opposite parent order.
    repo.git("switch", "--detach", "-q", stable)
    repo.git("merge", "-q", "--no-ff", base, "-m", "Resolve from the stable side")
    stable_first = repo.rev()
    repo.write("resolution-head.json", stable_first)
    event(repo, stable_first, base, CONFLICT_PREFIX, bot=True)
    repo.bash(approval_step)

    repo.write("resolution-head.json", head)
    event(repo, head, base, "merge/conflict-stable-into-develop-unrelated", bot=True)
    repo.bash(approval_step, success=False)
    event(repo, head, base, CONFLICT_BRANCH, bot=True, fork=True)
    repo.bash(approval_step, success=False)
    event(repo, head, base, CONFLICT_BRANCH, bot=True)
    event_data = json.loads((repo.path / "event.json").read_text(encoding="utf-8"))
    event_data["pull_request"]["user"]["id"] = 999
    repo.write("event.json", event_data)
    failure = repo.bash(approval_step, success=False)
    require("A maintainer must open" in failure, "only the publishing app may use the conflict PR exception")

    # A signed follow-up merge cannot replace the signed resolution.
    repo.commit("topic")
    topic = repo.rev()
    repo.git("switch", "--detach", "-q", head)
    repo.git("merge", "-q", "--no-ff", topic, "-m", "Merge topic over resolution")
    follow_up = repo.rev()
    extra_parent = repo.git("commit-tree", f"{head}^{{tree}}", "-p", base, "-p", stable, "-p", topic, "-m", "Add topic")

    repo.git("switch", "--detach", "-q", stable)
    repo.commit("Stable topic one")
    stable_topic = repo.rev()
    repo.git("switch", "--detach", "-q", stable)
    repo.commit("Stable topic two")
    repo.git("merge", "-q", "--no-ff", stable_topic, "-m", "Merge stable topics")
    for invalid_head in (repo.rev("origin/stable"), follow_up, extra_parent, repo.rev()):
        event(repo, invalid_head, base, CONFLICT_BRANCH, bot=True)
        repo.write("resolution-head.json", invalid_head)
        failure = repo.bash(approval_step, success=False)
        require("joins stable and develop" in failure, "only the resolution merge can satisfy the conflict policy")


def check_retargeted_approval(repo: Repo) -> None:
    """Check the request sent to GitHub while the same head still targets stable."""
    workflow = "ci-pr-approval-retarget"
    path = ROOT / ".github/workflows" / f"{workflow}.yml"
    config = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    signal_path = ROOT / ".github/workflows/approval-retarget-signal.yml"
    signal = yaml.load(signal_path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    require(
        signal["on"] == {"pull_request": {"branches": ["stable"], "types": ["edited"]}}
        and signal["run-name"]
        == "${{ github.event.changes.base.ref.from == 'develop' && 'Retargeted from develop' || 'Ordinary edit' }}"
        and signal["permissions"] == {}
        and signal["jobs"]["signal"]["if"] == "github.event.changes.base.ref.from == 'develop'",
        "only retargets from develop to stable should send a permissionless signal",
    )
    require(
        config["on"] == {"workflow_run": {"workflows": [signal["name"]], "types": ["completed"]}},
        "the retirement workflow must use a completed signal",
    )
    job = config["jobs"]["retire-approval"]
    require(
        job["if"]
        == "github.event.workflow_run.event == 'pull_request' && "
        "github.event.workflow_run.path == '.github/workflows/approval-retarget-signal.yml' && "
        "github.event.workflow_run.conclusion == 'success' && "
        "github.event.workflow_run.display_title == 'Retargeted from develop'"
        and all("uses" not in step for step in job["steps"])
        and job["steps"][1]["if"] == "steps.retarget.outputs.pr != ''",
        "retirement must use trusted workflow code and a verified retarget",
    )
    verify = workflow_step(workflow, "retire-approval", "id", "retarget")
    step = workflow_step(workflow, "retire-approval", "name", "Retire the approval check from develop")
    head = "a" * 40
    retargeted_at = "2026-01-01T12:00:00Z"
    pull = {
        "number": 9,
        "created_at": "2025-12-30T00:00:00Z",
        "state": "open",
        "head": {"repo": {"full_name": "contributor/test"}, "ref": "feature", "sha": head},
        "base": {"ref": "stable"},
    }
    transition = {"previousRefName": "develop", "currentRefName": "stable", "createdAt": retargeted_at}
    merge_head = "b" * 40
    association = [{"number": 9, "head": {"sha": head}}]
    associated = pull | {"merge_commit_sha": merge_head}
    success = f"pr=9\nhead={head}\nretargeted_at={retargeted_at}\n"
    for pulls, events, run_head, run_prs, expected in (
        ([pull], [transition], head, [], success),
        ([associated], [transition], merge_head, [], success),
        ([associated, associated | {"number": 10}], [transition], merge_head, association, success),
        ([pull], [transition], merge_head, association, ""),
        ([pull, pull | {"number": 10, "state": "closed"}], [transition], head, [], success),
        ([pull, pull | {"number": 10}], [transition], head, [], ""),
        ([pull], [transition], head, [{"number": 9, "head": {"sha": merge_head}}], ""),
        ([pull], [], head, [], ""),
        ([pull], [transition | {"previousRefName": "feature"}], head, [], ""),
        ([pull], [transition | {"createdAt": "2026-01-01T11:55:00Z"}], head, [], ""),
        ([pull], [transition | {"createdAt": "2026-01-01T12:00:02Z"}], head, [], ""),
        ([pull | {"base": {"ref": "develop"}}], [transition], head, [], ""),
        ([pull], [transition], merge_head, [], ""),
    ):
        repo.write("retarget-pulls.json", [pulls])
        repo.write("retarget-events.json", events)
        output_path = repo.path / "github-output"
        output_path.write_text("", encoding="utf-8")
        repo.bash(
            verify,
            RUN_HEAD=run_head,
            RUN_PRS=json.dumps(run_prs),
            HEAD_BRANCH="feature",
            HEAD_OWNER="contributor",
            HEAD_REPO="contributor/test",
            RUN_CREATED="2026-01-01T12:00:01Z",
            GITHUB_OUTPUT=str(output_path),
        )
        require(output_path.read_text(encoding="utf-8") == expected, "only a current, unambiguous retarget may proceed")

    approval_pr = {"number": 9, "head": {"sha": head}, "base": {"ref": "develop", "sha": "c" * 40}}
    failed_run = {
        "id": 101,
        "event": "pull_request",
        "status": "completed",
        "conclusion": "failure",
        "head_sha": head,
        "created_at": "2026-01-01T11:59:00Z",
    }
    repo.write(
        "approval-runs.json",
        [
            {
                "workflow_runs": [
                    failed_run | {"id": 106, "status": "queued", "conclusion": None, "pull_requests": [approval_pr]},
                    failed_run | {"id": 107, "pull_requests": [approval_pr]},
                    failed_run | {"id": 108, "pull_requests": [approval_pr]},
                    failed_run | {"pull_requests": [approval_pr], "head_sha": merge_head},
                    failed_run | {"id": 112, "pull_requests": [approval_pr], "head_sha": "e" * 40},
                    failed_run | {"id": 113, "pull_requests": [approval_pr], "head_sha": "f" * 40},
                    failed_run | {"id": 102, "pull_requests": [approval_pr | {"number": 10}]},
                    failed_run | {"id": 103, "pull_requests": [approval_pr, approval_pr | {"number": 10}]},
                    failed_run | {"id": 104, "conclusion": "success", "pull_requests": [approval_pr]},
                    failed_run
                    | {
                        "id": 110,
                        "pull_requests": [approval_pr | {"base": {"ref": "stable"}}],
                        "created_at": retargeted_at,
                    },
                    failed_run | {"id": 111, "pull_requests": [approval_pr | {"head": {"sha": merge_head}}]},
                    failed_run | {"id": 105, "pull_requests": [approval_pr]},
                    failed_run | {"id": 109, "pull_requests": [approval_pr], "created_at": "2026-01-01T12:00:01Z"},
                ]
            }
        ],
    )
    repo.write("current-pr.json", {"state": "open", "base": {"ref": "stable"}, "head": {"sha": head}})
    repo.bash(
        step,
        success=False,
        PR_NUMBER="9",
        PR_HEAD=head,
        HEAD_BRANCH="feature",
        RETARGETED_AT=retargeted_at,
        FAIL_GIT_LOOKUP="1",
    )
    require(
        repo.exists("commit-lookup-failed") and not repo.exists("rerun"),
        "the failed commit lookup must leave the approval run alone",
    )

    for state, base, live_head in (
        ("open", "develop", head),
        ("open", "stable", "b" * 40),
        ("closed", "stable", head),
        ("open", "stable", head),
    ):
        repo.write("current-pr.json", {"state": state, "base": {"ref": base}, "head": {"sha": live_head}})
        output = repo.bash(step, PR_NUMBER="9", PR_HEAD=head, HEAD_BRANCH="feature", RETARGETED_AT=retargeted_at)
        if (state, base, live_head) != ("open", "stable", head):
            require(not repo.exists("rerun"), "a stale event must leave the current checks alone")
        else:
            require("Approval run 107 is outside GitHub's 30-day rerun window" in output, "report the expired run")
            require("Approval run 108 has reached GitHub's 50-rerun limit" in output, "report the capped run")
    require(repo.exists("cancel"), "retargeting must cancel a new attempt of the original approval run")

    guard = workflow_step("ci-pr-approval", "approval", "name", "Confirm approval still applies")
    sleep = repo.path / "sleep"
    sleep.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    sleep.chmod(0o755)
    base_sha = "b" * 40
    for ref, live_base, live_head in (
        ("stable", base_sha, head),
        ("develop", "c" * 40, head),
        ("develop", base_sha, "d" * 40),
        ("develop", base_sha, head),
    ):
        repo.write(
            "current-pr.json", {"state": "open", "base": {"ref": ref, "sha": live_base}, "head": {"sha": live_head}}
        )
        valid = (ref, live_base, live_head) == ("develop", base_sha, head)
        output = repo.bash(guard, success=valid, PR_NUMBER="9", PR_HEAD=head, PR_BASE=base_sha)
        if not valid:
            require("Update the PR branch or submit a new review" in output, "explain the obsolete rerun")


def check_policy_revision(repo: Repo) -> None:
    """Exercise both revision guards against exact commits and live PR state."""
    repo.commit("base")
    base = repo.rev()
    repo.commit("head")
    head = repo.rev()
    missing = "a" * 40
    workflows = ROOT / ".github/workflows"
    require(
        workflow_step("ci-pr-approval", "approval", "id", "revision")
        == workflow_step("ci-pr-policy", "policy", "id", "revision"),
        "both policy workflows must apply the same revision checks",
    )
    for job in ("approval", "policy"):
        workflow = f"ci-pr-{job}"
        source = (workflows / f"{workflow}.yml").read_text(encoding="utf-8")
        steps = yaml.load(source, Loader=yaml.BaseLoader)["jobs"][job]["steps"]
        checkout = next(step for step in steps if step.get("id") == "checkout")
        require(checkout["continue-on-error"] == "true", "the guard must see failed checkouts")
        guard = next(step for step in steps if step.get("id") == "revision")
        require(
            guard["env"]["PR_BASE_REF"] == "${{ github.event.pull_request.base.ref }}",
            "the guard must check the event's actual target branch",
        )
        available = "steps.revision.outputs.available == 'true'"
        human = f"{available} && github.event.pull_request.user.type != 'Bot'"
        expected_conditions = (
            [available]
            if job == "approval"
            else [
                f"{available} && github.base_ref == 'stable' && github.head_ref == 'merge/master-into-stable'",
                human,
                human,
            ]
        )
        require(
            [step.get("if") for step in steps[steps.index(guard) + 1 :]] == expected_conditions,
            "policy must run only when the event commits are available",
        )
        for outcome, event_head, event_base, live, expected in (
            ("success", head, base, None, "available"),
            ("success", missing, base, ("closed", True, missing, "develop"), "merged"),
            ("success", head, missing, ("open", False, head, "develop"), "failure"),
            ("failure", head, base, ("closed", True, head, "develop"), "merged"),
            ("failure", head, base, ("open", False, head, "develop"), "failure"),
            ("failure", head, base, ("closed", False, head, "develop"), "failure"),
            ("failure", head, base, ("closed", True, missing, "develop"), "failure"),
            ("failure", head, base, ("closed", True, head, "stable"), "failure"),
            ("failure", head, base, None, "failure"),
        ):
            repo.output.write_text("", encoding="utf-8")
            response = repo.path / "revision-pr.json"
            response.unlink(missing_ok=True)
            if live is not None:
                state, merged, live_head, target = live
                repo.write(
                    response.name,
                    {"state": state, "merged": merged, "head": {"sha": live_head}, "base": {"ref": target}},
                )
            repo.bash(
                'gh() { [[ "$*" == "api repos/owner/test/pulls/9" ]] && cat revision-pr.json; }\n' + guard["run"],
                success=expected != "failure",
                CHECKOUT_OUTCOME=outcome,
                PR_NUMBER="9",
                PR_HEAD=event_head,
                PR_BASE=event_base,
                PR_BASE_REF="develop",
            )
            output = repo.output.read_text(encoding="utf-8")
            require(output == ("available=true\n" if expected == "available" else ""), f"{workflow}: {expected}")


def main() -> None:
    """Run the generator scenarios and the tests of the live workflow steps."""
    check_review_triggers()
    with tempfile.TemporaryDirectory() as scratch:
        check_policy_revision(Repo(Path(scratch).resolve(), "review"))
    check_release_ci_dispatch()
    check_performance_verdict_reuse()
    check_coverage_routing()
    with tempfile.TemporaryDirectory() as scratch:
        repo = Repo(Path(scratch).resolve(), "performance-report")
        check_performance_reports(repo)
        check_performance_report_targets(repo)
        check_performance_report_order(repo)
        check_performance_report_cleanup(repo)
    print("Running forward-merge repository scenarios", flush=True)
    result = subprocess.run(
        [str(ROOT / "scripts/test-forward-merge.py")], cwd=ROOT, capture_output=True, text=True, check=False
    )
    if result.returncode:
        print(f"Failed forward-merge repository scenarios (exit {result.returncode})")
        print("::group::Diagnostics for test-forward-merge.py")
        print(result.stdout, end="")
        print(result.stderr, end="")
        print("\n::endgroup::", flush=True)
        sys.exit(result.returncode)
    print(result.stdout, end="", flush=True)

    print("Running forward-merge cleanup and approval policy checks", flush=True)
    with tempfile.TemporaryDirectory() as scratch:
        close_forward_merge(Repo(Path(scratch).resolve(), "publish"))
    with tempfile.TemporaryDirectory() as scratch:
        approval = workflow_step("ci-pr-approval", "approval", "name", "Check forward-merge review requirements")
        check_review_policy(Repo(Path(scratch).resolve(), "review"), approval)
    with tempfile.TemporaryDirectory() as scratch:
        check_retargeted_approval(Repo(Path(scratch).resolve(), "retarget-approval"))
    print("Passed forward-merge cleanup and approval policy checks")
    print("Running forward-merge conflict publication checks", flush=True)
    with tempfile.TemporaryDirectory() as scratch:
        check_conflict_publication(Repo(Path(scratch).resolve(), "conflict"))
    print("Passed forward-merge conflict publication checks")


if __name__ == "__main__":
    main()
