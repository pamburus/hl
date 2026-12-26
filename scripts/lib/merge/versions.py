"""Reading the dependency versions that a forward merge can resolve, apart from the rest of a file."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from lib.merge.forms import (
    ACTION,
    ANNOTATED_TOOL,
    CARGO_ASSIGNMENT,
    CARGO_KEYS,
    CARGO_REQUIREMENT,
    CARGO_TABLE,
    PYTHON_REQUIREMENT,
    QUOTED_VERSION,
    RUNNER,
)
from lib.merge.paths import MANIFEST, TOOL_VERSIONS, UV_SCRIPT

CRATE_TABLES = {"package", "workspace.package"}
# The lines of a manifest where `cargo set-version` writes the version of a crate of the workspace.
CRATE_VERSION = re.compile(r"""version = "(?P<version>[0-9A-Za-z.+-]+)"\s*""")
CRATE_REQUIREMENT = re.compile(
    r"""[\w-]+ = \{(?=[^{}]*\bpath = ")[^{}]*\bversion = "(?P<version>[0-9A-Za-z.+-]+)"[^{}]*\}\s*"""
)
VERSION_FIELD = re.compile(r"\bversion[ \t]*=[ \t]*")
TOOL = re.compile(r"""[ \t]*"(?P<name>[^"]+)": \{\s*""")
# Stands for a version. A merge with this character, which is for private use, is refused, so nothing passes for it.
MASK = "\ue000"
SCRIPT_START, SCRIPT_END = "# /// script", "# ///"


@dataclass(frozen=True)
class Entry:
    """The version of a dependency in a line, and what it belongs to, which is empty for a crate of the workspace."""

    owner: tuple[str, ...]
    start: int
    end: int


def manifest_entries(lines: list[str]) -> Iterator[list[Entry]]:
    """Find the requirements and the crate versions of a manifest."""
    table = ""
    for line in lines:
        if line.lstrip().startswith("["):
            header = CARGO_TABLE.fullmatch(line.rstrip("\r\n"))
            table = header[1] if header else ""
            yield []
            continue
        requirements = table.rsplit(".", 1)[-1] in CARGO_KEYS
        own = CRATE_VERSION.fullmatch(line) if table in CRATE_TABLES else None
        if requirements:
            own = CRATE_REQUIREMENT.fullmatch(line)
        if own:
            yield [Entry((), *own.span("version"))]
            continue
        found = None
        if requirements and (assignment := CARGO_ASSIGNMENT.fullmatch(line.rstrip("\r\n"))):
            offset = assignment.start("value")
            if assignment["value"].startswith("{"):
                field = VERSION_FIELD.search(line, offset)
                offset = field.end() if field else len(line)
            if found := CARGO_REQUIREMENT.match(line, offset):
                yield [Entry((table, assignment["name"]), *found.span("version"))]
        if not found:
            yield []


def tool_entries(lines: list[str]) -> Iterator[list[Entry]]:
    """Find the versions of the tools in the list of them."""
    name = ""
    for line in lines:
        if tool := TOOL.fullmatch(line):
            name = tool["name"]
        found = QUOTED_VERSION.fullmatch(line)
        yield [Entry((name,), *found.span("version"))] if found else []


def script_entries(lines: list[str]) -> Iterator[list[Entry]]:
    """Find the exact requirements in the metadata of a uv script."""
    inside = False
    for line in lines:
        text = line.rstrip("\r\n")
        inside = text == SCRIPT_START or (inside and text != SCRIPT_END)
        found = PYTHON_REQUIREMENT.finditer(line) if inside else ()
        yield [Entry((match["name"],), *match.span("version")) for match in found]


def workflow_entries(lines: list[str]) -> Iterator[list[Entry]]:
    """Find the actions, the runners and the annotated tools of a workflow or an action."""
    for before, line in pairwise(["", *lines]):
        if action := ACTION.fullmatch(line):
            # The commit and the version in the comment belong together.
            yield [Entry(("action", action["name"]), action.start("ref"), action.start("suffix"))]
        elif runner := RUNNER.fullmatch(line):
            yield [Entry(("runner", runner["name"]), *runner.span("version"))]
        elif (tool := ANNOTATED_TOOL.fullmatch(before)) and (found := QUOTED_VERSION.fullmatch(line)):
            yield [Entry((tool["datasource"], tool["name"]), *found.span("version"))]
        else:
            yield []


@dataclass(frozen=True)
class Contents:
    """The text of a file with its versions masked, and the versions, with what each belongs to."""

    masked: str
    versions: frozenset[tuple[tuple[str, ...], str]]


def read(path: str, text: str) -> Contents:
    """Take the versions out of a file."""
    lines = text.splitlines(keepends=True)
    if Path(path).name == MANIFEST:
        found = manifest_entries(lines)
    elif path == TOOL_VERSIONS:
        found = tool_entries(lines)
    else:
        found = script_entries(lines) if UV_SCRIPT.fullmatch(path) else workflow_entries(lines)
    masked, versions = [], set()
    for line, entries in zip(lines, found, strict=True):
        rest = line
        for entry in reversed(entries):
            versions.add((entry.owner, line[entry.start : entry.end]))
            rest = f"{rest[: entry.start]}{MASK}{rest[entry.end :]}"
        masked.append(rest)
    return Contents("".join(masked), frozenset(versions))
