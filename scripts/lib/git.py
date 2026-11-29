"""Running git and reading its output."""

from pathlib import Path

from lib.cmd import output


def fields(text: str) -> list[str]:
    """Return the fields of the output of `git log -z`, each of which ends with a NUL."""
    return text.split("\0")[:-1]


def own_files(root: Path, *pathspec: str) -> list[Path]:
    """Return the files of the repository that match the pathspecs, relative to its root, in order.

    The new files that are not ignored are included, and the files deleted from the worktree are left out. So are the
    vendored files of `.specify/`, which are kept the same as upstream, so that the linters do not check them.
    """
    args = ("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *pathspec, ":!:.specify/")
    out = output("git", "-C", str(root), *args)
    return sorted(Path(name) for name in fields(out) if (root / name).is_file())
