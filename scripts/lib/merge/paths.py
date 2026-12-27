"""The files whose dependency versions a forward merge can resolve."""

import re
from pathlib import Path

MANIFEST = "Cargo.toml"
LOCK = "Cargo.lock"
TOOL_VERSIONS = ".github/tool-versions.json"
WORKFLOW = re.compile(r"\.github/workflows/[^/]+\.ya?ml")
COMPOSITE = re.compile(r"\.github/actions/(?:[^/]+/)+action\.ya?ml")
UV_SCRIPT = re.compile(r"(?:build|contrib|scripts)/.+\.py")


def dependency_file(path: str) -> bool:
    """Identify files with dependency formats handled by the forward merge."""
    return (
        path == TOOL_VERSIONS
        or Path(path).name == MANIFEST
        or any(kind.fullmatch(path) for kind in (WORKFLOW, COMPOSITE, UV_SCRIPT))
    )
