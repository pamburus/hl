#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Compares the number of instructions two builds of hl execute on the same inputs.

Usage:
  perf-gate.py [--base REV] [--threshold RATIO] [--repeat N] [--report-only] [--input REGEX] [--mode REGEX]
  perf-gate.py --base-hl PATH --hl PATH [...]

Builds the working tree unless --hl supplies an executable. Builds the commit where HEAD forked from the base
revision (origin/develop by default) unless --base-hl supplies an executable. The base build uses the worktree of
that commit and the shared base target directory (see lib/worktree.py). Each build runs on the same inputs in each
mode under cachegrind, with one processing thread and an empty cache unless the mode sets otherwise, as many runs at
a time as there are CPUs.
The counts repeat to within a fraction of a percent, so one run of each is enough by default.
With more runs, the medians are compared.
The check fails when the head exceeds the base by more than the threshold in any input and mode.

Valgrind runs on Linux only. Elsewhere, the script runs itself in a Docker container.
"""

import argparse
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from functools import partial
from pathlib import Path
from typing import IO, override

from lib import worktree
from lib.cmd import SHOWN, UTF8, executable

SAMPLES = ["kitchen-sink.log", "prometheus.log", "cafe.log"]
# With the Python version that the script requires, so that it runs there without uv.
IMAGE = "rust:1-trixie"
DOCKER_TARGET = Path("/target/linux")

# Arguments of each mode, and how it takes the input:
#   file: the input file
#   gz: the input file compressed with gzip
#   stdin: the input file on stdin
#   files: the input split in two files, with the records alternating between them
#   indexed: the input file, indexed by an earlier run without valgrind
MODES = {
    "cat": ([], "file"),
    "cat-threads": (["-C", "4"], "file"),
    "sort-file": (["-s"], "file"),
    "sort-files": (["-s"], "files"),
    "sort-indexed": (["-s"], "indexed"),
    "sort-gz": (["-s"], "gz"),
    "sort-stdin": (["-s"], "stdin"),
    "sort-threads": (["-s", "-C", "4"], "file"),
    "follow-stdin": (["-F"], "stdin"),
}

# One processing thread unless the mode asks for more: valgrind runs threads one at a time anyway, and the counts repeat
# more closely.
BASE_ARGS = ["--config", "-", "-P", "--color=always", "-C", "1"]

type Record = dict[str, object]


# --- inputs
#
# Inputs are made from the records in the sample directory, repeated with new timestamps until they reach the size.
# The timestamps go slightly out of order, so that sorting has work to do.


def sample_records() -> Iterator[Record]:
    """Yield the records of the samples."""
    for name in SAMPLES:
        for line in (worktree.ROOT / "sample" / name).read_text(encoding="utf-8").splitlines():
            if line.strip():
                yield json.loads(line)


def timestamp(i: int) -> str:
    """Return the timestamp of the record at an index."""
    ms = i * 10 + (i * 7919) % 13
    s, ms = divmod(ms, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"2026-01-01T{h:02}:{m:02}:{s:02}.{ms:03}Z"


def logfmt_value(v: object) -> str:
    """Return a value in logfmt, quoted where needed."""
    if isinstance(v, str):
        return v if v and re.fullmatch(r'[^\s"=]+', v) else json.dumps(v)
    return json.dumps(v)


def logfmt(record: Record, prefix: str = "") -> Iterator[str]:
    """Yield the fields of a record in logfmt, with nested objects flattened."""
    for k, v in record.items():
        if isinstance(v, dict):
            yield from logfmt(v, f"{prefix}{k}.")
        else:
            yield f"{prefix}{k}={logfmt_value(v)}"


def json_line(record: Record) -> str:
    """Return a record as a JSON line."""
    return json.dumps(record, ensure_ascii=False)


def logfmt_line(record: Record) -> str:
    """Return a record as a logfmt line."""
    return " ".join(logfmt(record))


FORMATS = {"json": json_line, "logfmt": logfmt_line}


def write_input(path: Path, fmt: str, size: int) -> None:
    """Write an input of a format and size, with a gzip copy of it and the two parts of it."""
    records = list(sample_records())
    lines: list[str] = []
    n = 0
    while n < size:
        i = len(lines)
        record = dict(records[i % len(records)])
        for key in ("ts", "time", "timestamp"):
            if key in record:
                record[key] = timestamp(i)
        lines.append(FORMATS[fmt](record) + "\n")
        n += len(lines[-1].encode())
    path.write_text("".join(lines), encoding="utf-8")
    with path.open("rb") as src, gzip.open(path.with_suffix(".log.gz"), "wb") as dst:
        shutil.copyfileobj(src, dst)
    for i, part in enumerate(input_parts(path)):
        part.write_text("".join(lines[i::2]), encoding="utf-8")


def input_parts(path: Path) -> list[Path]:
    """Return the two parts of an input."""
    return [path.with_suffix(f".{i}.log") for i in range(2)]


# --- runs


def instructions(hl: Path, mode: str, src: Path, workdir: Path) -> int:
    """Return the number of instructions that a build executes on an input in a mode."""
    cache = workdir / "cache"
    shutil.rmtree(cache, ignore_errors=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("HL_")}
    env["XDG_CACHE_HOME"] = str(cache)
    log = workdir / "valgrind.log"
    cmd = ["valgrind", "--tool=cachegrind", "--cache-sim=no", "--cachegrind-out-file=/dev/null", f"--log-file={log}"]
    args, how = MODES[mode]
    hl_cmd = [str(hl), *BASE_ARGS, *args]
    if how == "gz":
        hl_cmd.append(str(src.with_suffix(".log.gz")))
    elif how == "files":
        hl_cmd += map(str, input_parts(src))
    elif how != "stdin":
        hl_cmd.append(str(src))
    if how == "indexed":
        subprocess.run(hl_cmd, stdout=subprocess.DEVNULL, env=env, check=True)
    cmd += hl_cmd
    with ExitStack() as stack:
        stdin: IO[bytes] | int = stack.enter_context(src.open("rb")) if how == "stdin" else subprocess.DEVNULL
        proc = subprocess.run(cmd, check=False, stdin=stdin, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env)
    if proc.returncode != 0:
        msg = f"{hl} {mode}: exit code {proc.returncode}: {proc.stderr.decode(**SHOWN).strip()}"
        raise RuntimeError(msg)
    m = re.search(r"I\s+refs:\s+([\d,]+)", log.read_text(encoding="utf-8"))
    if not m:
        msg = f"{hl} {mode}: no instruction count in {log.read_text(encoding='utf-8')!r}"
        raise RuntimeError(msg)
    return int(m[1].replace(",", ""))


# --- builds


def build_environment() -> dict[str, str]:
    """Use the candidate's active Rust toolchain for both builds."""
    env = dict(os.environ)
    if "RUSTUP_TOOLCHAIN" not in env and shutil.which("rustup"):
        args = ["rustup", "show", "active-toolchain"]
        active = subprocess.check_output(args, cwd=worktree.ROOT, env=env, **UTF8)
        env["RUSTUP_TOOLCHAIN"] = active.split()[0]
    return env


def build(src: Path, target: Path, env: dict[str, str]) -> Path:
    """Build hl from a source directory into a target directory, and return the binary."""
    print(f"building {src}", flush=True)
    env = dict(env, CARGO_TARGET_DIR=str(target))
    subprocess.run(["cargo", "build", "--locked", "--release", "--bin=hl"], cwd=src, env=env, check=True)
    return target / "release" / "hl"


def build_base(src: Path, sha: str, hl: Path, env: dict[str, str], git_dir: Path | None) -> Path:
    """Copy the base build before releasing the shared target directory's lock."""
    if hl.exists():
        return hl

    target, lock = None, None
    if git_dir:
        top = DOCKER_TARGET
        top.mkdir(parents=True, exist_ok=True)
        target, lock = top / "base", top / "base.lock"

    def build_and_keep(src: Path, target: Path) -> None:
        hl.parent.mkdir(parents=True, exist_ok=True)
        tmp = hl.with_suffix(".tmp")
        shutil.copy2(build(src, target, env), tmp)
        tmp.replace(hl)

    with worktree.locked(lock) if lock else nullcontext():
        worktree.build(src, sha, build_and_keep, target=target, git_dir=git_dir)
    return hl


def docker_environment() -> dict[str, str]:
    """Keep Docker commands on one context even when the configured default changes."""
    env = dict(os.environ)
    if not env.get("DOCKER_CONTEXT") and not env.get("DOCKER_HOST"):
        env["DOCKER_CONTEXT"] = subprocess.check_output(["docker", "context", "show"], env=env, **UTF8).strip()
    return env


def docker_daemon_id(env: dict[str, str]) -> str:
    """Identify the Docker daemon that owns the container."""
    daemon = subprocess.check_output(["docker", "info", "--format", "{{.ID}}"], env=env, **UTF8).strip()
    if not daemon:
        msg = "Docker did not report a daemon ID"
        raise RuntimeError(msg)
    return daemon


def clear_docker_use(cidfile: Path) -> None:
    """Clear the recorded base use after its container has terminated."""
    cidfile.unlink(missing_ok=True)
    cidfile.with_suffix(".daemon").unlink(missing_ok=True)


def remove_docker_container(cidfile: Path, *, env: dict[str, str] | None = None) -> None:
    """Recover a recorded checkout on the Docker daemon that owns the container."""
    # The client can fail while the container is alive. Docker writes its ID before starting it.
    if cidfile.exists():
        container = cidfile.read_text(encoding="utf-8").strip()
        if container:
            daemon = cidfile.with_suffix(".daemon").read_text(encoding="utf-8")
            env = docker_environment() if env is None else env
            if docker_daemon_id(env) != daemon:
                msg = f"Cannot release the base worktree. Select Docker daemon {daemon} to remove {container}."
                raise RuntimeError(msg)
            # Force removal succeeds even if Docker already removed the container on exit.
            subprocess.run(["docker", "container", "rm", "--force", container], env=env, check=True)
    clear_docker_use(cidfile)


def in_docker(opts: argparse.Namespace, workdir: Path) -> int:
    """Run the script in a Docker container, and return its exit status.

    Linux target directories and toolchains are kept in volumes so later runs build incrementally. The base worktree
    is writable, to touch the files that changed since the base built last, and the git directory gives the changes.
    The image has no uv, and the script needs only the standard library, so it runs with the Python of the image.
    """
    if opts.hl or opts.base_hl:
        sys.exit("Use --hl or --base-hl on Linux with Valgrind. Docker requires source builds.")
    opts.base = worktree.git("merge-base", "HEAD", opts.base)
    # The container shares the source with other comparisons from this clone for its entire run.
    common = worktree.common_dir()
    env = docker_environment()
    recover = partial(remove_docker_container, env=env)
    with worktree.checkout(opts.base, recover) as (base_src, descriptor):
        cidfile = common / worktree.PENDING_USE
        cmd = ["docker", "run", "--rm", "--cidfile", str(cidfile)]
        cmd += ["-v", f"{worktree.ROOT}:/src:ro", "-v", f"{base_src}:/base"]
        cmd += ["-v", f"{common}:/git:ro"]
        cmd += ["-v", "hl-cargo-registry:/usr/local/cargo/registry", "-v", "hl-cargo-git:/usr/local/cargo/git"]
        cmd += ["-v", "hl-rustup:/usr/local/rustup", "-v", "hl-perf-gate-target:/target"]
        # Every source is mounted at /src, so Cargo needs a candidate target directory per host worktree.
        candidate = hashlib.sha256(os.fsencode(worktree.ROOT)).hexdigest()
        cmd += ["-v", f"hl-perf-gate-head-{candidate}:/candidate", "-e", "CARGO_TARGET_DIR=/candidate"]
        if opts.markdown:
            cmd += ["-v", f"{workdir.resolve()}:/report"]
        cmd += ["-w", "/src", IMAGE]
        script = "apt-get update -qq >/dev/null && apt-get install -y -qq valgrind >/dev/null"
        script += " && exec python3 scripts/perf-gate.py"
        cmd += ["bash", "-c", script + ' "$@"', "perf-gate.py", "--base-src=/base", "--base-git=/git"]
        cmd += [f"--base={opts.base}"]
        cmd += [f"--threshold={opts.threshold}", f"--repeat={opts.repeat}", f"--size={opts.size}"]
        cmd += [f"--input={opts.input}", f"--mode={opts.mode}"]
        cmd += ["--report-only"] if opts.report_only else []
        if opts.markdown:
            cmd += ["--markdown=/report/perf-gate.md", f"--report-head={worktree.git('rev-parse', 'HEAD')}"]
        cidfile.with_suffix(".daemon").write_text(docker_daemon_id(env), encoding="utf-8")
        result = None
        try:
            # The client may still be launching the container if the Python host is killed.
            result = subprocess.run(cmd, env=env, check=False, pass_fds=(descriptor,))
        finally:
            try:
                if result is None or result.returncode != 0:
                    recover(cidfile)
                else:
                    clear_docker_use(cidfile)
            finally:
                generated = workdir / "perf-gate.md"
                if result is not None and opts.markdown and generated.is_file():
                    shutil.copyfile(generated, opts.markdown)
    return result.returncode


# --- report


class Counts:
    """The instruction counts of the runs of a build on an input in a mode."""

    def __init__(self, counts: list[int]) -> None:
        """Summarize the counts by their median and spread."""
        self.median = statistics.median(counts)
        self.spread = (max(counts) - min(counts)) / self.median if len(counts) > 1 else None

    @override
    def __str__(self) -> str:
        """Return the median, with the spread from the lowest to the highest run when there are several."""
        return f"{self.median:,.0f}" + (f" ({self.spread:.2%})" if self.spread is not None else "")


# An input, a mode, the counts of the base and the head, and the ratio of their medians.
type Row = tuple[str, str, Counts, Counts, float]


def change(ratio: float) -> str:
    """Return the ratio of head to base as a change in percent."""
    return f"{ratio - 1:+.2%}"


def bold(text: str) -> str:
    """Return the text in bold markdown."""
    return f"**{text}**"


def table(header: list[str], align: list[str], rows: list[list[str]]) -> list[str]:
    """Return the lines of a markdown table."""
    return [f"| {' | '.join(cells)} |" for cells in [header, align, *rows]]


def regressions(rows: list[Row], over: set[tuple[str, str]]) -> list[str]:
    """Return a table of the changes by mode and input, for the modes with a case over the threshold."""
    inputs = list(dict.fromkeys(name for name, *_ in rows))
    changes: dict[str, dict[str, str]] = {}
    for name, mode, _, _, ratio in rows:
        changes.setdefault(mode, {})[name] = bold(change(ratio)) if (name, mode) in over else change(ratio)
    exceeded = {mode for _, mode in over}
    cells = [[mode, *(changes[mode].get(name, "") for name in inputs)] for mode in changes if mode in exceeded]
    return table(["mode", *inputs], ["---"] + ["---:"] * len(inputs), cells) if cells else []


def counts_table(rows: list[Row], over: set[tuple[str, str]]) -> list[str]:
    """Return a table of the counts by input and mode, with the cases over the threshold in bold and marked."""
    # The mark has a column of its own, so that it does not shift the change, and only when there is a mark to show.
    marked = bool(over)
    cells = []
    for name, mode, a, b, ratio in rows:
        row = [name, mode, str(a), str(b), change(ratio)]
        if marked:
            row = [*map(bold, row), "❌"] if (name, mode) in over else [*row, ""]
        cells.append(row)
    header = ["input", "mode", "base", "head", "change", *(["⚪"] if marked else [])]
    return table(header, ["---", "---", "---:", "---:", "---:", *([":---:"] if marked else [])], cells)


def report(rows: list[Row], opts: argparse.Namespace) -> bool:
    """Print the verdict, write the markdown report if asked to, and return whether the check fails."""
    threshold = opts.threshold
    report_only = opts.report_only
    failed = [r for r in rows if r[4] > threshold]
    over = {(name, mode) for name, mode, *_ in failed}
    if failed:
        verdict = f"{len(failed)} of {len(rows)} cases exceed {change(threshold)}"
        verdict += ", reported only" if report_only else ""
    else:
        verdict = f"all {len(rows)} cases within {change(threshold)}"
    # The results are printed as they come, the table goes to the markdown report.
    print(f"\n{verdict}")
    if opts.markdown:
        title = ""
        if not opts.base_hl:
            head = opts.report_head or worktree.git("rev-parse", "HEAD")
            title = f"Base {opts.base}, head {head}."
        hint = "Add the `perf-regression-accepted` label if the cost is intended." if failed and not report_only else ""
        icon = ("⚠️" if report_only else "❌") if failed else "✅"
        exceeded, details = regressions(rows, over), counts_table(rows, over)
        # Only the verdict and the modes with a case over the threshold are shown, the table is collapsed. GitHub
        # renders markdown inside the details element only after a blank line. The marker lets CI find the comment it
        # posted before, to update it.
        lines = [
            *["<!-- perf-gate -->", "## Instruction counts", "", f"{icon} **{verdict}**", "", *exceeded, ""],
            *[title, "", hint, ""],
            *["<details>", "<summary>Counts by input and mode</summary>", "", *details, "", "</details>"],
        ]
        Path(opts.markdown).write_text(re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() + "\n", encoding="utf-8")
    return bool(failed) and not report_only


def parse_args() -> argparse.Namespace:
    """Return the options."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    ap.add_argument("--base", default="origin/develop", help="compare with where HEAD forked from this revision")
    ap.add_argument("--hl", type=executable, help="head build, instead of building the working tree")
    ap.add_argument("--base-hl", type=executable, help="base build, instead of building the base revision")
    ap.add_argument("--base-cache", type=Path, help=argparse.SUPPRESS)
    ap.add_argument("--base-src", help=argparse.SUPPRESS)
    ap.add_argument("--base-git", help=argparse.SUPPRESS)
    ap.add_argument(
        "--threshold", type=float, default=1.01, help="largest allowed ratio of head to base medians (finite)"
    )
    ap.add_argument(
        "--repeat", type=int, default=1, help="positive number of runs of each input and mode on each build"
    )
    ap.add_argument("--size", type=int, default=2 << 20, help="size of each input in bytes")
    ap.add_argument("--input", default="", help="run only inputs whose name matches this regex")
    ap.add_argument("--mode", default="", help="run only modes whose name matches this regex")
    ap.add_argument("--report-only", action="store_true", help="report runs over the threshold without failing")
    ap.add_argument("--markdown", help="write the results as a markdown report to this file")
    ap.add_argument("--report-head", help=argparse.SUPPRESS)
    opts = ap.parse_args()
    if not math.isfinite(opts.threshold):
        ap.error("--threshold must be finite")
    if opts.repeat < 1:
        ap.error("--repeat must be positive")
    opts.formats = [name for name in FORMATS if re.search(opts.input, name)]
    opts.modes = [mode for mode in MODES if re.search(opts.mode, mode)]
    if not opts.formats or not opts.modes:
        ap.error("no benchmark cases match --input and --mode")
    return opts


def builds(opts: argparse.Namespace, workdir: Path) -> tuple[Path, Path]:
    """Return the base and head builds, building those not given, or exit when they cannot run here."""
    if opts.base_hl and opts.hl:
        if not shutil.which("valgrind"):
            sys.exit("valgrind is not installed")
        return opts.base_hl, opts.hl
    if not shutil.which("valgrind"):
        if not opts.base_src and sys.platform != "linux" and shutil.which("docker"):
            sys.exit(in_docker(opts, workdir))
        sys.exit("valgrind is not installed")
    env = build_environment()
    base_hl = opts.base_hl
    if base_hl is None:
        with ExitStack() as stack:
            base_git = Path(opts.base_git) if opts.base_git else None
            if opts.base_src:
                base_src = Path(opts.base_src)
                if base_git is None:
                    stack.enter_context(worktree.reserve(remove_docker_container))
            else:
                opts.base = worktree.git("merge-base", "HEAD", opts.base)
                base_src, _ = stack.enter_context(worktree.checkout(opts.base, remove_docker_container))
            print(f"base: {opts.base}", flush=True)
            # CI caches by base revision and build environment. Local runs let Cargo check what to reuse.
            base_cache = opts.base_cache or workdir / "base-hl"
            base_hl = build_base(base_src, opts.base, base_cache, env, base_git)
    if opts.hl:
        return base_hl, opts.hl
    target = worktree.head_target_dir()
    # Concurrent comparisons share the Cargo output. Keep a private executable for the counts.
    target.mkdir(parents=True, exist_ok=True)
    hl = workdir / "head-hl"
    with worktree.locked(target / "head.lock"):
        if opts.base_hl:
            # Cargo can overwrite the supplied executable when it is in the head target directory.
            base_hl = shutil.copy2(base_hl, workdir / "base-hl")
        shutil.copy2(build(worktree.ROOT, target, env), hl)
    return base_hl, hl


def measure(opts: argparse.Namespace, base_hl: Path, hl: Path, workdir: Path) -> list[Row]:
    """Run both builds on each input in each mode, printing the results as they come, and return them.

    Valgrind runs the threads of a program one at a time, so each run takes one core, and the counts do not depend on
    what else runs on the machine. The runs are started in turns between the builds.
    """
    cases = []
    for name in opts.formats:
        src = workdir / f"{name}.log"
        write_input(src, name, opts.size)
        cases += [(name, mode, src) for mode in opts.modes]

    def run(hl: Path, name: str, mode: str, src: Path, i: str) -> int:
        rundir = workdir / f"{name}-{mode}-{i}"
        rundir.mkdir()
        return instructions(hl, mode, src, rundir)

    with ThreadPoolExecutor(os.cpu_count()) as pool:
        runs: list[tuple[str, str, list[Future[int]], list[Future[int]]]] = []
        for name, mode, src in cases:
            base_runs: list[Future[int]] = []
            head_runs: list[Future[int]] = []
            for i in range(opts.repeat):
                base_runs.append(pool.submit(run, base_hl, name, mode, src, f"base-{i}"))
                head_runs.append(pool.submit(run, hl, name, mode, src, f"head-{i}"))
            runs.append((name, mode, base_runs, head_runs))
        rows: list[Row] = []
        for name, mode, base_runs, head_runs in runs:
            a, b = Counts([f.result() for f in base_runs]), Counts([f.result() for f in head_runs])
            ratio = b.median / a.median
            rows.append((name, mode, a, b, ratio))
            print(f"  {name:7} {mode:13} {a!s:>24} {b!s:>24} {change(ratio):>8}", flush=True)
    return rows


def main() -> None:
    """Compare the builds, and exit with 1 when the check fails."""
    opts = parse_args()
    with tempfile.TemporaryDirectory(prefix="hl-perf-gate-") as tmp:
        workdir = Path(tmp)
        base_hl, hl = builds(opts, workdir)
        rows = measure(opts, base_hl, hl, workdir)

    if report(rows, opts):
        sys.exit(1)


if __name__ == "__main__":
    main()
