#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["tomli-w==1.2.0"]
# ///
"""Check the repository's TOML files with Taplo."""

import os
import sys
import tempfile
import tomllib
from pathlib import Path

import tomli_w
from lib.cmd import passes_file_batches
from lib.git import own_files

ROOT = Path(__file__).absolute().parent.parent
# Taplo interprets each argument as a glob, including the checkout path.
GLOB_ESCAPE = str.maketrans({char: f"[{char}]" for char in "*?[]"})
# Taplo matches the configuration with globset, which also recognizes alternation and backslash escapes.
CONFIG_GLOB_ESCAPE = GLOB_ESCAPE | str.maketrans({char: f"[{char}]" for char in "{}"} | {"\\": r"\\"})


def check(files: list[str]) -> bool:
    """Run Taplo with its own configuration rules, escaping the checkout prefix where necessary."""
    prefix = ROOT.as_posix()
    escaped = prefix.translate(CONFIG_GLOB_ESCAPE)
    default = ".taplo.toml" if (ROOT / ".taplo.toml").is_file() else "taplo.toml"
    config_path = ROOT / os.environ.get("TAPLO_CONFIG", default)
    if prefix == escaped or not config_path.is_file():
        return passes_file_batches("taplo", "check", "--", files=files, cwd=ROOT)

    # Taplo prefixes relative configuration globs with the raw working directory. Give it absolute globs
    # in a temporary copy of the configuration so the exclusions and schema rules still match.
    with config_path.open("rb") as source:
        config = tomllib.load(source)
    for rule in [config, *config.get("rule", [])]:
        for key in ("include", "exclude"):
            if key in rule:
                rule[key] = [
                    pattern if Path(pattern).is_absolute() else f"{escaped}/{pattern}" for pattern in rule[key]
                ]
    with tempfile.TemporaryDirectory() as tmp:
        prepared = Path(tmp) / ".taplo.toml"
        with prepared.open("wb") as target:
            tomli_w.dump(config, target)
        return passes_file_batches("taplo", "check", "--config", prepared, "--", files=files, cwd=ROOT)


def main() -> None:
    """Check tracked and non-ignored TOML files, keeping Taplo's configured exclusions."""
    files = [(ROOT / path).as_posix().translate(GLOB_ESCAPE) for path in own_files(ROOT, "*.toml")]
    if files and not check(files):
        sys.exit(1)


if __name__ == "__main__":
    main()
