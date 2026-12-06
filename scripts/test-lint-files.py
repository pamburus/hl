#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Checks which files of the repository the linters check.

It builds two repositories in a temporary directory: one that ignores a file it has in its worktree, and another that
tracks a file of the same name. It lists the files of the first, as the linters do, with `GIT_INDEX_FILE` set to the
index of the second, as a git hook can have it, and checks that the ignored file is left out. Then it lists the files of
a repository with vendored spec-kit files, and checks that only the ones the repository maintains are in the list.
"""

import json
import os
import sys
import tempfile
from fnmatch import fnmatchcase
from pathlib import Path

from lib.git import env, isolated_env, own_files, run_git

EXPECTED = [Path(".gitignore"), Path("own.txt")]
# Files of spec-kit: a vendored script and template, and the constitution, which the repository maintains.
ROOT = Path(__file__).absolute().parent.parent
SPECKIT = (".specify/scripts/bash/common.sh", ".specify/templates/plan.md", ".specify/memory/constitution.md")
VENDORED = [Path(".specify/memory/constitution.md")]


def repo(path: Path, files: dict[str, str], *tracked: str) -> None:
    """Make a repository with files in its worktree, of which some are tracked."""
    path.mkdir()
    run_git(path, "init", "-q")
    for name, text in files.items():
        (path / name).write_text(text, encoding="utf-8")
    run_git(path, "add", "--", *tracked)


def vendored() -> list[Path]:
    """List the files of a repository with the vendored files of spec-kit and the ones it maintains among them."""
    with tempfile.TemporaryDirectory() as work:
        root = Path(work) / "repo"
        root.mkdir()
        run_git(root, "init", "-q")
        for name in SPECKIT:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("", encoding="utf-8")
        return own_files(root)


def markdownlint_globs() -> list[str]:
    """Return the globs of the files that markdownlint-cli2 lints, from its configuration, whose comments are lines."""
    config = (ROOT / ".markdownlint-cli2.jsonc").read_text(encoding="utf-8")
    globs: list[str] = json.loads(
        "\n".join(line for line in config.splitlines() if not line.lstrip().startswith("//"))
    )["globs"]
    return globs


def matches(name: str, glob: str) -> bool:
    """Return whether a path matches a glob of markdownlint-cli2, in which `*` does not match `/`."""
    parts, pattern = name.split("/"), glob.split("/")
    return len(parts) == len(pattern) and all(fnmatchcase(part, p) for part, p in zip(parts, pattern, strict=True))


def main() -> int:
    """List the files of a repository with the index of another one, and report whether the list is wrong."""
    files = vendored()
    if files != VENDORED:
        checked = [str(f) for f in files]
        print(f"❌ of the spec-kit files, the linters check {checked}, not {VENDORED[0]}", file=sys.stderr)
        return 1
    globs = markdownlint_globs()
    linted = [Path(n) for n in SPECKIT if n.endswith(".md") and any(matches(n, g) for g in globs)]
    if linted != VENDORED:
        print(
            f"❌ of the spec-kit files, markdownlint checks {[str(f) for f in linted]}, not {VENDORED[0]}",
            file=sys.stderr,
        )
        return 1
    print("✅ the linters and markdownlint check the vendored files that the repository maintains only")
    with tempfile.TemporaryDirectory() as work:
        tmp = Path(work)
        own = tmp / "own"
        repo(own, {".gitignore": "ignored.txt\n", "own.txt": "", "ignored.txt": ""}, ".gitignore", "own.txt")
        other = tmp / "other"
        repo(other, {"ignored.txt": ""}, "ignored.txt")
        hook = isolated_env() | {"GIT_INDEX_FILE": str(other / ".git" / "index")}
        os.environ.clear()
        os.environ.update(hook)
        # The environment of git is cached, and the earlier checks have already read it without the hook's variables.
        env.cache_clear()
        files = own_files(own)
    if files != EXPECTED:
        print(f"❌ the linters check {[str(f) for f in files]}, not {[str(f) for f in EXPECTED]}", file=sys.stderr)
        return 1
    print("✅ the linters check the files of the repository only")
    return 0


if __name__ == "__main__":
    sys.exit(main())
