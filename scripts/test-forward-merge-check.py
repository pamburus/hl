#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.5", "types-pyyaml==6.0.12.20261217"]
# ///
"""Exercise rehearsal against real Git refs and worktrees with lightweight check commands."""

import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import yaml
from lib.git import isolated_env
from lib.merge.route import destinations
from lib.worktree import locked

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/check-forward-merge.py"
HOPS = 3
JUST = "just --justfile justfile --working-directory ."


def require(condition: bool, message: str) -> None:  # noqa: FBT001 - the condition is the assertion under test
    """Report the violated fixture expectation."""
    if not condition:
        raise AssertionError(message)


def run(root: Path, environ: dict[str, str], *args: str | Path, status: int = 0) -> str:
    """Run a command against the isolated fixture and check its exit status."""
    result = subprocess.run(args, cwd=root, env=environ, check=False, text=True, capture_output=True)
    output = result.stdout + result.stderr
    if result.returncode != status:
        msg = f"{args} returned {result.returncode}, expected {status}:\n{output}"
        raise AssertionError(msg)
    return output


def test_native_lock(path: Path) -> None:
    """Verify native exclusion and release with an independent contender."""
    child = """
import sys
from pathlib import Path
from lib.worktree import locked
print("waiting", flush=True)
with locked(Path(sys.argv[1])):
    print("acquired", flush=True)
"""
    process: subprocess.Popen[str] | None = None
    try:
        with locked(path):
            process = subprocess.Popen(
                [sys.executable, "-c", child, str(path)], cwd=ROOT / "scripts", stdout=subprocess.PIPE, text=True
            )
            if process.stdout is None or process.stdout.readline().strip() != "waiting":
                msg = "The contender could not start."
                raise AssertionError(msg)
            # Integration test: outlast the native CRT's blocking-mode deadline.
            try:
                process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                pass
            else:
                msg = "The contender exited before the owner released the lock."
                raise AssertionError(msg)
        stdout, _ = process.communicate(timeout=10)
        require(process.returncode == 0 and "acquired" in stdout, "The contender must acquire once released.")
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait()


def test_routes() -> None:
    """Check both release routes and their numeric ordering."""
    versions = {"stable": (0, 12), "develop": (0, 15)}
    names = ["release/0.2", "release/0.10.3", "release/0.9", "release/0.13"]
    require(
        destinations("release/0.2", names, versions.__getitem__)
        == ["release/0.9", "release/0.10.3", "stable", "develop"],
        "Older releases must visit every newer release below stable in numeric order.",
    )
    require(
        destinations("release/0.13", names, versions.__getitem__) == ["develop"],
        "Releases above stable must go directly to develop.",
    )
    require(
        destinations("stable", names, versions.__getitem__) == ["develop"],
        "Stable must go directly to develop.",
    )
    require(
        destinations("develop", names, versions.__getitem__) == [],
        "Develop must end the chain.",
    )


def test_landing_conflict(checkout: Path, upstream: Path, tree: Path, log: Path, environ: dict[str, str]) -> None:
    """A prior rerere resolution must not conceal a simulated landing conflict."""
    log.unlink()
    run(upstream, environ, "git", "switch", "release/0.2")
    (upstream / "patch").write_text("independent upstream edit\n", encoding="utf-8")
    run(upstream, environ, "git", "add", "patch")
    run(upstream, environ, "git", "commit", "-qm", "conflict with the PR")
    run(checkout, environ, "git", "fetch", "origin")
    run(checkout, environ, "git", "config", "rerere.enabled", "true")
    run(checkout, environ, "git", "config", "rerere.autoupdate", "true")
    revision = run(checkout, environ, "git", "rev-parse", "HEAD").strip()
    run(tree, environ, "git", "reset", "--hard", "origin/release/0.2")
    run(tree, environ, "git", "merge", "--no-edit", revision, status=1)
    (tree / "patch").write_text("recorded resolution\n", encoding="utf-8")
    run(tree, environ, "git", "add", "patch")
    run(tree, environ, "git", "commit", "-qm", "record a previous resolution")
    output = run(checkout, environ, sys.executable, SCRIPT, "release/0.2")
    require("needs manual conflict resolution" in output, "A recorded resolution must not mask the conflict.")
    require("Checks for this destination and all later destinations were skipped." in output, "Report the skips.")
    require(not log.exists(), "A landing conflict must prevent destination checks.")


def test_marker_write_failure(checkout: Path, tree: Path, environ: dict[str, str]) -> None:
    """Roll back worktree creation if writing its ownership marker fails."""
    driver = runpy.run_path(str(SCRIPT))
    revision = run(checkout, environ, "git", "rev-parse", "HEAD").strip()
    marker_error = OSError("fixture could not write the ownership marker")
    with patch.object(Path, "write_text", side_effect=marker_error):
        try:
            driver["prepare"](checkout, tree, revision)
        except OSError as error:
            require(error is marker_error, "Report the original marker failure.")
        else:
            msg = "Expected the marker write to fail."
            raise AssertionError(msg)
    require(not tree.exists(), "Remove the checkout after marker initialization fails.")
    require(str(tree) not in run(checkout, environ, "git", "worktree", "list"), "Unregister the failed worktree.")


def test_rehearsal(root: Path) -> None:  # noqa: PLR0915 - one fixture exercises successive reruns
    """Check fresh refs, retained build artifacts and all rehearsal outcomes."""
    upstream = root / "upstream"
    checkout = root / "patch"
    tools = root / "bin"
    tools.mkdir()
    environ = isolated_env()
    run(root, environ, "git", "init", "-q", "-b", "start", upstream)
    (upstream / "Cargo.toml").write_text('[workspace.package]\nversion = "0.1.0"\n', encoding="utf-8")
    (upstream / "justfile").write_text(
        "ci:\n    cargo check --locked\ncheck:\nlint:\nfmt-check-rust:\ncheck-schema:\n", encoding="utf-8"
    )
    run(upstream, environ, "git", "add", "Cargo.toml", "justfile")
    run(upstream, environ, "git", "commit", "-qm", "start")
    for name, minor in (("release/0.2", 2), ("release/0.10", 10), ("stable", 12), ("develop", 15)):
        run(upstream, environ, "git", "switch", "-qc", name, "start")
        (upstream / "Cargo.toml").write_text(f'[workspace.package]\nversion = "0.{minor}.0"\n', encoding="utf-8")
        run(upstream, environ, "git", "commit", "-qam", name)

    run(root, environ, "git", "clone", "-q", "-b", "release/0.2", upstream, checkout)
    (checkout / "patch").write_text("committed patch\n", encoding="utf-8")
    run(checkout, environ, "git", "add", "patch")
    run(checkout, environ, "git", "commit", "-qm", "patch")
    (checkout / "staged").touch()
    run(checkout, environ, "git", "add", "staged")
    (checkout / ".git/info/exclude").write_text("/target/\n/.worktrees/\n", encoding="utf-8")
    original = run(checkout, environ, "git", "status", "--porcelain")
    original_head = run(checkout, environ, "git", "rev-parse", "HEAD")
    test_marker_write_failure(checkout, root / "failed-worktree", environ)

    # The stand-in merge handles the version-only conflict by keeping the target's manifest.
    for name in ("uv", "just"):
        shutil.copyfile(ROOT / "scripts/fixtures/forward-merge-check-tool.py.txt", tools / name)
        (tools / name).chmod(0o755)
    log = root / "checks"

    def rehearse(*args: str, status: int = 0) -> str:
        return run(checkout, environ, sys.executable, SCRIPT, *args, status=status)

    def checked() -> list[str]:
        return log.read_text(encoding="utf-8").splitlines()

    bad_route = run(
        checkout,
        environ,
        "uv",
        "run",
        "--script",
        ROOT / "scripts/forward-merge.py",
        "origin/release/0.2",
        "--into",
        "stable",
        status=1,
    )
    require(
        "must be forwarded to release/0.10 before stable" in bad_route,
        "The actual merge helper must reject skipping a release hop.",
    )
    run(checkout, environ, "git", "switch", "--detach", "origin/stable")
    wrong_head = run(
        checkout,
        environ,
        "uv",
        "run",
        "--script",
        ROOT / "scripts/forward-merge.py",
        "origin/release/0.2",
        "--into",
        "release/0.10",
        status=1,
    )
    require("checkout based on refs/remotes/origin/release/0.10" in wrong_head, "Reject a mislabeled destination.")
    run(checkout, environ, "git", "switch", "release/0.2")
    just = shutil.which("just")
    if just is None:
        msg = "The rehearsal test needs just on PATH."
        raise RuntimeError(msg)
    environ.update(
        PATH=f"{tools}{os.pathsep}{os.environ['PATH']}",
        HL_REHEARSAL_TEST_LOG=str(log),
        HL_REHEARSAL_TEST_DRIVER=str(SCRIPT),
        HL_REHEARSAL_TEST_JUST=just,
    )

    def recipe(*args: str) -> str:
        return run(
            checkout,
            environ,
            just,
            "--no-deps",
            "--justfile",
            ROOT / "justfile",
            "--working-directory",
            checkout,
            "check-forward-merge",
            "release/0.2",
            *args,
        )

    run(checkout, environ, "git", "remote", "rename", "origin", "upstream")
    require(recipe("upstream").count(f"{JUST} ci passed") == HOPS, "The Just recipe must use the selected remote.")
    run(checkout, environ, "git", "remote", "rename", "upstream", "origin")
    log.unlink()
    passed = recipe()
    require(passed.count(f"{JUST} ci passed") == HOPS, "The local suite must pass once per destination.")
    require(checked() == [f"{JUST} ci"] * HOPS, "The local mode must run only just ci.")
    (tree,) = (checkout / ".worktrees").iterdir()
    require(
        run(tree, environ, "git", "show", "HEAD^2^2:patch").strip() == "committed patch",
        "The last merge must carry the earlier merge and the patch.",
    )
    cache = tree / "target"
    cache.mkdir()
    (cache / "keep").touch()

    (upstream / "fresh").touch()
    run(upstream, environ, "git", "add", "fresh")
    run(upstream, environ, "git", "commit", "-qm", "advance develop")
    latest = run(upstream, environ, "git", "rev-parse", "HEAD").strip()
    destination_revisions = [
        run(upstream, environ, "git", "rev-parse", name).strip() for name in ("release/0.10", "stable", "develop")
    ]
    hosted_checks = [f"{JUST} check lint fmt-check-rust check-schema {revision}" for revision in destination_revisions]
    log.unlink()
    environ["HL_REHEARSAL_TEST_TREE"] = str(tree)
    run(checkout, environ, "git", "remote", "rename", "origin", "upstream")
    output = rehearse("release/0.2", "--remote", "upstream", "--hosted")
    run(checkout, environ, "git", "remote", "rename", "upstream", "origin")
    require(latest in output, "The hosted rerun must report the fresh destination commit.")
    require((tree / "fresh").exists(), "The reused worktree must contain the updated destination.")
    require((cache / "keep").exists(), "The hosted rerun must preserve ignored build artifacts.")
    require(
        checked() == hosted_checks,
        "Hosted mode must check compilation, all linters, Rust formatting and schemas at each destination.",
    )

    log.unlink()
    environ["HL_REHEARSAL_TEST_FAILURE"] = "check"
    output = rehearse("release/0.2", "--hosted", status=1)
    require("check failed on release/0.10" in output, "A hosted check failure must name its destination.")
    require(checked() == hosted_checks[:1], "A hosted check failure must stop the chain.")
    del environ["HL_REHEARSAL_TEST_TREE"]

    log.unlink()
    output = rehearse("release/0.2", status=1)
    require("check failed on release/0.10" in output, "The failure must name the first destination.")
    require(f"{JUST} ci (exit 9)" in output, "The failure must name the failing command and exit code.")
    require(checked() == [f"{JUST} ci"], "A check failure must stop the chain.")

    log.unlink()
    environ["HL_REHEARSAL_TEST_FAILURE"] = "prepare"
    output = rehearse("release/0.2", status=1)
    require("preparing release/0.2 → release/0.10 failed" in output, "Setup errors must identify the failed hop.")
    require(not log.exists(), "A preparation failure must stop all checks.")

    environ["HL_REHEARSAL_TEST_FAILURE"] = "conflict"
    output = rehearse("release/0.2")
    require("checks for this destination" in output.lower(), "The warning must report the skipped checks.")
    require("release/0.2 → release/0.10" in output, "The warning must identify both sides.")
    require("conflicted.txt" in output, "The warning must include the conflicted path.")
    require(not log.exists(), "A conflict must stop all checks.")
    require(
        bool(run(tree, environ, "git", "rev-parse", "--verify", "MERGE_HEAD")),
        "The fixture must leave an unfinished merge.",
    )

    del environ["HL_REHEARSAL_TEST_FAILURE"]
    (upstream / "later").touch()
    run(upstream, environ, "git", "add", "later")
    run(upstream, environ, "git", "commit", "-qm", "advance again")
    require(
        rehearse("release/0.2").count(f"{JUST} ci passed") == HOPS,
        "The rehearsal must recover from an unfinished merge.",
    )
    require((tree / "later").exists(), "The recovered worktree must use the freshest refs.")
    require((cache / "keep").exists(), "Recovery must preserve ignored build artifacts.")
    require(
        run(checkout, environ, "git", "status", "--porcelain") == original,
        "The rehearsal must preserve the caller's staged files.",
    )
    require(
        run(checkout, environ, "git", "rev-parse", "HEAD") == original_head,
        "The rehearsal must preserve the caller's branch tip.",
    )
    test_landing_conflict(checkout, upstream, tree, log, environ)
    rehearse("--cleanup")
    require(not tree.exists(), "Cleanup must remove the rehearsal worktree.")


def test_missing_justfile(root: Path) -> None:
    """Ensure a destination without a justfile cannot use its parent's recipes."""
    (root / "justfile").write_text("lint:\n    exit 1\n", encoding="utf-8")
    tree = root / ".worktrees/older-release"
    tree.mkdir(parents=True)
    driver = runpy.run_path(str(SCRIPT))
    try:
        driver["destination_check"](tree, "release/0.10", hosted=True)
    except driver["RehearsalError"] as error:
        require(
            str(error) == "cannot run checks on release/0.10: the destination has no justfile",
            "Name the missing file.",
        )
    else:
        msg = "The destination must provide its own justfile."
        raise AssertionError(msg)


def test_workflow() -> None:
    """Check that one hosted job drives the same rehearsal."""
    text = (ROOT / ".github/workflows/ci-basic.yml").read_text(encoding="utf-8")
    workflow = yaml.load(text, Loader=yaml.BaseLoader)
    jobs = [
        job
        for job in workflow["jobs"].values()
        if any("scripts/check-forward-merge.py" in step.get("run", "") for step in job["steps"])
    ]
    (job,) = jobs
    require("strategy" not in job, "The hosted job must run the entire chain in one runner.")
    require(
        job["if"]
        == 'github.event_name == \'pull_request\' && (contains(fromJSON(\'["master", "develop", "stable"]\'), '
        "github.base_ref) || startsWith(github.base_ref, 'release/'))",
        "The hosted job must report its check on pull requests to every release line, which the rulesets require.",
    )
    names = [other.get("name") for other in workflow["jobs"].values()]
    require(names.count(job["name"]) == 1, "Only one job may report the required check, also when it is skipped.")
    gate = "github.base_ref == 'stable' || startsWith(github.base_ref, 'release/')"
    report, *gated = job["steps"]
    require(
        report["if"] == "github.base_ref != 'stable' && !startsWith(github.base_ref, 'release/')"
        and all(gated_step.get("if") == gate for gated_step in gated),
        "The hosted job must rehearse pull requests to stable and release branches, and only report the others.",
    )
    (step,) = [step for step in job["steps"] if "scripts/check-forward-merge.py" in step.get("run", "")]
    require(
        step["run"] == 'uv run --script scripts/check-forward-merge.py "$PR_BASE" --revision "$PR_HEAD" --hosted',
        "The hosted job must invoke the shared driver in hosted mode.",
    )
    setup_steps = job["steps"][: job["steps"].index(step)]
    require(
        any(setup.get("uses", "").startswith("Swatinem/rust-cache@") for setup in setup_steps),
        "Restore the Rust cache before rehearsal.",
    )
    require(
        step["env"].get("CARGO_TARGET_DIR") == "${{ github.workspace }}/target",
        "Build in the cached target directory from each worktree.",
    )
    tools = {setup["with"]["tool"] for setup in setup_steps if setup.get("uses") == "./.github/actions/setup-tool"}
    require(
        {"taplo", "cargo-binstall"} <= tools,
        "Use the existing tool action to avoid building Taplo and its installer from source.",
    )
    require(
        any(
            setup.get("uses", "").startswith("dtolnay/rust-toolchain@")
            and setup.get("with") == {"toolchain": "nightly", "components": "rustfmt"}
            for setup in setup_steps
        ),
        "The hosted job must always install nightly with rustfmt before the rehearsal.",
    )
    require(step["env"]["PR_BASE"] == "${{ github.base_ref }}", "Use the target of the PR for routing.")
    require(
        step["env"]["PR_HEAD"] == "${{ github.event.pull_request.head.sha }}",
        "The hosted job must pass the immutable PR head revision.",
    )


if __name__ == "__main__":
    if sys.argv[1:] == ["--lock-only"]:
        with TemporaryDirectory() as directory:
            test_native_lock(Path(directory) / "rehearsal.lock")
        sys.exit(0)
    test_routes()
    with TemporaryDirectory() as directory:
        test_rehearsal(Path(directory))
    with TemporaryDirectory() as directory:
        test_missing_justfile(Path(directory))
    test_workflow()
