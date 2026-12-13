#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3", "types-pyyaml==6.0.12.20250915"]
# ///
"""Verify CI input selection against real Git merge snapshots."""

import argparse
import json
import runpy
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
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
    "audit-test",
    "coverage",
    "forward",
    "go",
    "inputs-test",
    "issues-test",
    "labels-test",
    "lint-files-test",
    "markdown",
    "msrv",
    "nightly-test",
    "nix",
    "performance",
    "python",
    "python-scan",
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
RUST = {"coverage", "msrv", "nix", "performance", "rust", "rust-scan", "spelling"}


def stage_symlink(repo: Path, name: str, target: str) -> None:
    """Stage a symbolic link without requiring OS symlink privileges."""
    (repo / name).write_text(target, encoding="utf-8")
    blob = run_git(repo, "hash-object", "-w", "--", name).strip()
    run_git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},{name}")


def check_symlinks(repo: Path, base: str) -> None:
    """Keep ShellCheck eligible for changes to a symlink or the file it aliases."""
    run_git(repo, "reset", "-q", "--hard", base)
    (repo / "payload").write_text("echo hello\n", encoding="utf-8")
    run_git(repo, "add", "--", "payload")
    stage_symlink(repo, "alias.sh", "payload")
    alias_base = commit(repo, "base with a shell alias")
    run_git(repo, "checkout", "-qB", "topic", alias_base)
    (repo / "payload").write_text("echo changed\n", encoding="utf-8")
    run_git(repo, "add", "--", "payload")
    head = commit(repo, "change the target of the shell alias")
    run_git(repo, "checkout", "-q", "base")
    run_git(repo, "merge", "-q", "--no-ff", "--no-edit", head)
    check(repo, alias_base, head, {"shell", "spelling", "uv"})

    run_git(repo, "reset", "-q", "--hard", base)
    stage_symlink(repo, "extensionless-alias", "shell-script")
    link_base = commit(repo, "base with an extensionless symlink")
    run_git(repo, "checkout", "-qB", "topic", link_base)
    run_git(repo, "rm", "--", "extensionless-alias")
    head = commit(repo, "delete the extensionless symlink")
    run_git(repo, "checkout", "-q", "base")
    run_git(repo, "merge", "-q", "--no-ff", "--no-edit", head)
    check(repo, link_base, head, {"shell", "spelling", "uv"})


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

    evaluate = "steps.verdict.outputs.reuse != 'true' && steps.inputs.outputs.changed-performance != 'false'"
    run_performance = (
        "steps.verdict.outputs.reuse != 'true' && github.event_name == 'pull_request' "
        "&& steps.inputs.outputs.changed-performance != 'false'"
    )
    for file, job, step, condition in (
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
    check_performance_logfmt(script)
    check_performance_docker(script["builds"], root)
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


def parse_logfmt_value(line: str, index: int, key: str) -> tuple[str, int]:
    """Parse one quoted or raw logfmt value starting at index."""
    length = len(line)
    if index < length and line[index] == '"':
        value, end = json.JSONDecoder().raw_decode(line, index)
        if not isinstance(value, str):
            msg = f"Expected quoted logfmt string for {key!r}: {line!r}"
            raise AssertionError(msg)
        if end < length and line[end] > " ":
            msg = f"Expected delimiter after quoted value for {key!r}: {line!r}"
            raise AssertionError(msg)
        return value, end

    start = index
    while index < length and line[index] > " ":
        if line[index] in ('"', "="):
            msg = f"Unexpected {line[index]!r} in unquoted logfmt value for {key!r}: {line!r}"
            raise AssertionError(msg)
        index += 1
    return line[start:index], index


def parse_logfmt_line(line: str) -> dict[str, str]:
    """Parse a logfmt line with the same quoting and raw-value rules as hl."""
    fields: dict[str, str] = {}
    index = 0
    length = len(line)
    while index < length:
        while index < length and line[index] <= " ":
            index += 1
        if index == length:
            break
        start = index
        while index < length and line[index] > " " and line[index] not in ('"', "="):
            index += 1
        if index in {start, length} or line[index] != "=":
            msg = f"Expected key=value in logfmt line at offset {index}: {line!r}"
            raise AssertionError(msg)
        key = line[start:index]
        value, index = parse_logfmt_value(line, index + 1, key)
        fields[key] = value
    return fields


def check_performance_logfmt(script: dict[str, Any]) -> None:
    """Ensure generated logfmt benchmark records quote arrays and stay parseable."""
    logfmt_value = script["logfmt_value"]
    logfmt_line = script["logfmt_line"]
    sample_records = script["sample_records"]

    endpoints = ["/health", "/users", "/orders"]
    expected_endpoints = json.dumps(json.dumps(endpoints))
    if logfmt_value(endpoints) != expected_endpoints:
        msg = f"Expected quoted serialized array {expected_endpoints!r}, got {logfmt_value(endpoints)!r}"
        raise AssertionError(msg)

    for value, expected in (
        ([], '"[]"'),
        ([1, 2, 3], '"[1, 2, 3]"'),
        ([{"table": "logs", "rows": 5000}], json.dumps(json.dumps([{"table": "logs", "rows": 5000}]))),
        (True, "true"),
        (False, "false"),
        (None, "null"),
        (42, "42"),
        (12.5, "12.5"),
        ("info", "info"),
        ("", '""'),
        ("a b", '"a b"'),
        ('a"b', r'"a\"b"'),
        ("a=b", '"a=b"'),
        ("a\x01b", r'"a\u0001b"'),
    ):
        actual = logfmt_value(value)
        if actual != expected:
            msg = f"Expected logfmt_value({value!r}) == {expected!r}, got {actual!r}"
            raise AssertionError(msg)

    sample_lines = [logfmt_line(record) for record in sample_records()]
    if not sample_lines:
        msg = "Expected non-empty performance sample records"
        raise AssertionError(msg)
    for line in sample_lines:
        if not parse_logfmt_line(line):
            msg = f"Expected parsed logfmt fields for sample line: {line!r}"
            raise AssertionError(msg)
    endpoints_lines = [parse_logfmt_line(line) for line in sample_lines if "endpoints=" in line]
    if not endpoints_lines or endpoints_lines[0]["endpoints"] != json.dumps(endpoints):
        msg = "Expected sample endpoints array to round-trip through logfmt parsing"
        raise AssertionError(msg)


def check_performance_docker(builds: Callable[[argparse.Namespace, Path], tuple[Path, Path]], root: Path) -> None:
    """Reject either supplied binary before preparing a Docker base checkout."""
    for option in ("hl", "base_hl"):
        opts = argparse.Namespace(hl=None, base_hl=None, base_src=None, base="HEAD")
        setattr(opts, option, root / "hl")
        with (
            patch.object(sys, "platform", "darwin"),
            patch("shutil.which", side_effect=lambda name: name if name == "docker" else None),
            patch("lib.worktree.git", return_value="base"),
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
        or "if" in job
        or "strategy" in job
        or gate != expected_gate
        or job["name"] != "Performance / Gate"
        or "github.event_name == 'pull_request'" not in job["concurrency"]["group"]
        or "github.event.pull_request.base.sha" not in job["concurrency"]["group"]
    ):
        msg = "The performance gate must keep its name and preserve the verdict for unrelated release PR updates"
        raise AssertionError(msg)
    special_conditions = {
        "verdict": "env.EVALUATE == 'false' && github.run_attempt == 1",
        "Report instruction counts": (
            "!cancelled() && github.event_name == 'pull_request' && hashFiles('perf-gate.md') != ''"
        ),
        "Upload instruction count report": "!cancelled() && hashFiles('perf-gate-report/pr') != ''",
    }
    for step in job["steps"]:
        condition = " ".join(step.get("if", "").split()).removeprefix("${{ ").removesuffix(" }}")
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


def check_performance_acceptance(repo: Path, base: str, head: str) -> None:
    """Execute the workflow's comparison step with a simulated regression."""
    path = GITHUB / "workflows/ci-perf-gate.yml"
    workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    check_performance_routing(workflow)
    job = workflow["jobs"]["perf-gate"]
    compare = next(step for step in job["steps"] if step.get("id") == "compare")
    if compare["env"]["BASE"] != "${{ steps.base.outputs.sha }}":
        msg = "The performance comparison must use the base SHA selected by the workflow"
        raise AssertionError(msg)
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


def main() -> None:
    """Exercise empty merges, independent groups, shared inputs and uncertain diffs."""
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        check_workflow_outputs(root)
        repo = root / "repo"
        run_git(root, "init", "-q", "--initial-branch=base", str(repo))
        # Stage a Git symlink without requiring OS symlink privileges.
        run_git(repo, "config", "core.symlinks", "false")
        (repo / "src").mkdir()
        source = repo / "src/lib.rs"
        source.write_text("fn main() {}\n", encoding="utf-8")
        (repo / "shell-script").write_text("#!/bin/bash\n", encoding="utf-8")
        run_git(repo, "add", "--", "src", "shell-script")
        base = commit(repo, "base")

        for name, expected in (
            (None, set()),
            ("README.md", {"markdown", "spelling"}),
            ("Cargo.lock", RUST),
            ("sample/cafe.log", RUST - {"rust-scan"} | {"inputs-test", "uv"}),
            ("scripts/perf-gate.py", {"inputs-test", "performance", "python", "python-scan", "spelling", "uv"}),
            ("src/new-line.rs" if sys.platform == "win32" else "src/new\nline.rs", RUST),
            ("benches/go/main.go", {"go", "spelling"}),
            ("scripts/example.py", {"python", "python-scan", "spelling", "uv"}),
            ("build/ci/coverage.py", {"coverage", "forward", "python", "python-scan", "spelling", "uv"}),
            (
                "contrib/bin/setup.py",
                {"coverage", "nightly-test", "python", "python-scan", "rust", "setup-test", "spelling", "uv"},
            ),
            ("scripts/test-check-toml.py", {"python", "python-scan", "rust", "spelling", "uv"}),
            ("tools/extensionless", {"shell", "spelling", "uv"}),
            ("tools/shebang-prefix", {"shell", "spelling", "uv"}),
            ("tools/shebang-invalid-utf8", {"shell", "spelling", "uv"}),
            ("tools/shebang-control-space", {"shell", "spelling", "uv"}),
            ("tools/extensionless-symlink", {"shell", "spelling", "uv"}),
            ("scripts/ci-inputs.py", GROUPS),
            (".github/workflows/build.yml", GROUPS),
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
        check_performance_acceptance(repo, base, head)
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
    main()
