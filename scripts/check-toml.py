#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Check the repository's TOML files with Taplo, against the schemas in the checkout and without downloads."""

import os
import sys
import tempfile
import tomllib
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from lib.cmd import passes_file_batches, warn
from lib.git import own_files

ROOT = Path(__file__).absolute().parent.parent
# Taplo interprets each argument as a glob, including the checkout path.
GLOB_ESCAPE = str.maketrans({char: f"[{char}]" for char in "*?[]"})


def load(name: str) -> dict[str, Any]:
    """Read a configuration file at the root."""
    return tomllib.loads((ROOT / name).read_text(encoding="utf-8"))


def matches(path: Path, patterns: list[str]) -> bool:
    """Check whether a path relative to the root matches any of the patterns, in which `*` also matches `/`."""
    return any(fnmatchcase(path.as_posix(), pattern) for pattern in patterns)


def named_schema(path: Path) -> str:
    """Return the file name of the schema that the `#:schema` line of a file refers to, or an empty string."""
    lines = (ROOT / path).read_text(encoding="utf-8", errors="replace").splitlines()
    return next((line.rsplit("/", 1)[-1].strip() for line in lines if line.strip().startswith("#:schema ")), "")


def check(schema: Path, paths: list[Path]) -> bool:
    """Run Taplo on the files with a schema, which takes precedence over their `#:schema` lines."""
    files = [(ROOT / path).as_posix().translate(GLOB_ESCAPE) for path in paths]
    args = ("taplo", "check", "--no-auto-config", "--schema", schema.as_uri(), "--")
    return passes_file_batches(*args, files=files, cwd=ROOT)


def main() -> None:
    """Check tracked and non-ignored TOML files, except those that the configuration of Taplo excludes."""
    # Another configuration could exclude files from the check.
    os.environ.pop("TAPLO_CONFIG", None)
    excluded = load(".taplo.toml").get("exclude", [])
    paths = [path for path in own_files(ROOT, "*.toml") if not matches(path, excluded)]
    # The files that use the schemas of hl, which tombi checks too.
    schemas = {schema["path"]: schema["include"] for schema in load("tombi.toml")["schemas"]}
    ok = True
    for schema, patterns in schemas.items():
        # A file that has moved must not leave the check unnoticed.
        for pattern in patterns:
            if not any(matches(path, [pattern]) for path in paths):
                warn(f"No file to check with {schema} matches {pattern}")
                ok = False
        files = [path for path in paths if matches(path, patterns)]
        if files:
            ok &= check(ROOT / schema, files)

    # A file that names a schema of hl without being listed must not pass as one without a schema.
    others = [path for path in paths if not any(matches(path, patterns) for patterns in schemas.values())]
    for path in others:
        name = named_schema(path)
        if name and (ROOT / "schema/json" / name).is_file():
            warn(f"{path.as_posix()} uses {name}: add it to the files of that schema in tombi.toml")
            ok = False
    with tempfile.TemporaryDirectory() as tmp:
        # Taplo 0.10 downloads the schemas of `#:schema` lines even with `--no-schema`, so the files without a schema in
        # the checkout get one that accepts everything.
        anything = Path(tmp).resolve() / "anything.json"
        anything.write_text("{}", encoding="utf-8")
        if others:
            ok &= check(anything, others)
    if not ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
