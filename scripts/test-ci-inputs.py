#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.5", "types-pyyaml==6.0.12.20261217"]
# ///
"""Verify CI input selection against real Git merge snapshots."""

import argparse
import contextlib
import io
import json
import os
import re
import runpy
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path
from typing import Any, Protocol
from unittest.mock import Mock, patch

import yaml
from lib.git import isolated_env, run_git

SCRIPT = Path(__file__).resolve().with_name("ci-inputs.py")
GITHUB = SCRIPT.parent.parent / ".github"


def check(repo: Path, base: str, head: str, expected: set[str] | None) -> None:
    """Run the workflow's detector and check its affected groups."""
    output = repo / "output"
    output.write_text("", encoding="utf-8")
    env = isolated_env() | {"GITHUB_OUTPUT": str(output), "PR_BASE": base, "PR_HEAD": head}
    subprocess.run([sys.executable, SCRIPT], cwd=repo, env=env, check=True)
    expected_outputs = (
        set()
        if expected is None
        else {f"changed-{group}={'true' if group in expected else 'false'}" for group in GROUPS}
    )
    lines = output.read_text(encoding="utf-8").splitlines()
    actual = set(lines)
    if len(lines) != len(expected_outputs) or actual != expected_outputs:
        message = f"Expected {sorted(expected_outputs)}, got {sorted(lines)}"
        raise AssertionError(message)


def commit(repo: Path, message: str, *args: str) -> str:
    """Commit the staged changes and return the revision."""
    run_git(repo, "commit", "-qm", message, *args)
    return run_git(repo, "rev-parse", "HEAD").strip()


GROUPS = {
    "actions",
    "audit",
    "audit-test",
    "bench-test",
    "coverage",
    "environment-test",
    "forward",
    "go",
    "inputs-test",
    "issues-test",
    "labels-test",
    "lint-files-test",
    "lock-refresh-test",
    "markdown",
    "msrv",
    "nightly-test",
    "nix",
    "performance",
    "python",
    "python-scan",
    "queue-test",
    "readme-help",
    "release",
    "release-assets-test",
    "release-notes-test",
    "retarget-test",
    "rust",
    "rust-scan",
    "setup-test",
    "shell",
    "spelling",
    "uv",
    "versions-test",
    "yaml",
}
RUST = {"coverage", "msrv", "nix", "performance", "readme-help", "release", "rust", "rust-scan", "spelling"}


def stage_symlink(repo: Path, name: str, target: str) -> None:
    """Stage a symbolic link without requiring OS symlink privileges."""
    (repo / name).write_text(target, encoding="utf-8")
    blob = run_git(repo, "hash-object", "-w", "--", name).strip()
    run_git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},{name}")


def check_alias(repo: Path, base: str, name: str, contents: tuple[str, str], groups: set[str]) -> None:
    """Keep the linter eligible when the target of its tracked alias changes."""
    run_git(repo, "reset", "-q", "--hard", base)
    (repo / "payload").write_text(contents[0], encoding="utf-8")
    run_git(repo, "add", "--", "payload")
    common = commit(repo, "base with the lint input")
    run_git(repo, "checkout", "-qB", "topic", common)
    (repo / "payload").write_text(contents[1], encoding="utf-8")
    run_git(repo, "add", "--", "payload")
    if groups == {"shell", "yaml"}:
        (repo / "changed.sh").write_text("echo hello\n", encoding="utf-8")
        run_git(repo, "add", "--", "changed.sh")
    head = commit(repo, "change the target of the lint input alias")
    run_git(repo, "checkout", "-q", "base")
    # Add the alias only on the base branch so the detector must inspect the tested merge tree.
    stage_symlink(repo, name, "payload")
    alias_base = commit(repo, "add a lint input alias on the base branch")
    run_git(repo, "merge", "-q", "--no-ff", "--no-edit", head)
    check(repo, alias_base, head, groups | {"spelling", "uv"})

    run_git(repo, "reset", "-q", "--hard", alias_base)
    run_git(repo, "checkout", "-qB", "topic", alias_base)
    head = commit(repo, "empty topic with a lint input alias", "--allow-empty")
    run_git(repo, "checkout", "-q", "base")
    run_git(repo, "merge", "-q", "--no-ff", "--no-edit", head)
    check(repo, alias_base, head, set())


def check_symlinks(repo: Path, base: str) -> None:
    """Keep linters eligible when Git paths do not describe all their inputs."""
    check_alias(repo, base, "alias.sh", ("echo hello\n", "echo changed\n"), {"shell"})
    for name in ("config.yaml", "config.yml", ".yamllint"):
        check_alias(repo, base, name, ("rules: {}\n", "rules: [\n"), {"yaml"})
    check_alias(repo, base, "config.yaml", ("rules: {}\n", "rules: [\n"), {"shell", "yaml"})

    run_git(repo, "reset", "-q", "--hard", base)
    stage_symlink(repo, "extensionless-alias", "shell-script")
    link_base = commit(repo, "base with an extensionless symlink")
    run_git(repo, "checkout", "-qB", "topic", link_base)
    run_git(repo, "rm", "--", "extensionless-alias")
    head = commit(repo, "delete the extensionless symlink")
    run_git(repo, "checkout", "-q", "base")
    run_git(repo, "merge", "-q", "--no-ff", "--no-edit", head)
    check(repo, link_base, head, {"shell", "spelling", "uv"})


def check_rehearsal() -> None:
    """Rehearse the release unless its inputs are unchanged, and report each required check exactly once."""
    build, rehearsal = (
        yaml.load((GITHUB / "workflows" / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)["jobs"]
        for name in ("build.yml", "ci-release.yml")
    )
    prepare, rehearse, unchanged = (rehearsal[name] for name in ("prepare", "rehearse", "unchanged"))
    changed = "steps.inputs.outputs.changed-release"
    steps = {step["name"]: step.get("if") for step in prepare["steps"]}
    expected: tuple[tuple[object, object], ...] = (
        (prepare["outputs"]["changed"], f"${{{{ {changed} }}}}"),
        (steps["Prepare release"], f"{changed} != 'false'"),
        (steps["Pass the prepared files to the release matrix"], f"{changed} != 'false'"),
        (rehearse["if"], "needs.prepare.outputs.changed != 'false'"),
        (unchanged["if"], "needs.prepare.outputs.changed == 'false'"),
        (build["build"]["name"], "Compile for ${{ matrix.name }}"),
        (unchanged["name"], f"${{{{ format('{rehearse['name']} / Compile for {{0}}', matrix.name) }}}}"),
        (unchanged["strategy"]["matrix"]["name"], build["build"]["strategy"]["matrix"]["name"]),
    )
    for actual, value in expected:
        if actual != value:
            message = f"The release rehearsal must have {value!r}, got {actual!r}"
            raise AssertionError(message)


FAST = {"Test / Other", "Test / Rust / Linux"}
# The jobs of the release rehearsal that need `Prepare release` run after it.
EXPENSIVE = {
    "CodeQL / ${{ matrix.name }}",
    "Coverage",
    "Coverage / ${{ matrix.platform }}",
    "Forward merge / Compatibility",
    "MSRV / ${{ matrix.platform }}",
    "Performance / Gate",
    "Prepare release",
    "Test / Nix",
    "Test / Python / Forward merge",
    "Test / Rust / ${{ matrix.platform }}",
}


def holds(condition: str, event: dict[str, Any]) -> bool:
    """Evaluate the condition of a job for an event, with the functions and operators that the workflows use."""

    def lookup(path: str) -> object:
        value: object = event
        for key in path.split(".")[1:]:
            if key == "*":
                continue
            if isinstance(value, list):
                value = [item[key] for item in value]
            else:
                value = value.get(key, "") if isinstance(value, dict) else ""
        return value

    text = " ".join(condition.split()).removeprefix("${{ ").removesuffix(" }}")
    text = re.sub(r"github(?:\.(?:\w+|\*))+", lambda match: f"lookup({match[0]!r})", text)
    text = re.sub(r"!(?!=)", " not ", text.replace("&&", " and ").replace("||", " or "))
    functions = {
        "lookup": lookup,
        "cancelled": lambda: False,
        "contains": lambda found, item: item in found,
        "fromJSON": json.loads,
        "startsWith": lambda value, prefix: value.startswith(prefix),
    }
    # The text is a condition of the repository's own workflows.
    return bool(eval(f"({text})", {"__builtins__": {}}, functions))  # noqa: S307


def started(workflows: dict[str, Any], event: dict[str, Any]) -> set[str]:
    """Return the names of the jobs that an event starts, of those that report required checks."""
    names = set()
    for file, workflow in workflows.items():
        trigger = workflow["on"].get(event["event_name"])
        if trigger is None:
            continue
        if event["event_name"] == "pull_request":
            if not any(fnmatchcase(event["base_ref"], branch) for branch in trigger.get("branches", ["*"])):
                continue
            if event["event"]["action"] not in trigger["types"]:
                continue
        for job in workflow["jobs"].values():
            if "needs" in job and file == "ci-release":
                continue
            name = job["name"]
            # The name of a skipped job is not evaluated. As an expression, it does not report the required check then.
            if "${{" not in name:
                message = f"{file}.yml: the name of {name} must be an expression, because the job can be skipped"
                raise AssertionError(message)
            if holds(job["if"], event):
                names.add(name.removeprefix("${{ '").removesuffix("' }}"))
    return names


def check_fast_checks() -> None:
    """Start the expensive checks of a line with a merge queue only by its label, and the fast ones only by a push."""
    label, other, accepted = "queue: checks", "bug", "perf-regression-accepted"

    def pull_request(base: str, action: str, labels: tuple[str, ...] = (), changed: str = "") -> dict[str, Any]:
        event = {"action": action, "pull_request": {"labels": [{"name": name} for name in labels]}}
        if changed:
            event["label"] = {"name": changed}
        return {"event_name": "pull_request", "base_ref": base, "event": event}

    def retargeted(base: str) -> dict[str, Any]:
        event = pull_request(base, "edited")
        event["event"]["changes"] = {"base": {"ref": {"from": "master"}}}
        return event

    workflows = {
        file: yaml.load((GITHUB / f"workflows/{file}.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        for file in ("ci-basic", "ci-coverage", "ci-perf-gate", "ci-release", "code-scanning")
    }
    everything = FAST | EXPENSIVE
    cases: list[tuple[dict[str, Any], set[str]]] = [
        ({"event_name": "push", "event": {}}, everything - {"Forward merge / Compatibility", "Prepare release"}),
        ({"event_name": "schedule", "event": {}}, {"CodeQL / ${{ matrix.name }}"}),
        (pull_request("feature/x", "opened"), {"Test / Other"}),
        (pull_request("feature/x", "labeled", (label,), label), set()),
        (pull_request("master", "labeled", (other,), other), set()),
    ]
    for action in ("opened", "reopened", "synchronize"):
        cases.append((pull_request("master", action), everything))
        for base in ("stable", "develop", "release/0.36"):
            cases.append((pull_request(base, action, (other,)), FAST))
            cases.append((pull_request(base, action, (other, label)), everything))
    for base in ("stable", "develop", "release/0.36"):
        cases += [
            (pull_request(base, "labeled", (other, label), label), EXPENSIVE),
            (pull_request(base, "labeled", (other, label), other), set()),
            (pull_request(base, "unlabeled", (other,), label), set()),
            # The queue removes its label when the gate fails, and accepting the cost has to replace that result.
            (pull_request(base, "labeled", (accepted,), accepted), {"Performance / Gate"}),
            (pull_request(base, "labeled", (accepted, label), accepted), {"Performance / Gate"}),
            (pull_request(base, "unlabeled", (), accepted), {"Performance / Gate"}),
            (pull_request(base, "edited"), set()),
            (retargeted(base), {"Performance / Gate"}),
        ]
    for event, expected in cases:
        actual = started(workflows, event)
        if actual != expected:
            message = f"{event} must start {sorted(expected)}, got {sorted(actual)}"
            raise AssertionError(message)


def check_workflow_outputs(root: Path) -> None:
    """Protect the detector output bindings and the build gates."""
    action = yaml.load((GITHUB / "actions/ci-inputs/action.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    expected = {
        name: f"${{{{ steps.detect.outcome == 'success' && steps.detect.outputs.{name} || '' }}}}"
        for name in (f"changed-{group}" for group in GROUPS)
    }
    actual = {name: output["value"] for name, output in action["outputs"].items()}
    if actual != expected:
        message = "The CI inputs action must forward each detector output by name on success"
        raise AssertionError(message)

    check_rehearsal()
    check_fast_checks()
    basic = yaml.load((GITHUB / "workflows/ci-basic.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    other = basic["jobs"]["other"]
    if other.get("name") != "${{ 'Test / Other' }}" or "needs" in other:
        message = "Test / Other must keep its required check name and run independently on pushes and pull requests"
        raise AssertionError(message)

    other_steps = {step["name"]: step for step in other["steps"]}
    for name, step_id in (
        ("Checkout repository", "checkout"),
        ("Detect changed inputs", "inputs"),
        ("Install uv", "uv"),
        ("Install just", "just"),
        ("Setup Rust cache", "help-cache"),
        ("Install cargo-binstall", "help-binstall"),
    ):
        if other_steps[name].get("id") != step_id:
            message = f"Test / Other: {name} must expose the ID {step_id} used by step conditions"
            raise AssertionError(message)

    inputs_test = other_steps["Test CI input selection"]
    if inputs_test["run"].strip() != "scripts/test-ci-inputs.py --performance-shell":
        message = "The Ubuntu CI input selection step must run the performance shell test"
        raise AssertionError(message)

    help_check = other_steps["Check generated help assets"]
    if help_check["run"].strip() != "just check-readme-help":
        message = "The README help step must check the assets for drift"
        raise AssertionError(message)

    evaluate = "steps.verdict.outputs.reuse != 'true' && steps.inputs.outputs.changed-performance != 'false'"
    run_performance = (
        "steps.verdict.outputs.reuse != 'true' && github.event_name == 'pull_request' "
        "&& steps.inputs.outputs.changed-performance != 'false'"
    )
    run_help = "steps.inputs.outputs.changed-readme-help != 'false'"
    after_checkout = "!cancelled() && steps.checkout.outcome == 'success'"
    after_uv = "!cancelled() && steps.uv.outcome == 'success'"
    check_help = (
        "!cancelled() && steps.just.outcome == 'success' && steps.help-cache.outcome == 'success' && "
        f"steps.help-binstall.outcome == 'success' && {run_help}"
    )
    for file, job, step, condition in (
        ("ci-basic.yml", "other", "Setup Rust cache", f"{after_checkout} && {run_help}"),
        ("ci-basic.yml", "other", "Install cargo-binstall", f"{after_checkout} && {run_help}"),
        (
            "ci-basic.yml",
            "other",
            "Install uv",
            f"{after_checkout} && (steps.inputs.outputs.changed-uv != 'false' || {run_help})",
        ),
        (
            "ci-basic.yml",
            "other",
            "Install just",
            f"{after_uv} && (steps.inputs.outputs.changed-setup-test != 'false' || {run_help})",
        ),
        ("ci-basic.yml", "other", "Check generated help assets", check_help),
        ("ci-basic.yml", "test", "Run tests", "steps.inputs.outputs.changed-rust != 'false'"),
        (
            "ci-perf-gate.yml",
            "perf-gate",
            "Build",
            evaluate,
        ),
        ("ci-perf-gate.yml", "perf-gate", "Install valgrind", run_performance),
        ("ci-perf-gate.yml", "perf-gate", "Compare instruction counts with the base", run_performance),
        (
            "ci-coverage.yml",
            "coverage-platform",
            "Generate code coverage",
            "steps.inputs.outputs.changed-coverage != 'false'",
        ),
        (
            "ci-coverage.yml",
            "coverage-platform",
            "Record unchanged coverage inputs",
            "steps.inputs.outputs.changed-coverage == 'false'",
        ),
    ):
        workflow = yaml.load((GITHUB / "workflows" / file).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        steps = {item["name"]: item for item in workflow["jobs"][job]["steps"]}
        actual_condition = steps[step]["if"].removeprefix("${{").removesuffix("}}").strip()
        if actual_condition != condition:
            message = f"{file}: {step} must use the input group decision {condition}"
            raise AssertionError(message)

    # The performance script imports the Unix worktree locking helper.
    if sys.platform != "win32":
        check_performance_report(root)


def check_performance_report(root: Path) -> None:
    """Exercise the actual comparator at and above the threshold, with and without acceptance."""
    script = runpy.run_path(str(SCRIPT.with_name("perf-gate.py")))
    check_performance_docker(script["builds"], root)
    check_performance_docker_base(script, root)
    check_performance_options(script["main"])
    check_performance_supplied_base(script["builds"], root)
    counts = script["Counts"]
    output = root / "perf-gate.md"
    cli_main = script["main"]
    for head, accepted, expected in ((101, False, 0), (102, False, 1), (102, True, 0)):
        rows = [("json", "cat", counts([100]), counts([head]), head / 100)]
        argv = ["perf-gate.py", "--base=base", "--report-head=head", f"--markdown={output}"]
        if accepted:
            argv.append("--report-only")
        output.unlink(missing_ok=True)
        with (
            patch.object(sys, "argv", argv),
            patch.dict(
                cli_main.__globals__, {"builds": Mock(return_value=(root, root)), "measure": Mock(return_value=rows)}
            ),
        ):
            try:
                cli_main()
            except SystemExit as error:
                actual = error.code
            else:
                actual = 0
        if actual != expected or "Base base, head head." not in output.read_text(encoding="utf-8"):
            msg = f"Unexpected verdict or missing Markdown for candidate count {head}, acceptance {accepted}"
            raise AssertionError(msg)


def check_performance_options(cli_main: Callable[[], None]) -> None:
    """Reject invalid numbers before preparing either build."""
    usage_error = 2
    for option, diagnostic in (
        ("--threshold=nan", "--threshold must be finite"),
        ("--threshold=inf", "--threshold must be finite"),
        ("--threshold=-inf", "--threshold must be finite"),
        ("--repeat=0", "--repeat must be positive"),
        ("--repeat=-1", "--repeat must be positive"),
    ):
        stderr = io.StringIO()
        prepare_builds = Mock(side_effect=AssertionError(f"Prepared builds with {option}"))
        with (
            patch.object(sys, "argv", ["perf-gate.py", option]),
            patch.dict(cli_main.__globals__, {"builds": prepare_builds}),
            contextlib.redirect_stderr(stderr),
        ):
            try:
                cli_main()
            except SystemExit as error:
                if error.code == usage_error and diagnostic in stderr.getvalue():
                    continue
            msg = f"Expected an argument error for {option}, got {stderr.getvalue()!r}"
            raise AssertionError(msg)


def check_performance_supplied_base(
    builds: Callable[[argparse.Namespace, Path], tuple[Path, Path]], root: Path
) -> None:
    """Preserve a supplied baseline even when the candidate build replaces it."""
    target = root / "candidate-target"
    base_hl = target / "release" / "hl"
    base_hl.parent.mkdir(parents=True)
    base_hl.write_bytes(b"base executable")
    base_hl.chmod(0o755)
    opts = argparse.Namespace(
        hl=None, base_hl=base_hl, base_src=None, base="missing-base", base_cache=None, base_git=None
    )

    def rebuild(*_args: object) -> Path:
        base_hl.write_bytes(b"candidate executable")
        return base_hl

    build = Mock(side_effect=rebuild)
    with (
        patch.object(sys, "platform", "linux"),
        patch("shutil.which", return_value="valgrind"),
        patch("lib.worktree.git", side_effect=AssertionError("Resolved an unused base revision")),
        patch("lib.worktree.checkout", side_effect=AssertionError("Checked out an unused base revision")),
        patch("lib.worktree.head_target_dir", return_value=target),
        patch.dict(builds.__globals__, {"build": build, "build_environment": Mock(return_value={})}),
    ):
        result = builds(opts, root)
    build.assert_called_once_with(SCRIPT.parent.parent, target, {})
    baseline, candidate = result
    if baseline.read_bytes() != b"base executable" or not os.access(baseline, os.X_OK):
        msg = "The candidate rebuild did not preserve the supplied baseline"
        raise AssertionError(msg)
    if candidate.read_bytes() != b"candidate executable" or not os.access(candidate, os.X_OK):
        msg = "The candidate executable copy did not preserve its contents and permissions"
        raise AssertionError(msg)


def check_performance_docker(builds: Callable[[argparse.Namespace, Path], tuple[Path, Path]], root: Path) -> None:
    """Reject either supplied binary before preparing a Docker base checkout."""
    for option in ("hl", "base_hl"):
        opts = argparse.Namespace(hl=None, base_hl=None, base_src=None, base="HEAD")
        setattr(opts, option, root / "hl")
        with (
            patch.object(sys, "platform", "darwin"),
            patch("shutil.which", side_effect=lambda name: name if name == "docker" else None),
            patch("lib.worktree.git", side_effect=AssertionError("Resolved an unused Docker base revision")),
            patch("lib.worktree.checkout") as checkout,
        ):
            try:
                builds(opts, root)
            except SystemExit as error:
                diagnostic = str(error)
            else:
                diagnostic = ""
            if "Docker requires source builds." not in diagnostic:
                msg = f"Expected Docker to reject {option}, got {diagnostic!r}"
                raise AssertionError(msg)
            checkout.assert_not_called()


def check_performance_docker_base(script: dict[str, Any], root: Path) -> None:
    """Pass the fork point to Docker and hold the clone lock while Docker uses its checkout."""
    repo = root / "docker-base"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "base")
    base = commit(repo, "base", "--allow-empty")
    run_git(repo, "checkout", "-qb", "topic")
    commit(repo, "topic", "--allow-empty")
    run_git(repo, "checkout", "-q", "base")
    commit(repo, "advance base past the fork", "--allow-empty")
    run_git(repo, "checkout", "-q", "topic")
    worktree = script["worktree"]
    with (
        patch.object(worktree, "ROOT", repo),
        patch.object(worktree, "env", isolated_env),
        patch.object(worktree, "git", partial(worktree.git, cwd=repo)),
        patch.object(worktree, "run", partial(worktree.run, cwd=repo)),
    ):
        for outcome in (0, -signal.SIGKILL, KeyboardInterrupt):
            check_docker_worktree_lock(script, base, outcome)
        check_docker_worktree_lock(script, base, 1, cleanup_status=125)
        check_pending_docker_use(script, base)
        check_docker_worktree_lock(script, base, 0)
        check_base_build_lock(script, root, base, in_container=False)
        check_base_build_lock(script, root, base, in_container=True)
        check_bench_compare_lock(base)


def check_bench_compare_lock(base: str) -> None:
    """Hold the clone lock through the base build only, and build and measure nothing if checkout is refused."""
    script = runpy.run_path(str(SCRIPT.with_name("bench-compare.py")))
    worktree = script["worktree"]
    common = worktree.common_dir()
    lock_path = common / worktree.LOCK
    output: Path = worktree.ROOT / "bench-target" / "bench-compare"
    calls: list[str] = []

    def executable(src: Path, env: dict[str, str]) -> Path:
        if src == worktree.ROOT:
            require_lock_free(script, lock_path)
            calls.append("build candidate")
            exe = output.parent / "bench"
            exe.parent.mkdir(parents=True, exist_ok=True)
            exe.write_bytes(b"")
            return exe
        require_lock_held(script, lock_path)
        calls.append("build base")
        Path(env["CARGO_TARGET_DIR"]).mkdir(parents=True, exist_ok=True)
        return src / ".git"

    def compare(base_build: BenchBuild, head: BenchBuild, *_args: object) -> None:
        require_lock_free(script, lock_path)
        require_private_executables(base_build, head)
        calls.append("compare")

    cli_main = script["main"]
    pending = common / worktree.PENDING_USE
    with (
        patch.object(sys, "argv", ["bench-compare.py", f"--base={base}", f"--output={output}"]),
        patch.dict(cli_main.__globals__, executable=executable, compare=compare),
    ):
        pending.touch()
        try:
            cli_main()
        except RuntimeError as error:
            if "previous use is recorded" not in str(error):
                raise
        else:
            msg = "bench-compare accepted a checkout still reserved by Docker"
            raise AssertionError(msg)
        finally:
            pending.unlink()
        if calls:
            msg = f"bench-compare built or measured despite checkout refusal: {calls}"
            raise AssertionError(msg)

        cli_main()
    if calls != ["build base", "build candidate", "compare"]:
        msg = f"Unexpected bench-compare phases: {calls}"
        raise AssertionError(msg)


class BenchBuild(Protocol):
    """A build of the benchmarks that bench-compare measures."""

    exe: Path
    src: Path


def require_private_executables(base: BenchBuild, head: BenchBuild) -> None:
    """Check that the builds run in their own worktrees, from copies that a rebuild there cannot replace."""
    if base.src == head.src:
        msg = "The base did not keep its worktree"
        raise AssertionError(msg)
    for build in (base, head):
        if not build.exe.is_file() or build.exe.is_relative_to(build.src):
            msg = f"bench-compare measures {build.exe}, where a build can replace it"
            raise AssertionError(msg)
    if base.exe == head.exe:
        msg = "The base and the candidate share one executable"
        raise AssertionError(msg)


def require_lock_free(script: dict[str, Any], path: Path) -> None:
    """Check that the lock file can be taken, so that nothing holds it."""
    flock = script["worktree"].fcntl
    with path.open(encoding="utf-8") as lock:
        flock.flock(lock, flock.LOCK_EX | flock.LOCK_NB)


def require_lock_held(script: dict[str, Any], path: Path) -> None:
    """Check exclusion on the lock file via an independent open file description."""
    flock = script["worktree"].fcntl
    with path.open("a", encoding="utf-8") as lock:
        try:
            flock.flock(lock, flock.LOCK_EX | flock.LOCK_NB)
        except BlockingIOError:
            return
    msg = f"A concurrent comparison could acquire {path}"
    raise AssertionError(msg)


def require_cli_exit(
    cli_main: Callable[[], None], expected: type[KeyboardInterrupt | subprocess.CalledProcessError] | int
) -> None:
    """Check that the CLI propagates cancellation or the container's exit status."""
    outcome: type[KeyboardInterrupt | subprocess.CalledProcessError] | str | int | None = None
    try:
        cli_main()
    except (KeyboardInterrupt, subprocess.CalledProcessError) as error:
        outcome = type(error)
    except SystemExit as error:
        outcome = error.code
    if outcome != expected:
        msg = f"Expected the comparison to terminate with {expected!r}, got {outcome!r}"
        raise AssertionError(msg)


def docker_result(command: list[str], status: int, *, checked: bool) -> subprocess.CompletedProcess[str]:
    """Model subprocess.run's checked Docker exit status."""
    result = subprocess.CompletedProcess[str](command, status)
    if checked:
        result.check_returncode()
    return result


def check_pending_docker_use(script: dict[str, Any], base: str) -> None:
    """Block checkout while the old container is unresolved, including from another Docker daemon."""
    worktree = script["worktree"]
    pending = worktree.common_dir() / worktree.PENDING_USE
    if pending.read_text(encoding="utf-8") != "test-container":
        msg = "Failed removal must keep the Docker container recorded"
        raise AssertionError(msg)
    base_src = worktree.ROOT / ".worktrees" / f"base-{base[:12]}"
    sentinel = base_src / "build-in-progress"
    sentinel.touch()
    recover = script["remove_docker_container"]
    unexpected_remove = Mock(side_effect=AssertionError("Attempted removal on the wrong Docker daemon"))
    with patch.dict(
        recover.__globals__,
        docker_environment=dict,
        docker_daemon_id=lambda _: "another-daemon",
        subprocess=Mock(run=unexpected_remove),
    ):
        try:
            with worktree.checkout(base, recover):
                pass
        except RuntimeError as error:
            if "Select Docker daemon" not in str(error):
                raise
        else:
            msg = "A checkout proceeded while the original Docker daemon was unavailable"
            raise AssertionError(msg)
    if not sentinel.exists():
        msg = "Checkout modified the base worktree before pending container recovery"
        raise AssertionError(msg)


def require_docker_context(env: object) -> None:
    """The selected context must stay pinned after another command changes the default."""
    if not isinstance(env, dict) or env.get("DOCKER_CONTEXT") != "test-context":
        msg = "Docker command did not use the context selected for the comparison"
        raise AssertionError(msg)


def docker_context_change() -> Callable[..., str]:
    """Simulate a concurrent default-context change immediately after probing the daemon."""
    context = "test-context"

    def docker_output(command: list[str], **kwargs: object) -> str:
        nonlocal context
        if command == ["docker", "context", "show"]:
            return context
        if command != ["docker", "info", "--format", "{{.ID}}"]:
            msg = f"Unexpected Docker command {command!r}"
            raise AssertionError(msg)
        require_docker_context(kwargs.get("env"))
        context = "another-context"
        return "test-daemon"

    return docker_output


def write_docker_fixture_report(command: list[str]) -> None:
    """Write the report the container would leave in its mounted output directory."""
    mount = next(arg.removesuffix(":/report") for arg in command if arg.endswith(":/report"))
    (Path(mount) / "perf-gate.md").write_text("comparison result", encoding="utf-8")


def check_docker_artifacts(pending: Path, report: Path, *, cleanup_failed: bool, interrupted: bool) -> None:
    """Keep the pending-use files only when needed, and publish the result of a completed comparison."""
    if pending.exists() != cleanup_failed or pending.with_suffix(".daemon").exists() != cleanup_failed:
        msg = "The Docker container and daemon records must remain only after cleanup fails"
        raise AssertionError(msg)
    if not interrupted and (not report.is_file() or report.read_text(encoding="utf-8") != "comparison result"):
        msg = "Expected the completed Docker comparison report on the host"
        raise AssertionError(msg)


def check_docker_worktree_lock(
    script: dict[str, Any], base: str, outcome: type[KeyboardInterrupt] | int, *, cleanup_status: int = 0
) -> None:
    """Keep the checkout lock continuously through Docker use and failure cleanup."""
    worktree = script["worktree"]
    base_src = worktree.ROOT.resolve() / ".worktrees" / f"base-{base[:12]}"
    lock_path = worktree.common_dir() / worktree.LOCK
    pending = lock_path.with_name(worktree.PENDING_USE)
    recovering = pending.exists()
    real_lock = worktree.locked
    events: list[str] = []
    descriptors: list[int] = []
    report = worktree.ROOT / "perf-gate.md"
    report.unlink(missing_ok=True)

    @contextlib.contextmanager
    def trace_lock(path: Path) -> Iterator[int]:
        try:
            with real_lock(path) as descriptor:
                events.append("acquire")
                descriptors.append(descriptor)
                yield descriptor
        finally:
            events.append("release")

    def run_docker(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        require_lock_held(script, lock_path)
        require_docker_context(kwargs.get("env"))
        if command == ["docker", "container", "rm", "--force", "test-container"]:
            events.append("remove Docker container")
            return docker_result(command, cleanup_status, checked=kwargs.get("check") is True)
        base_args = {f"{base_src}:/base", f"--base={base}"}
        if command[:2] != ["docker", "run"] or not base_args.issubset(command):
            msg = f"Expected Docker to compare against the merge base, got {command!r}"
            raise AssertionError(msg)
        events.append("run Docker container")
        if kwargs.get("pass_fds") != tuple(descriptors):
            msg = "The Docker client must inherit the held clone lock"
            raise AssertionError(msg)
        Path(command[command.index("--cidfile") + 1]).write_text("test-container", encoding="utf-8")
        if not isinstance(outcome, int):
            raise KeyboardInterrupt
        write_docker_fixture_report(command)
        return subprocess.CompletedProcess(command, outcome)

    with (
        patch.object(sys, "argv", ["perf-gate.py", "--base=base", f"--markdown={report}"]),
        patch.object(sys, "platform", "darwin"),
        patch("shutil.which", side_effect=lambda name: name if name == "docker" else None),
        patch.object(worktree, "locked", trace_lock),
        patch.dict(os.environ, DOCKER_CONTEXT="", DOCKER_HOST=""),
        patch.dict(
            script["in_docker"].__globals__, subprocess=Mock(run=run_docker, check_output=docker_context_change())
        ),
    ):
        require_cli_exit(script["main"], subprocess.CalledProcessError if cleanup_status else outcome)
    expected = ["acquire"] + ["remove Docker container"] * recovering + ["run Docker container"]
    if outcome != 0:
        expected.append("remove Docker container")
    expected.append("release")
    if events != expected:
        msg = f"Expected one continuous lock interval during Docker use, got {events!r}"
        raise AssertionError(msg)
    flock = worktree.fcntl
    with lock_path.open(encoding="utf-8") as lock:
        flock.flock(lock, flock.LOCK_EX | flock.LOCK_NB)
    check_docker_artifacts(
        pending, report, cleanup_failed=bool(cleanup_status), interrupted=outcome is KeyboardInterrupt
    )


def check_base_build_lock(script: dict[str, Any], root: Path, base: str, *, in_container: bool) -> None:
    """Hold the applicable build lock until the private baseline executable is ready."""
    worktree = script["worktree"]
    git_dir = worktree.common_dir()
    docker_target = root / "docker-target"
    base_src = worktree.ROOT.resolve() / ".worktrees" / f"base-{base[:12]}"
    lock_path = docker_target / "base.lock" if in_container else git_dir / worktree.LOCK

    def build_base(src: Path, target: Path, _env: dict[str, str]) -> Path:
        if src != base_src:
            msg = f"Expected the base build to use {base_src}, got {src}"
            raise AssertionError(msg)
        require_lock_held(script, lock_path)
        target.mkdir(parents=True, exist_ok=True)
        executable = target / "hl"
        executable.touch()
        return executable

    opts = argparse.Namespace(
        base=base if in_container else "base",
        base_src=base_src if in_container else None,
        base_git=git_dir if in_container else None,
        base_hl=None,
        base_cache=None,
        hl=root / "candidate",
    )
    build_root = root / ("container-build" if in_container else "native-build")
    with (
        patch("shutil.which", return_value="valgrind"),
        patch.dict(script["builds"].__globals__, build=build_base, build_environment=dict, DOCKER_TARGET=docker_target),
    ):
        executable, _ = script["builds"](opts, build_root)
    if not executable.is_file():
        msg = f"Expected the comparison to keep the built executable at {executable}"
        raise AssertionError(msg)


def check_performance_routing(workflow: dict[str, Any]) -> None:
    """Protect the routing and step conditions for reusing a performance verdict."""
    job = workflow["jobs"]["perf-gate"]
    trigger = workflow["on"]["pull_request"]
    gate = " ".join(job["env"]["EVALUATE"].split())
    expected_gate = (
        "${{ github.event_name == 'push' || "
        'contains(fromJSON(\'["opened","reopened","synchronize"]\'), github.event.action) || '
        "(github.event.action == 'edited' && github.event.changes.base.ref.from != '') || "
        "((github.event.action == 'labeled' || github.event.action == 'unlabeled') && "
        "github.event.pull_request.state == 'open' && github.event.label.name == 'perf-regression-accepted') }}"
    )
    if (
        trigger["branches"] != ["master", "develop", "stable", "release/*"]
        or "branches-ignore" in trigger
        or set(trigger["types"]) != {"opened", "reopened", "synchronize", "edited", "labeled", "unlabeled"}
        or "strategy" in job
        or gate != expected_gate
        or job["name"] != "${{ 'Performance / Gate' }}"
        or "github.event_name == 'pull_request'" not in job["concurrency"]["group"]
        or "github.event.pull_request.base.sha" not in job["concurrency"]["group"]
    ):
        msg = "The performance gate must keep its name and preserve the verdict for unrelated release PR updates"
        raise AssertionError(msg)
    special_conditions = {
        "verdict": "env.EVALUATE == 'false'",
        "Report instruction counts": (
            "!cancelled() && github.event_name == 'pull_request' && hashFiles('perf-gate.md') != ''"
        ),
        "Upload instruction count report": "!cancelled() && hashFiles('perf-gate-report/pr') != ''",
    }
    scope = "PR {0} / base {1}"
    scope_args = "github.event.pull_request.number, github.event.pull_request.base.sha"
    verdict_key = "${{ format('{0} / accepted {1}', env.VERDICT_SCOPE, env.ACCEPTED) }}"
    reuse = next(step for step in job["steps"] if step.get("id") == "verdict")
    if job["env"]["VERDICT_SCOPE"] != f"${{{{ format('{scope}', {scope_args}) }}}}" or (
        reuse["env"]["VERDICT_KEY"] != verdict_key
    ):
        msg = "Performance verdict lookup must use the same scope and acceptance as the markers"
        raise AssertionError(msg)

    fresh_verdict = "!cancelled() && github.event_name == 'pull_request' && steps.verdict.outputs.reuse != 'true'"
    acceptance = (
        "(steps.compare.outputs.mode == 'report-only' || (steps.compare.outputs.mode == '' && env.ACCEPTED == 'true'))"
    )
    markers = {
        f"${{{{ format('{scope} / accepted {accepted}', {scope_args}) }}}}": f"{fresh_verdict} && {condition}"
        for accepted, condition in (("true", acceptance), ("false", f"!{acceptance}"))
    }
    special_conditions.update(markers)
    for step in job["steps"]:
        condition = " ".join(step.get("if", "").split()).removeprefix("${{ ").removesuffix(" }}")
        if step["name"] in markers and step.get("run") != "true":
            msg = f"{step['name']} must record a successful verdict marker"
            raise AssertionError(msg)
        expected_condition = special_conditions.pop(step.get("id", step["name"]), None)
        if expected_condition is not None:
            if condition != expected_condition:
                msg = f"{step['name']} must use the condition {expected_condition}"
                raise AssertionError(msg)
            continue
        guards = condition.split(" && ")
        if "steps.verdict.outputs.reuse != 'true'" not in guards or "||" in condition:
            msg = f"Reusing a performance verdict must skip {step['name']}"
            raise AssertionError(msg)
    if special_conditions:
        msg = f"Missing performance gate steps: {', '.join(special_conditions)}"
        raise AssertionError(msg)


def check_performance_acceptance(repo: Path, base: str, head: str, *, run_shell: bool) -> None:
    """Check workflow wiring and optionally execute it with a simulated regression."""
    path = GITHUB / "workflows/ci-perf-gate.yml"
    workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    check_performance_routing(workflow)
    job = workflow["jobs"]["perf-gate"]
    compare = next(step for step in job["steps"] if step.get("id") == "compare")
    if compare["env"]["BASE"] != "${{ steps.base.outputs.sha }}":
        msg = "The performance comparison must use the base SHA selected by the workflow"
        raise AssertionError(msg)
    if not run_shell:
        return

    base_step = next(step for step in job["steps"] if step.get("id") == "base")
    root = repo.parent
    output = root / "performance-output"
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", base_step["run"]],
        cwd=repo,
        env=isolated_env() | {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_OUTPUT": str(output)},
        check=True,
    )
    selected = output.read_text(encoding="utf-8").strip()
    if selected != f"sha={base}":
        msg = f"Expected the performance gate to select first parent {base}, got {selected!r}"
        raise AssertionError(msg)
    # Simulate gh's label response and a comparator over the threshold. The workflow must pass the flag
    # that allows the comparison to succeed and record the matching mode for the downstream reporter.
    stubs = """
function gh {
    printf '%s\\n' "$TEST_LABEL"
}
function scripts/perf-gate.py {
    printf '%s\\n' "$@" > "$TEST_ARGUMENTS"
    for arg in "$@"; do
        if [[ "$arg" == --report-only ]]; then
            return 0
        fi
    done
    return 1
}
"""
    arguments = root / "performance-arguments"
    for label, mode, status in (("", "enforce", 1), ("perf-regression-accepted", "report-only", 0)):
        output.write_text("", encoding="utf-8")
        arguments.write_text("", encoding="utf-8")
        env = isolated_env() | {
            "TEST_ARGUMENTS": str(arguments),
            "TEST_LABEL": label,
            "GITHUB_OUTPUT": str(output),
            "PR": "1",
            "BASE": selected.removeprefix("sha="),
            "PR_HEAD": head,
        }
        result = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", stubs + compare["run"]], cwd=root, env=env, check=False
        )
        actual = (result.returncode, output.read_text(encoding="utf-8").splitlines())
        expected = (status, [f"mode={mode}"])
        if actual != expected:
            msg = f"Expected performance verdict {expected} for {label!r}, got {actual}"
            raise AssertionError(msg)
        expected_base = ["--base", base, "--base-cache", f"target/perf-gate/hl-{base}"]
        if arguments.read_text(encoding="utf-8").splitlines()[:4] != expected_base:
            msg = "The performance comparison must use the selected base SHA and its cached binary"
            raise AssertionError(msg)


def commit_base_fixture(repo: Path) -> str:
    """Commit the files shared by the merge fixtures."""
    (repo / "src").mkdir()
    source = repo / "src/lib.rs"
    source.write_text("fn main() {}\n", encoding="utf-8")
    (repo / "shell-script").write_text("#!/bin/bash\n", encoding="utf-8")
    (repo / "build/ci").mkdir(parents=True)
    (repo / "build/ci/check.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    run_git(repo, "add", "--", "src", "shell-script", "build/ci/check.sh")
    return commit(repo, "base")


def main(*, performance_shell: bool) -> None:
    """Exercise empty merges, independent groups, shared inputs and uncertain diffs."""
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        check_workflow_outputs(root)
        repo = root / "repo"
        run_git(root, "init", "-q", "--initial-branch=base", str(repo))
        # Stage a Git symlink without requiring OS symlink privileges.
        run_git(repo, "config", "core.symlinks", "false")
        base = commit_base_fixture(repo)

        for name, expected in (
            (None, set()),
            ("README.md", {"markdown", "readme-help", "release", "release-assets-test", "spelling", "uv"}),
            ("docs/assets/help-dark.svg", {"readme-help", "spelling"}),
            ("docs/assets/help-light.svg", {"readme-help", "spelling"}),
            ("docs/assets/help.txt", {"readme-help", "spelling"}),
            ("docs/assets/screenshot-dark.svg", {"readme-help", "spelling"}),
            ("docs/assets/screenshot-light.svg", {"readme-help", "spelling"}),
            ("build/readme-help.toml", {"readme-help", "release", "rust", "spelling"}),
            ("build/readme-help-theme.toml", {"readme-help", "release", "rust", "spelling"}),
            ("build/screenshot.toml", {"readme-help", "release", "rust", "spelling"}),
            ("build/termframe-fonts.toml", {"readme-help", "release", "rust", "spelling"}),
            (
                "scripts/readme-help.py",
                {"lint-files-test", "python", "python-scan", "readme-help", "spelling", "uv"},
            ),
            ("docs/nested/example.md", {"markdown", "spelling"}),
            ("Cargo.lock", RUST | {"audit", "release-assets-test", "uv"}),
            ("sample/cafe.log", RUST - {"rust-scan"}),
            ("scripts/perf-gate.py", {"inputs-test", "performance", "python", "python-scan", "spelling", "uv"}),
            ("scripts/bench-compare.py", {"bench-test", "inputs-test", "python", "python-scan", "spelling", "uv"}),
            (
                "scripts/lib/jsonl.py",
                {
                    "audit-test",
                    "bench-test",
                    "forward",
                    "inputs-test",
                    "issues-test",
                    "labels-test",
                    "python",
                    "python-scan",
                    "queue-test",
                    "release-notes-test",
                    "setup-test",
                    "spelling",
                    "uv",
                },
            ),
            ("src/new-line.rs" if sys.platform == "win32" else "src/new\nline.rs", RUST),
            ("benches/go/main.go", {"go", "spelling"}),
            ("nix/binary-assets.json", {"nix", "release-assets-test", "spelling", "uv"}),
            (
                "build/ci/check-release-promotion.sh",
                {"forward", "release-assets-test", "retarget-test", "shell", "spelling", "uv"},
            ),
            ("build/ci/check-master-paths.sh", {"forward", "retarget-test", "shell", "spelling", "uv"}),
            ("build/ci/automation-environment.json", {"environment-test", "forward", "spelling", "uv"}),
            (
                "build/ci/check-automation-environment.py",
                {"environment-test", "forward", "python", "python-scan", "spelling", "uv"},
            ),
            (".github/renovate.json", {"forward", "spelling"}),
            (".coderabbit.yaml", {"queue-test", "spelling", "uv", "yaml"}),
            ("scripts/check-file-owners.py", {"forward", "python", "python-scan", "spelling", "uv"}),
            ("scripts/merge-queue.py", {"python", "python-scan", "queue-test", "spelling", "uv"}),
            ("scripts/test-merge-queue.py", {"python", "python-scan", "queue-test", "spelling", "uv"}),
            (
                "scripts/forward-merge.py",
                {"forward", "python", "python-scan", "retarget-test", "spelling", "uv"},
            ),
            (
                "scripts/lib/cmd.py",
                GROUPS
                - {
                    "actions",
                    "coverage",
                    "environment-test",
                    "go",
                    "markdown",
                    "msrv",
                    "nightly-test",
                    "nix",
                    "release",
                    "rust-scan",
                    "versions-test",
                },
            ),
            (
                "scripts/lib/git.py",
                GROUPS
                - {
                    "actions",
                    "audit",
                    "coverage",
                    "environment-test",
                    "go",
                    "lock-refresh-test",
                    "markdown",
                    "msrv",
                    "nightly-test",
                    "nix",
                    "release",
                    "rust-scan",
                    "stress",  # only `develop` has this group
                    "versions-test",
                },
            ),
            (
                "scripts/lib/merge/pin.py",
                {
                    "audit-test",
                    "forward",
                    "issues-test",
                    "labels-test",
                    "python",
                    "python-scan",
                    "queue-test",
                    "release-notes-test",
                    "retarget-test",
                    "setup-test",
                    "spelling",
                    "uv",
                },
            ),
            (
                "build/ci/forward-merge-pairs.json",
                {"forward", "issues-test", "queue-test", "retarget-test", "spelling", "uv"},
            ),
            ("build/ci/workflow-owners.json", {"forward", "retarget-test", "spelling", "uv"}),
            ("scripts/example.py", {"python", "python-scan", "spelling", "uv"}),
            ("build/ci/test-coverage.py", {"coverage", "forward", "python", "python-scan", "spelling", "uv"}),
            ("build/ci/coverage.py", {"coverage", "forward", "python", "python-scan", "spelling", "uv"}),
            ("justfile", {"coverage", "forward", "readme-help", "rust", "setup-test", "spelling", "uv"}),
            (
                "contrib/bin/setup.py",
                {
                    "coverage",
                    "lint-files-test",
                    "nightly-test",
                    "python",
                    "python-scan",
                    "readme-help",
                    "rust",
                    "setup-test",
                    "spelling",
                    "uv",
                },
            ),
            ("scripts/test-check-toml.py", {"python", "python-scan", "rust", "spelling", "uv"}),
            (".shellcheckrc", {"shell", "spelling", "uv"}),
            ("shellcheckrc", {"shell", "spelling", "uv"}),
            ("build/ci/.shellcheckrc", {"forward", "shell", "spelling", "uv"}),
            ("build/shellcheckrc", {"shell", "spelling", "uv"}),
            ("tools/extensionless", {"shell", "spelling", "uv"}),
            ("tools/shebang-prefix", {"shell", "spelling", "uv"}),
            ("tools/shebang-invalid-utf8", {"shell", "spelling", "uv"}),
            ("tools/shebang-control-space", {"shell", "spelling", "uv"}),
            ("tools/extensionless-symlink", {"shell", "spelling", "uv"}),
            ("scripts/ci-inputs.py", GROUPS),
            (".github/workflows/build.yml", GROUPS),
            (".github/workflows/ci-release.yml", GROUPS),
            (".github/workflows/release.yml", GROUPS - {"release"}),
            (".github/workflows/update.yml", GROUPS - {"release"}),
            (".github/actions/prepare-release/action.yml", GROUPS),
            (".github/tool-versions.json", GROUPS),
        ):
            run_git(repo, "checkout", "-qB", "topic", base)
            if name is not None:
                path = repo / name
                path.parent.mkdir(parents=True, exist_ok=True)
                if name == "tools/extensionless-symlink":
                    stage_symlink(repo, name, "../shell-script")
                else:
                    content = {
                        "scripts/example.py": b"#!/usr/bin/env python3\n",
                        "tools/extensionless": b"#!/bin/sh\n",
                        "tools/shebang-prefix": b"#!/bin/env -" + b"x" * 239 + b" bashX\n",
                        "tools/shebang-invalid-utf8": b"#!/bin/env -S --option=\xff bash\n",
                        "tools/shebang-control-space": b"#!/usr/bin/env\x1cbash\n",
                    }.get(name, b"test\n")
                    path.write_bytes(content)
                    run_git(repo, "add", "--", name)
            head = commit(repo, "topic", "--allow-empty")
            run_git(repo, "checkout", "-q", "base")
            run_git(repo, "merge", "-q", "--no-ff", "--no-edit", head)
            check(repo, base, head, expected)
            run_git(repo, "reset", "-q", "--hard", base)

        run_git(repo, "checkout", "-qB", "topic", base)
        run_git(repo, "mv", "--", "src/lib.rs", "moved.md")
        head = commit(repo, "rename Rust source to Markdown")
        run_git(repo, "checkout", "-q", "base")
        run_git(repo, "merge", "-q", "--no-ff", "--no-edit", head)
        check(repo, base, head, RUST | {"markdown"})
        check_performance_acceptance(repo, base, head, run_shell=performance_shell)
        check(repo, base, base, None)
        check(repo, "", head, None)

        run_git(repo, "reset", "-q", "--hard", base)
        run_git(repo, "checkout", "-qB", "topic", base)
        run_git(repo, "rm", "--", "src/lib.rs")
        head = commit(repo, "delete Rust source")
        run_git(repo, "checkout", "-q", "base")
        run_git(repo, "merge", "-q", "--no-ff", "--no-edit", head)
        check(repo, base, head, RUST)

        # Exercise the same shallow history as the workflow checkout.
        shallow = root / "shallow"
        run_git(root, "clone", "-q", "--depth=2", repo.as_uri(), str(shallow))
        check(shallow, base, head, RUST)
        run_git(shallow, "fetch", "-q", "--depth=1", "origin", "base")
        check(shallow, base, head, None)

        check_symlinks(repo, base)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--performance-shell", action="store_true", help="also run the performance acceptance test (requires Bash)"
    )
    main(performance_shell=parser.parse_args().performance_shell)
