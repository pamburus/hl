#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["actionlint-py==1.7.12.25", "shellcheck-py==0.11.0.1"]
# ///
"""Lints the GitHub Actions workflows with actionlint and the shell scripts of the repository with shellcheck.

actionlint also checks the shell code of the `run` steps of the workflows with the same shellcheck. The vendored
scripts of `.specify/` are left out, as they are kept the same as upstream.
"""

import re
import sys
from pathlib import Path

from lib.cmd import installed, passes
from lib.git import own_files

ROOT = Path(__file__).absolute().parent.parent
# The first line of a script that a shell checked by shellcheck runs, directly or through `env` with its options.
SHEBANG = re.compile(r"#!\s*(\S*/env\s+(-\S*\s+)*|\S*/)(sh|bash|dash|ksh)(\s|$)")


def is_script(path: Path) -> bool:
    """Return whether a file is a `.sh` file or starts with the shebang of a shell that shellcheck checks."""
    if path.suffix == ".sh":
        return True
    with path.open("rb") as file:
        return SHEBANG.match(file.readline(256).decode("utf-8", errors="replace")) is not None


def scripts() -> list[Path]:
    """Return the shell scripts of the repository, including the new ones, relative to the root."""
    return [path for path in own_files(ROOT) if is_script(ROOT / path)]


def main() -> None:
    """Run both linters, and fail if either reports a problem."""
    shellcheck = installed("shellcheck")
    # Without pyflakes, which is not pinned here, so that the result does not depend on whether it is on PATH.
    ok = passes(installed("actionlint"), f"-shellcheck={shellcheck}", "-pyflakes=", cwd=ROOT)
    if files := scripts():
        ok = passes(shellcheck, *files, cwd=ROOT) and ok
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
