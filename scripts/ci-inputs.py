#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Identify which CI checks can skip work on a pull request."""

import os
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

from lib.shell import has_shell_shebang

# Here '*' can match across directories. Paths are relative to the checkout root.
SHARED_TOOLS = (
    ".github/actions/*",
    ".github/tool-versions.json",
    ".gitattributes",
    "*/.gitattributes",
    "scripts/ci-inputs.py",
    "scripts/lib/shell.py",
)
SHARED = (*SHARED_TOOLS, ".github/workflows/*")
CARGO = ("*.rs", "*/Cargo.toml", "Cargo.toml", "*/Cargo.lock", "Cargo.lock", ".cargo/*", "rust-toolchain*")
RUST = (*CARGO, "src/*", "crates/*", "tests/*", "etc/*", "schema/*", ".build/capnp/*", "sample/*")
RUST_SCAN = (*CARGO, "schema/*", ".build/capnp/*", ".github/codeql/*")
PYTHON = ("*.py", "*.pyi", "pyproject.toml", "*requirements*.txt", "uv.lock")
PYTHON_LINT = (*PYTHON, "ruff.toml", ".ruff.toml", "mypy.ini")
LINT_HELPERS = ("scripts/lib/cmd.py", "scripts/lib/git.py")
YAML = ("*.yaml", "*.yml", ".yamllint", "scripts/lint-yaml.py", *LINT_HELPERS)
SHELL = (
    "*.sh",
    ".shellcheckrc",
    "*/.shellcheckrc",
    "shellcheckrc",
    "*/shellcheckrc",
    ".github/actionlint.yaml",
    "scripts/lint-shell.py",
    *LINT_HELPERS,
)
AUDIT = ("Cargo.lock", "scripts/check-new-vulnerabilities.py", "scripts/lib/cargo.py", "scripts/lib/cmd.py")
CHECK_TESTS = {
    "audit-test": (
        "scripts/*audit-fix.py",
        "scripts/*check-lockfile-update.py",
        "scripts/*check-new-vulnerabilities.py",
        "scripts/lib/*",
        "scripts/fixtures/*",
    ),
    "bench-test": (
        "scripts/*bench-compare.py",
        "scripts/lib/paired.py",
        "scripts/lib/cmd.py",
        "scripts/lib/git.py",
        "scripts/lib/jsonl.py",
        "scripts/lib/worktree.py",
    ),
    "environment-test": ("build/ci/*automation-environment.*",),
    "inputs-test": (
        "scripts/*ci-inputs.py",
        "scripts/bench-compare.py",
        "scripts/perf-gate.py",
        "scripts/lib/cmd.py",
        "scripts/lib/git.py",
        "scripts/lib/jsonl.py",
        "scripts/lib/paired.py",
        "scripts/lib/worktree.py",
    ),
    "issues-test": (
        "scripts/*check-pr-issues.py",
        "scripts/lib/*",
        "scripts/fixtures/*",
        "build/ci/forward-merge-pairs.json",
    ),
    "labels-test": (
        "scripts/*label-resolved-issues.py",
        "scripts/*sync-issue-statuses.py",
        "scripts/lib/*",
        "scripts/fixtures/*",
    ),
    "lint-files-test": (
        "scripts/test-lint-files.py",
        "scripts/lint-python.py",
        "scripts/lib/versions.py",
        "scripts/readme-help.py",
        "scripts/lib/cmd.py",
        "scripts/lib/git.py",
        ".markdownlint*",
        ".gitignore",
        "contrib/bin/setup.py",
    ),
    "lock-refresh-test": (
        "scripts/*cargo-lock-refresh.py",
        ".github/cargo-lock-refresh.toml",
        "scripts/lib/cargo.py",
        "scripts/lib/cmd.py",
    ),
    "queue-test": (
        "scripts/*merge-queue*.py",
        "scripts/lib/*",
        "build/ci/forward-merge-pairs.json",
        ".coderabbit.yaml",
    ),
    "release-assets-test": (
        ".github/workflows/build.yml",
        ".github/workflows/release.yml",
        "build/ci/check-release-promotion.sh",
        ".github/actions/prepare-release/action.yml",
        "scripts/*release-assets.py",
        "scripts/record-released-schemas.py",
        "scripts/set-readme-badges.py",
        "scripts/set-release-version.py",
        "Cargo.toml",
        "Cargo.lock",
        "nix/binary-hashes.nix",
        "nix/binary-assets.json",
        "README.md",
        *LINT_HELPERS,
    ),
    "release-notes-test": ("scripts/test-release-notes*", "scripts/cliff-*.py", "scripts/lib/*", "cliff.toml"),
    "retarget-test": (
        "build/ci/*retarget-prs.sh",
        "build/ci/check-master-paths.sh",
        "build/ci/check-release-promotion.sh",
        "build/ci/merge-master-automation.sh",
        "build/ci/verified-forward-merge.sh",
        "build/ci/forward-merge-pairs.json",
        "build/ci/workflow-owners.json",
        "scripts/forward-merge.py",
        "scripts/lib/cmd.py",
        "scripts/lib/git.py",
        "scripts/lib/merge/*",
    ),
    "setup-test": (
        "scripts/test-setup-run.py",
        "scripts/lib/*",
        "contrib/bin/setup.py",
        "contrib/bin/screenshot.py",
        "scripts/install-*.py",
        "scripts/mmd2svg.py",
        "scripts/nix-run.py",
        "justfile",
        # No recipe of the justfile runs when just cannot read a module. This test runs one.
        "build/ci/tooling.just",
        "Makefile",
    ),
    "updates-test": (
        "scripts/*commit-to-update.py",
        "scripts/*rust-version.py",
        "scripts/lib/cargo.py",
        "scripts/lib/cmd.py",
    ),
    "versions-test": ("scripts/check-tool-versions.py", "scripts/lib/versions.py"),
}
INPUTS = {
    "audit": AUDIT,
    "actions": (".github/workflows/*", ".github/actions/*", ".github/codeql/*"),
    "coverage": (*RUST, "benches/bench/*", "codecov.yml", "build/ci/*coverage.*", "contrib/bin/setup.py", "justfile"),
    "forward": (
        ".github/renovate.json",
        "scripts/forward-merge.py",
        "scripts/check-file-owners.py",
        "scripts/check-forward-merge.py",
        "scripts/check-merge-result.py",
        "scripts/test-forward-merge*",
        "scripts/publish-forward-merge-conflict.py",
        "scripts/lib/*",
        "scripts/fixtures/forward-merge-*",
        "build/ci/*",
        "justfile",
        "rust-toolchain*",
    ),
    "go": (
        "*.go",
        "*/go.mod",
        "*/go.sum",
        "*/go.work",
        "*/go.work.sum",
        "go.mod",
        "go.sum",
        "go.work",
        "go.work.sum",
        ".github/codeql/*",
    ),
    "markdown": ("*.md", ".markdownlint*"),
    "msrv": (*RUST, "benches/bench/*"),
    "nix": (*RUST, "benches/bench/*", "*.nix", "nix/binary-assets.json", "flake.lock"),
    "performance": (
        *RUST,
        ".build/*",
        "scripts/perf-gate.py",
        "scripts/lib/cmd.py",
        "scripts/lib/git.py",
        "scripts/lib/worktree.py",
    ),
    "python": PYTHON_LINT,
    "python-scan": (*PYTHON, ".github/codeql/*"),
    "readme-help": (
        *RUST,
        "README.md",
        "docs/assets/help*",
        "docs/assets/screenshot-*",
        "scripts/readme-help.py",
        "build/readme-help*.toml",
        "build/screenshot.toml",
        "build/termframe-fonts.toml",
        "justfile",
        "contrib/bin/setup.py",
        *LINT_HELPERS,
    ),
    # The rehearsal is by far the most expensive check, so it names its workflows and skips the changes of others.
    "release": (
        *RUST,
        *SHARED_TOOLS,
        "*.toml",
        "README.md",
        "scripts/cliff-merged-pr.py",
        "scripts/record-released-schemas.py",
        "scripts/set-readme-badges.py",
        ".github/workflows/build.yml",
        ".github/workflows/ci-extended.yml",
        ".github/workflows/ci-release-summary.yml",
        ".github/workflows/ci-release.yml",
    ),
    "rust": (
        *RUST,
        "benches/bench/*",
        "*.toml",
        "justfile",
        "contrib/bin/setup.py",
        "scripts/*check-toml.py",
        *LINT_HELPERS,
    ),
    "rust-scan": RUST_SCAN,
    "shell": SHELL,
    "spelling": ("*",),
    "stress": (*RUST, "scripts/stress-test.*", "scripts/lib/cmd.py", "scripts/lib/size.py"),
    **CHECK_TESTS,
    "uv": (*AUDIT, *PYTHON_LINT, *SHELL, *YAML, *(pattern for paths in CHECK_TESTS.values() for pattern in paths)),
    "yaml": YAML,
}


def git(*args: str) -> bytes:
    """Read Git output without translating newlines in file names."""
    return subprocess.run(["git", *args], check=True, stdout=subprocess.PIPE).stdout


def changed_paths(base: str, head: str) -> tuple[list[str], bool] | None:
    """Compare the tested merge tree with its first parent after checking the event's revisions."""
    parents = git("rev-list", "--parents", "-n", "1", "HEAD").decode("ascii").split()[1:]
    if parents != [base, head]:
        return None
    # Raw diff records include both file modes. Disabling rename detection gives both paths as separate records.
    raw = git("diff", "--no-renames", "--no-ext-diff", "--ignore-submodules=none", "--raw", "-z", base, "HEAD", "--")
    fields = raw.split(b"\0")[:-1]
    paths = [os.fsdecode(path) for path in fields[1::2]]
    symlinks_changed = any(b"120000" in entry[1:].split(b" ", 2)[:2] for entry in fields[::2])
    return paths, symlinks_changed


def matches(paths: list[str], patterns: tuple[str, ...]) -> bool:
    """Check whether any changed path matches an input pattern."""
    return any(fnmatchcase(path, pattern) for path in paths for pattern in patterns)


def shell_shebang_changed(base: str, paths: list[str]) -> bool:
    """Check candidates in both snapshots with the same predicate as the linter."""
    # Fixed-string search only locates blobs that might have a shebang. Python owns decoding and classification.
    grep = subprocess.run(
        [
            "git",
            "--literal-pathspecs",
            "grep",
            "-l",
            "-z",
            "-a",
            "-F",
            "--no-textconv",
            "-e",
            "#!",
            base,
            "HEAD",
            "--",
            *paths,
        ],
        check=False,
        stdout=subprocess.PIPE,
    )
    if grep.returncode != 0:
        return grep.returncode != 1

    for name in grep.stdout.split(b"\0")[:-1]:
        # Closing the pipe on exit leaves large blobs unread beyond the predicate's prefix.
        with subprocess.Popen(
            ["git", "cat-file", "blob", os.fsdecode(name)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as blob:
            if blob.stdout is None or has_shell_shebang(blob.stdout) is not False:
                return True
    return False


def lint_alias_groups() -> set[str]:
    """Find tracked symlinks that can make linters read files under a different name."""
    tree = git("ls-tree", "-r", "-z", "HEAD")
    groups = set()
    for entry in tree.split(b"\0"):
        if entry.startswith(b"120000 "):
            path = entry.partition(b"\t")[2]
            if path.endswith(b".sh"):
                groups.add("shell")
            if path.endswith((b".yaml", b".yml")) or path == b".yamllint":
                groups.add("yaml")
    return groups


def changed_groups(base: str, head: str) -> set[str] | None:
    """Identify groups affected by the verified pull request diff."""
    changes = changed_paths(base, head)
    if changes is None:
        return None
    paths, symlinks_changed = changes
    if matches(paths, SHARED):
        return {group for group in INPUTS if group != "release" or matches(paths, INPUTS[group])}
    affected = {group for group, patterns in INPUTS.items() if matches(paths, patterns)}
    # A tracked alias can hide the path the linter reads from the Git diff.
    if paths and not {"shell", "yaml"} <= affected:
        aliases = lint_alias_groups()
        if aliases:
            affected.update(aliases | {"uv"})
    # The shell linter also checks extensionless paths with a shell shebang.
    if paths and "shell" not in affected and (symlinks_changed or shell_shebang_changed(base, paths)):
        affected.update(("shell", "uv"))
    return affected


def main() -> None:
    """Report input changes for each group when the diff is available."""
    try:
        affected = changed_groups(os.environ["PR_BASE"], os.environ["PR_HEAD"])
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError):
        affected = None
    if affected is None:
        print("::warning::Could not determine pull request changes.")
        return
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        for group in INPUTS:
            changed = "true" if group in affected else "false"
            print(f"changed-{group}={changed}", file=output)


if __name__ == "__main__":
    main()
