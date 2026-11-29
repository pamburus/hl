#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["typos==1.52.2"]
# ///
"""Checks the spelling of the code, the docs and the configuration of the repository with typos.

The words that are spelled so on purpose are listed in `.typos.toml`.
"""

import sys
from pathlib import Path

from lib.cmd import installed, passes
from lib.git import own_files

ROOT = Path(__file__).absolute().parent.parent


def main() -> None:
    """Run typos on the files of the repository, and fail if it finds a misspelling.

    The files are given to typos on stdin, as there are too many for a command line on Windows, so that it checks the
    same files as the other linters, including the hidden ones, which it skips when it looks for them itself.
    `--force-exclude` keeps the exclusions of `.typos.toml` for them, and `--sort` keeps the order of the reports.
    """
    files = "".join(f"{path}\n" for path in own_files(ROOT))
    ok = passes(installed("typos"), "--force-exclude", "--sort", "--file-list", "-", cwd=ROOT, stdin=files)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
