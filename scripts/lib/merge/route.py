"""Routing for rehearsals and the forward-merge publisher."""

import re
import tomllib
from collections.abc import Callable, Iterable

CONFLICT_EXIT = 3
RELEASE = re.compile(r"release/([0-9]+)\.([0-9]+)(?:\.[0-9]+|\.\*)?")
type Line = tuple[int, int]


def conflict_branches(prefix: str) -> re.Pattern[str]:
    """Match the conflict branches of a pair: its prefix, alone or with the run and the attempt that opened a draft."""
    return re.compile(rf"{re.escape(prefix)}(?:-[0-9]+-[0-9]+)?")


def pair_branch(branch: str, pair: dict[str, str]) -> bool:
    """Tell whether a branch belongs to a pair: the one of its merges, or one that resolves their conflicts."""
    return (
        branch == pair["reserved"]
        or branch.startswith(pair["manual"])
        or conflict_branches(pair["conflict"]).fullmatch(branch) is not None
    )


def workspace_version(manifest: str) -> str:
    """Read the version of the hl workspace."""
    return str(tomllib.loads(manifest)["workspace"]["package"]["version"])


def manifest_line(manifest: str) -> Line:
    """Read the major and minor of the hl workspace release."""
    major, minor, _ = workspace_version(manifest).split(".", 2)
    return int(major), int(minor)


def destinations(base: str, names: Iterable[str], line: Callable[[str], Line]) -> list[str]:
    """Follow older releases in order to stable, and send newer releases directly to develop."""
    if base == "develop":
        return []
    stable, develop = line("stable"), line("develop")
    if stable >= develop:
        msg = "stable must be an older release line than develop"
        raise ValueError(msg)
    if base == "stable":
        return ["develop"]

    releases = {
        name: (int(match[1]), int(match[2])) for name in names if (match := RELEASE.fullmatch(name)) is not None
    }
    if base not in releases:
        msg = f"{base} is not a maintained release ref"
        raise ValueError(msg)
    source = releases[base]
    if source in {stable, develop} or source > develop:
        msg = f"{base} cannot be forwarded between stable and develop"
        raise ValueError(msg)
    if source > stable:
        return ["develop"]

    newer = sorted((version, name) for name, version in releases.items() if source < version < stable)
    if len({version for version, _ in newer}) != len(newer):
        msg = "multiple maintained refs name the same downstream release line"
        raise ValueError(msg)
    return [*(name for _, name in newer), "stable", "develop"]
