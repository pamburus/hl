#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Compares the benchmarks of the working tree with those of the commit where it forked from a base revision.

Usage:
  bench-compare.py [--base REV] [--reuse-base] [-- CRITERION-ARGS...]

Runs the benchmarks of the base revision (origin/develop by default) in its worktree, which the worktrees of the clone
share (see lib/worktree.py), saving them as a criterion baseline. Then runs those of the working tree, compared with
that baseline. Benchmarks the base does not have are measured without a comparison. The reference benchmarks, which
measure third-party code and language or library primitives, are skipped. Criterion arguments, such as a benchmark
filter, apply to both runs.

Each run of the base benchmarks is also stored in the git common directory, keyed by the base commit, a hash of the
benchmark executable and the criterion arguments. With --reuse-base, or with HL_BENCH_REUSE_BASE set, a stored run with
the same key is used instead of running the base benchmarks again. Stored runs older than 14 days are removed.

One comparison runs at a time in the clone, another one fails right away.
"""

import argparse
import fcntl
import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from lib import git, worktree
from lib.cmd import UTF8
from lib.jsonl import records

LOCK = "hl-bench-compare.lock"
BASELINE = "bench-compare-base"
STORE = "hl-bench-compare"
# Ages under this many hours are given in hours, longer ones in days.
MAX_HOURS = 48


def bench(src: Path, env: dict[str, str], *args: str) -> None:
    """Run the benchmarks of a source directory, exiting if they fail."""
    proc = subprocess.run(["cargo", "bench", "--locked", "--bench=bench", "--", *args], check=False, cwd=src, env=env)
    if proc.returncode != 0:
        sys.exit(proc.returncode)


def executable(src: Path, env: dict[str, str]) -> Path:
    """Build the benchmarks of a source directory, and return their executable."""
    cmd = ["cargo", "bench", "--locked", "--bench=bench", "--no-run", "--message-format=json-render-diagnostics"]
    proc = subprocess.run(cmd, check=False, cwd=src, env=env, stdout=subprocess.PIPE, **UTF8)
    if proc.returncode != 0:
        sys.exit(proc.returncode)
    for msg in records(proc.stdout):
        if msg.get("reason") == "compiler-artifact" and msg["target"]["name"] == "bench" and msg.get("executable"):
            return Path(msg["executable"])
    sys.exit("cargo did not report the benchmark executable")


def key(sha: str, exe: Path, args: list[str]) -> str:
    """Return the key of a stored run of the base benchmarks.

    The executable stands for everything the build depends on, such as the toolchain, the flags and the features, and
    the arguments for which benchmarks run and how they are measured.
    """
    h = hashlib.sha256()
    with exe.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    h.update(b"\0".join(arg.encode() for arg in args))
    return f"{sha[:12]}-{h.hexdigest()[:12]}"


def baselines(root: Path) -> list[Path]:
    """Return the directories of the baseline under a criterion directory."""
    return sorted(root.rglob(BASELINE)) if root.exists() else []


def save(criterion: Path, entry: Path) -> None:
    """Store the baseline of a criterion directory as a run of the base benchmarks."""
    tmp = entry.with_name(entry.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for path in baselines(criterion):
        shutil.copytree(path, tmp / path.relative_to(criterion))
    shutil.rmtree(entry, ignore_errors=True)
    tmp.rename(entry)


def expire(store: Path) -> None:
    """Remove the stored runs older than the expiry."""
    for entry in store.iterdir() if store.exists() else []:
        if time.time() - entry.stat().st_mtime > worktree.EXPIRY:
            shutil.rmtree(entry, ignore_errors=True)


def age(entry: Path) -> str:
    """Return how long ago a run was stored, in words."""
    hours = (time.time() - entry.stat().st_mtime) / 3600
    if hours < 1:
        n, unit = round(hours * 60), "minute"
    elif hours < MAX_HOURS:
        n, unit = round(hours), "hour"
    else:
        n, unit = round(hours / 24), "day"
    return f"{n} {unit}" if n == 1 else f"{n} {unit}s"


def main() -> None:
    """Compare the benchmarks."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    ap.add_argument("--base", default="origin/develop", help="compare with where HEAD forked from this revision")
    ap.add_argument(
        "--reuse-base",
        action="store_true",
        default=bool(os.environ.get("HL_BENCH_REUSE_BASE")),
        help="use a stored run of the base benchmarks with the same key, if any",
    )
    ap.add_argument("args", nargs="*", help="criterion arguments for both runs, after --, such as a benchmark filter")
    opts = ap.parse_args()

    # Runs in worktrees of one clone would skew each other's timings, and runs in one worktree would share its results.
    with (worktree.common_dir() / LOCK).open("w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("another bench-compare is running in this clone")

        sha = worktree.git("merge-base", "HEAD", opts.base)

        # Both runs keep their results with those of the working tree, so that it is compared with the baseline the base
        # saved. The baseline of an earlier run is removed, so that benchmarks this run leaves out are not compared with
        # another base.
        criterion = worktree.head_target_dir() / "criterion"
        env = dict(git.env(), CRITERION_HOME=str(criterion), HL_BENCH_NO_REFERENCE="1")
        store = worktree.common_dir() / STORE

        # The benchmarks of the base run in the target directory the bases share, so under its lock, while no other
        # base builds there.
        def run_base(src: Path, target: Path) -> None:
            base_env = dict(env, CARGO_TARGET_DIR=str(target))
            entry = store / key(sha, executable(src, base_env), opts.args)
            if opts.reuse_base and entry.exists():
                print(f"reusing the benchmarks of the base, {sha}, run {age(entry)} ago", flush=True)
                shutil.copytree(entry, criterion, dirs_exist_ok=True)
                return
            print(f"running the benchmarks of the base, {sha}", flush=True)
            bench(src, base_env, f"--save-baseline={BASELINE}", *opts.args)
            save(criterion, entry)

        with worktree.checkout(sha) as (src, _):
            for path in baselines(criterion):
                shutil.rmtree(path)
            expire(store)
            worktree.build(src, sha, run_base)
        print("running the benchmarks of the working tree, compared with the base", flush=True)
        bench(worktree.ROOT, env, f"--baseline-lenient={BASELINE}", *opts.args)


if __name__ == "__main__":
    main()
