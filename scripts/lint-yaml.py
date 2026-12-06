#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["yamllint==1.38.0"]
# ///
"""Lints the YAML files of the repository with yamllint, as configured in `.yamllint`.

The vendored files of `.specify/` are left out, as they are kept the same as upstream.
"""

import sys
from pathlib import Path

from lib.cmd import installed, passes
from lib.git import own_files

ROOT = Path(__file__).absolute().parent.parent


def main() -> None:
    """Run yamllint on the YAML files and its own config, and fail if it reports a problem."""
    files = own_files(ROOT, "*.yml", "*.yaml", ".yamllint")
    sys.exit(0 if passes(installed("yamllint"), "--no-warnings", *files, cwd=ROOT) else 1)


if __name__ == "__main__":
    main()
