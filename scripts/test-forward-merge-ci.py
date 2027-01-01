#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.5", "types-pyyaml==6.0.12.20261217"]
# ///
"""Run the forward-merge fixtures and check the workflow policy against local Git repositories."""

import json
import os
import runpy
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml
from lib.git import isolated_env

ROOT = Path(__file__).resolve().parent.parent
# Whether one workflow calls the extended checks. The release lines get it first, and master with the next release.
# Then this and what checks the older form can go.
CALLED = (ROOT / ".github/workflows/ci-extended.yml").exists()
BRANCH = "merge/stable-into-develop"
REF = f"refs/heads/{BRANCH}"
CONFLICT_PREFIX = "merge/conflict-stable-into-develop"
CONFLICT_BRANCH = f"{CONFLICT_PREFIX}-10-1"
CONFLICT_REF = f"refs/heads/{CONFLICT_BRANCH}"
LIST_CONFLICT_DRAFTS = "gh api --paginate --slurp -X GET repos/owner/test/pulls -f base=develop -f state=all"
BOT_EMAIL = "bot@example.org"
LANDING_APP = "automerge"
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
    """Preserve each CI workflow's dispatch scope."""
    workflows = ROOT / ".github/workflows"
    queue = runpy.run_path(str(ROOT / "scripts/merge-queue.py"))
    policy = yaml.load((ROOT / queue["POLICY"]).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    ci = yaml.load((workflows / "ci-basic.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    require("pull_request_review" not in policy["on"], "reviews must not rerun PR policy")
    require("pull_request_review" not in ci["on"], "reviews must not rerun the forward-merge tests")
    lifecycle = {"opened", "reopened", "synchronize", "edited", "ready_for_review"}
    require(
        set(policy["on"]["pull_request"]["types"]) >= lifecycle,
        "PR policy must run on PR edits and ready-for-review events as well as commits",
    )
    check_titles(workflows)
    require(ci["on"]["pull_request"] == {}, "basic CI must run on PRs to all branches with the default events")
    other = ci["jobs"]["other"]
    require(
        (other.get("if"), other["name"]) == ("${{ !cancelled() }}", "Test / Other") and not other.get("needs"),
        "Test / Other must run independently of release-only jobs",
    )
    check_workflow_owners(workflows)
    require("if" not in policy["jobs"]["policy"], "PR / Policy must check the workflows in the PRs of bots too")

    publisher = yaml.load((workflows / "forward-merge.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    check_forward_routes(publisher, workflows)
    pair = yaml.load((workflows / "forward-merge-pair.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    check_forward_credentials(publisher, pair, workflows)
    steps = {step["id"]: step for step in pair["jobs"]["publish"]["steps"] if "id" in step}
    current = "steps.lines.outputs.current == 'true'"
    require(
        steps["lines"]["if"] == "steps.check.outputs.merge == 'true' && needs.merge.result == 'success'",
        "each result, also that of a job with nothing to merge, must be about the current lines",
    )
    again = [
        step for step in pair["jobs"]["publish"]["steps"] if step.get("if") == "steps.lines.outputs.current == 'false'"
    ]
    require(
        [step.get("id") for step in again] == ["generate-restart-token", None]
        and "gh workflow run forward-merge.yml" in again[1]["run"]
        and "--ref stable" in again[1]["run"],
        "lines that have moved must be merged again in a new run",
    )
    require(
        steps["verify"]["if"] == f"{current} && needs.merge.outputs.result == 'merged'",
        "only a merge of the current lines is checked",
    )
    require(
        steps["conflict"]["if"]
        == f"{current} && (needs.merge.outputs.result == 'conflict' || steps.verify.outputs.refused == 'true')",
        "conflicts and refused merges of the current lines open a tracking draft",
    )
    require(steps["publish"]["if"] == "steps.verify.outputs.verified == 'true'", "only a checked merge is attested")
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
        master_condition == "github.ref_name == 'master'",
        "master must select the sync route",
    )
    sync = {"source": "master", "target": "stable"}
    forward = {"source": "stable", "target": "develop"}
    require(json.loads(stable_routes + "]") == [forward, sync], "stable pushes must refresh both routes")
    require(json.loads(master_routes + "]") == [sync], "master pushes must sync only to stable")
    require(json.loads(fallback.removeprefix("'").removesuffix("'")) == [forward], "develop must forward from stable")
    pairs = json.loads((ROOT / "build/ci/forward-merge-pairs.json").read_text(encoding="utf-8"))
    routes = [forward, sync]
    require(
        sorted((pair["source"], pair["target"]) for pair in pairs)
        == sorted((route["source"], route["target"]) for route in routes),
        "every forward-merge pair must have a route, and every route a pair",
    )
    for pair in pairs:
        names = f"{pair['source']}-into-{pair['target']}"
        require(
            (pair["reserved"], pair["conflict"], pair["manual"])
            == (f"merge/{names}", f"merge/conflict-{names}", f"merge/manual-{names}/"),
            f"the branches of {names} must follow the documented names",
        )


def check_workflow_owners(workflows: Path) -> None:
    """Give each workflow one owner, and make exceptions only for files that master does not own."""
    owners = json.loads((ROOT / "build/ci/workflow-owners.json").read_text(encoding="utf-8"))
    for name, paths in owners.items():
        require(paths == sorted(set(paths)), f"the paths of {name} must be sorted and unique")
    exceptions = owners.pop("until-next-release")
    require(set(owners) == {"master", "stable", "develop"}, "only these branches may own workflows")
    owned = [path for paths in owners.values() for path in paths]
    require(len(owned) == len(set(owned)), "a file must have only one owner")
    require(not set(exceptions) & set(owners["master"]), "the files that master owns need no exception")
    missing = {path.relative_to(ROOT).as_posix() for path in workflows.iterdir()} - set(owned)
    require(not missing, f"workflow-owners.json must list {sorted(missing)}")
    # Renovate takes the workflows of master from there, and leaves them out elsewhere.
    root = ".github/workflows/"
    others = {file for owner in ("stable", "develop") for file in owners[owner] if file.startswith(root)}
    expected = {f"{root}**", *(f"!{file}" for file in others)}
    renovate = json.loads((ROOT / ".github/renovate.json").read_text(encoding="utf-8"))
    rules = [
        rule
        for rule in renovate["packageRules"]
        if rule.get("matchBaseBranches") in (["master"], ["stable"]) and f"{root}**" in rule.get("matchFileNames", [])
    ]
    require(
        [(rule["matchBaseBranches"], rule["enabled"]) for rule in rules] == [(["master"], True), (["stable"], False)],
        "Renovate must update the workflows of master there, and not on stable",
    )
    for rule in rules:
        require(
            set(rule["matchFileNames"]) == expected,
            f"the rule {rule['description']!r} of renovate.json must leave out exactly the workflows of other owners",
        )
    # Later rules win. A merge into master during a release would stop it, and its workflows run with credentials.
    merging = [rule for rule in renovate["packageRules"] if "automerge" in rule]
    require(
        merging[-1].get("matchBaseBranches") == ["master"] and merging[-1]["automerge"] is False,
        "Renovate must leave the merges into master to a maintainer",
    )
    # On develop, the rules that leave updates to the other branches keep them for the workflows that only it has.
    kept = {f"!{file}" for file in owners["develop"]}
    routes = {
        "Compatible action and tool updates flow forward to develop, except for the files that only it has",
        "Runner images flow forward to develop, except for the workflow that only it has",
    }
    rules = [rule for rule in renovate["packageRules"] if rule["description"] in routes]
    require(
        sorted(rule["description"] for rule in rules) == sorted(routes),
        "renovate.json must have each rule that leaves updates to the other branches once",
    )
    for rule in rules:
        listed = {name for name in rule["matchFileNames"] if name.startswith(f"!{root}")}
        require(
            listed == kept and rule["enabled"] is False and rule.get("matchBaseBranches") == ["develop"],
            f"the rule {rule['description']!r} of renovate.json must keep only the workflows of develop there",
        )


def check_forward_credentials(publisher: dict[str, Any], pair: dict[str, Any], workflows: Path) -> None:
    """Give the credentials only to the job that publishes, and skip the pushes made with them."""
    leaf = yaml.load((workflows / "sync-master-automation.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    declared = publisher["on"]["workflow_call"]["secrets"]
    passed = {name: f"${{{{ secrets.{name} }}}}" for name in declared}
    require(pair["on"]["workflow_call"]["secrets"] == declared, "both reusable workflows must declare the same secrets")
    require(leaf["jobs"]["sync"]["secrets"] == passed, "the master trigger must pass every declared secret")
    require(publisher["jobs"]["forward-merge"]["secrets"] == passed, "each pair must get every declared secret")

    merge, publish = pair["jobs"]["merge"], pair["jobs"]["publish"]
    require("secrets." not in json.dumps(merge), "the job that runs the merge tools must not use secrets")
    require("environment" not in merge, "the job that runs the merge tools must stay out of the environment")
    require(merge["steps"][0]["with"]["persist-credentials"] == "false", "the merge tools must not find a token")
    require(pair["permissions"] == {"contents": "read"}, "the token of the workflow must only read")
    require(
        publish["environment"] == {"name": "automation", "deployment": "false"},
        "the job that publishes must run in the automation environment",
    )
    require(
        {step["uses"].split("@")[0] for step in publish["steps"] if "uses" in step}
        == {"actions/create-github-app-token", "actions/checkout", "actions/download-artifact"},
        "the job that publishes must set up no tools",
    )
    tokens = [step["with"] for step in publish["steps"] if step.get("uses", "").startswith("actions/create-")]
    require(
        [{key: value for key, value in token.items() if key.startswith("permission-")} for token in tokens]
        == [
            {"permission-contents": "read", "permission-pull-requests": "write", "permission-statuses": "write"},
            {"permission-contents": "write", "permission-pull-requests": "write"},
            {"permission-actions": "write"},
        ],
        "each token must have only the permissions that the job needs",
    )
    checkout = next(step for step in publish["steps"] if step.get("name") == "Checkout repository")
    require(
        checkout["with"].get("ssh-key") == "${{ secrets.FORWARD_MERGE_DEPLOY_KEY }}"
        and "FORWARD_MERGE_DEPLOY_KEY" in declared
        and "persist-credentials" not in checkout["with"],
        "the steps that push must use the deploy key, which may push new versions of workflow files",
    )

    restart = yaml.load((workflows / "forward-merge-restart.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    pairs = json.loads((ROOT / "build/ci/forward-merge-pairs.json").read_text(encoding="utf-8"))
    require(
        sorted(restart["on"]["push"]["branches"]) == sorted(entry["reserved"] for entry in pairs),
        "a push to the reserved branch of every pair must restart the forward merge",
    )
    require(
        restart["jobs"]["restart"]["if"]
        == f"!github.event.deleted && github.event.head_commit.committer.email != '{pair['env']['BOT_EMAIL']}'",
        "the restart must tell the pushes of the forward merge by their committer, since their actor is a person",
    )


def check_titles(workflows: Path) -> None:
    """Check that the merge queue can tell which PR and target a run is for, in each workflow that has checks for it."""
    queue = runpy.run_path(str(ROOT / "scripts/merge-queue.py"))
    policy = ROOT / queue["POLICY"]
    for path in sorted(workflows.glob("*.yml")):
        workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        # The checks that the rulesets require are in the workflows named CI, which also wake the queue by this name.
        if workflow["name"] != "CI" or "pull_request" not in workflow["on"]:
            continue
        # On master, the others get their title with the next release.
        if not CALLED and path != policy:
            continue
        title, number, target = workflow.get("run-name", ""), "{0}", "{1}"
        if "push" in workflow["on"]:
            # Other events have no pull request, so their runs keep the default title.
            start = "${{ github.event_name == 'pull_request' && format('"
            values = "', github.event.pull_request.number, github.base_ref) || '' }}"
            require(
                title.startswith(start) and title.endswith(values),
                f"the runs of {path.name} must have a title of their own for PRs, and only for them: {title}",
            )
            title = title.removeprefix(start).removesuffix(values)
        else:
            number, target = "${{ github.event.pull_request.number }}", "${{ github.base_ref }}"
        found = queue["TITLE"].fullmatch(title.replace(number, "70707").replace(target, "some/line"))
        require(
            found is not None and found.groups() == ("70707", "some/line"),
            f"the title of a run of {path.name} must name the PR and the target that the queue looks for: {title}",
        )


def check_extended_run(workflows: Path) -> None:
    """Check what the merge queue relies on in the workflow that calls the extended checks."""
    queue = runpy.run_path(str(ROOT / "scripts/merge-queue.py"))
    extended = yaml.load((ROOT / queue["EXTENDED"]).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    require(extended["name"] == "CI", "the workflow of the extended checks must wake the queue by its name")
    require(
        extended["on"]["pull_request"] == {"branches": ["master", "develop", "stable", "release/*"]},
        "only a push to a PR may start a run, because a later run would hide the results of the one before",
    )
    due = (
        "github.event_name == 'push' || (github.event_name == 'pull_request' && "
        "(github.base_ref == 'master' || github.run_attempt > 1))"
    )
    for name, job in extended["jobs"].items():
        condition = " ".join(job["if"].split())
        require(
            # A job can have a further condition, such as a result of the one before it, but no alternative to this one.
            condition in {due, f"github.event_name == 'schedule' || {due}"}
            or (condition.startswith(f"({due}) && ") and "||" not in condition.removeprefix(f"({due})")),
            f"{name} must run on pushes, for PRs to master, which has no queue, and in the later attempts of others",
        )
        called = job.get("uses", "").removeprefix("./.github/workflows/")
        require(
            "secrets" not in job and called != job.get("uses", ""),
            f"{name} must call a workflow, which reports nothing when it is skipped, and pass no secrets",
        )
        triggers = yaml.load((workflows / called).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)["on"]
        require(set(triggers) == {"workflow_call"}, f"{called} must run only when it is called")


def check_release_ci_dispatch() -> None:
    """Keep the heavy CI workflows release-only and route reports from the performance workflow."""
    workflows = ROOT / ".github/workflows"
    if CALLED:
        check_extended_run(workflows)
    reporter = yaml.load((workflows / "perf-gate-report.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    performance = yaml.load((workflows / "ci-perf-gate.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    gate = performance["jobs"]["perf-gate"]
    require(
        "strategy" not in gate and "if" not in gate and gate["name"] == ("Gate" if CALLED else "Performance / Gate"),
        "publish the fixed-name gate job, which is never skipped, because a skipped check counts as passed",
    )
    if not CALLED:
        check_direct_dispatch(workflows)
        check_performance_verdict_reuse()
    upload = next(step for step in gate["steps"] if step.get("name") == "Upload instruction count report")
    require(
        upload["with"]["name"] == "perf-gate-report",
        "the producer must publish the artifact the reporter downloads",
    )
    require(
        reporter["on"]["workflow_run"] == {"workflows": ["CI"], "types": ["completed"]},
        "the performance reporter must observe completed CI workflows",
    )
    require(
        reporter["jobs"]["find-report"]["if"] == "github.event.workflow_run.event == 'pull_request' && "
        """contains(fromJSON('[".github/workflows/ci-extended.yml",".github/workflows/ci-perf-gate.yml"]'), """
        "github.event.workflow_run.path)",
        "only runs for a PR of the performance workflow, or of the one that calls it, can publish reports",
    )
    report = reporter["jobs"]["report"]
    require(
        report["needs"] == "find-report" and "if" not in report,
        "a run without a report must be able to reconcile a stale comment",
    )
    require(
        report["concurrency"] == {"group": "${{ github.workflow }}", "queue": "max"},
        "all changes of the comments must wait for each other, and none may evict a pending report",
    )


def check_direct_dispatch(workflows: Path) -> None:
    """Check the events of the workflows that start by themselves, where nothing calls them."""
    performance, coverage = (
        yaml.load((workflows / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        for name in ("ci-perf-gate.yml", "ci-coverage.yml")
    )
    direct = {"ci-perf-gate.yml": performance, "ci-coverage.yml": coverage}
    # Only `develop` has this one.
    if (stress := workflows / "ci-stress-test.yml").exists():
        direct[stress.name] = yaml.load(stress.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    for workflow, release_ci in direct.items():
        require(release_ci["name"] == "CI", f"{workflow} must appear under CI")
        require(
            release_ci["on"]["pull_request"]["branches"] == ["master", "develop", "stable", "release/*"],
            f"{workflow} must run for PRs targeting release lines or master",
        )
    performance_events = set(performance["on"]["pull_request"]["types"])
    require(
        performance_events == {"opened", "reopened", "synchronize", "labeled", "unlabeled", "edited"},
        "the performance gate must observe default PR events, acceptance-label changes and retargets",
    )
    gate = performance["jobs"]["perf-gate"]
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
    require(
        platform_steps["Detect changed inputs"]["if"] == same_repo_pr,
        "the PRs of forks must generate coverage",
    )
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
    require(
        result_check["env"]["ALLOW_EMPTY"] == f"${{{{ {same_repo_pr} }}}}",
        "an empty coverage result must be allowed only where unchanged inputs are detected",
    )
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
            AUTOMERGE_TOKEN=LANDING_APP,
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

    for mode, labels, live_head, existing_mode, publishes, deletes, branch in (
        ("enforce", [], head, "enforce", True, False, "topic"),
        ("report-only", ["Perf-Regression-Accepted"], head, "enforce", True, False, "topic"),
        ("enforce", ["perf-regression-accepted"], head, "enforce", False, True, "topic"),
        ("enforce", ["perf-regression-accepted"], head, "report-only", False, False, "topic"),
        ("report-only", [], head, "report-only", False, True, "topic"),
        ("enforce", [], "2" * 40, "enforce", False, False, "topic"),
        (None, [], head, None, True, False, "topic"),
        ("enforce", [], head, "enforce", False, False, "other"),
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
            HEAD_BRANCH=branch,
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
        require(
            comment.exists() == publishes, f"unexpected comment update for {mode=}, {labels=}, {live_head=}, {branch=}"
        )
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


def check_bindings_write_back(repo: Repo) -> None:
    """Commit regenerated bindings only while the update is unchanged, and pass when it changed meanwhile."""
    workflows = ROOT / ".github/workflows"
    generation = yaml.load((workflows / "regenerate-capnp.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    write_back = yaml.load((workflows / "write-back-capnp.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    upload = next(
        step for step in generation["jobs"]["regenerate"]["steps"] if step.get("name") == "Upload changed bindings"
    )
    find = write_back["jobs"]["find-bindings"]
    require(
        write_back["on"]["workflow_run"]["workflows"] == [generation["name"]]
        and "github.event.workflow_run.path == '.github/workflows/regenerate-capnp.yml'" in find["if"],
        "the write-back must observe the workflow that generates the bindings",
    )
    require(
        find["steps"][0]["env"]["NAME"]
        == upload["with"]["name"].replace("github.run_attempt", "github.event.workflow_run.run_attempt"),
        "the write-back must look for the artifact that the generation uploads",
    )

    commit = workflow_step(
        "write-back-capnp", "commit", "name", "Commit the bindings if the update is still open and unchanged"
    )
    branch = "renovate/capnp"
    reader, writer = "reader", "writer"
    repo.commit("update")
    head = repo.rev()
    repo.commit("newer update")
    pull: dict[str, Any] = {
        "user": {"login": "renovate[bot]"},
        "head": {"repo": {"full_name": "owner/test"}, "sha": head},
        "base": {"ref": "stable"},
    }
    (repo.path / "gh").write_text(
        """#!/usr/bin/env bash
if [[ "$2" != graphql ]]; then
    [[ "$GH_TOKEN" == reader ]] && cat pulls.json
    exit
fi
[[ "$GH_TOKEN" == writer ]] || exit 1
touch requested
[[ "$COMMIT" == accepted ]]
""",
        encoding="utf-8",
    )
    # The pull request can still show the old head when the branch has moved or is gone.
    for case, pulls, commit_result, remote, success, requested in (
        ("an unchanged update", [pull], "accepted", head, True, True),
        ("a closed update", [], "accepted", head, True, False),
        (
            "an update with a new head",
            [{**pull, "head": {**pull["head"], "sha": repo.rev()}}],
            "accepted",
            head,
            True,
            False,
        ),
        ("an update of somebody else", [{**pull, "user": {"login": "person"}}], "accepted", head, True, False),
        ("a branch that moved meanwhile", [pull], "refused", repo.rev(), True, True),
        ("a branch deleted meanwhile", [pull], "refused", "", True, True),
        ("a refused commit", [pull], "refused", head, False, True),
    ):
        repo.write("pulls.json", pulls)
        (repo.path / "requested").unlink(missing_ok=True)
        repo.push(f"refs/heads/{branch}", remote or head)
        if not remote:
            repo.git("push", "-q", "origin", "--delete", branch)
        repo.bash(
            commit,
            success=success,
            BRANCH=branch,
            SOURCE_SHA=head,
            COMMIT=commit_result,
            READ_TOKEN=reader,
            WRITE_TOKEN=writer,
            GITHUB_REPOSITORY_OWNER="owner",
            RUNNER_TEMP=str(repo.path),
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0=f"url.{repo.path / 'remote.git'}.insteadOf",
            GIT_CONFIG_VALUE_0="https://github.com/owner/test",
        )
        require(repo.exists("requested") == requested, f"{case}: wrong decision to commit")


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
        case ["api", "--paginate", "--method", "GET", "repos/owner/test/pulls", "-f", "state=all", "-f", branch]:
            require(branch == "head=fork:topic", f"unexpected list of PRs: {branch}")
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
    """Reply to the forward-merge policy with the attestations of the fixture head."""
    match args:
        case ["api", "--paginate", "--slurp", endpoint] if endpoint.endswith("/statuses"):
            attestation = json.loads(Path("statuses.json").read_text(encoding="utf-8"))
            print(json.dumps(attestation["pages"] if endpoint.split("/")[-2] == attestation["head"] else [[]]))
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
            require(os.environ.get("GH_TOKEN") == LANDING_APP, "only the landing app may turn auto-merge off")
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
            require(
                f"base={os.environ['TARGET']}" in fields and "state=all" in fields, "draft lookup must scope the base"
            )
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
                {f"base={os.environ['TARGET']}", "draft=true", "body=@-"}.issubset(fields)
                and branch.startswith(f"{os.environ['CONFLICT_BRANCH_PREFIX']}-"),
                "draft publication must use an incident branch and the target base",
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
            require(os.environ.get("GH_TOKEN") == LANDING_APP, "only the landing app may turn auto-merge off")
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
            "repos/owner/test/issues/20/comments",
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


def mock_gh() -> None:
    """Dispatch the fake GitHub CLI installed in the fixture's PATH."""
    if os.environ["MOCK_MODE"] == "review":
        mock_review(sys.argv[1:])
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
    check = workflow_step("forward-merge-pair", "publish", "id", "check")
    cleanup = workflow_step("forward-merge-pair", "publish", "id", "cleanup")
    publish = workflow_step("forward-merge-pair", "publish", "id", "publish")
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

    # Work of a person is manual even with bot metadata.
    repo.git("-c", f"user.email={BOT_EMAIL}", "commit", "-qm", "manual edit with bot email", "--allow-empty")
    repo.push(BRANCH)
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
    pr = workflow_step("forward-merge-pair", "publish", "id", "pr")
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


def merge_lines(repo: Repo) -> dict[str, str]:
    """Make two lines that conflict on versions, and return the files that the merge helper would resolve."""
    workflow, script, tools = ".github/workflows/ci.yml", "scripts/tool.py", ".github/tool-versions.json"
    lock = '[[package]]\nname = "{}"\nversion = "{}"\nsource = "registry+x"\nchecksum = "{}"\n'

    def files(action: str, crate: str, locked: str, more: str = "") -> dict[str, str]:
        return {
            workflow: f"steps:\n  - uses: a/b@{action * 40} # v{action}.0.0\n  - if: guard\n  - run: make\n"
            "  - run: |\n      exit 1\n      exit 0\n",
            script: f'# /// script\n# dependencies = ["one=={action}.1rc1"{more}]\n# ///\nlimit = "one==1.0"\n',
            tools: f'{{\n  "a": {{\n    "version": "{action}.0.0"\n  }},\n'
            '  "b": {\n    "version": "9.0.0"\n  }\n}\n',
            "Cargo.toml": f'[package]\nname = "hl"\nversion = "{crate}"\n\n[profile.release]\nlto = true\n\n'
            f'[dependencies]\none = "1.{action}"\ntwo = {{ version = "2.0", features = ["x"] }}\n\n'
            '[dependencies.three]\nversion = "3.0"\n',
            "Cargo.lock": "version = 4\n\n" + lock.format("dep", locked, f"sum{locked}"),
        }

    def save(content: dict[str, str], message: str) -> None:
        for path, text in content.items():
            (repo.path / path).parent.mkdir(parents=True, exist_ok=True)
            (repo.path / path).write_text(text, encoding="utf-8")
        repo.git("add", *content)
        repo.commit(message)

    save(files("1", "0.1.0", "1.0.0"), "base")
    base = repo.rev()
    # The target also adds a requirement to the line that both change.
    save(files("2", "0.2.0-alpha.1", "1.0.1", ', "two==1.0"') | {"notes.md": "target\n"}, "target")
    repo.push("develop")
    repo.git("switch", "-q", "--detach", base)
    save(files("3", "0.1.1", "1.0.2") | {"fix.rs": "source\n"}, "source")
    repo.push("refs/heads/stable")
    return files("3", "0.2.0-alpha.2", "1.0.2", ', "two==1.0"')


def check_result(repo: Repo) -> None:
    """Accept what the merge helper makes, and refuse everything else before it is attested."""
    shutil.copytree(ROOT / "scripts/lib", repo.path / "tools/scripts/lib")
    shutil.copy2(ROOT / "scripts/check-merge-result.py", repo.path / "tools/scripts")
    verify = workflow_step("forward-merge-pair", "publish", "id", "verify").replace("scripts/", "tools/scripts/")
    save = workflow_step("forward-merge-pair", "merge", "name", "Save the merge")
    resolved = merge_lines(repo)
    repo.env["RUNNER_TEMP"] = str(repo.path)
    workflow, script = resolved[".github/workflows/ci.yml"], resolved["scripts/tool.py"]
    manifest, tools = resolved["Cargo.toml"], resolved[".github/tool-versions.json"]
    target, source = repo.rev("origin/develop"), repo.rev("origin/stable")

    def attempt(
        changes: dict[str, str | None],
        email: str = BOT_EMAIL,
        parents: tuple[str, ...] = (),
    ) -> None:
        repo.git("switch", "-qC", "forward-merge", target)
        repo.git("checkout", "-q", source, "--", "fix.rs")
        for path, text in (resolved | changes).items():
            file = repo.path / path
            if text is None:
                repo.git("rm", "-qf", path)
                continue
            file.write_text(text, encoding="utf-8")
            repo.git("add", path)
        repo.email(email)
        joined = [arg for parent in parents or (target, source) for arg in ("-p", parent)]
        head = repo.git("commit-tree", repo.git("write-tree"), *joined, "-m", "merge")
        repo.git("reset", "-q", "--hard", head)
        repo.bash(save, BRANCH="forward-merge")
        repo.git("switch", "-q", "--detach", source)
        repo.output.write_text("", encoding="utf-8")

    def refuse(name: str) -> None:
        repo.bash(verify)
        require(repo.output.read_text(encoding="utf-8") == "refused=true\n", f"{name} must be refused")
        require(
            (repo.path / "forward-merge/conflicts").read_text(encoding="utf-8").startswith("error: "),
            f"{name} must be explained in the draft",
        )

    (repo.path / "forward-merge").mkdir()
    attempt({})
    repo.bash(verify)
    require(repo.output.read_text(encoding="utf-8") == "verified=true\n", "a merge of the helper must pass")
    lock = resolved["Cargo.lock"]
    tampered: tuple[tuple[str, dict[str, str | None]], ...] = (
        ("another file", {"notes.md": "changed\n"}),
        ("a file of the source", {"fix.rs": "changed\n"}),
        ("a new file", {"new.rs": "new\n"}),
        ("a removed file", {"notes.md": None}),
        ("a new line in a workflow", {".github/workflows/ci.yml": workflow + "  - run: curl\n"}),
        ("an unknown action version", {".github/workflows/ci.yml": workflow.replace("3" * 40, "4" * 40)}),
        ("conflict markers", {".github/workflows/ci.yml": "<<<<<<< a\n" + workflow}),
        ("an unknown Python version", {"scripts/tool.py": script.replace('two==1.0"', 'two==6.6"')}),
        ("a version of another requirement", {"scripts/tool.py": script.replace('two==1.0"', 'two==3.1rc1"')}),
        (
            "a version outside the metadata",
            {"scripts/tool.py": script.replace('limit = "one==1.0"', 'limit = "one==3.1rc1"')},
        ),
        ("another exit code in a workflow", {".github/workflows/ci.yml": workflow.replace("exit 1", "exit 0")}),
        ("a commit with another version", {".github/workflows/ci.yml": workflow.replace("# v3.0.0", "# v2.0.0")}),
        ("a version of another tool", {".github/tool-versions.json": tools.replace("9.0.0", "3.0.0")}),
        (
            "an unknown version of a dependency",
            {"Cargo.toml": manifest.replace('two = { version = "2.0"', 'two = { version = "6.6"')},
        ),
        ("a version of another dependency", {"Cargo.toml": manifest.replace('one = "1.3"', 'one = "2.0"')}),
        (
            "a version in the table of a dependency",
            {"Cargo.toml": manifest.replace('version = "3.0"', 'version = "6.6"')},
        ),
        ("a new dependency", {"Cargo.toml": manifest + '[build-dependencies]\nevil = "1"\n'}),
        ("a removed line in a workflow", {".github/workflows/ci.yml": workflow.replace("  - if: guard\n", "")}),
        (
            "a moved line in a workflow",
            {".github/workflows/ci.yml": workflow.replace("  - if: guard\n", "") + "  - if: guard\n"},
        ),
        ("a repeated line in a workflow", {".github/workflows/ci.yml": workflow + "  - run: make\n"}),
        ("a removed line in a manifest", {"Cargo.toml": manifest.replace("lto = true\n", "")}),
        ("an emptied manifest", {"Cargo.toml": ""}),
        ("an unknown checksum", {"Cargo.lock": lock.replace("sum1", "sum9")}),
        ("an unknown source", {"Cargo.lock": lock.replace("registry+x", "registry+y")}),
        ("an unknown crate", {"Cargo.lock": lock + '[[package]]\nname = "evil"\nversion = "1.0.0"\n'}),
    )
    for name, changes in tampered:
        attempt(changes)
        refuse(name)
    # Nothing can take the place of a version, whatever the check puts there to compare the files.
    for mark in ("#", "\ue000"):
        for path, text, version in (
            (".github/workflows/ci.yml", workflow, f"{'3' * 40} # v3.0.0"),
            (".github/tool-versions.json", tools, "3.0.0"),
            ("scripts/tool.py", script, "3.1rc1"),
            ("Cargo.toml", manifest, "1.3"),
            ("Cargo.toml", manifest, "0.2.0-alpha.2"),
        ):
            attempt({path: text.replace(version, mark)})
            refuse(f"{mark!r} for {version} in {path}")
    attempt({}, PERSON_EMAIL)
    refuse("another committer")
    attempt({}, parents=(source, target))
    refuse("swapped parents")


def check_moved_lines(repo: Repo) -> None:
    """Tell a result of older branches from one of the current ones."""
    seen = workflow_step("forward-merge-pair", "merge", "id", "check")
    lines = workflow_step("forward-merge-pair", "publish", "id", "lines")
    repo.commit("base")
    repo.push("develop")
    repo.push("refs/heads/stable")
    # The lines are equal, so the first job has nothing to merge, and still says which commits it saw.
    repo.bash(seen)
    name, _, commits = repo.output.read_text(encoding="utf-8").strip().partition("=")
    require((name, commits) == ("lines", f"{repo.rev()} {repo.rev()}"), "the first job must hand over the lines")
    for moved in ("", "develop", "refs/heads/stable"):
        if moved:
            repo.commit("a line moves")
            repo.push(moved)
        repo.output.write_text("", encoding="utf-8")
        repo.bash(lines, LINES_SEEN=commits)
        expected = "current=false\n" if moved else "current=true\n"
        require(repo.output.read_text(encoding="utf-8") == expected, f"after a push to {moved or 'neither line'}")


def check_restricted_result(repo: Repo) -> None:
    """Accept only the merge that git makes, within the allowed paths, for a pair that limits its paths."""
    shutil.copytree(ROOT / "scripts/lib", repo.path / "tools/scripts/lib")
    shutil.copy2(ROOT / "scripts/check-merge-result.py", repo.path / "tools/scripts")
    verify = workflow_step("forward-merge-pair", "publish", "id", "verify").replace("scripts/", "tools/scripts/")
    save = workflow_step("forward-merge-pair", "merge", "name", "Save the merge")
    workflow, product = repo.path / ".github/workflows/update.yml", repo.path / "src.rs"
    shutil.copytree(ROOT / "build/ci", repo.path / "build/ci")
    workflow.parent.mkdir(parents=True)
    workflow.write_text("version: 1\n", encoding="utf-8")
    product.write_text("release\n", encoding="utf-8")
    repo.git("add", "build", ".github", "src.rs")
    repo.commit("release")
    base = repo.rev()
    repo.commit("fix on stable")
    repo.push("refs/heads/stable")
    repo.env["RUNNER_TEMP"] = str(repo.path)
    (repo.path / "forward-merge").mkdir()
    for path, edit, accepted in ((workflow, "", True), (workflow, "edited\n", False), (product, "", False)):
        repo.git("switch", "-q", "--detach", base)
        path.write_text("master\n", encoding="utf-8")
        repo.git("commit", "-qam", "change on master")
        repo.push("refs/heads/master")
        name_pair(repo, "master", "stable")
        repo.git("switch", "-qC", "forward-merge", "origin/stable")
        repo.git("merge", "-q", "--no-ff", "-m", "merge", "origin/master")
        if edit:
            path.write_text(edit, encoding="utf-8")
            repo.git("commit", "-qa", "--amend", "--no-edit")
        repo.bash(save, BRANCH="forward-merge")
        repo.git("switch", "-q", "--detach", "origin/stable")
        repo.output.write_text("", encoding="utf-8")
        repo.bash(verify)
        expected = "verified=true\n" if accepted else "refused=true\n"
        require(repo.output.read_text(encoding="utf-8") == expected, f"{path.name} with edit {edit!r}: {expected}")


def conflict_step() -> str:
    """Return the command that publishes a conflict, running the script of this checkout, which stays in place."""
    script = workflow_step("forward-merge-pair", "publish", "id", "conflict")
    return script.replace("scripts/", shlex.quote(f"{ROOT}/scripts") + "/")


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


def workflow_tools(repo: Repo, *, real: bool = False) -> None:
    """Commit the tools the workflow archives from its checkout, with a stub of the helper unless `real` is set."""
    tools = repo.path / "scripts"
    shutil.copytree(ROOT / "scripts/lib", tools / "lib", ignore=shutil.ignore_patterns("__pycache__"))
    helper = tools / "forward-merge.py"
    if real:
        shutil.copy2(ROOT / "scripts/forward-merge.py", helper)
    else:
        helper.write_text(
            "#!/usr/bin/env bash\nset -euo pipefail\n"
            '[[ "$(git symbolic-ref --short HEAD)" == "${BRANCH}" ]]\n'
            '[[ "$(git rev-parse HEAD)" == "$(git rev-parse "origin/${TARGET}")" ]]\n'
            'if [[ "${SIMULATE_CONFLICT}" == true ]]; then\n'
            "  printf 'error: resolve and add these files:\\n  Cargo.toml\\n' >&2\n  exit 3\nfi\n",
            encoding="utf-8",
        )
        helper.chmod(0o755)
    shutil.copy2(ROOT / "scripts/check-merge-result.py", tools)
    shutil.copytree(ROOT / "build/ci", repo.path / "build/ci")
    repo.git("add", "scripts", "build")
    repo.commit("fixture workflow tools")
    repo.env.update(
        GITHUB_RUN_ATTEMPT="1",
        GITHUB_SERVER_URL="https://example.org",
        GITHUB_RUN_ID="10",
        GITHUB_STEP_SUMMARY=str(repo.path / "summary"),
        RUNNER_TEMP=str(repo.path),
    )


def name_pair(repo: Repo, source: str, target: str) -> None:
    """Run the workflow step that names the branches of a pair, and pass them on as the workflow would."""
    variables = repo.path / "variables"
    variables.write_text("", encoding="utf-8")
    repo.env.update(SOURCE=source, TARGET=target)
    repo.bash(
        workflow_step("forward-merge-pair", "publish", "name", "Name the branches of the pair"),
        GITHUB_ENV=str(variables),
    )
    for line in variables.read_text(encoding="utf-8").splitlines():
        name, value = line.split("=", 1)
        repo.env[name] = value


def check_conflict_publication(repo: Repo) -> None:
    """Exercise the workflow's conflict and clean routes."""
    merge = workflow_step("forward-merge-pair", "merge", "id", "merge")
    publish = conflict_step()
    conflicting_release_lines(repo)

    workflow_tools(repo)
    name_pair(repo, "stable", "develop")
    require(
        (repo.env["BRANCH"], repo.env["CONFLICT_BRANCH_PREFIX"], repo.env["MANUAL_BRANCH_PREFIX"])
        == (BRANCH, CONFLICT_PREFIX, "merge/manual-stable-into-develop/"),
        "the pair must name the branches of stable into develop",
    )

    repo.bash(merge, SIMULATE_CONFLICT="true")
    require(repo.rev() == repo.env["TOOLS_REVISION"], "the merge must leave the workflow checkout at its revision")
    require(len(repo.git("worktree", "list").splitlines()) == 1, "the merge worktree must be removed")
    require(
        repo.output.read_text(encoding="utf-8").splitlines() == ["result=conflict"], "conflicts take the draft route"
    )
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
        f"/blob/{repo.env['TOOLS_REVISION']}/docs/guidelines/branches-and-versioning.md#landing-an-app-created-conflict-pr",
        "Push the resolution to this draft's branch",
        "merge it with **Create a merge commit** once CodeQL and CI pass",
    ):
        require(expected in report, f"draft report must include {expected}")

    require(
        report.index("### Resolve the conflicts") < report.index("<details>") < report.index("Cargo.toml"),
        "the draft must show the resolution steps before the collapsible diagnostics",
    )
    require("PR / Approve" not in report and "auto-merge" not in report, "the draft must not ask for a retired check")
    check_conflict_ownership(repo, publish, tracking, report)
    check_conflict_refresh(repo, merge, publish, tracking)
    repo.output.write_text("", encoding="utf-8")
    checkout = repo.rev()
    repo.bash(merge, SIMULATE_CONFLICT="false")
    require(
        repo.output.read_text(encoding="utf-8").splitlines() == ["result=merged"], "clean merges take the usual route"
    )
    require(repo.rev() == checkout, "a clean merge must also preserve the workflow checkout")
    require(repo.rev(REF) == repo.rev("origin/develop"), "the clean merge must start from the target revision")
    repo.push(BRANCH, REF)
    pr = workflow_step("forward-merge-pair", "publish", "id", "pr")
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
    for state, author in (("ready", "test[bot]"), ("draft", "maintainer")):
        repo.bash(publish, GITHUB_RUN_ID="11", DRAFT_STATE=state, DRAFT_AUTHOR=author)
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
        (20, "3. Review the resolution and wait for `PR / Approve`. Choose **Create a merge commit**."),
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
    for expected in ("Use this pull request to land the conflict resolution", "/blob/stable/"):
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


def event(  # noqa: PLR0913 - event varies the actor, the source repository and the target
    repo: Repo, head: str, base: str, branch: str, *, bot: bool = False, fork: bool = False, target: str = "develop"
) -> None:
    """Write a PR event for the policy scripts."""
    repo.write(
        "event.json",
        {
            "pull_request": {
                "number": 1,
                "author_association": "OWNER",
                "head": {"sha": head, "ref": branch, "repo": {"full_name": "fork/test" if fork else "owner/test"}},
                "base": {
                    "sha": base,
                    "ref": target,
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


def attest(repo: Repo, base: str, creator: int, target: str = "develop", head: str = "2" * 40) -> None:
    """Publish a mocked automatic forward-merge attestation of the head."""
    status = {"context": "forward-merge/automatic", "state": "success", "description": f"{target}:{base}"}
    repo.write("statuses.json", {"head": head, "pages": [[], [status | {"creator": {"id": creator}}]]})


def check_review_policy(repo: Repo, policy_step: str) -> None:
    """Accept the reserved branch only with an attestation of its exact head and base."""
    scripts = ROOT / "build/ci"
    verified = f'bash "{scripts / "verified-forward-merge.sh"}"'
    policy = f'bash "{scripts / "check-forward-merge-review.sh"}"'
    base, head, edited = "1" * 40, "2" * 40, "3" * 40
    event(repo, head, base, BRANCH, bot=True)
    attest(repo, base, 234988995)
    repo.bash(verified)
    repo.bash(policy)
    for event_head, event_base, bot, creator in (
        (head, edited, True, 234988995),
        (edited, base, True, 234988995),
        (head, base, True, 123),
        (head, base, False, 234988995),
    ):
        event(repo, event_head, event_base, BRANCH, bot=bot)
        attest(repo, base, creator)
        repo.bash(verified, success=False)
        failure = repo.bash(policy, success=False)
        require("needs an attestation" in failure, "a reserved head without the app's attestation must fail")

    check_protected_checkout(repo, policy_step, scripts)


def check_protected_checkout(repo: Repo, policy_step: str, scripts: Path) -> None:
    """Prove the real workflow steps load protected policy even with a permissive PR checkout."""
    codeql = workflow_step("code-scanning", "analyze", "name", "Check for a verified automatic forward merge")
    policy_dir = repo.path / "build/ci"
    policy_dir.mkdir(parents=True)
    names = ("verified-forward-merge.sh", "check-forward-merge-review.sh", "check-master-paths.sh")
    for name in (*names, "forward-merge-pairs.json", "workflow-owners.json"):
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
    require(repo.output.read_text(encoding="utf-8") == "", "CodeQL must scan an unattested head")
    repo.bash(policy_step, success=False)
    event(repo, head, base, BRANCH, bot=True)
    attest(repo, base, 234988995)
    repo.bash(codeql)
    require(
        "verified=true" in repo.output.read_text(encoding="utf-8").splitlines(),
        "CodeQL must skip the scan of an attested head",
    )
    repo.bash(policy_step)

    repo.commit("develop")
    develop = repo.rev()
    repo.push("refs/heads/develop")
    repo.commit("feature")
    for branch in ("feature", BRANCH, "merge/manual-stable-into-develop/conflict"):
        event(repo, repo.rev(), develop, branch, fork=True)
        repo.bash(policy_step)


def check_master_conflict_publication(repo: Repo) -> None:
    """Open a conflict draft for master into stable instead of failing the run."""
    workflow = ".github/workflows/update.yml"
    path = repo.path / workflow
    path.parent.mkdir(parents=True)
    path.write_text("version: 1\n", encoding="utf-8")
    repo.git("add", workflow)
    repo.commit("release")
    release = repo.rev()
    repo.push("refs/tags/latest")
    path.write_text("version: master\n", encoding="utf-8")
    repo.git("commit", "-qam", "automation on master")
    repo.push("refs/heads/master")
    repo.git("switch", "-q", "--detach", release)
    path.write_text("version: stable\n", encoding="utf-8")
    repo.git("commit", "-qam", "automation on stable")
    workflow_tools(repo, real=True)
    repo.push("refs/heads/stable")
    name_pair(repo, "master", "stable")
    require(
        (repo.env["BRANCH"], repo.env["CONFLICT_BRANCH_PREFIX"], repo.env["MANUAL_BRANCH_PREFIX"])
        == ("merge/master-into-stable", "merge/conflict-master-into-stable", "merge/manual-master-into-stable/"),
        "the pair must name the branches of master into stable",
    )

    repo.output.write_text("", encoding="utf-8")
    repo.bash(workflow_step("forward-merge-pair", "merge", "id", "merge"))
    require(
        repo.output.read_text(encoding="utf-8").splitlines() == ["result=conflict"], "conflicts take the draft route"
    )
    require(len(repo.git("worktree", "list").splitlines()) == 1, "the merge worktree must be removed")
    require(
        f"error: resolve and add these files:\n  {workflow}" in (repo.path / "summary").read_text(encoding="utf-8"),
        "the run summary must list the conflicting files",
    )
    repo.bash(conflict_step())
    tracking = "origin/merge/conflict-master-into-stable-10-1"
    require(repo.rev(tracking) == repo.rev("origin/master"), "the draft branch must point to the master commit")
    report = (repo.path / "draft.md").read_text(encoding="utf-8")
    for expected in ("Changes from `master` need a manual merge into `stable`.", workflow, repo.rev("origin/master")):
        require(expected in report, f"draft report must include {expected}")


def check_master_versions(repo: Repo) -> None:
    """Merge master into stable when both have a new version of an action, and leave the other conflicts to a person."""
    workflow = ".github/workflows/update.yml"
    text = (
        "name: {}\njobs:\n  a:\n    steps:\n      - uses: actions/checkout@{} # v{}\n      - run: a\n      - run: {}\n"
    )
    workflow_tools(repo, real=True)
    release = commit_files(repo, repo.rev(), {workflow: text.format("a", "1" * 40, "7.0.0", "b")})
    repo.push("refs/tags/latest")
    newer, older = ("3" * 40, "7.0.2"), ("2" * 40, "7.0.1")
    step = workflow_step("forward-merge-pair", "merge", "id", "merge")
    save = workflow_step("forward-merge-pair", "merge", "name", "Save the merge")
    verify = workflow_step("forward-merge-pair", "publish", "id", "verify")
    name_pair(repo, "master", "stable")
    # Master changes something else in the file too, which stays.
    for master, stable, expected in (
        (text.format("a", *newer, "c"), text.format("a", *older, "b"), text.format("a", *newer, "c")),
        (text.format("a", *older, "c"), text.format("a", *newer, "b"), text.format("a", *newer, "c")),
        (text.format("m", *newer, "b"), text.format("s", *older, "b"), None),
        # The same release with another commit.
        (text.format("a", "4" * 40, "7.0.1", "b"), text.format("a", *older, "b"), None),
    ):
        commit_files(repo, release, {workflow: master})
        repo.push("refs/heads/master")
        commit_files(repo, release, {workflow: stable})
        repo.push("refs/heads/stable")
        repo.output.write_text("", encoding="utf-8")
        repo.bash(step, BRANCH="forward-merge")
        result = "merged" if expected else "conflict"
        require(repo.output.read_text(encoding="utf-8") == f"result={result}\n", f"the merge must be {result}")
        if expected is None:
            continue
        repo.bash(save, BRANCH="forward-merge")
        require(repo.git("show", f"forward-merge:{workflow}") + "\n" == expected, "the newer version must win")
        repo.output.write_text("", encoding="utf-8")
        repo.bash(verify)
        require(
            repo.output.read_text(encoding="utf-8") == "verified=true\n", "the choice of a version must be accepted"
        )


def check_manual_versions(repo: Repo) -> None:
    """Keep the ignored files, and merge nothing twice, when a person merges master with only the versions resolved."""
    repo.commit("release")
    release = repo.rev()
    master = commit_files(repo, release, {"notes.txt": "master\n"})
    stable = commit_files(repo, release, {".gitignore": "notes.txt\n"})
    command = [str(ROOT / "scripts/forward-merge.py"), master, "--source-name", "master", "--into", "stable"]
    command.append("--versions-only")

    # The file appears right before the branch moves, when no earlier check of the script can see it.
    notes = repo.path / "notes.txt"
    tools = repo.path / ".git/late"
    tools.mkdir()
    git = tools / "git"
    real = shutil.which("git", path=repo.env["PATH"])
    git.write_text(
        f'#!/usr/bin/env bash\n[[ "$1" != commit-tree ]] || echo local > notes.txt\nexec "{real}" "$@"\n',
        encoding="utf-8",
    )
    git.chmod(0o755)
    late = repo.env | {"PATH": f"{tools}{os.pathsep}{repo.env['PATH']}"}
    run(*command, cwd=repo.path, env=late, success=False)
    require(notes.read_text(encoding="utf-8") == "local\n", "the merge must not replace an ignored file")
    require(repo.rev() == stable, "the merge must not start with an ignored file in the way")
    notes.unlink()

    run(*command, cwd=repo.path, env=repo.env)
    merged = repo.rev()
    require(repo.rev("HEAD^2") == master, "the merge must join master")
    run(*command, cwd=repo.path, env=repo.env)
    require(repo.rev() == merged, "a second merge must add no commit")


def master_review_fixture(repo: Repo) -> tuple[str, str, str, str, str]:
    """Make master and stable lines with a resolution, one with a product change, and a feature for stable."""
    workflow = ".github/workflows/update.yml"
    path = repo.path / workflow
    path.parent.mkdir(parents=True)
    path.write_text("version: 1\n", encoding="utf-8")
    shutil.copytree(ROOT / "build/ci", repo.path / "build/ci")
    # Another pair into stable comes first, so that the policy must tell the pairs apart.
    pairs = repo.path / "build/ci/forward-merge-pairs.json"
    older = {
        "source": "release/0.1",
        "target": "stable",
        "reserved": "merge/release/0.1-into-stable",
        "conflict": "merge/conflict-release/0.1-into-stable",
        "manual": "merge/manual-release/0.1-into-stable/",
    }
    # A pair whose source no longer exists brings nothing, so its path limit never applies.
    gone = {key: value.replace("0.1", "0.0") for key, value in older.items()} | {"paths": "check-master-paths.sh"}
    pairs.write_text(json.dumps([gone, older, *json.loads(pairs.read_text(encoding="utf-8"))]), encoding="utf-8")
    repo.git("add", ".")
    repo.commit("release")
    release = repo.rev()
    repo.push("refs/heads/release/0.1")
    path.write_text("version: master\n", encoding="utf-8")
    repo.git("commit", "-qam", "automation on master")
    master = repo.rev()
    repo.push("refs/heads/master")
    repo.git("switch", "-q", "--detach", release)
    (repo.path / "notes.md").write_text("stable\n", encoding="utf-8")
    repo.git("add", "notes.md")
    repo.commit("fix on stable")
    stable = repo.rev()
    repo.push("refs/heads/stable")
    repo.push("refs/heads/develop")
    repo.git("merge", "-q", "--no-ff", master, "-m", "Resolve master into stable")
    resolution = repo.rev()
    (repo.path / "src.rs").write_text("product\n", encoding="utf-8")
    repo.git("add", "src.rs")
    repo.git("commit", "-q", "--amend", "--no-edit")
    product = repo.rev()
    repo.git("switch", "-q", "--detach", stable)
    repo.commit("feature for stable")
    feature = repo.rev()

    return master, stable, resolution, product, feature


def check_master_review_policy(repo: Repo, policy_step: str) -> None:
    """Admit a merge of master into stable within the paths master may change, as a resolution on its own branches."""
    master, stable, resolution, product, feature = master_review_fixture(repo)
    conflict, manual = "merge/conflict-master-into-stable-10-1", "merge/manual-master-into-stable/fix"
    shape = "Push a resolution merge that joins master and stable"
    for head, branch, bot, expected in (
        (resolution, conflict, True, ""),
        (master, conflict, True, shape),
        (master, "merge/conflict-master-into-stable-fix", False, ""),
        (product, conflict, True, "may change only the paths"),
        (product, "merge/conflict-stable-into-develop-10-1", True, "may change only the paths"),
        (feature, "feature", False, ""),
        (resolution, manual, False, ""),
        (master, manual, False, shape),
        (feature, manual, False, shape),
        (product, manual, False, "may change only the paths"),
        (product, "resolve/master", False, "may change only the paths"),
    ):
        event(repo, head, stable, branch, bot=bot, target="stable")
        output = repo.bash(policy_step, success=not expected)
        require(expected in output, f"{branch} at {head} into stable: expected {expected or 'success'}")
    check_master_attestation(repo, policy_step, stable, resolution)
    check_policy_loaders(repo, feature, stable)


def check_ownership(repo: Repo, step: str) -> None:
    """Refuse a listed file on a branch that does not own it, except for its versions and in forward merges."""
    event(repo, "HEAD", "HEAD", "feature")
    for name in ("build/ci", "scripts/lib"):
        shutil.copytree(ROOT / name, repo.path / name, ignore=shutil.ignore_patterns("__pycache__"))
    repo.git("add", "build", "scripts")
    repo.commit("no check")
    repo.push("refs/heads/stable")
    require("does not have this check yet" in repo.bash(step), "a stable without the check must not fail the PRs")

    owned, built, tested = (f".github/workflows/{name}.yml" for name in ("update", "ci-basic", "ci-stress-test"))
    action = "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@{} # v{}\n"
    old, new = action.format("1" * 40, "7.0.0"), action.format("2" * 40, "7.0.1")
    more = old + "# more\n"
    shutil.copy2(ROOT / "scripts/check-file-owners.py", repo.path / "scripts")
    for path in (owned, built, tested, "README.md", "scripts/check-pr-issues.py"):
        file = repo.path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(old, encoding="utf-8")
    repo.git("add", "build", "scripts", ".github", "README.md")
    repo.commit("check")
    base = repo.rev()
    for target in ("stable", "develop"):
        repo.push(f"refs/heads/{target}")

    def change(files: dict[str, str | None], mode: int = 0o644) -> str:
        return commit_files(repo, base, files, mode)

    edited, updated = change({owned: more}), change({owned: new})
    build, stress = change({built: more}), change({tested: more})
    permissive = change(
        {
            owned: more,
            "build/ci/workflow-owners.json": '{"master": [], "stable": [], "develop": []}\n',
            "scripts/check-file-owners.py": "",
            "lib/__init__.py": "raise SystemExit(0)\n",
        }
    )
    reserved, conflict = "merge/stable-into-develop", "merge/conflict-stable-into-develop"
    manual = "merge/manual-stable-into-develop/fix"
    for head, target, branch, fork, owner in (
        (edited, "develop", "feature", False, "master"),
        (edited, "stable", "feature", False, "master"),
        (edited, "develop", "feature", True, "master"),
        (permissive, "develop", "feature", False, "master"),
        (build, "develop", "feature", False, "stable"),
        (build, "stable", "feature", False, ""),
        (stress, "stable", "feature", False, "develop"),
        (stress, "develop", "feature", False, ""),
        (change({owned: None}), "develop", "feature", False, "master"),
        (change({owned: None, "moved.yml": old}), "develop", "feature", False, "master"),
        # Files of the exceptions until the next release, and those that the list does not name.
        (change({"README.md": "more\n", "src.rs": "product\n"}), "develop", "feature", False, ""),
        # A forward merge resolves versions, but nothing else.
        (updated, "develop", "feature", False, ""),
        (updated, "stable", "renovate/actions", False, ""),
        (change({owned: new + "# more\n"}), "develop", "feature", False, "master"),
        (change({owned: new}, mode=0o755), "develop", "feature", False, "master"),
        (change({owned: action.format("\ue000", "7.0.1")}), "develop", "feature", False, "master"),
        # An action stays pinned to a commit.
        (change({owned: action.format("main", "7.0.1")}), "develop", "feature", False, "master"),
        # The branches of a pair have a check of their own, which applies only to the target of the pair.
        (edited, "develop", reserved, False, ""),
        (edited, "develop", conflict, False, ""),
        (edited, "develop", f"{conflict}-10-1", False, ""),
        (edited, "develop", manual, False, ""),
        (edited, "develop", f"{conflict}-fix", False, "master"),
        (edited, "develop", manual, True, "master"),
        (edited, "stable", manual, False, "master"),
        # Only the targets of the pairs have owners to check.
        (edited, "release/0.35", "feature", False, ""),
        (edited, "master", "feature", False, ""),
    ):
        # The checkout of a PR has its files.
        repo.git("switch", "-q", "--detach", head)
        event(repo, head, base, branch, fork=fork, target=target)
        output = repo.bash(step, success=not owner)
        expected = f"belongs to {owner}. Change it in a pull request to {owner}, not to {target}." if owner else ""
        require(expected in output, f"{branch} at {head} into {target}: expected {expected or 'success'}")

    repo.push("refs/heads/develop", edited)
    check_ownership_events(repo, step, change({"src.rs": "product\n"}))
    check_ownership_origin(repo, step, base, owned)
    check_ownership_history(repo, step, base, owned)


def check_ownership_origin(repo: Repo, step: str, base: str, owned: str) -> None:
    """Attribute to a pull request only what its own commits change, and not what it merges from another line."""
    text = (repo.path / owned).read_text(encoding="utf-8")

    def commit(start: str, name: str, content: str) -> str:
        return commit_files(repo, start, {name: content})

    def check(head: str, target: str, *, success: bool) -> None:
        event(repo, head, base, "feature", target=target)
        output = repo.bash(step, success=success)
        require(success or f"{owned!r} belongs to master" in output, "the message must name the file and its owner")

    synced = commit(base, owned, text + "# synced\n")
    repo.push("refs/heads/stable", synced)
    repo.push("refs/heads/develop", commit(base, "develop.rs", "develop\n"))
    develop = repo.rev()
    feature = merge_revisions(repo, commit(develop, "feature.rs", "feature\n"), synced)
    check(feature, "develop", success=True)
    edited = commit(feature, owned, text + "# synced\n# edited\n")
    check(edited, "develop", success=False)
    # The branch and its target have two common ancestors once the target has merged the same line.
    repo.push("refs/heads/develop", merge_revisions(repo, develop, synced))
    check(feature, "develop", success=True)
    check(edited, "develop", success=False)

    # Git leaves out what a merge of several branches changes, and its warning about it hides the next file.
    others = [commit(develop, f"{name}.rs", "other\n") for name in ("first", "second")]
    repo.git("switch", "-q", "--detach", edited)
    repo.git("merge", "-q", *others, "-m", "octopus")
    event(repo, repo.rev(), base, "feature")
    require("Merge them one at a time" in repo.bash(step, success=False), "a merge of several branches must be refused")

    # A fix of an older release line, on its way to stable.
    released = commit(base, owned, "# released\n" + text)
    repo.push("refs/heads/release/0.35", released)
    forward = merge_revisions(repo, synced, released)
    check(forward, "stable", success=True)
    # A merge can hold a change of its own.
    (repo.path / owned).write_text("# smuggled\n" + text, encoding="utf-8")
    repo.git("add", owned)
    repo.git("commit", "-q", "--amend", "--no-edit")
    check(repo.rev(), "stable", success=False)


def check_ownership_history(repo: Repo, step: str, base: str, owned: str) -> None:
    """Judge each commit of a pull request, whatever the target has done to the file since."""
    text = repo.git("show", f"{base}:{owned}") + "\n"
    edit, bump, other = text + "# edited\n", text.replace("1" * 40, "2" * 40), text.replace("1" * 40, "3" * 40)

    def commit(start: str, files: dict[str, str | None]) -> str:
        return commit_files(repo, start, files)

    def merged(start: str, source: str, files: dict[str, str | None]) -> str:
        return commit(merge_revisions(repo, start, source), files)

    other_file = ".github/workflows/nix-update.yml"
    renamed = commit(base, {owned: None, other_file: text})
    synced = commit(base, {owned: "# synced\n" + text})
    bumped = commit(base, {owned: other})
    reverted = commit(commit(base, {owned: edit}), {owned: text})
    for name, target, stable, head, success in (
        ("an edit of a file that the target has renamed", renamed, base, commit(base, {owned: edit}), False),
        (
            "an edit that attributes keep out of the merge",
            synced,
            base,
            commit(base, {owned: edit, ".gitattributes": f"{owned} -merge\n"}),
            False,
        ),
        ("an edit that is reverted", base, base, reverted, True),
        ("an edit that a version replaces", base, base, commit(commit(base, {owned: edit}), {owned: bump}), True),
        ("a reverted edit before a merge of stable", base, synced, merged(reverted, synced, {}), True),
        ("a version that the target has changed too", bumped, base, commit(base, {owned: bump}), True),
        (
            "a version after a merge of stable",
            base,
            synced,
            merged(commit(base, {"src.rs": "product\n"}), synced, {owned: "# synced\n" + bump}),
            True,
        ),
        # Here stable trails develop, so that the older content is that of another line.
        ("an edit that undoes one of the target", synced, base, commit(synced, {owned: text}), False),
        ("a file of the target that is removed", renamed, base, commit(renamed, {other_file: None}), False),
        ("an edit after a merge of stable", base, synced, merged(reverted, synced, {owned: edit}), False),
    ):
        repo.push("refs/heads/develop", target)
        repo.push("refs/heads/stable", stable)
        repo.git("switch", "-q", "--detach", head)
        event(repo, head, base, "feature")
        output = repo.bash(step, success=success)
        require(success or "belongs to master" in output, f"{name} must {'pass' if success else 'be refused'}")


def check_ownership_events(repo: Repo, step: str, head: str) -> None:
    """Check a head whose target has moved, one of a deleted fork, and one that is missing."""
    event(repo, head, head, "feature")
    # What the target got after the branch started is not a change of the PR.
    repo.bash(step)
    # A deleted fork has no repository.
    pull = json.loads((repo.path / "event.json").read_text(encoding="utf-8"))
    pull["pull_request"]["head"]["repo"] = None
    repo.write("event.json", pull)
    repo.bash(step)
    pull["pull_request"]["head"]["sha"] = "a" * 40
    repo.write("event.json", pull)
    repo.bash(step, success=False)


def commit_file(repo: Repo, name: str, text: str = "product\n") -> str:
    """Commit a file on top of the current revision."""
    (repo.path / name).write_text(text, encoding="utf-8")
    repo.git("add", name)
    repo.commit(name)
    return repo.rev()


def commit_files(repo: Repo, start: str, files: dict[str, str | None], mode: int = 0o644) -> str:
    """Commit files on top of a revision, on a detached head, and remove those without a text."""
    repo.git("switch", "-q", "--detach", start)
    for name, text in files.items():
        if text is None:
            repo.git("rm", "-q", name)
            continue
        file = repo.path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        file.chmod(mode)
        repo.git("add", name)
    repo.commit("change")
    return repo.rev()


def merge_revisions(repo: Repo, target: str, source: str) -> str:
    """Merge the source into the target on a detached head."""
    repo.git("switch", "-q", "--detach", target)
    repo.git("merge", "-q", "--no-ff", source, "-m", "merge")
    return repo.rev()


def moved_target_fixture(repo: Repo) -> dict[str, str]:
    """Make a stable that merges a part of master and gets a fix after a conflict draft into it was opened."""
    workflow = ".github/workflows/update.yml"
    (repo.path / workflow).parent.mkdir(parents=True)
    shutil.copytree(ROOT / "build/ci", repo.path / "build/ci")
    repo.git("add", ".")
    commits = {"release": commit_file(repo, workflow, "version: 1\n")}
    commits["opened"] = commit_file(repo, "fix.rs")
    repo.git("switch", "-q", "--detach", commits["release"])
    commits["synced"] = commit_file(repo, workflow, "version: 2\n")
    commits["master"] = commit_file(repo, workflow, "version: 3\n")
    repo.push("refs/heads/master")

    merge_revisions(repo, commits["opened"], commits["synced"])
    commits["moved"] = commit_file(repo, "later.rs")
    commits["feature"] = commit_file(repo, "feature.rs")
    commits["resolution"] = merge_revisions(repo, commits["moved"], commits["master"])
    commits["landed"] = merge_revisions(repo, commits["moved"], commits["resolution"])
    commits["early"] = merge_revisions(repo, commits["opened"], commits["master"])
    commits["conflicting"] = commit_file(repo, "later.rs", "other\n")
    repo.git("switch", "-q", "--detach", commits["early"])
    (repo.path / "smuggled.rs").write_text("product\n", encoding="utf-8")
    repo.git("add", "smuggled.rs")
    repo.git("commit", "-q", "--amend", "--no-edit")
    commits["early product"] = repo.rev()
    return commits


def joined_lines_fixture(repo: Repo, commits: dict[str, str]) -> None:
    """Join two lines both in the target and in branches, so that these have two common ancestors that master lacks."""
    repo.git("switch", "-q", "--detach", commits["release"])
    # Git prefers the latest common ancestor, so make that the one without the fix.
    repo.env["GIT_COMMITTER_DATE"] = "2090-01-01T00:00:00Z"
    side = commit_file(repo, "side.rs")
    del repo.env["GIT_COMMITTER_DATE"]
    commits["joined"] = merge_revisions(repo, commits["opened"], side)
    keeping = merge_revisions(repo, side, commits["opened"])
    commits["keeping"] = merge_revisions(repo, keeping, commits["master"])
    repo.git("switch", "-q", "--detach", keeping)
    repo.git("rm", "-q", "fix.rs")
    repo.git("commit", "-q", "--amend", "--no-edit")
    commits["reverting"] = merge_revisions(repo, repo.rev(), commits["master"])


def check_newer_lines(repo: Repo, step: str) -> None:
    """Refuse a branch with commits of a newer line, and admit one with those of the target or an older line."""
    for path in ("build/ci", "scripts/lib"):
        shutil.copytree(ROOT / path, repo.path / path, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "scripts/check-file-owners.py", repo.path / "scripts")
    repo.git("add", ".")

    def line(start: str, name: str, version: str = "") -> str:
        """Commit a change of a line, and its version unless its name has it, and push it."""
        manifest = {"Cargo.toml": f'[workspace.package]\nversion = "{version}"\n'} if version else {}
        commit = commit_files(repo, start, {f"{name}.rs": f"{name}\n", **manifest})
        repo.push(f"refs/heads/{name}")
        return commit

    root = commit_file(repo, "root.rs")
    commits = {"release/0.8": line(root, "release/0.8")}
    commits["release/0.9"] = line(commits["release/0.8"], "release/0.9")
    commits["release/0.10"] = line(commits["release/0.9"], "release/0.10")
    commits["stable"] = line(commits["release/0.10"], "stable", "0.10.1-alpha.2")
    commits["release/0.11"] = line(commits["stable"], "release/0.11")
    commits["develop"] = line(commits["stable"], "develop", "0.12.0-alpha.5")
    # A branch made from stable that landed on develop. Develop has nothing of the release that is newer than stable.
    commits["landed"] = commit_files(repo, commits["stable"], {"landed.rs": "landed\n"})
    commits["develop"] = merge_revisions(repo, commits["develop"], commits["landed"])
    repo.push("refs/heads/develop")
    commits["feature/x"] = commits["release/0.8"]
    repo.push("refs/heads/feature/x", commits["feature/x"])
    for start, target, expected in (
        ("stable", "stable", ""),
        ("release/0.9", "stable", ""),
        ("landed", "stable", "commits of develop"),
        ("develop", "stable", "commits of develop"),
        ("release/0.11", "stable", "commits of release/0.11"),
        ("release/0.8", "release/0.8", ""),
        ("release/0.9", "release/0.8", "commits of release/0.9"),
        ("stable", "release/0.9", "commits of release/0.10"),
        ("develop", "release/0.9", "commits of release/0.10"),
        # Stable has the same version and is not newer, but release/0.11 was made from its commit.
        ("stable", "release/0.10", "commits of release/0.11"),
        ("develop", "release/0.10", "commits of release/0.11"),
        ("stable", "release/0.11", ""),
        ("develop", "release/0.11", "commits of develop"),
        ("stable", "develop", ""),
        ("develop", "feature/x", ""),
    ):
        head = commit_files(repo, commits[start], {"change.rs": f"{start} {target}\n"})
        for branch, source in (("fix", head), ("merge", merge_revisions(repo, commits[target], head))):
            event(repo, source, root, branch, target=target)
            output = repo.bash(step, success=not expected)
            require(expected in output, f"{branch} from {start} into {target}: expected {expected or 'success'}")

    # A branch with a history of its own, a rerun after the PR has landed, and a line that no longer exists.
    empty = repo.git("hash-object", "-t", "tree", os.devnull).strip()
    unrelated = repo.git("commit-tree", empty, "-m", "unrelated").strip()
    event(repo, unrelated, root, "fix", target="stable")
    repo.bash(step)
    event(repo, commits["develop"], root, "fix", target="stable")
    repo.push("refs/heads/stable", commits["develop"])
    repo.bash(step)
    repo.push("refs/heads/stable", commits["stable"])
    for name in ("develop", "release/0.11"):
        repo.push(f"refs/heads/{name}", "")
    repo.bash(step)


def check_moved_target(repo: Repo, policy_step: str) -> None:
    """Compare a head with the current target when the event still has the target that the draft was opened against."""
    commits = moved_target_fixture(repo)
    joined_lines_fixture(repo, commits)
    conflict = "merge/conflict-master-into-stable-10-1"
    shape = "Push a resolution merge that joins master and stable"
    paths = "may change only the paths"
    for target, head, branch, expected in (
        ("moved", "resolution", conflict, ""),
        # The target has merged a part of the source since this resolution was made.
        ("moved", "early", conflict, ""),
        ("moved", "early product", conflict, paths),
        ("moved", "master", conflict, shape),
        # The commits of master that this branch has came with the target.
        ("moved", "feature", "feature", ""),
        # The result counts when the target and the branch have several common ancestors.
        ("joined", "reverting", "resolve/master", paths),
        ("joined", "keeping", "resolve/master", ""),
        ("moved", "conflicting", "resolve/master", "Resolve the conflicts with stable"),
        # A rerun after the PR has merged.
        ("landed", "resolution", conflict, ""),
    ):
        repo.push("refs/heads/stable", commits[target])
        event(repo, commits[head], commits["opened"], branch, target="stable")
        output = repo.bash(policy_step, success=not expected)
        require(expected in output, f"{head} into {target}: expected {expected or 'success'}")


def check_master_attestation(repo: Repo, policy_step: str, base: str, head: str) -> None:
    """Accept the automatic master sync only with an attestation, in every check that admits it."""
    codeql = workflow_step("code-scanning", "analyze", "name", "Check for a verified automatic forward merge")
    for branch, target, attested, verified in (
        ("merge/master-into-stable", "stable", True, True),
        ("merge/master-into-stable", "stable", False, False),
        ("merge/master-into-stable", "develop", True, False),
        ("merge/stable-into-develop", "stable", True, False),
    ):
        event(repo, head, base, branch, bot=True, target=target)
        attest(repo, base, 234988995 if attested else 123, "stable", head)
        repo.output.write_text("", encoding="utf-8")
        repo.bash(codeql)
        scanned = "verified=true" not in repo.output.read_text(encoding="utf-8").splitlines()
        require(scanned != verified, f"CodeQL must skip {branch} into {target} only with an attestation")
        # Only the reserved branch of the target needs the attestation; the others pass the path limit.
        repo.bash(policy_step, success=verified or (branch, target) != ("merge/master-into-stable", "stable"))


def check_policy_loaders(repo: Repo, feature: str, stable: str) -> None:
    """Read the pairs from stable for an older loader, and fail closed on a pairs file that does not parse."""
    # The loader of the approval workflow on develop before the pairs file existed.
    older = (
        'policy="$(mktemp -d)"\n'
        "git archive refs/remotes/origin/stable build/ci/check-forward-merge-review.sh \\\n"
        '  build/ci/verified-forward-merge.sh | tar -x -C "$policy"\n'
        'bash "$policy/build/ci/check-forward-merge-review.sh"\n'
    )
    event(repo, feature, stable, "feature", target="develop")
    repo.bash(older)
    base, head = "1" * 40, "2" * 40
    for creator, expected in ((234988995, True), (123, False)):
        event(repo, head, base, BRANCH, bot=True)
        attest(repo, base, creator)
        output = repo.bash(older, success=expected)
        require(expected or "needs an attestation" in output, "an older loader must still check the attestation")

    policy = repo.path / "policy"
    shutil.copytree(repo.path / "build/ci", policy)
    checks = [f'bash "{policy / name}"' for name in ("verified-forward-merge.sh", "check-forward-merge-review.sh")]
    event(repo, head, base, "merge/master-into-stable", bot=True, target="stable")
    attest(repo, base, 234988995, "stable")
    for check in checks:
        repo.bash(check)
    for broken in ("[", "{}"):
        (policy / "forward-merge-pairs.json").write_text(broken, encoding="utf-8")
        for check in checks:
            repo.bash(check, success=False)


def check_policy_revision(repo: Repo) -> None:
    """Exercise both revision guards against exact commits and live PR state."""
    repo.commit("base")
    base = repo.rev()
    repo.commit("head")
    head = repo.rev()
    missing = "a" * 40
    workflows = ROOT / ".github/workflows"
    for job in ("policy",):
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
        human = "github.event.pull_request.user.type != 'Bot'"
        require(
            [step.get("if") for step in steps[steps.index(guard) + 1 :]]
            == [
                f"{available} && ({human} || startsWith(github.head_ref, 'merge/'))",
                available,
                available,
                available,
                f"{available} && {human}",
            ],
            "policy must run only when the event commits are available, and also check the workflows of bots",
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
    check_coverage_routing()
    with tempfile.TemporaryDirectory() as scratch:
        check_bindings_write_back(Repo(Path(scratch).resolve(), "write-back"))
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

    print("Running forward-merge cleanup and policy checks", flush=True)
    for scenario in (close_forward_merge, check_result, check_restricted_result, check_moved_lines):
        with tempfile.TemporaryDirectory() as scratch:
            scenario(Repo(Path(scratch).resolve(), "publish"))
    policy = workflow_step("ci-pr-policy", "policy", "name", "Check forward-merge requirements")
    for check in (check_review_policy, check_master_review_policy, check_moved_target):
        with tempfile.TemporaryDirectory() as scratch:
            check(Repo(Path(scratch).resolve(), "review"), policy)
    ownership = workflow_step("ci-pr-policy", "policy", "name", "Check that the changes belong on the target branch")
    for belongs in (check_ownership, check_newer_lines):
        with tempfile.TemporaryDirectory() as scratch:
            belongs(Repo(Path(scratch).resolve(), "review"), ownership)
    print("Passed forward-merge cleanup and policy checks")
    print("Running forward-merge conflict publication checks", flush=True)
    with tempfile.TemporaryDirectory() as scratch:
        check_conflict_publication(Repo(Path(scratch).resolve(), "conflict"))
    with tempfile.TemporaryDirectory() as scratch:
        check_master_conflict_publication(Repo(Path(scratch).resolve(), "conflict"))
    for scenario in (check_master_versions, check_manual_versions):
        with tempfile.TemporaryDirectory() as scratch:
            scenario(Repo(Path(scratch).resolve(), "publish"))
    print("Passed forward-merge conflict publication checks")


if __name__ == "__main__":
    main()
