#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Checks the spelling of the code, the docs and the configuration of the repository with typos.

The words that are spelled so on purpose are listed in `.typos.toml`.
"""

import sys
from pathlib import Path

from lib.cmd import passes
from lib.git import own_files
from lib.versions import tool_version

ROOT = Path(__file__).absolute().parent.parent


def main() -> None:
    """Run typos, at the version that CI sets up, on the files of the repository, and fail if it finds a misspelling.

    It gives typos the files of the repository on stdin, as there are too many for a command line on Windows, so that
    the ignore files of the developer, which typos follows when it finds the files itself, cannot leave out a tracked
    file. A new file that one of them matches is left out, as it is from a clean checkout in CI.
    `--force-exclude` applies the excludes of `.typos.toml` to them, so that it checks the same files as CI, which runs
    it with its action in a clean checkout. `--sort` keeps the order of the reports.
    """
    files = "".join(f"{path}\n" for path in own_files(ROOT))
    typos = ("uv", "tool", "run", f"typos=={tool_version('typos')}")
    ok = passes(*typos, "--force-exclude", "--sort", "--file-list", "-", cwd=ROOT, stdin=files)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
