#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Set the version of hl in the manifest and the lock file in the current directory.

The release workflow starts the next version on develop with it, in the job that publishes the release, which runs no
tool from elsewhere. For any other change of the version, use `cargo set-version`.
"""

import argparse
import re
import sys
from pathlib import Path

VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?")
# The version that the crate inherits from the workspace, and its entry in the lock file, which has no source.
FIELDS = {
    "Cargo.toml": re.compile(r'(^\[workspace\.package\]\n(?:(?!\[).*\n)*?version = ")[^"\n]+(?=")', re.MULTILINE),
    "Cargo.lock": re.compile(r'(^\[\[package\]\]\nname = "hl"\nversion = ")[^"\n]+(?="\n(?!source = ))', re.MULTILINE),
}


def main() -> None:
    """Change both files, or fail without changing either."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("version", help="the new version")
    version = parser.parse_args().version
    if not VERSION.fullmatch(version):
        sys.exit(f"Not a version: {version}")
    texts = {}
    for name, field in FIELDS.items():
        texts[name], count = field.subn(lambda match: match[1] + version, Path(name).read_text(encoding="utf-8"))
        if count != 1:
            sys.exit(f"Expected one version of hl in {name}, found {count}")
    for name, text in texts.items():
        Path(name).write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
