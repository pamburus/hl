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
from urllib.parse import urlsplit

import tomli_w
from lib.cmd import passes_file_batches
from lib.git import own_files

ROOT = Path(__file__).absolute().parent.parent
DEFAULT_THEMES = "etc/defaults/themes"
# Taplo interprets each argument as a glob, including the checkout path.
GLOB_ESCAPE = str.maketrans({char: f"[{char}]" for char in "*?[]"})
# Taplo matches the configuration with globset, which also recognizes alternation and backslash escapes.
CONFIG_GLOB_ESCAPE = GLOB_ESCAPE | str.maketrans({char: f"[{char}]" for char in "{}"} | {"\\": r"\\"})


def schema_glob_prefix(prefix: str) -> str:
    """Match Taplo 0.10's serialized file URL without its scheme."""
    # The URL parser discards ASCII tabs and newlines in every component.
    prefix = prefix.translate(str.maketrans("", "", "\t\r\n"))
    # Only the path treats backslashes as separators. Taplo matches the query and fragment too.
    path = prefix.split("#", 1)[0].split("?", 1)[0]
    suffix = prefix[len(path) :]
    parts = path[1:].replace("\\", "/").split("/")
    if suffix and parts[-1].lower().replace("%2e", ".") in {".", ".."}:
        # A dot segment at the end of the URL path leaves a trailing slash.
        parts.append("")
    segments: list[str] = []
    # Keep empty segments because file URLs preserve repeated separators.
    for segment in parts:
        dot_segment = segment.lower().replace("%2e", ".")
        if dot_segment == "..":
            if segments:
                segments.pop()
        elif dot_segment != ".":
            segments.append(segment)
    normalized = "/" + "/".join(segments) if segments else ""
    return (normalized + suffix).translate(CONFIG_GLOB_ESCAPE)


def check(files: list[str], themes: list[str]) -> bool:
    """Run Taplo with its own configuration rules, escaping the checkout prefix where necessary."""
    prefix = ROOT.as_posix()
    escaped = prefix.translate(CONFIG_GLOB_ESCAPE)
    default = ".taplo.toml" if (ROOT / ".taplo.toml").is_file() else "taplo.toml"
    config_path = ROOT / os.environ.get("TAPLO_CONFIG", default)
    if (prefix == escaped and not themes) or not config_path.is_file():
        return passes_file_batches("taplo", "check", "--", files=files, cwd=ROOT)

    # Taplo prefixes relative configuration globs with the raw working directory. Give it absolute globs
    # in a temporary copy of the configuration so the exclusions and schema rules still match.
    with config_path.open("rb") as source:
        config = tomllib.load(source)
    theme_rules = [
        rule
        for rule in config.get("rule", [])
        if themes
        and rule.get("include") == [f"{DEFAULT_THEMES}/*.toml"]
        and "schema" in rule
        and "keys" not in rule
        and not rule.get("exclude")
    ]
    # Taplo 0.10 parses raw paths as file URLs. Schema associations see backslashes
    # as slashes. Top-level file selection still needs the literal filesystem prefix.
    has_backslash = "\\" in prefix
    schema_prefix = schema_glob_prefix(prefix) if has_backslash else escaped
    for rule in [config, *config.get("rule", [])]:
        base = escaped
        schema = rule.get("schema") if rule is not config else None
        if schema and has_backslash:
            base = schema_prefix
            schema_path = schema.get("path")
            if schema_path and not urlsplit(schema_path).scheme:
                schema["url"] = (ROOT / schema.pop("path")).as_uri()
        for key in ("include", "exclude"):
            if key in rule:
                rule[key] = [pattern if Path(pattern).is_absolute() else f"{base}/{pattern}" for pattern in rule[key]]
    with tempfile.TemporaryDirectory() as tmp:
        prepared = Path(tmp) / ".taplo.toml"
        with prepared.open("wb") as target:
            tomli_w.dump(config, target)
        args = ("taplo", "check", "--config", prepared, "--")
        if not passes_file_batches(*args, files=files, cwd=ROOT):
            return False
        if not theme_rules:
            return True

        # Taplo 0.10 matches schema rules against URL paths with an extra slash before Windows drive letters.
        # Within this batch every file matches the theme rule, so let Taplo use its default match-all glob.
        for rule in theme_rules:
            del rule["include"]
        with prepared.open("wb") as target:
            tomli_w.dump(config, target)
        return passes_file_batches(*args, files=themes, cwd=ROOT)


def main() -> None:
    """Check tracked and non-ignored TOML files, keeping Taplo's configured exclusions."""
    paths = own_files(ROOT, "*.toml")
    files = [(ROOT / path).as_posix().translate(GLOB_ESCAPE) for path in paths]
    themes = []
    if os.name == "nt":
        # Taplo's globset is case-sensitive and allows '*' to match directory separators.
        themes = [
            file for path, file in zip(paths, files, strict=True) if path.as_posix().startswith(f"{DEFAULT_THEMES}/")
        ]
    if files and not check(files, themes):
        sys.exit(1)


if __name__ == "__main__":
    main()
