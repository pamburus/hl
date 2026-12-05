#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Checks which files of the repository the linters check, when a git hook points git at another repository's index.

It builds two repositories in a temporary directory: one that ignores a file it has in its worktree, and another that
tracks a file of the same name. It lists the files of the first, as the linters do, with `GIT_INDEX_FILE` set to the
index of the second, as a git hook can have it, and checks that the ignored file is left out.
"""

import os
import sys
import tempfile
from pathlib import Path

from lib.cmd import passes
from lib.git import isolated_env, own_files

EXPECTED = [Path(".gitignore"), Path("own.txt")]


def git(path: Path, *args: str) -> None:
    """Run a git command in a repository, which writes its errors to stderr, or exit if it fails."""
    if not passes("git", *args, cwd=path, env=isolated_env()):
        sys.exit(f"git {' '.join(args)} failed")


def repo(path: Path, files: dict[str, str], *tracked: str) -> None:
    """Make a repository with files in its worktree, of which some are tracked."""
    path.mkdir()
    git(path, "init", "-q")
    for name, text in files.items():
        (path / name).write_text(text, encoding="utf-8")
    git(path, "add", "--", *tracked)


def main() -> int:
    """List the files of a repository with the index of another one, and report whether the list is wrong."""
    with tempfile.TemporaryDirectory() as work:
        tmp = Path(work)
        own = tmp / "own"
        repo(own, {".gitignore": "ignored.txt\n", "own.txt": "", "ignored.txt": ""}, ".gitignore", "own.txt")
        other = tmp / "other"
        repo(other, {"ignored.txt": ""}, "ignored.txt")
        hook = isolated_env() | {"GIT_INDEX_FILE": str(other / ".git" / "index")}
        os.environ.clear()
        os.environ.update(hook)
        files = own_files(own)
    if files != EXPECTED:
        print(f"❌ the linters check {[str(f) for f in files]}, not {[str(f) for f in EXPECTED]}", file=sys.stderr)
        return 1
    print("✅ the linters check the files of the repository only")
    return 0


if __name__ == "__main__":
    sys.exit(main())
