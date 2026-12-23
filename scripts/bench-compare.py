#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Compares the benchmarks of the working tree with those of the commit where it forked from a base revision.

Usage:
  bench-compare.py [--base REV] [OPTIONS] [FILTER | --all]

Builds the benchmarks of the base revision (origin/develop by default) in its worktree, which the worktrees of the clone
share (see lib/worktree.py), and those of the working tree. Lists the benchmarks of both with the same filter and
environment, and matches them by name. Then measures one matched benchmark at a time, the base and the working tree back
to back, in pairs that alternate which goes first, until the change of its time is classified as slower, faster, within
noise or inconclusive (see lib/paired.py). The reference benchmarks, which measure third-party code and language or
library primitives, are skipped. Without a filter, only the pipeline benchmarks are compared, which parse and format
whole log samples, and --all compares every benchmark. The filter and the options of a run are those of criterion, with
the same names, and the script runs criterion with them itself.

Writes a concise report of the changes beyond the noise threshold, and the details of every benchmark, with all the
timings, to the output directory, after each benchmark.

One comparison runs at a time in the clone, another one fails right away.
"""

import argparse
import json
import math
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from lib import git, paired, worktree
from lib.cmd import UTF8
from lib.jsonl import records

LOCK = "hl-bench-compare.lock"
REPORT = "report.md"
DETAILS = "details.json"
# The criterion filter of the default selection: the benchmarks of the whole pipeline, from parsing to formatting.
PIPELINE = "^ws:hl:combined/"


@dataclass(frozen=True)
class Build:
    """A benchmark executable, the source directory it runs in, as cargo bench runs it, and its environment."""

    exe: Path
    src: Path
    env: dict[str, str]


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


def run(build: Build, *args: str, home: str | None = None) -> str:
    """Run a benchmark executable in benchmark mode and return its output, exiting with its output if it fails.

    With a home, criterion keeps its results there.
    """
    env = dict(build.env, CRITERION_HOME=home) if home else build.env
    cmd = [str(build.exe), "--bench", *args]
    proc = subprocess.run(cmd, check=False, cwd=build.src, env=env, capture_output=True, **UTF8)
    if proc.returncode != 0:
        print(proc.stdout, end="")
        print(proc.stderr, end="", file=sys.stderr)
        sys.exit(proc.returncode)
    return proc.stdout


def cases(build: Build, selection: str | None) -> list[str]:
    """Return the names of the benchmarks of a build that a criterion filter selects, or of all of them without one.

    The terse format of the listing is the one of the libtest harness, which tools read: a line for each benchmark. The
    filter follows --, so that criterion takes it as the filter even when it starts with a dash, and so does a name.
    """
    suffix = ": benchmark"
    lines = run(build, "--list", "--format=terse", "--", *([selection] if selection else [])).splitlines()
    return [line.removesuffix(suffix) for line in lines if line.endswith(suffix)]


def measure(build: Build, options: list[str], name: str) -> float:
    """Run one benchmark of a build with criterion options and return its median time of an iteration, in nanoseconds.

    Each run has a criterion directory of its own, so that it is not compared with an earlier one.
    """
    with tempfile.TemporaryDirectory(prefix="hl-bench-compare-") as home:
        run(build, "--noplot", *options, "--exact", "--", name, home=home)
        found = sorted(Path(home).rglob("new/estimates.json"))
        if len(found) != 1:
            sys.exit(f"expected the estimates of one benchmark for {name}, found {len(found)}")
        estimates = json.loads(found[0].read_text(encoding="utf-8"))
    return float(estimates["median"]["point_estimate"])


def percent(value: float) -> str:
    """Return a signed percentage with two decimal places."""
    return f"{value * 100:+.2f}%"


def estimated(est: paired.Estimate) -> str:
    """Return an estimated change with its confidence interval."""
    return f"{percent(est.change)} [{percent(est.low)}, {percent(est.high)}]"


def progress(index: int, total: int) -> Callable[[paired.Case], None]:
    """Return a function that prints the estimate of a case after each round."""

    def show(case: paired.Case) -> None:
        verdict = case.estimate.verdict or "measuring"
        print(
            f"[{index}/{total}] {case.name}: {len(case.pairs)} pairs, {estimated(case.estimate)}, {verdict}", flush=True
        )

    return show


def summary(done: list[paired.Case]) -> str:
    """Return the benchmarks the report leaves out, by classification, with their estimates."""
    lines = []
    for verdict in (paired.Verdict.NOISE, paired.Verdict.INCONCLUSIVE):
        omitted = [c for c in done if c.estimate.verdict == verdict]
        lines += [f"{verdict}: {len(omitted)}", *(f"  {estimated(c.estimate)} {c.name}" for c in omitted)]
    return "\n".join([*lines, ""])


def report(sha: str, policy: paired.Policy, done: list[paired.Case], planned: int) -> str:
    """Return the concise report: the changes beyond the noise threshold, positive when slower.

    Until every planned benchmark is compared, the report says it is incomplete.
    """
    lines = [
        "# Benchmark comparison" + ("" if len(done) == planned else " (incomplete)"),
        "",
        f"Base `{sha}`, changes of the elapsed time beyond the noise threshold of {policy.threshold * 100:.2f}%.",
        f"Compared {len(done)} of {planned} benchmarks.",
        "",
    ]
    counts = [f"{sum(c.estimate.verdict == v for c in done)} {v}" for v in paired.Verdict]
    lines += [f"Classified: {', '.join(counts)}.", ""]
    changed = [c for c in done if c.estimate.verdict in {paired.Verdict.SLOWER, paired.Verdict.FASTER}]
    if not changed:
        return "\n".join([*lines, "No changes.", ""])
    lines += ["| Change | Benchmark |", "| ---: | --- |"]
    lines += [f"| {percent(c.estimate.change)} | `{c.name}` |" for c in changed]
    return "\n".join([*lines, ""])


def details(
    sha: str, policy: paired.Policy, done: list[paired.Case], planned: int, only: dict[str, list[str]]
) -> dict[str, Any]:
    """Return the details of the comparison, with the timings and the estimates of every case."""

    def case(c: paired.Case) -> dict[str, Any]:
        timings = [dict(asdict(p), ratio=p.ratio) for p in c.pairs]
        # JSON has no infinity, which an interval too wide for floats has.
        est = {k: None if isinstance(v, float) and not math.isfinite(v) else v for k, v in asdict(c.estimate).items()}
        return {"name": c.name, "pairs": len(c.pairs), **est, "timings": timings}

    return {
        "base": sha,
        "policy": asdict(policy),
        "unit": "ns",
        "planned": planned,
        "complete": len(done) == planned,
        "only_in_base": only["base"],
        "only_in_candidate": only["candidate"],
        "cases": [case(c) for c in done],
    }


def write(out: Path, name: str, text: str) -> None:
    """Write a file of the output directory atomically, so that an interrupted run leaves the last complete one."""
    tmp = out / f".{name}.tmp"
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(out / name)


def seconds(text: str) -> float:
    """Parse a number of seconds that criterion takes: at least a nanosecond, and with whole seconds in 64 bits."""
    value = float(text)
    if not 1e-9 <= value < 2**64:  # noqa: PLR2004 # Criterion's limits.
        msg = f"not from a nanosecond to 2^64 seconds: {text}"
        raise argparse.ArgumentTypeError(msg)
    return value


def sample_size(text: str) -> int:
    """Parse a sample size that criterion takes: at least 10, and an unsigned integer of the platform's size."""
    value = int(text)
    if not 10 <= value <= 2 * sys.maxsize + 1:  # noqa: PLR2004 # Criterion's limits.
        msg = f"not from 10 to {2 * sys.maxsize + 1}: {text}"
        raise argparse.ArgumentTypeError(msg)
    return value


def parse() -> tuple[argparse.Namespace, paired.Policy]:
    """Parse the command line."""
    defaults = paired.Policy()
    ap = argparse.ArgumentParser(
        description=(__doc__ or "").partition("\n")[0],
        allow_abbrev=False,
    )
    ap.add_argument("--base", default="origin/develop", help="compare with where HEAD forked from this revision")
    ap.add_argument(
        "filter",
        nargs="?",
        metavar="FILTER",
        help=f"criterion filter, a regular expression, of the benchmarks to compare (default: {PIPELINE})",
    )
    ap.add_argument("--all", action="store_true", help="compare every benchmark, instead of the pipeline ones")
    ap.add_argument("--warm-up-time", type=seconds, help="criterion's warm-up time of each run, in seconds")
    ap.add_argument("--measurement-time", type=seconds, help="criterion's measurement time of each run, in seconds")
    ap.add_argument("--sample-size", type=sample_size, help="criterion's sample size of each run, at least 10")
    ap.add_argument(
        "--threshold",
        type=float,
        default=defaults.threshold * 100,
        help="practical noise threshold, in percent of the base time (default: %(default)s)",
    )
    ap.add_argument(
        "--confidence",
        type=float,
        default=defaults.confidence,
        help="confidence level of a classification over all its checks (default: %(default)s)",
    )
    ap.add_argument(
        "--min-pairs",
        type=int,
        default=defaults.min_pairs,
        help="pairs before the first check, even (default: %(default)s)",
    )
    ap.add_argument(
        "--max-pairs",
        type=int,
        default=defaults.max_pairs,
        help="most pairs of a benchmark, even (default: %(default)s)",
    )
    ap.add_argument(
        "--max-seconds",
        type=float,
        default=defaults.max_seconds,
        help="most seconds to spend on a benchmark, then it stops after the current round (default: %(default)s)",
    )
    ap.add_argument(
        "--output",
        type=Path,
        default=worktree.head_target_dir() / "bench-compare",
        help=f"directory of {REPORT} and {DETAILS} (default: bench-compare in the target directory)",
    )
    opts = ap.parse_args()
    if opts.all and opts.filter is not None:
        ap.error("--all takes no filter")
    # An empty filter selects every benchmark.
    opts.filter = "" if opts.all else PIPELINE if opts.filter is None else opts.filter
    given = {
        "--warm-up-time": opts.warm_up_time,
        "--measurement-time": opts.measurement_time,
        "--sample-size": opts.sample_size,
    }
    # Each value goes to criterion as given, an integer as it is and seconds in full.
    opts.criterion = [f"{name}={value}" for name, value in given.items() if value is not None]
    try:
        policy = paired.Policy(
            threshold=opts.threshold / 100,
            confidence=opts.confidence,
            min_pairs=opts.min_pairs,
            max_pairs=opts.max_pairs,
            max_seconds=opts.max_seconds,
        )
    except ValueError as error:
        ap.error(str(error))
    return opts, policy


def main() -> None:
    """Compare the benchmarks."""
    opts, policy = parse()

    # Runs in worktrees of one clone would skew each other's timings.
    with ExitStack() as held:
        try:
            held.enter_context(worktree.locked(worktree.common_dir() / LOCK, wait=False))
        except BlockingIOError:
            sys.exit("another bench-compare is running in this clone")
        sha = worktree.git("merge-base", "HEAD", opts.base)
        env = dict(git.env(), HL_BENCH_NO_REFERENCE="1")

        with tempfile.TemporaryDirectory(prefix="hl-bench-compare-") as tmp:
            # Each executable is copied out of its target directory, so that a build there while the benchmarks run,
            # such as another base or an edit of the working tree, does not change what is measured. The base builds
            # in the target directory the bases share, so under its lock, while no other base builds there.
            def keep(exe: Path, revision: paired.Revision) -> Path:
                (Path(tmp) / revision).mkdir()
                return Path(shutil.copy2(exe, Path(tmp) / revision / exe.name))

            print(f"building the benchmarks of the base, {sha}", flush=True)
            with worktree.checkout(sha) as (src, _):
                exe = worktree.build(src, sha, lambda s, t: executable(s, dict(env, CARGO_TARGET_DIR=str(t))))
                base = Build(keep(exe, paired.Revision.BASE), src, env)
            print("building the benchmarks of the working tree", flush=True)
            head = Build(keep(executable(worktree.ROOT, env), paired.Revision.CANDIDATE), worktree.ROOT, env)
            compare(base, head, sha, opts, policy)


def compare(base: Build, head: Build, sha: str, opts: argparse.Namespace, policy: paired.Policy) -> None:
    """Measure the benchmarks both builds have, one at a time, and write the report and the details after each."""
    # The same filter and environment list the benchmarks of both builds.
    in_base, in_head = cases(base, opts.filter), cases(head, opts.filter)
    base_names, head_names = set(in_base), set(in_head)
    names = [name for name in in_head if name in base_names]
    only = {
        "base": [name for name in in_base if name not in head_names],
        "candidate": [name for name in in_head if name not in base_names],
    }
    for revision, missing in only.items():
        if missing:
            print(f"only in the {revision}, not compared: {', '.join(missing)}", flush=True)
    if not names:
        sys.exit("no benchmarks to compare: none that the filter selects is in both revisions")
    builds = {paired.Revision.BASE: base, paired.Revision.CANDIDATE: head}
    opts.output.mkdir(parents=True, exist_ok=True)
    # The results of an earlier run go first, its report before its details, so that a report never sits beside the
    # details of another run. Each save writes the details before the report.
    for name in (REPORT, DETAILS):
        (opts.output / name).unlink(missing_ok=True)
    done: list[paired.Case] = []

    def save() -> str:
        text = report(sha, policy, done, len(names))
        data = details(sha, policy, done, len(names), only)
        write(opts.output, DETAILS, json.dumps(data, indent=2, allow_nan=False) + "\n")
        write(opts.output, REPORT, text)
        return text

    text = save()
    for index, name in enumerate(names, 1):

        def one(revision: paired.Revision, name: str = name) -> float:
            return measure(builds[revision], opts.criterion, name)

        done.append(paired.compare(name, one, policy, report=progress(index, len(names))))
        text = save()
    print(f"\n{summary(done)}\ndetails: {opts.output / DETAILS}\n\n{text}", end="", flush=True)


if __name__ == "__main__":
    main()
