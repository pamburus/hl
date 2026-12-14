#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Rehearse the forward merges of a committed patch in a dedicated worktree."""

import argparse
import hashlib
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from lib.cmd import UTF8, line_buffered, warn
from lib.git import env, fields
from lib.merge.route import CONFLICT_EXIT, RELEASE, destinations, manifest_line
from lib.worktree import locked

SCRIPT = Path(__file__).resolve()
MARKER = "hl-forward-merge-rehearsal"
CARGO_CHECK = ("cargo", "check", "--workspace", "--locked")
# Used solely for synthetic commits in the rehearsal worktree.
GIT_OPTIONS = (
    ("core.hooksPath", os.devnull),
    ("commit.gpgSign", "false"),
    ("rerere.enabled", "false"),
    ("user.name", "Forward merge rehearsal"),
    ("user.email", "forward-merge@localhost"),
)


class RehearsalError(Exception):
    """A failed setup or check."""


def rehearsal_env() -> dict[str, str]:
    """Keep the caller's tooling settings and override Git settings for synthetic commits."""
    result = dict(env())
    params = result.get("GIT_CONFIG_PARAMETERS", "")
    options = " ".join(f"'{key}={value}'" for key, value in GIT_OPTIONS)
    result["GIT_CONFIG_PARAMETERS"] = f"{params} {options}".strip()
    return result


def run(root: Path, *args: str, capture: bool = False) -> subprocess.CompletedProcess[str]:
    """Run a command in the rehearsal environment."""
    return subprocess.run(args, cwd=root, env=rehearsal_env(), check=False, capture_output=capture, **UTF8)


def git(root: Path, *args: str) -> str:
    """Return Git output or report the command and its error."""
    result = run(root, "git", *args, capture=True)
    if result.returncode:
        msg = f"{shlex.join(('git', *args))} failed in {root}: {result.stderr.strip()}"
        raise RehearsalError(msg)
    return result.stdout.removesuffix("\n")


@contextmanager
def fresh_refs(root: Path, remote: str) -> Iterator[dict[str, str]]:
    """Fetch a single snapshot into private refs, without replacing remote-tracking refs or FETCH_HEAD."""
    prefix = f"refs/worktree/hl-rehearsal/{uuid4().hex}/"
    try:
        git(
            root,
            "fetch",
            "--atomic",
            "--no-tags",
            "--no-write-fetch-head",
            "--refmap=",
            "--",
            remote,
            *(f"refs/heads/{name}:{prefix}{name}" for name in ("stable", "develop", "release/*")),
        )
        yield {
            name.removeprefix(prefix): revision
            for entry in git(root, "for-each-ref", "--format=%(refname) %(objectname)", prefix).splitlines()
            for name, revision in (entry.split(),)
        }
    finally:
        for ref in git(root, "for-each-ref", "--format=%(refname)", prefix).splitlines():
            git(root, "update-ref", "-d", ref)


def route(root: Path, base: str, refs: dict[str, str]) -> list[str]:
    """Compute the chain using only the revisions pinned by the fetch."""
    return destinations(base, refs, lambda name: manifest_line(git(root, "show", f"{refs[name]}:Cargo.toml")))


def worktree_marker(root: Path, worktree: Path) -> Path | None:
    """Identify a rehearsal worktree before changing or removing it."""
    if not worktree.exists():
        return None
    if worktree.is_symlink() or Path(git(worktree, "rev-parse", "--show-toplevel")).resolve() != worktree:
        msg = f"refusing to use {worktree}: expected a rehearsal worktree"
        raise RehearsalError(msg)
    marker = Path(git(worktree, "rev-parse", "--absolute-git-dir")) / MARKER
    if (
        not marker.is_file()
        or marker.read_text(encoding="utf-8") != str(root)
        or run(worktree, "git", "symbolic-ref", "--quiet", "HEAD", capture=True).returncode != 1
    ):
        msg = f"refusing to use {worktree}: expected a detached rehearsal worktree owned by {root}"
        raise RehearsalError(msg)
    return marker


def prepare(root: Path, tree: Path, revision: str) -> None:
    """Create or reset the rehearsal, keeping ignored build artifacts."""
    if worktree_marker(root, tree) is None:
        tree.parent.mkdir(parents=True, exist_ok=True)
        tool = "coworktree" if shutil.which("git-coworktree") else "worktree"
        git(root, tool, "add", "--detach", "--", str(tree), revision)
        try:
            marker = Path(git(tree, "rev-parse", "--absolute-git-dir")) / MARKER
            marker.write_text(str(root), encoding="utf-8")
        except (OSError, RehearsalError):
            removal = run(root, "git", "worktree", "remove", "--force", str(tree), capture=True)
            if removal.returncode:
                warn(f"Could not remove the uninitialized worktree {tree}: {removal.stderr.strip()}")
            raise
    reset(tree, revision)


def reset(tree: Path, revision: str) -> None:
    """Discard tracked and unignored changes and reset to a pinned commit."""
    git(tree, "reset", "--hard")
    git(tree, "clean", "-ffd")
    git(tree, "checkout", "--detach", "--force", revision)


def warn_conflict(source: str, target: str) -> None:
    """Report which checks a conflict prevents."""
    warn(f"Warning: {source} → {target} needs manual conflict resolution.")
    warn("Checks for this destination and all later destinations were skipped.")


def land(tree: Path, base: str, revision: str) -> bool:
    """Integrate the pinned PR revision with its fresh base."""
    result = run(tree, "git", "merge", "--no-ff", "--no-edit", "--", revision)
    if not result.returncode:
        return True
    paths = fields(git(tree, "diff", "--name-only", "--diff-filter=U", "-z"))
    if result.returncode == 1 and paths:
        warn_conflict(f"PR {revision}", base)
        return False
    msg = f"landing PR {revision} on {base} failed (git merge exited {result.returncode})"
    raise RehearsalError(msg)


def destination_checks(tree: Path, target: str, *, hosted: bool) -> tuple[tuple[str, ...], ...]:
    """Select checks exposed by the destination's tooling."""
    # A rehearsal worktree lives below the main checkout. Do not let just search
    # upwards and run a recipe from that checkout when the destination has no justfile.
    justfile = next((name for name in ("justfile", "Justfile", ".justfile") if (tree / name).is_file()), None)
    if justfile is None:
        if hosted:
            print(f"{target}: skipped just lint-python because the destination has no justfile")
            return (CARGO_CHECK,)
        msg = f"cannot run just ci on {target}: the destination has no justfile"
        raise RehearsalError(msg)
    just = ("just", "--justfile", justfile, "--working-directory", ".")
    if not hosted:
        return ((*just, "ci"),)
    recipes = run(tree, *just, "--summary", capture=True)
    if recipes.returncode:
        msg = f"could not list {target}'s just recipes: {recipes.stderr.strip()}"
        raise RehearsalError(msg)
    if "lint-python" in recipes.stdout.split():
        return CARGO_CHECK, (*just, "lint-python")
    print(f"{target}: skipped just lint-python because the destination has no lint-python recipe")
    return (CARGO_CHECK,)


def rehearse(tree: Path, base: str, hops: list[str], refs: dict[str, str], *, hosted: bool) -> None:
    """Merge the previous simulated result into each pinned destination and run its checks."""
    for target in hops:
        source = git(tree, "rev-parse", "HEAD")
        reset(tree, refs[target])
        print(f"Rehearsing {base} ({source}) → {target} ({refs[target]})")
        result = run(
            tree,
            "uv",
            "run",
            "--script",
            str(SCRIPT.with_name("forward-merge.py")),
            source,
            "--source-name",
            base,
            "--into",
            target,
        )
        if result.returncode == CONFLICT_EXIT:
            warn_conflict(base, target)
            return
        if result.returncode:
            msg = f"preparing {base} → {target} failed (forward-merge.py exited {result.returncode})"
            raise RehearsalError(msg)
        revision = git(tree, "rev-parse", "HEAD")
        for command in destination_checks(tree, target, hosted=hosted):
            command_text = shlex.join(command)
            print(f"{target} ({revision}): {command_text}")
            check = run(tree, *command)
            if check.returncode:
                msg = (
                    f"check failed on {target} at {revision}: {command_text} (exit {check.returncode}).\n"
                    f"Compare the same check on the pinned destination {refs[target]} if attribution is unclear. "
                    f"Rework the patch to pass on its original base and {target}."
                )
                raise RehearsalError(msg)
            print(f"{target} ({revision}): {command_text} passed")
        base = target


def main() -> int:
    """Run or clean up the rehearsal associated with this checkout."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", nargs="?", help="upstream PR base")
    parser.add_argument("--remote", default="origin", help="remote that holds the PR base and destination branches")
    parser.add_argument("--revision", default="HEAD", help="committed PR revision to rehearse")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cleanup", action="store_true", help="remove this checkout's rehearsal worktree")
    mode.add_argument("--hosted", action="store_true", help="run only the hosted quick checks")
    mode.add_argument("--route", action="store_true", help="print the route from fresh upstream refs")
    args = parser.parse_args()
    if args.cleanup != (args.base is None):
        parser.error("supply the PR base or --cleanup")
    if args.base and args.base not in {"stable", "develop"} and not RELEASE.fullmatch(args.base):
        parser.error(f"unsupported PR base: {args.base}")

    line_buffered()
    try:
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel")).resolve()
        if args.route:
            with fresh_refs(root, args.remote) as refs:
                print("\n".join(route(root, args.base, refs)))
            return 0
        common = Path(git(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        main_tree = Path(fields(git(root, "worktree", "list", "--porcelain", "-z"))[0].removeprefix("worktree "))
        key = hashlib.sha256(os.fsencode(root)).hexdigest()[:12]
        tree = main_tree / ".worktrees" / f"{root.name}-forward-merge-check-{key}"
        with locked(common / f"{MARKER}-{key}.lock"):
            if args.cleanup:
                if worktree_marker(root, tree):
                    git(root, "worktree", "remove", "--force", str(tree))
                return 0
            revision = git(root, "rev-parse", "--verify", "--end-of-options", f"{args.revision}^{{commit}}")
            with fresh_refs(root, args.remote) as refs:
                hops = route(root, args.base, refs)
                if not hops:
                    print(f"{args.base} has no forward-merge destinations")
                    return 0
                prepare(root, tree, refs[args.base])
                if land(tree, args.base, revision):
                    rehearse(tree, args.base, hops, refs, hosted=args.hosted)
    except (OSError, ValueError, KeyError, RehearsalError) as error:
        warn(f"Forward merge rehearsal failed: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
