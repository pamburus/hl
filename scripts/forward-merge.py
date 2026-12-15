#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["packaging==26.4", "pyyaml==6.0.4", "semver==3.2.1", "types-pyyaml==6.0.12.20261206"]
# ///
"""Merges an older release line, such as `release/X.Y`, into a newer one, resolving the conflicts such merges have.

Run it on a branch made from the target. It resolves workspace versions, Cargo.lock and comparable dependency
pin updates. For other conflicts, resolve and add the files, then run it again with the same arguments and `--continue`.
See scripts/README.md for the rules it follows.
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

import yaml
from lib.cmd import SHOWN, UTF8, passes, succeeds, try_output, warn
from lib.git import env, fields
from lib.merge.pin import Pin, PinLine, resolve_pin_conflicts, whole_line
from lib.merge.route import CONFLICT_EXIT, RELEASE, destinations, manifest_line
from packaging.version import Version as PythonVersion
from semver import Version as SemVer
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

TOOL_VERSIONS = ".github/tool-versions.json"
WORKFLOW = re.compile(r"\.github/workflows/[^/]+\.ya?ml")
COMPOSITE = re.compile(r"\.github/actions/(?:[^/]+/)+action\.ya?ml")
UV_SCRIPT = re.compile(r"(?:build|contrib|scripts)/.+\.py")
RUNNER = re.compile(
    r"""(?P<prefix>[ \t]*(?:- )?(?:runs-on|os):[ \t]+(?P<quote>["']?)(?P<name>ubuntu|macos|windows)-)"""
    r"(?P<version>[0-9]+(?:\.[0-9]+)*)(?P<suffix>(?P=quote)[ \t]*(?:\#[^\r\n]*)?(?:\r?\n)?)"
)
SCRIPT_METADATA = re.compile(r"(?m)^# /// script\r?\n((?:^#(?: .*|)\r?\n)*?)^# ///\r?$")
DEPENDENCIES = re.compile(r"""^[ \t]*(?:dependencies|"dependencies"|'dependencies')[ \t]*=[ \t]*\[""")
TOML_ARRAY_TOKEN = re.compile(
    r"\#[^\r\n]*|(?P<multiline>\x22{3}|\x27{3})|"
    r""""(?:\\[^\r\n]|[^"\\\r\n])*"|'[^'\r\n]*'|\]"""
)
PYTHON_REQUIREMENT = re.compile(
    r"""(?P<quote>["'])(?P<name>[a-zA-Z0-9_.-]+(?:\[[a-zA-Z0-9_,.-]+\])?)[ \t]*==[ \t]*"""
    r"""(?P<version>[^"'\s;]+)(?:[ \t]*;[^"']*)?(?P=quote)"""
)
ACTION = re.compile(
    r"""(?P<prefix>[ \t]*(?:- )?uses:[ \t]+(?P<quote>["']?)(?P<name>[\w.-]+/[\w./-]+)@)"""
    r"""(?P<ref>[^\s#'"]+)(?P=quote)"""
    r"(?:(?P<comment>[ \t]+\#[ \t]+)(?P<annotation>[^\s#]+))?(?P<suffix>[ \t]*(?:\r?\n)?)"
)
ACTION_DIGEST = re.compile(r"[a-fA-F0-9]{40}")
ANNOTATED_TOOL = re.compile(
    r"[ \t]*# renovate: datasource=(?P<datasource>[a-z-]+) depName=(?P<name>[^\s]+)"
    r"(?: (?:packageName|package)=[^\s]+)?(?: extractVersion=[^\s]+)?[ \t]*\r?\n"
)
QUOTED_VERSION = re.compile(
    r"""(?P<prefix>[ \t]*(?:"version"|[A-Z][A-Z0-9_]*)[ \t]*[:=][ \t]*(?P<quote>["']))"""
    r"""(?P<version>[^\s"']+)(?P<suffix>(?P=quote),?[ \t]*(?:\#[^\r\n]*)?(?:\r?\n)?)"""
)
CARGO_TABLE = re.compile(r"^[ \t]*\[([^\[\]]+)\][ \t]*(?:#.*)?$")
CARGO_KEYS = frozenset(("dependencies", "dev-dependencies", "build-dependencies"))
CARGO_ASSIGNMENT = re.compile(r"^[ \t]*(?P<name>[A-Za-z0-9_-]+)[ \t]*=[ \t]*(?P<value>.*)$")
CARGO_BOUND = re.compile(r"(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?(?:\.(0|[1-9][0-9]*))?(-[0-9A-Za-z.-]+)?")
CARGO_REQUIREMENT = re.compile(r"""(?P<quote>["'])(?P<operator>[~^=]?)[ \t]*(?P<version>[0-9A-Za-z.-]+)(?P=quote)""")
SHORT_ACTION_TAG = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*))?")
MANIFEST = "Cargo.toml"
LOCK = "Cargo.lock"
# The files that the script changes, the manifests and the lock file, as the magic and the pattern of a pathspec, from
# which come the pathspecs of those files and of all the other files.
CHANGED = (("glob", f"**/{MANIFEST}"), ("literal", LOCK))
OWN = tuple(f":({magic}){pattern}" for magic, pattern in CHANGED)
OTHER = (".", *(f":(exclude,{magic}){pattern}" for magic, pattern in CHANGED))
MANIFESTS = OWN[0]
PACKAGE = "hl"
# The kinds of conflicts of directory renames that git reports without entries for them in the index, also when a path
# they name has entries of another conflict.
REPORTED = frozenset(
    {
        "CONFLICT (file in way of directory rename)",
        "CONFLICT(directory rename collision)",
        "CONFLICT(directory rename unclear split)",
    }
)
REGISTRY = ("registry+", "sparse+")
# How cargo starts the error when the manifests or the other locked versions do not allow a version.
REFUSED = "failed to select a version"
# Where the copies have refs while they merge, whose names the conflict markers show. Each worktree has its own, so a
# forward merge in another one does not matter.
MERGE_REFS = "refs/worktree/forward-merge/"
REMOTE_REF = "refs/remotes/"
CONTINUE = "once that is fixed, run again with the same arguments and --continue, or abort with `git merge --abort`"


class MergeError(Exception):
    """The merge cannot be completed without a person."""


class MergeConflictError(MergeError):
    """Git reported a conflict that needs a person to resolve it."""


@dataclass(frozen=True, order=True)
class Version:
    """A SemVer version, ordered by precedence, without build metadata."""

    core: tuple[int, int, int]
    # 1 for a release, which orders after all its pre-releases, 0 for a pre-release.
    release: int
    # The identifiers of a pre-release: numeric ones order before the others, and numerically among themselves.
    pre: tuple[tuple[int, int, str], ...]

    @staticmethod
    def parse(text: str) -> "Version":
        """Parse a version such as `1.2.3-alpha.4+build`."""
        core, _, pre = text.split("+", 1)[0].partition("-")
        major, minor, patch = (int(part) for part in core.split("."))
        ids = (
            tuple((0, int(i), "") if i.isascii() and i.isdigit() else (1, 0, i) for i in pre.split(".")) if pre else ()
        )
        return Version((major, minor, patch), 0 if pre else 1, ids)

    def series(self) -> tuple[int, ...]:
        """Return the part of the version that a caret requirement, the default of cargo, keeps."""
        major, minor, patch = self.core
        return (major,) if major else (0, minor) if minor else (0, 0, patch)


# A package that a lock file resolves: its name, version and source, which is empty for a path dependency.
type Package = tuple[str, str, str]
# An update of a package in a lock file: its name, its source, and the version before and after. The source is part of
# what cargo identifies a package by, since two registries can have a package of the same name and version.
type Update = tuple[str, str, str, str]
# The versions of the crates of a workspace, by name.
type Versions = dict[str, str]


@dataclass(frozen=True)
class Snapshot:
    """A commit of a release line, as cargo sees it: the versions of the crates of its workspace and its lock."""

    versions: Versions
    packages: frozenset[Package]


@dataclass
class Resolution:
    """What the merge did: the version of the target before and after, and the summary lines on the rest."""

    head: str
    old: str
    new: str
    crates: list[str]
    updated: list[str]
    skipped: list[str]


def git(*args: str) -> str:
    """Return the output of a git command without the trailing newline, after what has been printed to stdout.

    The output is read as bytes, so that a path in it keeps a carriage return, which text would make a newline.
    """
    sys.stdout.flush()
    proc = subprocess.run(["git", *args], check=False, stdout=subprocess.PIPE)
    if proc.returncode:
        msg = f"`git {' '.join(args)}` failed"
        raise MergeError(msg)
    return proc.stdout.decode(**UTF8).removesuffix("\n")


def conflicts() -> list[str]:
    """Return the files that still have conflicts."""
    return fields(git("diff", "--name-only", "--diff-filter=U", "-z"))


def stage() -> None:
    """Add the changes of the manifests and the lock file to the index."""
    git("add", "--update", "--", *OWN)


def metadata(root: Path, name: str, *, deps: bool = True) -> Any:  # noqa: ANN401
    """Return what `cargo metadata` reports for the workspace in a directory, without changing its lock.

    The name of the checkout is the one in an error. Cargo runs in the current directory, so that it uses the toolchain
    of the work tree for the other checkouts too. All the features are on, since the lock file has the packages of every
    feature. Without the dependencies, cargo reads only the manifests, even if the lock file does not match them.
    """
    args = ["cargo", "metadata", "--format-version", "1", "--locked", "--all-features"]
    args += ["--manifest-path", str(root / MANIFEST)]
    if not deps:
        args.append("--no-deps")
    text = try_output(*args)
    if text is None:
        msg = f"`cargo metadata --locked` failed on {name}"
        raise MergeError(msg)
    return json.loads(text)


def members(found: Any) -> Versions:  # noqa: ANN401
    """Return the versions of the crates of the workspace, from what `cargo metadata` reports.

    A path dependency that is not a member has no source either, so the members are taken from their list.
    """
    ids = set(found["workspace_members"])
    return {entry["name"]: entry["version"] for entry in found["packages"] if entry["id"] in ids}


def crate_versions(root: Path, name: str) -> Versions:
    """Return the versions of the crates of the workspace in a directory, from its manifests alone."""
    return members(metadata(root, name, deps=False))


def display_path(path: str) -> str:
    """Keep each path on one line and distinguish escaped names from literal ones."""
    return path if path.isprintable() and not path.startswith(("'", '"')) else repr(path)


def restore_command(tree: str, paths: list[str]) -> str:
    """Build a shell command that restores exactly these paths in the index."""
    args = ["git", "restore", "--staged", f"--source={tree}"]
    specs = [f":(top,literal){path}" for path in paths]
    if all(path.isprintable() for path in paths):
        return shlex.join([*args, "--", *specs])
    # Pass NUL-delimited pathspecs via printf's octal escapes so no control characters reach the terminal.
    encoded = ["".join(f"\\0{byte:03o}" for byte in spec.encode(**UTF8)) for spec in specs]
    feed = shlex.join(["printf", r"%b\0", *encoded])
    return f"{feed} | {shlex.join([*args, '--pathspec-from-file=-', '--pathspec-file-nul'])}"


def require_none(message: str, paths: list[str], after: str = "") -> None:
    """Fail with a message that asks for the files to be dealt with, one on each line, and then the text after them."""
    if paths:
        msg = message + "".join(f"\n  {path}" for path in paths) + (f"\n{after}" if after else "")
        raise MergeError(msg)


def resolve_lock() -> None:
    """Bring the lock file in line with the merged manifests, without updating anything else.

    That takes in what the manifests changed, such as the versions or a dependency of the source.
    """
    proc = subprocess.run(["cargo", "update", "--workspace", "--quiet"], check=False, capture_output=True, **UTF8)
    if proc.returncode != 0:
        msg = f"cargo cannot resolve the dependencies of the merged manifests from the {LOCK} of the target:\n"
        raise MergeError(msg + proc.stderr.strip())


def merge_base(head: str, source: str) -> str:
    """Return the merge base of the target and the source, which the versions of the source are compared with."""
    bases = git("merge-base", "--all", head, source).split()
    if len(bases) != 1:
        msg = f"the merge needs one merge base, and there are {len(bases)}"
        raise MergeError(msg)
    return bases[0]


def release_version(versions: Versions) -> str:
    """Return the version of the release among the versions of the crates of a workspace."""
    if PACKAGE not in versions:
        msg = f"the workspace has no package {PACKAGE}"
        raise MergeError(msg)
    return versions[PACKAGE]


def locked_packages(found: Any) -> frozenset[Package]:  # noqa: ANN401
    """Return the packages that a lock file resolves, from what `cargo metadata` reports."""
    return frozenset((entry["name"], entry["version"], entry["source"] or "") for entry in found["packages"])


def snapshot(root: Path, name: str) -> Snapshot:
    """Return the versions of the crates and the locked packages in a directory, which the name is in an error."""
    found = metadata(root, name)
    return Snapshot(members(found), locked_packages(found))


@contextmanager
def worktrees(*revs: str) -> Iterator[list[Path]]:
    """Check out each revision in a temporary worktree, which is removed at the end."""
    with tempfile.TemporaryDirectory() as tmp:
        paths: list[Path] = []
        try:
            for index, rev in enumerate(revs):
                path = Path(tmp, str(index))
                # Git can register a worktree and still fail, so it is removed in either case.
                paths.append(path)
                git("worktree", "add", "--quiet", "--detach", str(path), rev)
            yield paths
        finally:
            for path in paths:
                if not succeeds("git", "worktree", "remove", "--force", str(path)):
                    # Its directory is removed with the others, and git keeps it in the list until a prune, which skips
                    # it while it is locked.
                    warn(
                        f"warning: the temporary worktree {path} was not removed; `git worktree prune` forgets it, "
                        f"after `git worktree unlock {shlex.quote(str(path))}` if it is locked"
                    )


def set_version(root: Path, packages: list[str], *args: str) -> None:
    """Set the version of crates of the workspace in a directory, given as cargo-edit takes it, which does it.

    It refuses to lower a version. Crates that inherit the version of the workspace, named in one call, change it once.
    """
    named = [arg for package in packages for arg in ("--package", package)]
    if try_output("cargo", "set-version", "--manifest-path", str(root / MANIFEST), *named, *args) is None:
        msg = f"`cargo set-version` failed for {', '.join(packages)}"
        raise MergeError(msg)


def check_lines(target: str, source: str, label: str) -> None:
    """Check that the source is an older line than the target, from the versions of their releases."""
    if Version.parse(target).core[:2] <= Version.parse(source).core[:2]:
        msg = f"{label} at {source} is not older than the target at {target}: a forward merge goes into a newer minor"
        raise MergeError(msg)


def set_versions(root: Path, wanted: Versions) -> None:
    """Raise the versions of the crates in a directory to those wanted, with one call for the crates of each version.

    A call can raise crates that it does not name, those that inherit the version it sets, so the versions go from the
    lowest up, and each call takes only the crates that are still lower, which `cargo set-version` would not lower.
    """
    for version in sorted(set(wanted.values()), key=Version.parse):
        current = crate_versions(root, "a checkout")
        names = [
            name
            for name, wanted_version in sorted(wanted.items())
            if wanted_version == version and name in current and Version.parse(version) > Version.parse(current[name])
        ]
        if names:
            set_version(root, names, version)


def commit(root: Path, message: str) -> str:
    """Commit the changes of the manifests and the lock file of a checkout, and return the commit."""
    # Only the files that the script changes, since git can see others as changed in a new checkout, as with a filter.
    git("-C", str(root), "add", "--update", "--", *OWN)
    git(
        "-C",
        str(root),
        "-c",
        "commit.gpgSign=false",
        "commit",
        "--quiet",
        "--allow-empty",
        "--message",
        message,
    )
    return git("-C", str(root), "rev-parse", "HEAD")


def aligned(root: Path, wanted: Versions) -> str:
    """Commit a checkout with the versions of the crates raised to those wanted, and return the commit."""
    set_versions(root, wanted)
    return commit(root, "build: give the crates the versions of the merge")


def highest(target: Versions, source: Versions) -> Versions:
    """Return the higher of the two versions of each crate that both lines have.

    `cargo set-version` cannot lower a version, so the copies that the merge starts from get the higher one.
    """
    return {name: max(target[name], source[name], key=Version.parse) for name in target.keys() & source.keys()}


def merge_trees(base: str, ours: str, theirs: str, label: str) -> tuple[str, list[str], str]:
    """Merge the copies without the index or the work tree, and return the tree, its conflicts and git's messages.

    The tree has the files that conflict with conflict markers in them. The conflicts are the entries of the index for
    those files, of the merge base and of the two sides, in the form that `git update-index --index-info` reads.
    """
    # Conflict markers name the two sides by the names given, so the copies get refs named after the lines. A ref is
    # made only where none is, and removed only while it is the one made, so that two runs in the worktree do not take
    # each other's. A source given as an expression, such as `release/X.Y~1`, is not a valid name of a ref, and its side
    # is named so.
    # A line named as HEAD, or under it, would take the place of the target's ref, and is named so too, in any case,
    # since a file system can ignore it.
    taken = label.casefold() == "head" or label.casefold().startswith("head/")
    side = label if not taken and succeeds("git", "check-ref-format", f"{MERGE_REFS}{label}") else "source"
    refs = {f"{MERGE_REFS}{name}": rev for name, rev in {"HEAD": ours, side: theirs}.items()}
    made: list[str] = []
    try:
        for ref, rev in refs.items():
            if not succeeds("git", "update-ref", "--no-deref", ref, rev, ""):
                # A ref that is there by the name, or by a part of it or a name under it, as of another source.
                msg = (
                    f"`{ref}` cannot be made, as while another forward merge runs in this worktree; once none runs,"
                    f" delete the refs under `{MERGE_REFS}`"
                )
                raise MergeError(msg)
            made.append(ref)
        args = ["merge-tree", "--write-tree", f"--merge-base={base}"]
        names = [ref.removeprefix("refs/") for ref in refs]
        # The output is read as bytes, so that a path keeps a carriage return, which text would make a newline.
        proc = subprocess.run(["git", *args, "-z", *names], check=False, capture_output=True)
        # It exits with 1 when files conflict.
        if proc.returncode not in (0, 1):
            msg = f"`git merge-tree` failed:\n{proc.stderr.decode(**SHOWN).strip()}"
            raise MergeError(msg)
        tree, entries, messages = merge_output(proc.stdout.decode(**UTF8))
        # Git tells each conflict in its messages, also one that no file shows in the index, as of a directory that one
        # side renamed and the other added to, which a person could not see, and the commit would take as git placed it.
        # Such a conflict is of a kind that git only reports, or is about no file that has entries.
        conflicted = {entry.split("\t", 1)[1] for entry in entries}
        hidden = [
            message.display_text()
            for message in messages
            if message.kind in REPORTED
            or (message.kind.startswith("CONFLICT") and not conflicted.intersection(message.paths))
        ]
        # Git found conflicts with no entries and no message about them, which it is not known to do.
        if hidden or (proc.returncode == 1 and not entries):
            text = "".join(hidden or (message.display_text() for message in messages)).rstrip()
            msg = f"git found conflicts that the script cannot leave in the index for a person:\n{text}"
            raise MergeConflictError(msg)
        other_conflicts = {
            path
            for message in messages
            if message.kind.startswith("CONFLICT") and message.kind != "CONFLICT (contents)"
            for path in message.paths
        }
        candidates = {
            path
            for message in messages
            if message.kind == "CONFLICT (contents)"
            for path in message.paths
            if path not in other_conflicts and dependency_file(path)
        }
        tree, entries, selected = resolve_pins(tree, entries, candidates, (names[0], names[1]))
    finally:
        for ref in made:
            succeeds("git", "update-ref", "--no-deref", "-d", ref, refs[ref])
    diagnostics = "".join(message.display_text() for message in messages if not resolved_content(message, entries))
    return tree, entries, diagnostics + selected


@dataclass(frozen=True)
class Message:
    """A message of `git merge-tree`: the paths it is about, its kind, such as `CONFLICT (contents)`, and its text."""

    paths: tuple[str, ...]
    kind: str
    text: str

    def display_text(self) -> str:
        """Show Git's message and list any ambiguous paths separately."""
        if all(display_path(path) == path for path in self.paths):
            return self.text
        # Git gives the path names separately but does not give their positions in the message. Escape individual
        # control characters in the prose and quote the structured paths without guessing where they appear.
        body = self.text.removesuffix("\n")
        safe = "".join(char if char.isprintable() else repr(char)[1:-1] for char in body)
        paths = ", ".join(map(repr, self.paths))
        return f"{safe}\n  paths: {paths}\n"


def resolved_content(message: Message, entries: list[str]) -> bool:
    """Identify Git's content conflict messages for paths we resolved."""
    return message.kind == "CONFLICT (contents)" and not any(
        entry.split("\t", 1)[1] in message.paths for entry in entries
    )


def mapping(node: Node | None) -> dict[str, Node]:
    """Read the scalar keys of a YAML mapping."""
    if not isinstance(node, MappingNode):
        return {}
    return {key.value: value for key, value in node.value if isinstance(key, ScalarNode)}


def action_pin(node: Node, lines: list[str], location: tuple[str, ...]) -> tuple[int, PinLine] | None:
    """Read an action reference at a stable job or step location."""
    uses = mapping(node).get("uses")
    if isinstance(uses, ScalarNode):
        index = uses.start_mark.line
        line = lines[index]
        if (match := ACTION.fullmatch(line)) and uses.value == f"{match['name']}@{match['ref']}":
            digest = ACTION_DIGEST.fullmatch(match["ref"]) is not None
            version = match["annotation"] if digest else match["ref"]
            if version is not None:
                comment = match["comment"] or ""
                literal_annotation = "" if digest else match["annotation"] or ""
                layout = (*location, match["prefix"], str(digest), comment, literal_annotation, match["suffix"])
                return index, whole_line(match["name"], layout, version, line, "action")
    return None


def sequence(node: Node | None) -> list[Node]:
    """Read the items of a YAML sequence."""
    return node.value if isinstance(node, SequenceNode) else []


def mapping_identity(node: Node, *excluded: str) -> str:
    """Represent a YAML item's non-pin configuration without its row position."""
    values = [
        (ScalarNode("tag:yaml.org,2002:str", key), value)
        for key, value in sorted(mapping(node).items())
        if key not in excluded
    ]
    return yaml.serialize(MappingNode("tag:yaml.org,2002:map", values), Dumper=yaml.SafeDumper)


def step_pins(container: Node | None, lines: list[str], location: str) -> dict[int, PinLine]:
    """Read action references inside a workflow job or composite action."""
    pins: dict[int, PinLine] = {}
    for node in sequence(mapping(container).get("steps")):
        identity = ("step", location, mapping_identity(node, "uses"))
        if pin := action_pin(node, lines, identity):
            pins[pin[0]] = pin[1]
    return pins


def annotated_pins(lines: list[str], jobs: dict[str, Node]) -> dict[int, PinLine]:
    """Read assignments explicitly annotated for Renovate, in YAML or a shell block."""
    pins: dict[int, PinLine] = {}
    steps = [
        (job, node, mapping_identity(node, "env", "run"))
        for job, definition in jobs.items()
        for node in sequence(mapping(definition).get("steps"))
    ]
    for index, (annotation, line) in enumerate(pairwise(lines), start=1):
        if (tool := ANNOTATED_TOOL.fullmatch(annotation)) and (match := QUOTED_VERSION.fullmatch(line)):
            job = next((name for name, node in jobs.items() if node.start_mark.line <= index < node.end_mark.line), "")
            step = next(
                (
                    identity
                    for name, node, identity in steps
                    if name == job and node.start_mark.line <= index < node.end_mark.line
                ),
                "",
            )
            layout = (job, step, annotation, match["prefix"], match["suffix"])
            pins[index] = whole_line(tool["name"], layout, match["version"], line, tool["datasource"])
    return pins


def runner_pins(job: Node, name: str, lines: list[str]) -> dict[int, PinLine]:
    """Read a job's direct and matrix runner labels."""
    settings = mapping(job)
    matrix = mapping(mapping(settings.get("strategy")).get("matrix"))
    labels = [("direct", settings.get("runs-on"))]
    for group in ("include", "exclude"):
        labels.extend(
            (f"{group}/{mapping_identity(item, 'os')}", mapping(item).get("os")) for item in sequence(matrix.get(group))
        )
    pins: dict[int, PinLine] = {}
    for location, runner in labels:
        if isinstance(runner, ScalarNode):
            index = runner.start_mark.line
            if (match := RUNNER.fullmatch(lines[index])) and runner.value == f"{match['name']}-{match['version']}":
                layout = (name, location, match["prefix"], match["suffix"])
                pins[index] = whole_line(match["name"], layout, match["version"], lines[index], "runner")
    return pins


def workflow_pins(document: dict[str, Node], lines: list[str]) -> dict[int, PinLine]:
    """Find each supported workflow pin and its stable location."""
    jobs = mapping(document.get("jobs"))
    pins = annotated_pins(lines, jobs)
    for name, job in jobs.items():
        pins.update(step_pins(job, lines, name))
        pins.update(runner_pins(job, name, lines))
        if pin := action_pin(job, lines, ("reusable workflow", name)):
            pins[pin[0]] = pin[1]
    return pins


def tool_pins(tools: dict[str, Node], lines: list[str]) -> dict[int, PinLine]:
    """Find independent tool versions and include their update configuration in the identity."""
    pins: dict[int, PinLine] = {}
    for name, node in tools.items():
        settings = mapping(node)
        version = settings.pop("version", None)
        if (
            {"package", "datasource"} <= settings.keys()
            and "bundled-by" not in settings
            and isinstance(version, ScalarNode)
        ):
            index = version.start_mark.line
            if match := QUOTED_VERSION.fullmatch(lines[index]):
                tool_settings = tuple(
                    f"{key}={scalar.value}"
                    for key, scalar in sorted(settings.items())
                    if isinstance(scalar, ScalarNode)
                )
                if len(tool_settings) == len(settings):
                    identity = (name, *tool_settings, match["prefix"], match["suffix"])
                    datasource = settings["datasource"]
                    if isinstance(datasource, ScalarNode):
                        pins[index] = whole_line(name, identity, match["version"], lines[index], datasource.value)
    return pins


def python_pins(text: str, lines: list[str]) -> dict[int, PinLine]:
    """Read exact Python requirements from the PEP 723 dependencies array."""
    blocks = list(SCRIPT_METADATA.finditer(text))
    if len(blocks) != 1:
        return {}
    block = blocks[0]
    first = text.count("\n", 0, block.start(1))
    last = first + len(block[1].splitlines())
    body = [line[2:] if line.startswith("# ") else line[1:] for line in lines[first:last]]
    try:
        requirements = tomllib.loads("".join(body)).get("dependencies")
    except tomllib.TOMLDecodeError:
        return {}
    if not isinstance(requirements, list):
        return {}
    if any(token.lastgroup == "multiline" for row in body for token in TOML_ARRAY_TOKEN.finditer(row)):
        return {}
    for index, row in enumerate(body):
        if row.lstrip().startswith("["):
            break
        if array := DEPENDENCIES.match(row):
            body[index] = row[array.end() :]
            return python_array_pins(lines, body[index:], first + index, requirements)
    return {}


def python_array_pins(lines: list[str], body: list[str], first: int, requirements: list[object]) -> dict[int, PinLine]:
    """Reconcile literal dependency tokens with the array parsed by TOML."""
    found: list[str] = []
    pins: dict[int, PinLine] = {}
    for index, row in enumerate(body, first):
        line = lines[index]
        tokens = list(TOML_ARRAY_TOKEN.finditer(line, len(line) - len(row)))
        matches = [
            match for token in tokens if (match := PYTHON_REQUIREMENT.fullmatch(line, token.start(), token.end()))
        ]
        if matches:
            parts: list[str] = []
            versions: list[Pin] = []
            end = 0
            for match in matches:
                parts.append(line[end : match.start("version")])
                end = match.end("version")
                identity = (line[match.start() : match.start("version")], line[match.end("version") : match.end()])
                versions.append(Pin(match["name"], match["version"], match["version"], identity))
                found.append(match[0][1:-1])
            parts.append(line[end:])
            pins[index] = PinLine((), "pypi", tuple(parts), tuple(versions))
        if any(token[0] == "]" for token in tokens):
            break
    return pins if found == requirements else {}


def cargo_pin(line: str, table: str) -> PinLine | None:
    """Extract a registry dependency's simple requirement from a Cargo manifest line."""
    assignment = CARGO_ASSIGNMENT.fullmatch(line.rstrip("\r\n"))
    if assignment is None:
        return None
    name = assignment["name"]
    try:
        value = tomllib.loads(line)[name]
    except tomllib.TOMLDecodeError:
        return None
    offset = assignment.start("value")
    if isinstance(value, dict):
        if any(key in value for key in ("git", "path", "workspace")):
            return None
        version_field = re.search(r"\bversion[ \t]*=[ \t]*", assignment["value"])
        if version_field is None:
            return None
        offset += version_field.end()
        requirement = value.get("version")
    else:
        requirement = value
    match = CARGO_REQUIREMENT.match(line, offset)
    if match is None or match[0][1:-1] != requirement or not CARGO_BOUND.fullmatch(match["version"]):
        return None
    parts = (line[: match.start("version")], line[match.end("version") :])
    scheme = {"=": "cargo-exact", "~": "cargo-tilde"}.get(match["operator"], "cargo-caret")
    version = match["version"]
    return PinLine((table,), scheme, parts, (Pin(name, version, version),))


def cargo_pins(lines: list[str]) -> dict[int, PinLine]:
    """Identify requirements in Cargo's dependency tables, apart from workspace crate versions."""
    table = ""
    pins: dict[int, PinLine] = {}
    for index, line in enumerate(lines):
        if line.lstrip().startswith("["):
            match = CARGO_TABLE.fullmatch(line.rstrip("\r\n"))
            table = match[1] if match else ""
        elif (table in CARGO_KEYS or table.startswith(("workspace.", "target."))) and (
            table.rsplit(".", 1)[-1] in CARGO_KEYS and (pin := cargo_pin(line, table)) is not None
        ):
            pins[index] = pin
    return pins


def dependency_lines(path: str, text: str) -> dict[int, PinLine]:
    """Find dependency pins at their source locations."""
    lines = text.splitlines(keepends=True)
    if Path(path).name == MANIFEST:
        # A multiline TOML literal can contain a dependency table lookalike.
        return cargo_pins(lines) if not any(delimiter in text for delimiter in ('"""', "'''")) else {}
    if UV_SCRIPT.fullmatch(path):
        return python_pins(text, lines)
    try:
        document = mapping(yaml.compose(text, Loader=yaml.BaseLoader))
    except yaml.YAMLError:
        return {}
    if path == TOOL_VERSIONS:
        return tool_pins(document, lines)
    if COMPOSITE.fullmatch(path):
        return step_pins(document.get("runs"), lines, "composite")
    return workflow_pins(document, lines)


def numeric_order(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    """Compare version components numerically."""
    return (left > right) - (left < right)


def cargo_version(version: str) -> SemVer:
    """Parse a Cargo lower bound, padding the omitted minor or patch."""
    if not (match := CARGO_BOUND.fullmatch(version)):
        raise ValueError(version)
    return SemVer.parse(".".join(part or "0" for part in match.groups()[:3]) + (match[4] or ""))


def cargo_order(scheme: str, target: str, source: str) -> int:
    """Keep the target's Cargo constraint and its specified minor series."""
    ours, theirs = cargo_version(target), cargo_version(source)
    precision = target.partition("-")[0].count(".") + 1
    # Padding is only for comparison. A shorter requirement can admit a wider range.
    if source.partition("-")[0].count(".") + 1 < precision:
        return 1
    width = min(precision, 2)
    # With a specified patch, a caret requirement below 0.1 permits only that patch.
    if scheme == "cargo-caret" and precision > width and (ours.major, ours.minor) == (0, 0):
        width = precision
    if scheme == "cargo-exact" or ours.to_tuple()[:width] != theirs.to_tuple()[:width]:
        return 1
    # Cargo admits prereleases only when the requirement names one on the same core version.
    if theirs.prerelease and (not ours.prerelease or ours.to_tuple()[:3] != theirs.to_tuple()[:3]):
        return 1
    return ours.compare(theirs)


def action_prefix(tag: str) -> tuple[int, ...]:
    """Read a complete action version core or a numeric major/minor tag."""
    if SHORT_ACTION_TAG.fullmatch(tag):
        return tuple(map(int, tag.split(".")))
    major, minor, patch = SemVer.parse(tag).to_tuple()[:3]
    return major, minor, patch


def action_order(left: str, right: str) -> int:
    """Compare release tags, allowing shorthand with a provably different prefix."""
    if SHORT_ACTION_TAG.fullmatch(left) or SHORT_ACTION_TAG.fullmatch(right):
        a, b = action_prefix(left), action_prefix(right)
        width = min(len(a), len(b))
        return numeric_order(a[:width], b[:width])
    return SemVer.parse(left).compare(SemVer.parse(right))


def version_order(scheme: str, target: str, source: str) -> int:
    """Compare versions using the updater's version format and the target Cargo policy."""
    left, right = target.removeprefix("v"), source.removeprefix("v")
    if scheme == "runner":
        return numeric_order(tuple(map(int, left.split("."))), tuple(map(int, right.split("."))))
    if scheme == "pypi":
        ours, theirs = PythonVersion(left), PythonVersion(right)
        return (ours > theirs) - (ours < theirs)
    if scheme == "action":
        return action_order(left, right)
    if scheme.startswith("cargo"):
        return cargo_order(scheme, left, right)
    return SemVer.parse(left).compare(SemVer.parse(right))


def read_blob(oid: str) -> str:
    """Read a blob without stripping its final newline."""
    return subprocess.run(["git", "cat-file", "blob", oid], check=True, capture_output=True).stdout.decode(**UTF8)


def dependency_file(path: str) -> bool:
    """Identify files with dependency formats handled by the forward merge."""
    return (
        path == TOOL_VERSIONS
        or Path(path).name == MANIFEST
        or any(kind.fullmatch(path) for kind in (WORKFLOW, COMPOSITE, UV_SCRIPT))
    )


def resolve_pins(tree: str, entries: list[str], paths: set[str], labels: tuple[str, str]) -> tuple[str, list[str], str]:
    """Update merge-tree's result in a private index before the real checkout is touched."""
    updates: list[str] = []
    resolved: set[str] = set()
    report: list[str] = []
    for path in sorted(paths):
        stages = [entry.split("\t", 1)[0].split() for entry in entries if entry.split("\t", 1)[1] == path]
        modes = {mode for mode, _, _ in stages}
        if len(modes) != 1 or not modes <= {"100644", "100755"} or [stage for _, _, stage in stages] != ["1", "2", "3"]:
            continue
        mode = modes.pop()
        base, ours, theirs = (read_blob(oid) for _, oid, _ in stages)
        indexes = (dependency_lines(path, base), dependency_lines(path, ours), dependency_lines(path, theirs))
        revised, selected = resolve_pin_conflicts((base, ours, theirs), indexes, version_order, labels)
        if revised is None:
            continue
        blob = (
            subprocess.run(
                ["git", "hash-object", "-w", "--stdin"],
                input=revised.text.encode(**UTF8),
                check=True,
                capture_output=True,
            )
            .stdout.decode("ascii")
            .strip()
        )
        updates.append(f"{mode} {blob}\t{path}\0")
        report.extend(f"Selected {pin} in {display_path(path)}\n" for pin in selected)
        if not revised.conflicted:
            resolved.add(path)
    if updates:
        with tempfile.TemporaryDirectory() as tmp:
            index = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp, "index"))}
            subprocess.run(["git", "read-tree", tree], env=index, check=True)
            index_info("".join(updates).encode(**UTF8), "record resolved dependency pins", index)
            tree = subprocess.run(
                ["git", "write-tree"], env=index, check=True, capture_output=True, **UTF8
            ).stdout.strip()
    return tree, [entry for entry in entries if entry.split("\t", 1)[1] not in resolved], "".join(report)


def merge_output(text: str) -> tuple[str, list[str], list[Message]]:
    """Return the tree, the entries of the files that conflict, and the messages from `git merge-tree -z`.

    The entries end with an empty field when messages follow. Each message is the number of paths it is about, the
    paths, its type and its text.
    """
    tree, *rest = fields(text)
    entries = rest
    if "" in rest:
        end = rest.index("")
        entries, rest = rest[:end], rest[end + 1 :]
    else:
        rest = []
    messages = []
    while rest:
        count = int(rest[0])
        messages.append(Message(tuple(rest[1 : count + 1]), rest[count + 1], rest[count + 2]))
        rest = rest[count + 3 :]
    return tree, entries, messages


def stage_conflicts(entries: list[str]) -> None:
    """Replace the entries of the files that conflict in the index with those of the conflicts, as `git merge` does."""
    if not entries:
        return
    paths = dict.fromkeys(entry.split("\t", 1)[1] for entry in entries)
    # An entry with mode 0 removes the one that the tree had for the file.
    none = "0" * len(entries[0].split()[1])
    text = "".join(f"0 {none}\t{path}\0" for path in paths) + "".join(f"{entry}\0" for entry in entries)
    index_info(text.encode(**UTF8), "record the conflicts")


def index_info(data: bytes, what: str, variables: dict[str, str] | None = None) -> None:
    """Write entries to the index, or to the one that the variables name, in the form of `git ls-files --stage -z`."""
    proc = subprocess.run(["git", "update-index", "-z", "--index-info"], check=False, input=data, env=variables)
    if proc.returncode:
        msg = f"`git update-index` failed to {what}"
        raise MergeError(msg)


def ignored_in_way(tree: str) -> list[str]:
    """Return the ignored files of the work tree that the step to the merge in a tree would replace.

    Git refuses to replace an untracked file, but replaces an ignored one, which would be lost: one at the path of a
    file of the tree, one where the tree has a directory, and one in a directory where the tree has a file.
    """
    listed = fields(git("ls-files", "--others", "--ignored", "--exclude-standard", "-z"))
    # A directory that git does not enter, such as a repository of its own, is listed with a slash at the end.
    ignored = [path.removesuffix("/") for path in listed]
    if not ignored:
        return []
    # Where the file system ignores case, as git records in core.ignorecase, paths that differ in case are one file.
    ignorecase = try_output("git", "config", "--type=bool", "core.ignorecase", quiet=True) == "true\n"
    fold = str.casefold if ignorecase else str
    files = {fold(path) for path in fields(git("ls-tree", "-r", "--name-only", "-z", tree))}

    def parents(path: str) -> Iterator[str]:
        return (path[:i] for i, char in enumerate(path) if char == "/")

    dirs = {parent for path in files for parent in parents(path)}

    def in_way(path: str) -> bool:
        return path in files or path in dirs or any(parent in files for parent in parents(path))

    return [path for path in ignored if in_way(fold(path))]


def start(source: str, label: str) -> str:
    """Start the merge of the source, from copies of the merge base, the target and the source with the same versions.

    The two lines change the versions each in its own way, so they would conflict in every merge. With the same
    versions in all three, they merge cleanly, and a conflict that is left is a real one. Return the tree of the merge.
    """
    # The expression is resolved as it is first, since a suffix would become a part of one such as `:/<text>`.
    found = git("rev-parse", "--verify", "--end-of-options", source)
    source = git("rev-parse", "--verify", f"{found}^{{commit}}")
    # The target is read once, for the merge base and for the merge, so that both are of the same commit.
    head = git("rev-parse", "HEAD")
    with worktrees(merge_base(head, source), head, source) as (base_root, target_root, source_root):
        target = crate_versions(target_root, "HEAD")
        versions = crate_versions(source_root, label)
        check_lines(release_version(target), release_version(versions), label)
        wanted = highest(target, versions)
        base, ours, theirs = (aligned(root, wanted) for root in (base_root, target_root, source_root))
    # The merge is made apart from the index and the work tree, which then move from the target to it in one step. Git
    # refuses the step, and changes nothing, if the branch moved on since the copies were made, or a change in the way
    # was made meanwhile.
    tree, entries, messages = merge_trees(base, ours, theirs, label)
    message = "these ignored files are in the way of the merge, so it is not started; move them away:"
    require_none(message, [display_path(path) for path in ignored_in_way(tree)])
    try:
        git("read-tree", "-m", "-u", head, tree)
    except MergeError as error:
        msg = f"{error}, so the merge is not started"
        raise MergeError(msg) from error
    try:
        # It exits with 1 when the index differs from the tree, and with another code when it fails.
        diff = subprocess.run(
            ["git", "diff-index", "--quiet", "--cached", tree], check=False, capture_output=True, **UTF8
        )
    except BaseException:
        # Interrupted, as by Ctrl-C, before the merge is marked as in progress: the work tree steps back to the target.
        succeeds("git", "read-tree", "-m", "-u", tree, head)
        raise
    if diff.returncode:
        # A change staged meanwhile to a file that the merge did not change stays through the step, and the merge would
        # commit it. A step back to the target keeps it.
        msg = "the index changed while the merge was starting"
        # Git's own error, which comes last.
        detail = ""
        if diff.returncode != 1:
            msg = "`git diff-index` failed while the merge was starting"
            detail = f":\n{diff.stderr.strip()}"
        if not succeeds("git", "read-tree", "-m", "-u", tree, head):
            msg = f"{msg}, and the index has the merge too, which `git status` shows{detail}"
            raise MergeError(msg)
        msg = f"{msg}, so the merge is not started{detail}"
        raise MergeError(msg)
    try:
        stage_conflicts(entries)
        moved(head)
        # The merge is in progress from here on, for `git commit` and `git merge --abort`, as after
        # `git merge --no-commit`, and its commit has the target and the source as its parents, not the copies with the
        # versions set. ORIG_HEAD keeps the target the merge was made from, as `git merge` does, for --continue.
        git("update-ref", "ORIG_HEAD", head)
        git_path("MERGE_HEAD").write_text(f"{source}\n", **UTF8)
    except BaseException as error:
        # The merge was not made in full, as when the script is interrupted. A run with --continue would commit what
        # is there as a merge of the source, so the work tree is set back as it was instead, and the merge, if it was
        # marked as in progress, is ended.
        if not succeeds("git", "reset", "--quiet", "--merge"):
            msg = f"{error}, and `git reset --merge` failed, so the work tree may have a part of the merge"
            raise MergeError(msg) from error
        if isinstance(error, MergeError):
            msg = f"{error}, so the merge is not started"
            raise MergeError(msg) from error
        raise
    # Shown as `git merge` shows them, once the merge is in progress, for `--continue` and `git merge --abort`.
    sys.stdout.flush()
    sys.stderr.write(messages)
    # Where rerere is on, it records the conflicts and applies the resolutions recorded before, as after `git merge`;
    # `git commit` records the resolutions. It does nothing elsewhere, and a failure leaves the conflicts as they are. A
    # resolution it applies stays in the work tree only, for a person to check and add, since --continue refuses a
    # staged change that the merge did not make.
    succeeds("git", "rerere", "--no-rerere-autoupdate")
    return tree


def staged_tree() -> str:
    """Return a tree of the files in the index that `own_changes` checks: all but the manifests and the lock file.

    The lock file may still conflict, which the script resolves itself later, and `git write-tree` refuses an index with
    a conflict, so the tree is written from a copy of the other entries, which have none.
    """
    # Bytes, so that a path keeps a carriage return.
    entries = subprocess.run(["git", "ls-files", "--stage", "-z", "--", *OTHER], check=False, capture_output=True)
    if entries.returncode:
        msg = "`git ls-files` failed to list the staged files"
        raise MergeError(msg)
    with tempfile.TemporaryDirectory() as tmp:
        index = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp, "index"))}
        index_info(entries.stdout, "copy the staged files", index)
        tree = subprocess.run(["git", "write-tree"], check=False, capture_output=True, env=index, **UTF8)
    if tree.returncode:
        msg = f"`git write-tree` failed:\n{tree.stderr.strip()}"
        raise MergeError(msg)
    return tree.stdout.strip()


def own_changes(tree: str) -> None:
    """Refuse a change in the index, other than of the manifests and the lock file, to the merge as resolving found it.

    Such a change was staged while the script ran, and the commit would take it.
    """
    other = fields(git("diff-index", "--cached", "--name-only", "-z", tree, "--", *OTHER))
    # A file that the merge added or changed is restored to the merge, not to the target, and the work tree keeps it.
    if other:
        command = restore_command(tree, other)
        message = "these files were staged while the merge ran, which the merge would take:"
        require_none(
            message,
            [display_path(path) for path in other],
            f"restore them in the index, which keeps the work tree, with:\n  {command}",
        )


def replayable(package: Package) -> bool:
    """Return whether a package comes from a registry, so that `cargo update --precise` can set its version."""
    return package[2].startswith(REGISTRY)


def next_update(
    locked: frozenset[Package], wanted: frozenset[Package], known: frozenset[Package], tried: set[Update]
) -> Update | None:
    """Return an update of a locked package to a version wanted that is not tried yet, or None if there is none.

    A locked version gives way to a wanted one of the same series that is newer, or to any wanted one of the series if
    it is not known, that is, neither line locked it, as one that cargo picked for a requirement or a dependency that
    the source added. A version of another series is left alone, since a caret requirement, which allows one series,
    would refuse it.
    """
    for name, text, origin in sorted(package for package in wanted - locked if replayable(package)):
        version = Version.parse(text)
        olds = [
            package[1]
            for package in locked
            if package[0] == name and package[2] == origin and package[1] != text
            if Version.parse(package[1]).series() == version.series()
            if Version.parse(package[1]) < version or package not in known
        ]
        for old in sorted(olds, key=lambda old: (Version.parse(old), old), reverse=True):
            if (name, origin, old, text) not in tried:
                return name, origin, old, text
    return None


def update_packages(wanted: frozenset[Package], known: frozenset[Package]) -> frozenset[Package]:
    """Update the packages in the lock file in the work tree to the versions wanted, where cargo allows it.

    Return the packages locked at the end, which `cargo metadata --locked` checked to be consistent.

    Cargo refuses a version that the requirements of the manifests do not allow, so a pin in a manifest stays. A version
    that the target pinned back only in its lock file gives way to a newer one, so a pin belongs in the manifest.
    """
    # An update can bring in a package, or move one, so the updates repeat until none is left to try. Each one that
    # worked is tried at most once, which bounds the repetition, and one that cargo refused is tried again after another
    # one has worked, since that can lift what stood in its way.
    done: set[Update] = set()
    refused: set[Update] = set()
    locked = locked_packages(metadata(Path(), "the work tree"))
    while (update := next_update(locked, wanted, known, done | refused)) is not None:
        name, origin, old, text = update
        # Cargo refuses a version that the manifests or the other locked versions do not allow, which is expected, so
        # those errors are not shown. Any other failure, such as a registry that cannot be reached or a signal, refused
        # nothing, so the run stops, and --continue replays the lock file again.
        args = ["cargo", "update", "--quiet", "--package", f"{origin}#{name}@{old}", "--precise", text]
        lock = Path(LOCK).read_text(**UTF8)
        proc = subprocess.run(args, check=False, capture_output=True, **UTF8)
        if proc.returncode != 0 and REFUSED not in proc.stderr:
            msg = f"`cargo update` for {name} failed with status {proc.returncode}:\n{proc.stderr.strip()}"
            raise MergeError(msg)
        if proc.returncode == 0:
            updated = locked_packages(metadata(Path(), "the work tree"))
            if lowered(locked, updated, (name, origin, old)):
                # The newer version of the target wins over the update that would lower it.
                Path(LOCK).write_text(lock, **UTF8)
                refused.add(update)
                continue
            done.add(update)
            refused.clear()
            locked = updated
        else:
            refused.add(update)
    return locked


def lowered(before: frozenset[Package], after: frozenset[Package], updated: tuple[str, str, str]) -> bool:
    """Return whether an update lowered the highest locked version in a series that it did not update.

    The update is of a package, from a source, at a version. A series that is gone, as when the update dropped its only
    user, is not lowered. Another series of the same package counts as any other.
    """
    package, source, at = updated
    skipped = package, source, Version.parse(at).series()

    def tops(found: frozenset[Package]) -> dict[tuple[str, str, tuple[int, ...]], Version]:
        result: dict[tuple[str, str, tuple[int, ...]], Version] = {}
        for name, text, origin in found:
            version = Version.parse(text)
            key = name, origin, version.series()
            if key != skipped and (key not in result or version > result[key]):
                result[key] = version
        return result

    old, new = tops(before), tops(after)
    return any(key in new and new[key] < version for key, version in old.items())


def replay_lock(
    original: frozenset[Package], base: frozenset[Package], wanted: frozenset[Package]
) -> tuple[list[str], list[str]]:
    """Replay the package versions that the source locked on the lock file of the target, which is in place.

    The packages are those that the target, the merge base and the source locked. Return the lines of the summary on the
    versions of the source that were taken, and on those that were not.
    """
    # Only what the source changed, so that a version that the target set back, and the source kept from the merge base,
    # stays.
    changes = wanted - base
    try:
        final = update_packages(changes, original | wanted)
    finally:
        stage()
    updated: list[str] = []
    skipped: list[str] = []

    def versions(found: frozenset[Package], name: str, origin: str) -> str:
        return ", ".join(sorted(text for n, text, o in found if (n, o) == (name, origin))) or "none"

    def label(name: str, origin: str) -> str:
        # A package of the same name from another source is told apart by the source.
        shared = any(n == name and o != origin for n, _, o in original | wanted | final)
        return f"`{name}` ({origin})" if shared else f"`{name}`"

    for name, text, origin in sorted(package for package in (changes & final) - original if replayable(package)):
        updated.append(f"{label(name, origin)} {versions(original - final, name, origin)} → {text}")
    for package in sorted(changes - final):
        name, text, origin = package
        if replayable(package):
            skipped.append(f"{label(name, origin)} {text}: the lock has {versions(final, name, origin)}")
        elif origin:
            skipped.append(f"`{name}` {text} {origin}: not from a registry, so it is not replayed")
    return updated, skipped


def summary(source: str, target: str, resolution: Resolution) -> str:
    """Return the description of the merge, in Markdown."""
    lines = [f"Merges `{source}` into `{target}`.", ""]
    if resolution.old == resolution.new:
        lines.append(f"- Version: {resolution.old}, kept, because the version of `{source}` did not change")
    else:
        lines.append(f"- Version: {resolution.old} → {resolution.new}")
    for title, items in (
        ("Versions of the other crates of the workspace", resolution.crates),
        (f"Package versions taken from `{source}`", resolution.updated),
        (f"Package versions of `{source}` not taken", resolution.skipped),
    ):
        if items:
            lines.append(f"- {title}:")
            lines.extend(f"  - {line}" for line in items)
    return "\n".join(lines) + "\n"


def moved(head: str) -> None:
    """Fail if the target branch has moved on from the commit the merge was made from, as by a commit made meanwhile.

    The merge commit would have the new commit as its parent, and undo its changes.
    """
    now = git("rev-parse", "HEAD")
    if now != head:
        msg = f"the target moved from {head[:12]} to {now[:12]} during the merge, so abort it and run again"
        raise MergeError(msg)


def resolve(started: str | None) -> Resolution:
    """Resolve the merge in progress, given the tree of the merge if this run started it."""
    if unresolved := [path for path in conflicts() if path != LOCK]:
        msg = "resolve and add these files:" + "".join(f"\n  {display_path(path)}" for path in unresolved)
        raise MergeConflictError(msg)
    # The script adds its own changes of the manifests, which would add the changes of a person that are not added with
    # them. The lock file is replaced.
    unstaged = [display_path(path) for path in fields(git("diff", "--name-only", "-z", "--", MANIFESTS))]
    require_none("add or undo the changes of these files that are not added:", unstaged)
    # A merge of several commits at once, as `git merge` makes of several branches, would commit all of them, and only
    # the first is checked.
    heads = git_path("MERGE_HEAD").read_text(**UTF8).split()
    if len(heads) != 1:
        msg = f"the merge in progress has {len(heads)} sources, and the script merges one"
        raise MergeError(msg)
    source = git("rev-parse", "MERGE_HEAD")
    # The target the merge was made from, which `git merge` and the script both keep, also after a run that stopped.
    head = git("rev-parse", "ORIG_HEAD")
    moved(head)
    # The merge that the commit takes, with the changes of the script: the one this run started, or the one a person
    # resolved, before any step that takes time, in which a change could be staged.
    resolved = started or staged_tree()
    with worktrees(head, merge_base(head, source), source) as (target_root, base_root, source_root):
        target = snapshot(target_root, "HEAD")
        base = snapshot(base_root, "the merge base")
        merged = snapshot(source_root, "MERGE_HEAD")
        # Also for a merge in progress that the script did not start, such as one of `git merge`.
        check_lines(release_version(target.versions), release_version(merged.versions), "MERGE_HEAD")
        # Each crate whose version the source changed gets the next pre-release of the higher of its two versions, so
        # that it is not lower than either. A crate that both lines added since the merge base, as by a backport, counts
        # as changed when their versions differ. It is set in a checkout of the target, and bumped there in one call, so
        # that the version of the workspace is bumped once.
        changed = sorted(
            name
            for name, version in merged.versions.items()
            if name in target.versions and base.versions.get(name, target.versions[name]) != version
        )
        final = target.versions
        if changed:
            top = highest(target.versions, merged.versions)
            set_versions(target_root, {name: top[name] for name in changed})
            set_version(target_root, changed, "--bump", "alpha")
            final = crate_versions(target_root, "HEAD")
    # The merge left each crate at the higher of its two versions, and the final one is that, or the next pre-release of
    # it, so it only needs to be raised, which `cargo set-version` does at the line of the version, and a run with
    # --continue finds it done. A version that is higher, as one that a person set while resolving a conflict, or one
    # that a crate inherits from the workspace since the source switched it, is not lowered, and the run stops for a
    # person to set it.
    current = crate_versions(Path(), "the work tree")
    # A resolution that removed or renamed the release would commit the merge without it.
    release_version(current)
    higher = [
        name
        for name, version in sorted(final.items())
        if Version.parse(current.get(name, version)) > Version.parse(version)
    ]
    if higher:
        found = ", ".join(f"`{name}` {current[name]}" for name in higher)
        wanted = ", ".join(f"`{name}` {final[name]}" for name in higher)
        msg = f"the work tree has higher versions than the merge gives, {found}; set them to {wanted}"
        raise MergeError(msg)
    # Version checks read only the manifests. Keep a person's lock file resolution until those checks pass, then
    # start dependency resolution from the target's lock file.
    git("checkout", "HEAD", "--", LOCK)
    # Before `cargo set-version`, which resolves the dependencies too, for the error that names the cause, and before
    # the replay of the lock file, which starts from it.
    try:
        resolve_lock()
        if any(current.get(name) != version for name, version in final.items()):
            set_versions(Path(), final)
    finally:
        # The changes are added as they are made, so that `git merge --abort` can undo them, also after an interrupt.
        stage()
    # Crates that inherit the version of the workspace, and that the merge gives different versions, as after a
    # resolution that made them inherit it, all end at the highest of them. A crate that the merge or a resolution
    # removed has no version to check.
    current = crate_versions(Path(), "the work tree")
    differ = [
        f"`{name}` {current[name]} → {final[name]}"
        for name in sorted(final.keys() & current.keys())
        if current[name] != final[name]
    ]
    message = (
        "the work tree has other versions than the merge gives, as when crates that it gives different versions inherit"
        " the version of the workspace; give them these versions:"
    )
    require_none(message, differ)
    lines = [
        f"`{name}` {version} → {final[name]}"
        for name, version in sorted(target.versions.items())
        if name != PACKAGE and final[name] != version
    ]
    old, new = release_version(target.versions), release_version(final)
    updated, skipped = replay_lock(target.packages, base.packages, merged.packages)
    own_changes(resolved)
    return Resolution(head, old, new, lines, updated, skipped)


def line_name(source: str) -> str:
    """Return the name of the line that a ref names, without the remote of a remote-tracking one."""
    full = (try_output("git", "rev-parse", "--symbolic-full-name", source, quiet=True) or "").strip()
    # A name of a remote can have a slash in it, so the longest one that the ref starts with is the remote.
    for remote in sorted(git("remote").split(), key=len, reverse=True):
        if full.startswith(prefix := f"{REMOTE_REF}{remote}/"):
            return full.removeprefix(prefix)
    return source


def check_route(source: str, name: str, target: str) -> None:
    """Enforce the next hop when forwarding an upstream release ref."""
    full = git("rev-parse", "--symbolic-full-name", source)
    if not full.startswith(REMOTE_REF) or (name != "stable" and not RELEASE.fullmatch(name)):
        return
    prefix = full.removesuffix(name)
    refs = git("for-each-ref", "--format=%(refname)", prefix)
    lines = [ref.removeprefix(prefix) for ref in refs.splitlines()]

    def series(ref: str) -> tuple[int, int]:
        return manifest_line(git("show", f"{ref}:{MANIFEST}"))

    try:
        hops = destinations(name, lines, lambda line: series(prefix + line))
        if hops and hops[0] == target:
            base = prefix + target
            if succeeds("git", "merge-base", "--is-ancestor", base, "HEAD") and series("HEAD") == series(base):
                return
            msg = f"prepare this merge on a checkout based on {base} and on its release line"
            raise MergeError(msg)
    except (KeyError, ValueError) as error:
        msg = f"cannot determine the forward-merge route of {name}: {error}"
        raise MergeError(msg) from error
    msg = f"{name} must be forwarded to {hops[0] if hops else 'no further release line'} before {target}"
    raise MergeError(msg)


def source_name(source: str, target: str, label: str | None, *, resume: bool) -> str:
    """Name the source and check its route when it is an upstream ref."""
    name = line_name(source)
    if not resume:
        check_route(source, name, target)
    return label or name


def git_path(name: str) -> Path:
    """Return the path of a file or a directory of git's own, which can be one of the main worktree."""
    # One for each call, since the path can have any character in it, such as a line separator.
    return Path(git("rev-parse", "--git-path", name))


def pending_operation() -> str | None:
    """Return the name of a cherry-pick, a revert, a rebase or a `git am` in progress, or None if there is none."""
    # The refs are looked up through git, since a ref backend such as reftable keeps them out of files.
    for ref, name in (("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert")):
        if succeeds("git", "rev-parse", "--verify", "--quiet", ref):
            return name
    # A sequence of them keeps its state in a directory, also between the steps, which set no ref.
    if git_path("sequencer").exists():
        return "cherry-pick or revert"
    if git_path("rebase-merge").exists():
        return "rebase"
    # A `git am` keeps its state in the directory of a rebase that applies patches, with a file that tells them apart.
    if (applying := git_path("rebase-apply")).exists():
        return "`git am`" if (applying / "applying").exists() else "rebase"
    return None


def merging() -> bool:
    """Return whether a merge is in progress."""
    return succeeds("git", "rev-parse", "--verify", "--quiet", "MERGE_HEAD")


def commit_merge(message: str, head: str, person: dict[str, str]) -> None:
    """Commit the merge on the target at a commit, with the environment of the person, or exit with the error."""
    if passes("git", "commit", "--quiet", "--file", "-", cwd=Path(), stdin=message, env=person):
        return
    # Git can fail after it made the commit, as when it cannot write the index, and the merge is then done.
    msg = "error: `git commit` failed"
    if merging():
        msg = f"{msg}\n{CONTINUE}"
    elif (made := (try_output("git", "rev-parse", "HEAD") or "").strip()) not in {"", head}:
        msg = f"{msg} after it made the merge commit {made[:12]}, which needs a check"
    warn(msg)
    sys.exit(1)


def main() -> None:
    """Merge the source into the current branch."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("source", help="the line to merge, such as release/X.Y or origin/release/X.Y")
    parser.add_argument("--source-name", help="name to display when the source is a pinned revision")
    parser.add_argument("--into", required=True, help="the name of the target line, such as develop")
    parser.add_argument("--continue", dest="resume", action="store_true", help="finish a merge after manual resolution")
    args = parser.parse_args()
    try:
        # Variables that locate a repository, as git sets them for a hook, would point the commands in the temporary
        # worktrees at the repository of the caller.
        kept = env()
        os.environ.clear()
        os.environ.update(kept)
        # The hooks of the repository run for the commit of the merge, which is the work of a person, and not for the
        # steps of the script. Git takes the setting as it takes `git -c`, after all the others, also those of a caller.
        person = dict(os.environ)
        given = os.environ.get("GIT_CONFIG_PARAMETERS", "")
        os.environ["GIT_CONFIG_PARAMETERS"] = f"{given} 'core.hooksPath'='{os.devnull}'".lstrip()
        # The paths that git reports, and those of the files the script edits, are relative to the top of the work
        # tree.
        os.chdir(git("rev-parse", "--show-toplevel"))
        name = source_name(args.source, args.into, args.source_name, resume=args.resume)
        started = None
        if args.resume:
            # The line may have moved on since the merge started, as after a fetch.
            if not merging() or not succeeds("git", "merge-base", "--is-ancestor", "MERGE_HEAD", args.source):
                parser.error(f"--continue needs a merge of {args.source} in progress")
        else:
            if merging():
                parser.error("finish the merge in progress first")
            # The commit of the merge would end such an operation, which can stop with nothing to commit.
            if pending := pending_operation():
                parser.error(f"finish the {pending} in progress first")
            if succeeds("git", "merge-base", "--is-ancestor", args.source, "HEAD"):
                warn(f"{args.source} is already merged")
                return
            # The script replaces the manifest and the lock file, and commits what is staged.
            if not succeeds("git", "diff", "--quiet") or not succeeds("git", "diff", "--cached", "--quiet"):
                parser.error("commit or stash the local changes first")
            started = start(args.source, name)
        resolution = resolve(started)
        # Right before the commit, which would otherwise have a commit made meanwhile as its parent.
        moved(resolution.head)
        text = summary(name, args.into, resolution)
        # The commit can wait, as for a hook or a signature, where it can be interrupted too.
        commit_merge(f"build: merge {name} into {args.into}\n\n{text}", resolution.head, person)
        print(text, end="")
    except MergeError as error:
        # A merge that did not start leaves nothing to go on with.
        warn(f"error: {error}" + (f"\n{CONTINUE}" if merging() else ""))
        sys.exit(CONFLICT_EXIT if isinstance(error, MergeConflictError) else 1)
    except (Exception, KeyboardInterrupt):
        # An error that the script does not expect, as of a tool whose output it cannot read, or an interrupt, which
        # Python shows with its traceback, after the ways to go on with a merge it left.
        if merging():
            warn(CONTINUE)
        raise


if __name__ == "__main__":
    main()
