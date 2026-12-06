#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Checks that the actions that bundle a tool bundle the version of it in `.github/tool-versions.json`.

Such an action takes no version input: its own version decides the version of the tool. An entry of the versions file
names it in `bundled-by`, and this script reads the version that each pinned commit of the action in the workflows
bundles, so that an update of the action fails CI until the versions file has the version it bundles. That keeps the
recipes, which run the tool at the version in the file, at the version that CI runs.
"""

import json
import re
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path

from lib.versions import tool_versions

ROOT = Path(__file__).absolute().parent.parent
TIMEOUT = 30


def package_dependency(name: str) -> Callable[[str], str | None]:
    """Return a reader of the version of a dependency in a `package.json`."""

    def read(text: str) -> str | None:
        version: str | None = json.loads(text).get("dependencies", {}).get(name)
        return version

    return read


def shell_variable(name: str) -> Callable[[str], str | None]:
    """Return a reader of the value that a shell script assigns to a variable."""

    def read(text: str) -> str | None:
        found = re.search(rf"^\s*{name}=(\S+)$", text, re.MULTILINE)
        return None if found is None else found[1]

    return read


# Where each action that bundles a tool keeps the version of it, as a file of the action and a reader of that file.
BUNDLED: dict[str, tuple[str, Callable[[str], str | None]]] = {
    "DavidAnson/markdownlint-cli2-action": ("package.json", package_dependency("markdownlint-cli2")),
    "crate-ci/typos": ("action/entrypoint.sh", shell_variable("VERSION")),
}


def pinned_commits(action: str) -> set[str]:
    """Return the commits of an action that the workflows and the local actions use."""
    files = [*(ROOT / ".github" / "workflows").glob("*.yml"), *(ROOT / ".github" / "actions").glob("*/action.yml")]
    pattern = re.compile(rf"^\s*(?:-\s+)?uses:\s+{re.escape(action)}@([0-9a-f]{{40}})\b", re.MULTILINE)
    return {sha for path in files for sha in pattern.findall(path.read_text(encoding="utf-8"))}


def fetch(action: str, sha: str, path: str) -> str:
    """Return a file of an action at a commit."""
    url = f"https://raw.githubusercontent.com/{action}/{sha}/{path}"
    with urllib.request.urlopen(url, timeout=TIMEOUT) as response:
        text: str = response.read().decode("utf-8")
        return text


def check(tool: str, version: str, action: str) -> bool:
    """Check that every pinned commit of an action bundles the version of a tool, and report the result."""
    if action not in BUNDLED:
        print(f"❌ {tool}: {action} is not known to bundle it; add where it keeps the version to this script")
        return False
    commits = pinned_commits(action)
    if not commits:
        print(f"❌ {tool}: no workflow uses {action} pinned to a commit")
        return False
    path, read = BUNDLED[action]
    ok = True
    for sha in sorted(commits):
        bundled = read(fetch(action, sha, path))
        if bundled != version:
            print(f"❌ {tool}: {action}@{sha} bundles {bundled}, while .github/tool-versions.json has {version}")
            ok = False
    if ok:
        print(f"✅ {tool}: {action} bundles {version}")
    return ok


def main() -> None:
    """Check every tool of the versions file that an action bundles."""
    ok = True
    for tool, entry in sorted(tool_versions().items()):
        if action := entry.get("bundled-by"):
            ok = check(tool, entry["version"], action) and ok
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
