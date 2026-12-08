"""Merge competing dependency pins independently of their file formats."""

import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from lib.cmd import UTF8

type VersionOrder = Callable[[str, str, str], int]

MAX_MERGE_CONFLICT_STATUS = 127


@dataclass(frozen=True)
class Pin:
    """One version and the text that must move together with it."""

    name: str
    version: str
    value: str
    identity: tuple[str, ...] = ()


@dataclass(frozen=True)
class PinLine:
    """The fixed text and independently replaceable pins of a source line."""

    identity: tuple[str, ...]
    scheme: str
    parts: tuple[str, ...]
    pins: tuple[Pin, ...]


@dataclass(frozen=True)
class Site:
    """A pin and its position in one file revision."""

    pin: Pin
    row: int
    start: int

    @property
    def end(self) -> int:
        """Return the end of the version and any coupled text."""
        return self.start + len(self.pin.value)


type PinKey = tuple[str, tuple[str, ...], tuple[str, ...]]


def whole_line(name: str, identity: tuple[str, ...], version: str, line: str, scheme: str = "semver") -> PinLine:
    """Describe one pin whose entire source line must be kept together."""
    return PinLine(identity, scheme, ("", ""), (Pin(name, version, line),))


def newer_pin(base: Pin, target: Pin, source: Pin, scheme: str, order: VersionOrder) -> Pin | None:
    """Select a one-sided edit or the newer of two competing version updates."""
    if source in (target, base):
        return target
    if target == base:
        return source
    prefixes = {pin.version.startswith("v") for pin in (base, target, source)}
    if len(prefixes) != 1 or base.version in (target.version, source.version):
        return None
    try:
        comparison = order(scheme, target.version, source.version)
    except ValueError:
        return None
    if comparison == 0:
        return None
    return target if comparison > 0 else source


def pin_sites(pins: dict[int, PinLine]) -> dict[PinKey, Site]:
    """Index version spans by stable dependency identity, ignoring ambiguous occurrences."""
    found: dict[PinKey, list[Site]] = {}
    for index, line in pins.items():
        start = 0
        for prefix, pin in zip(line.parts[:-1], line.pins, strict=True):
            start += len(prefix)
            key = (line.scheme, pin.identity, ()) if pin.identity else (line.scheme, line.identity, line.parts)
            found.setdefault(key, []).append(Site(pin, index, start))
            start += len(pin.value)
    return {key: sites[0] for key, sites in found.items() if len(sites) == 1}


@dataclass(frozen=True)
class MergedFile:
    """Git's merged content and whether any conflicting text remains."""

    text: str
    conflicted: bool


def remerge(contents: list[str], labels: tuple[str, str]) -> MergedFile | None:
    """Let Git merge the normalized text and retain markers around other conflicts."""
    with tempfile.TemporaryDirectory() as tmp:
        base, target, source = [Path(tmp, side) for side in ("base", "target", "source")]
        for path, content in zip((base, target, source), contents, strict=True):
            path.write_bytes(content.encode(**UTF8))
        args = ["git", "merge-file", "--stdout", "--diff3", "-L", labels[0], "-L", "merge base", "-L", labels[1]]
        result = subprocess.run([*args, str(target), str(base), str(source)], capture_output=True, check=False)
    # Git caps the exit status counting remaining conflicts. On failure preserve
    # the original Git merge tree instead of installing partial output.
    if 0 <= result.returncode <= MAX_MERGE_CONFLICT_STATUS and not result.stderr:
        return MergedFile(result.stdout.decode(**UTF8), result.returncode != 0)
    return None


def apply_pins(lines: list[str], edits: list[tuple[Site, Pin]]) -> str:
    """Apply edits from right to left so the positions remain valid."""
    for site, pin in sorted(edits, key=lambda item: (item[0].row, item[0].start), reverse=True):
        line = lines[site.row]
        lines[site.row] = line[: site.start] + pin.value + line[site.end :]
    return "".join(lines)


def resolve_pin_conflicts(
    contents: tuple[str, str, str],
    indexes: tuple[dict[int, PinLine], dict[int, PinLine], dict[int, PinLine]],
    order: VersionOrder,
    labels: tuple[str, str],
) -> tuple[MergedFile | None, list[str]]:
    """Normalize independent pins, then let Git merge surrounding changes."""
    base, target, source = map(pin_sites, indexes)
    base_lines, target_lines, source_lines = (text.splitlines(keepends=True) for text in contents)
    base_edits: list[tuple[Site, Pin]] = []
    target_edits: list[tuple[Site, Pin]] = []
    source_edits: list[tuple[Site, Pin]] = []
    report: list[str] = []
    for key in sorted(base.keys() & target.keys() & source.keys()):
        before, left, right = base[key], target[key], source[key]
        if left.pin == right.pin or base_lines[before.row] in (target_lines[left.row], source_lines[right.row]):
            continue
        choice = newer_pin(before.pin, left.pin, right.pin, key[0], order)
        if choice is not None:
            base_edits.append((before, choice))
            target_edits.append((left, choice))
            source_edits.append((right, choice))
            report.append(f"{choice.name}: {choice.version} (from {left.pin.version} and {right.pin.version})")
    if not report:
        return None, []
    normalized = [
        apply_pins(base_lines, base_edits),
        apply_pins(target_lines, target_edits),
        apply_pins(source_lines, source_edits),
    ]
    result = remerge(normalized, labels)
    return (None, []) if result is None else (result, report)
