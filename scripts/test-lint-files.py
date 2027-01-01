#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Checks which files of the repository the linters check.

It builds two repositories in a temporary directory: one that ignores a file it has in its worktree, and another that
tracks a file of the same name. It lists the files of the first, as the linters do, with `GIT_INDEX_FILE` set to the
index of the second, as a git hook can have it, and checks that the ignored file is left out. Then it lists the files of
a repository with vendored spec-kit files, and checks that only the ones the repository maintains are in the list. It
also checks in which form the Python linter accepts the dependencies of a script.
"""

import os
import runpy
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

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


def markdownlint() -> bool:
    """Run the pinned Markdown linter on a worktree with tracked and untracked Markdown."""
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        config = ".markdownlint-cli2.mjs"
        shutil.copyfile(ROOT / config, root / config)
        linted = (".specify/memory/constitution.md", "docs/nested/with spaces.md")
        excluded = (
            ".specify/templates/plan.md",
            ".agents/skills/speckit-plan/SKILL.md",
            ".claude/skills/speckit-plan/SKILL.md",
            ".github/agents/speckit.plan.agent.md",
            ".github/prompts/speckit.plan.prompt.md",
        )
        untracked = "docs/draft.md"
        deleted = "docs/deleted.md"
        for name in (*linted, *excluded, untracked, deleted):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Example\n\n```\ntext\n```\n", encoding="utf-8")
        run_git(root, "init", "-q")
        run_git(root, "add", "-f", "--", *linted, *excluded, deleted)
        (root / deleted).unlink()
        result = subprocess.run(
            [sys.executable, str(ROOT / "contrib/bin/setup.py"), "run", "markdownlint-cli2"],
            cwd=root,
            env=env(),
            capture_output=True,
            text=True,
            check=False,
        )
        errors = [line.split(":3 error MD040", 1)[0] for line in result.stderr.splitlines() if " error MD" in line]
        if result.returncode != 1 or sorted(errors) != sorted(linted):
            print(result.stdout, result.stderr, sep="", file=sys.stderr)
            return False
        return True


def dependencies() -> bool:
    """Accept the dependencies of a script only in the form that the setup steps of CI read."""
    read = runpy.run_path(str(ROOT / "scripts/lint-python.py"))["dependencies"]
    header = '#!/usr/bin/env -S uv run --script\n# /// script\n# requires-python = ">=3.12"\n'
    with tempfile.TemporaryDirectory() as work:
        script = Path(work) / "script.py"
        for block, expected in (
            ("# dependencies = []", ()),
            ('# dependencies = ["b[x]==2", "a==1"]', ("a==1", "b[x]==2")),
            ('# dependencies = [\n#   "a==1",\n# ]', None),
            ('# dependencies = ["b[x]==2",\n#   "a==1"]', None),
            ('# dependencies=["a==1"]', None),
        ):
            # The comment after the block is no list.
            script.write_text(f"{header}{block}\n# ///\n# dependencies = []\n", encoding="utf-8")
            if (found := read(script)) != expected:
                print(f"❌ the Python linter reads {block!r} as {found}, not as {expected}", file=sys.stderr)
                return False
    return True


def main() -> int:
    """List the files of a repository with the index of another one, and report whether the list is wrong."""
    files = vendored()
    if files != VENDORED:
        checked = [str(f) for f in files]
        print(f"❌ of the spec-kit files, the linters check {checked}, not {VENDORED[0]}", file=sys.stderr)
        return 1
    if not markdownlint() or not dependencies():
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
        check_assets = runpy.run_path(str(ROOT / "scripts/readme-help.py"))["check_assets"]
        with patch.dict(check_assets.__globals__, {"ROOT": own}):
            if not check_assets({Path("own.txt"): b""}):
                print("❌ the README help check must ignore the foreign Git index", file=sys.stderr)
                return 1
    if files != EXPECTED:
        print(f"❌ the linters check {[str(f) for f in files]}, not {[str(f) for f in EXPECTED]}", file=sys.stderr)
        return 1
    print("✅ the linters check the files of the repository only")
    return 0


if __name__ == "__main__":
    sys.exit(main())
