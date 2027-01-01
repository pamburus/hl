"""The package hl of the working tree."""

import json

from lib.cmd import output


def hl_version() -> str | None:
    """Return the version of hl in the working tree, or None if the workspace has no package of that name."""
    metadata = json.loads(output("cargo", "metadata", "--no-deps", "--format-version=1"))
    return next((str(package["version"]) for package in metadata["packages"] if package["name"] == "hl"), None)
