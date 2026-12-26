#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Record the schemas in the current directory as those of a release, for the build script to compare with."""

import argparse
import hashlib
from pathlib import Path

RECORD = Path("schema/released.toml")
SCHEMAS = Path("schema/json")
HEADER = """\
# The schemas of the latest release, which the build script compares with those in the checkout to keep the `#:schema`
# lines current. Only the preparation of a release changes this file, with scripts/record-released-schemas.py.
"""


def text_hash(path: Path) -> str:
    """Hash the lines of a text file as the build script does, so that the line endings make no difference."""
    text = path.read_bytes().replace(b"\r\n", b"\n")
    if text and not text.endswith(b"\n"):
        text += b"\n"
    return hashlib.sha256(text).hexdigest()


def main() -> None:
    """Write the record, after the references inside the schemas have the tag of the release."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="URL of the directory with the schemas at the tag of the release")
    url = parser.parse_args().url.rstrip("/") + "/"
    hashes = [f'"{path.name}" = "{text_hash(path)}"\n' for path in sorted(SCHEMAS.glob("*.json"))]
    RECORD.write_text(f'{HEADER}\nurl = "{url}"\n\n[sha256]\n{"".join(hashes)}', encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
