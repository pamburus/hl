"""Worktrees and builds of base revisions, for the scripts that compare a build of the working tree with one of a base.

Each base revision has one worktree, `.worktrees/base-<sha>` in the main worktree of the clone, or in the git common
directory where no worktree can find the main one, as in a bare clone. It is created on first use and never moved to
another commit. Every script and every worktree of the clone that compares with that commit shares it. Worktrees unused
for 14 days are removed.

The base worktrees take turns in one target directory, `target/base` in the same directory, so that dependencies are
built once, not once per base. It stays separate from the target directories of the heads, because cargo gives a
workspace crate the same identity wherever its source is: a head build would take the crates built for a base.

Creating, preparing, building and removing the worktrees runs under a lock in the git common directory, so that
worktrees of one clone do not race on them.
"""

import fcntl
import functools
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from lib.git import fields

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "base-"
EXPIRY = 14 * 24 * 60 * 60
LOCK = "hl-base-worktrees.lock"
# The time of the last use, in the administrative directory of the worktree, so that git removes it with the worktree.
# It also marks the worktrees made here, so that others with a similar name are left alone.
USED = "hl-base-last-used"
# The revision built last in a base target directory.
BUILT = "hl-base-revision"


@functools.cache
def env() -> dict[str, str]:
    """Return the environment of the git commands.

    It is without the variables that locate a repository, such as those git sets for hooks, which would take precedence
    over the worktree or git directory a command names.
    """
    local = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"],
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="surrogateescape",
    )
    return {k: v for k, v in os.environ.items() if k not in local.stdout.split()}


def run(*args: str, cwd: Path = ROOT, check: bool = False) -> subprocess.CompletedProcess[str]:
    """Run a git command in a directory, returning its output and errors."""
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=check,
        capture_output=True,
        encoding="utf-8",
        errors="surrogateescape",
        env=env(),
    )


def git(*args: str, cwd: Path = ROOT) -> str:
    """Return the output of a git command in a directory, raising if it fails."""
    return run(*args, cwd=cwd, check=True).stdout.strip()


def common_dir() -> Path:
    """Return the git common directory of the clone."""
    return Path(git("rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()


def home() -> Path:
    """Return the main worktree of the clone, or the git common directory if the worktrees cannot find it.

    The main worktree is not always the parent of the git common directory. A submodule names it in core.worktree. A
    bare clone has none, and with --separate-git-dir nothing in the git directory names it.
    """
    common = common_dir()

    def config(file: str, key: str, *opts: str) -> str:
        return run("config", f"--file={common / file}", *opts, key).stdout.strip()

    worktree = ""
    # With per-worktree configuration, the main worktree keeps core.worktree in a file of its own.
    if config("config", "extensions.worktreeConfig", "--type=bool") == "true":
        worktree = config("config.worktree", "core.worktree")
    worktree = worktree or config("config", "core.worktree")
    if worktree:
        return (common / worktree).resolve()
    if common.name == ".git":
        return common.parent
    return common


def head_target_dir() -> Path:
    """Return the target directory of the working tree, the one cargo builds it in."""
    return Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target")).resolve()


def target_dir() -> Path:
    """Return the target directory that the base worktrees share."""
    return home() / "target" / "base"


@contextmanager
def locked(path: Path) -> Iterator[None]:
    """Hold an exclusive lock on a file."""
    with path.open("w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def worktrees() -> list[Path]:
    """Return the worktrees of the clone."""
    out = git("worktree", "list", "--porcelain")
    return [Path(line.removeprefix("worktree ")).resolve() for line in out.splitlines() if line.startswith("worktree ")]


def used(path: Path) -> Path:
    """Return the file whose modification time is the last use of a worktree."""
    return Path(git("rev-parse", "--absolute-git-dir", cwd=path)) / USED


def remove(path: Path) -> None:
    """Remove a worktree, warning if it cannot be removed."""
    proc = run("worktree", "remove", "--force", str(path))
    if proc.returncode != 0:
        print(f"cannot remove {path}: {proc.stderr.strip()}", file=sys.stderr)


def expire(registered: list[Path], keep: Path) -> None:
    """Remove the base worktrees unused for longer than the expiry, except one to keep."""
    for path in registered:
        if path == keep or path.parent != keep.parent or not path.name.startswith(PREFIX):
            continue
        try:
            last = used(path).stat().st_mtime
        except FileNotFoundError:
            continue
        if time.time() - last > EXPIRY:
            print(f"removing {path}, unused for 14 days", flush=True)
            remove(path)


def checkout(sha: str) -> Path:
    """Return the worktree of the commit sha, with any local changes in it discarded."""
    common = common_dir()
    path = home() / ".worktrees" / f"{PREFIX}{sha[:12]}"
    with locked(common / LOCK):
        git("worktree", "prune")
        registered = worktrees()
        # Earlier versions of perf-gate kept one worktree for every base, inside the worktree they ran from.
        old = ROOT / ".worktrees" / "perf-gate-base"
        if old in registered:
            print(f"removing {old}, replaced by {path}", flush=True)
            remove(old)
        if path in registered:
            # Otherwise the checkout rewrites the files touched for a build, and cargo rebuilds them. Files that differ
            # from the index make it fail, the checkout restores them.
            run("update-index", "-q", "--refresh", cwd=path)
            git("checkout", "-q", "--force", "--detach", sha, cwd=path)
            git("clean", "-q", "-d", "--force", cwd=path)
        else:
            path.parent.mkdir(exist_ok=True)
            git("worktree", "add", "-q", "--detach", str(path), sha)
        used(path).touch()
        expire(registered, path)
    return path


def changed(git_dir: Path, last: str | None, sha: str) -> list[str]:
    """Return the files that differ between the revision built last and this one.

    Files that exist only in the last one need nothing, because cargo treats a missing source file as changed. Without a
    last revision, or with one this clone does not have, all files count as changed.
    """
    cmd = ["git", "-c", "safe.directory=*", f"--git-dir={git_dir}"]
    if last:
        diff = [*cmd, "diff", "--name-only", "--no-renames", "-z", last, sha]
        proc = subprocess.run(
            diff, check=False, capture_output=True, encoding="utf-8", errors="surrogateescape", env=env()
        )
        if proc.returncode == 0:
            return fields(proc.stdout)
    tree = [*cmd, "ls-tree", "-r", "--name-only", "-z", sha]
    return fields(
        subprocess.run(
            tree, check=True, capture_output=True, encoding="utf-8", errors="surrogateescape", env=env()
        ).stdout
    )


def build[T](  # noqa: PLR0913 # perf-gate passes the directories of its container in place of those of this clone.
    src: Path,
    sha: str,
    run: Callable[[Path, Path], T],
    *,
    target: Path | None = None,
    git_dir: Path | None = None,
    lock: Path | None = None,
) -> T:
    """Run run(src, target) for the worktree src of the commit sha, under the lock, and returns what it returns.

    Cargo checks the source files of a workspace crate by modification time only, relative to the package root. A base
    worktree whose files are older than the artifacts built from another one would silently reuse those artifacts, even
    where the content differs. So before a build of another revision, the files that differ from the revision built
    last are touched, and cargo rebuilds only the crates whose source changed and the crates that depend on them.

    The target directory, the git directory to compare the revisions in and the lock default to those of this clone.
    """
    target = target or target_dir()
    git_dir = git_dir or common_dir()
    with locked(lock or git_dir / LOCK):
        stamp = target / BUILT
        last = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else None
        if last != sha:
            if last or target.exists():
                for name in changed(git_dir, last, sha):
                    if (src / name).is_file():
                        os.utime(src / name)
            # Until the build completes, the target directory holds crates of both revisions.
            stamp.unlink(missing_ok=True)
        result = run(src, target)
        stamp.write_text(sha, encoding="utf-8")
        return result
