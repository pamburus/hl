#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.5", "types-pyyaml==6.0.12.20261217"]
# ///
"""Check that only the listed jobs use the `automation` environment, and only two workflows `pull_request_target`.

Usage:
  check-automation-environment.py WORKFLOWS

WORKFLOWS is the directory of the workflows to check. The jobs that may use the environment are listed by workflow file
in `automation-environment.json` next to this script. The PR policy takes both from the protected `stable` branch, so
this script uses nothing else of the repository. A listed job does not have to exist, because the branches differ.

A job uses the environment when it names it, or when it calls a workflow of the directory with a job that uses it. What
cannot be read from the directory counts as a use too: a name from an expression, and a called workflow from elsewhere.

A workflow on `pull_request_target` runs with the trust of the default branch for a pull request of anyone, so it must
not run code of the pull request. The two that may use the trigger call no other workflow and no action of the work
tree, check out only the commit of the default branch, and take no value from an expression into a script, because the
text of a pull request could add commands to it. The check cannot see what their scripts fetch.
"""

import json
import sys
from pathlib import Path
from typing import Any

import yaml

ENVIRONMENT = "automation"
ALLOWED = Path(__file__).resolve().with_name("automation-environment.json")
LOCAL = "./.github/workflows/"
TRIGGER = "pull_request_target"
# An Actions policy of the repository allows the trigger for the same files.
TRIGGERED = ("ci-master-paths.yml", "retarget-opened-pr.yml")
CHECKOUT_INPUTS = {"ref": "${{ github.sha }}", "persist-credentials": "false"}

# A job by its workflow file and its name.
type Job = tuple[str, str]
# The jobs of a workflow by name.
type Jobs = dict[str, dict[str, Any]]


def direct_use(job: dict[str, Any]) -> str | None:
    """Say how a job itself uses the environment, or may use it, if it does."""
    environment = job.get("environment", "")
    name = environment.get("name", "") if isinstance(environment, dict) else environment
    if not isinstance(name, str):
        return "has an environment that cannot be read"
    if "${{" in name:
        return f"takes the name of its environment from an expression, {name!r}"
    # GitHub ignores the case of the names of environments.
    if name.strip().casefold() == ENVIRONMENT:
        return f"runs in the {ENVIRONMENT} environment"
    return None


def find_uses(workflows: dict[str, Jobs]) -> dict[Job, str]:
    """Find the jobs that use the environment, themselves or through the workflows they call, and say how."""
    uses: dict[Job, str] = {}
    calls: dict[Job, str] = {}
    for file, jobs in workflows.items():
        for name, job in jobs.items():
            if how := direct_use(job):
                uses[file, name] = how
            elif called := job.get("uses"):
                callee = called.removeprefix(LOCAL)
                if called.startswith(LOCAL) and callee in workflows:
                    calls[file, name] = callee
                else:
                    uses[file, name] = f"calls {called!r}, which this check cannot read"

    # Each round adds the callers of the workflows found so far, until there are no more.
    while found := {
        job: f"calls {callee!r}, which uses the {ENVIRONMENT} environment"
        for job, callee in calls.items()
        if job not in uses and any(file == callee for file, _ in uses)
    }:
        uses |= found
    return uses


def untrusted_use(job: dict[str, Any]) -> str | None:
    """Say how a job on the trigger could run code of a pull request, if it could."""
    steps = job.get("steps")
    if "uses" in job or not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
        return "has steps that this check cannot read"
    for step in steps:
        action = str(step.get("uses", ""))
        # GitHub ignores the case of the names of actions.
        if action.casefold().startswith("actions/checkout@"):
            if step.get("with") != CHECKOUT_INPUTS:
                return f"must check out with exactly these inputs: {CHECKOUT_INPUTS}"
        elif action.startswith("."):
            return f"uses {action!r} from the work tree"
        inputs = step.get("with")
        # The input with this name is the script of actions/github-script.
        scripts = [step.get("run"), inputs.get("script") if isinstance(inputs, dict) else None]
        if any("${{" in str(script) for script in scripts):
            return "puts an expression into a script, which must take the value from its environment"
    return None


def check_trigger(file: str, workflow: dict[str, Any]) -> list[str]:
    """Report how a workflow breaks the rules of the trigger, if it uses it."""
    events = workflow.get("on")
    names = events if isinstance(events, (dict, list)) else [events]
    # Whatever GitHub makes of another case, it is not let through.
    if TRIGGER not in {str(name).strip().casefold() for name in names}:
        return []
    if file not in TRIGGERED:
        return [f"The workflow {file!r} uses {TRIGGER}, which only these may use: {', '.join(TRIGGERED)}."]
    jobs: Jobs = workflow["jobs"]
    return [
        f"The job {name!r} of {file!r} runs on {TRIGGER} and {how}."
        for name, job in jobs.items()
        if (how := untrusted_use(job))
    ]


def load_workflow(path: Path) -> dict[str, Any]:
    """Read a workflow with all scalars as strings, or exit if it is not one."""
    try:
        workflow: object = yaml.load(path.read_bytes(), Loader=yaml.BaseLoader)
    except (OSError, yaml.YAMLError) as error:
        sys.exit(f"Cannot read the workflow {path.name!r}: {error}")
    if (
        not isinstance(workflow, dict)
        or not isinstance(jobs := workflow.get("jobs"), dict)
        or not all(isinstance(job, dict) for job in jobs.values())
    ):
        sys.exit(f"Cannot read the jobs of the workflow {path.name!r}")
    return workflow


def main() -> int:
    """Report each job that uses the environment without being listed, and each misuse of the trigger."""
    if len(sys.argv) != 2:  # noqa: PLR2004 - the script and its argument
        sys.exit(__doc__)
    allowed = json.loads(ALLOWED.read_text(encoding="utf-8"))
    files = sorted(path for path in Path(sys.argv[1]).iterdir() if path.suffix in {".yml", ".yaml"})
    if not files:
        sys.exit(f"There are no workflows in {sys.argv[1]!r}")
    workflows = {path.name: load_workflow(path) for path in files}
    misused = [problem for file, workflow in workflows.items() for problem in check_trigger(file, workflow)]
    for problem in misused:
        print(problem, file=sys.stderr)
    if misused:
        print(f"See 'The {TRIGGER} Trigger' in docs/guidelines/tooling.md for the rules.", file=sys.stderr)
    refused = {
        job: how
        for job, how in find_uses({file: workflow["jobs"] for file, workflow in workflows.items()}).items()
        if job[1] not in allowed.get(job[0], [])
    }
    for (file, name), how in refused.items():
        print(f"The job {name!r} of {file!r} {how}, and is not on the list of the jobs that may.", file=sys.stderr)
    if refused:
        print(
            f"See 'The Automation Environment' in docs/guidelines/tooling.md for when a job belongs in {ALLOWED.name}.",
            file=sys.stderr,
        )
    return 1 if refused or misused else 0


if __name__ == "__main__":
    sys.exit(main())
