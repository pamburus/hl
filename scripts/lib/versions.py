"""The versions of the development tools in `.github/tool-versions.json`, which CI and the scripts use alike."""

import json
from pathlib import Path

FILE = Path(__file__).absolute().parent.parent.parent / ".github" / "tool-versions.json"


def tool_versions() -> dict[str, dict[str, str]]:
    """Return the entries of the tools, each with its version and where to find newer ones."""
    versions: dict[str, dict[str, str]] = json.loads(FILE.read_text(encoding="utf-8"))
    return versions


def tool_version(tool: str) -> str:
    """Return the version of a tool."""
    return tool_versions()[tool]["version"]
