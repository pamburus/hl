#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Verify CI input selection against real Git merge snapshots."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from lib.git import isolated_env, run_git

SCRIPT = Path(__file__).resolve().with_name("ci-inputs.py")


def check(repo: Path, base: str, head: str, expected: set[str]) -> None:
    """Run the workflow's detector and check its affected groups."""
    output = repo / "output"
    output.write_text("", encoding="utf-8")
    env = isolated_env() | {"GITHUB_OUTPUT": str(output), "PR_BASE": base, "PR_HEAD": head}
    subprocess.run([sys.executable, SCRIPT], cwd=repo, env=env, check=True)
    skipped = set(json.loads(output.read_text(encoding="utf-8").removeprefix("skipped=")))
    actual = GROUPS - skipped
    if actual != expected:
        message = f"Expected {sorted(expected)}, got {sorted(actual)}"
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
    "stress",
    "uv",
    "versions-test",
    "yaml",
}
RUST = {"coverage", "msrv", "nix", "performance", "rust", "rust-scan", "spelling", "stress"}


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


def main() -> None:
    """Exercise empty merges, independent groups, shared inputs and uncertain diffs."""
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        repo = root / "repo"
        repo.mkdir()
        run_git(repo, "init", "-q", "--initial-branch=base")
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
            ("scripts/perf-gate.py", {"performance", "python", "python-scan", "spelling", "uv"}),
            ("scripts/stress-test.py", {"python", "python-scan", "spelling", "stress", "uv"}),
            ("scripts/stress-test.toml", {"rust", "spelling", "stress"}),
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
        check(repo, base, base, GROUPS)
        check(repo, "", head, GROUPS)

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
        check(shallow, base, head, GROUPS)

        check_symlinks(repo, base)


if __name__ == "__main__":
    main()
