"""Running git and reading its output, also in a test repository."""

import functools
import os
import re
import subprocess
import sys
from pathlib import Path

from lib.cmd import UTF8, succeeds

# Variables that a git hook sets, such as GIT_DIR or GIT_INDEX_FILE, which would point git at another repository, and
# CLIFF_TIP, GITHUB_REPO, GITHUB_TOKEN or GIT_CLIFF__*, which change what git-cliff renders.
CALLER = re.compile(r"GIT_|GITHUB_|CLIFF_")


@functools.cache
def env() -> dict[str, str]:
    """Return the environment of the git commands.

    It is without the variables that locate a repository, such as those git sets for hooks, which would take precedence
    over the worktree or git directory a command names. The settings given to git, as by `git -c` or an alias, stay.
    """
    local = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"],
        check=True,
        capture_output=True,
        **UTF8,
    )
    settings = {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"}
    return {k: v for k, v in os.environ.items() if k not in local.stdout.split() or k in settings}


class GitError(Exception):
    """A git command failed."""


def checked_git(
    *args: str, statuses: tuple[int, ...] = (0,), text: str | None = None, extra: dict[str, str] | None = None
) -> str:
    """Return the output of git, read as bytes to keep the carriage returns in it, or raise `GitError` if it fails.

    Git reads the text, if any, and has the extra variables in its environment.
    """
    data = None if text is None else text.encode(**UTF8)
    variables = os.environ | extra if extra else None
    proc = subprocess.run(["git", *args], check=False, input=data, stdout=subprocess.PIPE, env=variables)
    if proc.returncode not in statuses:
        msg = f"`git {' '.join(args)}` failed"
        raise GitError(msg)
    return proc.stdout.decode(**UTF8)


def is_ancestor(commit: str, head: str) -> bool:
    """Tell whether a head has a commit in its history."""
    return succeeds("git", "merge-base", "--is-ancestor", commit, head)


def content(rev: str, path: str) -> str:
    """Return a file of a revision, which is empty if the revision has no such file."""
    entry = checked_git("ls-tree", "-z", rev, "--", f":(top,literal){path}")
    return checked_git("cat-file", "blob", entry.split("\t", 1)[0].split()[2]) if entry else ""


def fields(text: str) -> list[str]:
    """Return the fields of the output of `git log -z`, each of which ends with a NUL."""
    return text.split("\0")[:-1]


def own_files(root: Path, *pathspec: str) -> list[Path]:
    """Return the files of the repository that match the pathspecs, relative to its root, in order.

    The new files that are not ignored are included, and the files deleted from the worktree are left out. So are the
    vendored files of `.specify/`, which are kept the same as upstream, so that the linters do not check them, but not
    those of `.specify/memory/`, which the repository maintains. Git runs without the variables that a hook sets, which
    could point it at the index of another repository.
    """
    args = ("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *pathspec)
    proc = subprocess.run(["git", "-C", str(root), *args], check=False, stdout=subprocess.PIPE, env=env())
    if proc.returncode != 0:
        sys.exit(proc.returncode)
    # Text-mode capture translates carriage returns, which can be part of Git paths.
    names = (
        name
        for name in fields(proc.stdout.decode(**UTF8))
        if not name.startswith(".specify/") or name.startswith(".specify/memory/")
    )
    return sorted(Path(name) for name in names if (root / name).is_file())


def changed_files(old: str, new: str) -> dict[str, str]:
    """Return the files that differ between two trees, with the raw line of git for each.

    Without rename detection, both ends of a rename are among them.
    """
    changes = fields(checked_git("diff-tree", "-r", "-z", "--raw", "--no-renames", old, new))
    return dict(zip(changes[1::2], changes[::2], strict=True))


def isolated_env() -> dict[str, str]:
    """Return the environment of git in a test repository.

    It is that of the caller without the matching variables, with no global or system config, and a fixed author and
    committer.
    """
    caller = {name: value for name, value in os.environ.items() if not CALLER.match(name)}
    return caller | {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }


def run_git(path: Path, *args: str, test_env: dict[str, str] | None = None) -> str:
    """Run git in a test repository, returning stdout or exiting with the command and its errors.

    Use the isolated environment unless the caller supplies its own test environment.
    """
    proc = subprocess.run(
        ["git", *args],
        cwd=path,
        env=isolated_env() if test_env is None else test_env,
        check=False,
        capture_output=True,
    )
    if proc.returncode != 0:
        sys.exit(f"git {' '.join(args)} failed: {proc.stderr.decode(**UTF8).strip()}")
    # Text-mode capture translates carriage returns, which can be part of Git paths.
    return proc.stdout.decode(**UTF8)
