#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Runs hl on large inputs and checks its output, CPU time and peak memory.

Usage:
  stress-test.py --hl PATH [--profile quick|full] [--case REGEX] [--mode REGEX] [--keep]

Cases and profiles are defined in stress-test.toml next to this script, which also explains the checks.
Each case runs in each of its modes at two sizes and compares the two runs, so a check catches time or
memory that grows faster than it should without depending on how fast the machine is.
"""

import argparse
import gzip
import itertools
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Iterable, Iterator, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from lib.cmd import SHOWN, UTF8, executable

CASES = Path(__file__).with_suffix(".toml")
CHUNK = 1 << 20
BATCH = 1 << 16
# A run may exceed its limit by this much CPU time, a few scheduler ticks that do not depend on the input size.
CPU_NOISE = 0.02

MODES = {
    "cat": [],
    "sort-file": ["-s"],
    "sort-stdin": ["-s"],
    "sort-gz": ["-s"],
    "follow-stdin": ["-F"],
    "follow-file": ["-F"],
}

# A case or a profile of stress-test.toml.
type Table = dict[str, Any]


def parse_size(s: str) -> int:
    """Return a size given in bytes, KiB, MiB or GiB, in bytes."""
    m = re.fullmatch(r"(\d+)\s*(|KiB|MiB|GiB)", s)
    if not m:
        msg = f"invalid size: {s}"
        raise ValueError(msg)
    return int(m[1]) << {"": 0, "KiB": 10, "MiB": 20, "GiB": 30}[m[2]]


def format_size(n: int) -> str:
    """Return a size in the largest unit that divides it."""
    for unit, shift in (("GiB", 30), ("MiB", 20), ("KiB", 10)):
        if n >= 1 << shift and n % (1 << shift) == 0:
            return f"{n >> shift}{unit}"
    return str(n)


# --- inputs
#
# An input is a list of writes, each a list of items. An item is a short record, given by its number, or a text
# that is not a record, given by its length and whether it ends with a delimiter. Writes matter only when following
# a file, where each write is appended separately after a pause.


@dataclass
class Text:
    """A text that is not a record, of a size, ending with a delimiter or not."""

    size: int
    terminated: bool = True


type Item = int | bytes | Text
type Writes = list[Sequence[Item]]


def record_ts(i: int) -> tuple[str, str]:
    """Return the timestamp of a record, as it is in the input and as hl shows it."""
    s, ms = divmod(i, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"2026-01-01T{h:02}:{m:02}:{s:02}.{ms:03}Z", f"2026-01-01 {h:02}:{m:02}:{s:02}.{ms:03}"


def record_msg(i: int) -> str:
    """Return the message of a record."""
    return f"record {i} " + "y" * 100


def record(i: int) -> bytes:
    """Return a short record."""
    return f'{{"ts":"{record_ts(i)[0]}","msg":"{record_msg(i)}"}}\n'.encode()


def text_chunks(text: Text, i: int) -> Iterator[bytes]:
    """Yield a record too long to be parsed, so it is shown as it is."""
    head = f'{{"ts":"{record_ts(i)[0]}","msg":"'.encode()
    tail = b'"}\n' if text.terminated else b'"}'
    left = text.size - len(head) - len(tail)
    yield head
    while left > 0:
        n = min(left, CHUNK)
        yield b"x" * n
        left -= n
    yield tail


def batched(chunks: Iterable[bytes], size: int = BATCH) -> Iterator[bytes]:
    """Join short chunks so that files are written and compared in fewer, larger pieces."""
    batch: list[bytes] = []
    n = 0
    for chunk in chunks:
        if len(chunk) >= size:
            if batch:
                yield b"".join(batch)
                batch, n = [], 0
            yield chunk
            continue
        batch.append(chunk)
        n += len(chunk)
        if n >= size:
            yield b"".join(batch)
            batch, n = [], 0
    if batch:
        yield b"".join(batch)


def item_chunks(items: Iterable[Item]) -> Iterator[bytes]:
    """Yield the input of a write."""

    def chunks() -> Iterator[bytes]:
        for i, item in enumerate(items):
            if isinstance(item, Text):
                yield from text_chunks(item, i)
            elif isinstance(item, bytes):
                yield item
            else:
                yield record(item)

    return batched(chunks())


def make_input(kind: str, line: int, input_size: int) -> Writes:
    """Return the writes of an input of a kind, with long lines of a size, or of a total size."""
    if kind == "long-line":
        return [[0, Text(line), 2]]
    if kind == "unterminated-long-line":
        return [[0, 1, Text(line, terminated=False)]]
    if kind == "short-lines":
        # A range, not a list: on Linux the peak memory of hl includes the memory this script has when starting it.
        return [range(input_size // len(record(0)))]
    msg = f"unknown input: {kind}"
    raise ValueError(msg)


def split_record_input() -> tuple[Writes, range]:
    """Return complete records that reach the limit together, with the start of one more record in the same write."""
    rec = record(60)
    return [[*range(60), rec[:30]], [rec[30:]]], range(61)


# --- expected output


class Formatter:
    """Formats a short record the way the tested build does, learned from the build itself on one sample record."""

    def __init__(self, hl: str, env: dict[str, str]) -> None:
        """Learn the format from a run of a build on a sample record."""
        ts_in, ts_out = record_ts(0)
        sample = f'{{"ts":"{ts_in}","msg":"MSG"}}\n'.encode()
        proc = subprocess.run([hl, *BASE_ARGS], input=sample, capture_output=True, env=env, check=True)
        out = proc.stdout.decode(**UTF8)
        if out.count(ts_out) != 1 or out.count("MSG") != 1:
            msg = f"cannot learn the output format from {out!r}"
            raise RuntimeError(msg)
        self.template = out.replace(ts_out, "\0ts\0").replace("MSG", "\0msg\0")

    def __call__(self, i: int) -> bytes:
        """Return the output of a short record."""
        return self.template.replace("\0ts\0", record_ts(i)[1]).replace("\0msg\0", record_msg(i)).encode(**UTF8)


def expected_chunks(writes: Writes, mode: str, fmt: Formatter) -> Iterator[bytes]:
    """Yield the expected output of an input in a mode."""

    def chunks() -> Iterator[bytes]:
        for i, item in enumerate(itertools.chain.from_iterable(writes)):
            if isinstance(item, Text):
                if not mode.startswith("sort"):
                    yield from text_chunks(item, i)
                    if not item.terminated:
                        yield b"\n"
            elif isinstance(item, int):
                yield fmt(item)

    return batched(chunks())


def expected_file(workdir: Path, writes: Writes, mode: str, fmt: Formatter) -> Path:
    """Return the file of the expected output, writing it if needed.

    Sorting drops what is not a record, the other modes show it, so the modes share one of two files.
    """
    path = workdir / ("expected-sorted" if mode.startswith("sort") else "expected-shown")
    if not path.exists():
        with path.open("wb") as f:
            f.writelines(expected_chunks(writes, mode, fmt))
    return path


def first_difference(path: Path, expected: Path) -> tuple[int, bytes, bytes] | None:
    """Return the offset of the first difference of two files and what each has there, or None if they are equal."""
    with path.open("rb") as f, expected.open("rb") as e:
        offset = 0
        while True:
            want, got = e.read(CHUNK), f.read(CHUNK)
            if want != got:
                n = next((k for k in range(min(len(want), len(got))) if got[k] != want[k]), min(len(want), len(got)))
                return offset + n, want[n : n + 40], got[n : n + 40]
            if not want:
                return None
            offset += len(want)


# --- runs

BASE_ARGS = ["--config", "-", "-P", "--color=never"]


@dataclass
class Run:
    """The CPU time and peak memory of a run, and its error, if any."""

    cpu: float
    rss: int
    error: str | None = None


def write_file(path: Path, writes: Writes, *, gz: bool = False) -> None:
    """Write an input to a file, compressed with gzip if asked to."""
    with gzip.open(path, "wb", compresslevel=1) if gz else path.open("wb") as f:
        for write in writes:
            f.writelines(item_chunks(write))


def wait(proc: subprocess.Popen[bytes], deadline: float) -> resource.struct_rusage:
    """Wait for a process until a deadline, killing it then, and return its resource usage.

    The exit code is None if it was killed.
    """
    while True:
        pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
        if pid:
            proc.returncode = os.waitstatus_to_exitcode(status)
            return usage
        if time.monotonic() > deadline:
            proc.kill()
            pid, status, usage = os.wait4(proc.pid, 0)
            proc.returncode = None
            return usage
        time.sleep(0.01)


def clean_env(cache: Path) -> dict[str, str]:
    """Return the environment of hl, without its settings and with a cache directory."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("HL_")}
    env["XDG_CACHE_HOME"] = str(cache)
    return env


def follow(  # noqa: PLR0913, PLR0917 # The parts of a run, which it is a step of.
    proc: subprocess.Popen[bytes], src: Path, writes: Writes, out: Path, expected_size: int, deadline: float
) -> float:
    """Append each write to a followed file, wait for all of the expected output, and return the deadline to stop by."""
    time.sleep(0.5)
    with src.open("ab") as f:
        for n, write in enumerate(writes):
            if n:
                time.sleep(1.5)
            f.writelines(item_chunks(write))
            f.flush()
    while out.stat().st_size < expected_size and time.monotonic() < deadline and proc.poll() is None:
        time.sleep(0.02)
    time.sleep(0.2)
    if proc.poll() is None:
        proc.send_signal(signal.SIGINT)
    return time.monotonic() + 10


# --- checks


def growth_limit(growth: str, factor: int, slack: float) -> float:
    """Return the largest ratio between the two runs that a growth allows."""
    return {"constant": slack, "linear": factor * slack}[growth]


def known_issue(case: Table, key: str) -> tuple[str, bool] | None:
    """Return the known issue of a check of a case and whether it is intermittent, or None.

    An entry is an issue, or a table with the issue, the platforms it fails on, as named by `sys.platform`, and whether
    it fails only sometimes.
    """
    entry = case.get("known", {}).get(key)
    if isinstance(entry, dict):
        if sys.platform not in entry.get("os", [sys.platform]):
            return None
        return entry["issue"], entry.get("intermittent", False)
    return (entry, False) if entry else None


def mode_growth(growth: str | dict[str, str], mode: str) -> str:
    """Return the growth of a mode, which a case can give a mode of its own."""
    if isinstance(growth, dict):
        return growth.get(mode, growth["default"])
    return growth


def ratio_check(  # noqa: PLR0913, PLR0917 # The measurements, which a check compares, and how.
    a: float, b: float, growth: str, factor: int, slack: float, shown: str, noise: float = 0
) -> tuple[bool, str]:
    """Return whether the growth from one run to the other is within its limit, and the line that shows it."""
    limit = growth_limit(growth, factor, slack)
    ratio = b / a
    ok = b <= a * limit + noise
    return ok, f"{shown} ×{ratio:.2f} ≤ {limit:.2f}" + (" within noise" if ok and ratio > limit else "")


class Stress:
    """Runs the cases on a build, and collects the results of their checks."""

    def __init__(self, opts: argparse.Namespace, profile: Table, root: Path) -> None:
        """Set up the runs of a profile in a work directory."""
        self.opts = opts
        self.profile = profile
        self.root = root
        self.sizes = {k: parse_size(profile[k]) for k in ("line", "limit", "input")}
        self.factor: int = profile["factor"]
        self.slack: float = profile["slack"]
        self.timeout: float = profile["timeout"]
        self.hl = str(opts.hl)
        self.fmt = Formatter(self.hl, clean_env(root / "cache"))
        self.failures: list[str] = []
        self.known: list[str] = []
        self.fixed: list[str] = []

    def run_hl(self, mode: str, args: list[str], workdir: Path, writes: Writes, expected_size: int) -> Run:
        """Run the build on an input in a mode.

        The input files are written once per directory and shared by the modes, only the followed file is written anew.
        The cache starts empty in each run, so that sorting a file builds its index every time.
        """
        cache = workdir / "cache"
        shutil.rmtree(cache, ignore_errors=True)
        env = clean_env(cache)
        out_path = workdir / "out"
        cmd = [self.hl, *BASE_ARGS, *MODES[mode], *args]
        with ExitStack() as stack:
            stdin: IO[bytes] | int = subprocess.DEVNULL
            if mode == "sort-gz":
                src = workdir / "in.log.gz"
                if not src.exists():
                    write_file(src, writes, gz=True)
                cmd.append(str(src))
            elif mode == "follow-file":
                src = workdir / "followed.log"
                src.write_bytes(b"")
                cmd.append(str(src))
            else:
                src = workdir / "in.log"
                if not src.exists():
                    write_file(src, writes)
                if mode.endswith("stdin"):
                    stdin = stack.enter_context(src.open("rb"))
                else:
                    cmd.append(str(src))

            with out_path.open("wb") as out:
                deadline = time.monotonic() + self.timeout
                proc = subprocess.Popen(cmd, stdin=stdin, stdout=out, stderr=subprocess.PIPE, env=env)
                if mode == "follow-file":
                    deadline = follow(proc, src, writes, out_path, expected_size, deadline)
                usage = wait(proc, deadline)

        rss = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
        error = None
        stderr = proc.stderr.read().decode(**SHOWN).strip() if proc.stderr else ""
        if proc.returncode is None:
            error = f"timed out after {self.timeout} s"
        elif proc.returncode != 0 and mode != "follow-file":
            error = f"exit code {proc.returncode}: {stderr}"
        if proc.stderr:
            proc.stderr.close()
        # CPU time counts both user and system time, it does not depend on what else the machine is doing as wall time
        # does.
        return Run(usage.ru_utime + usage.ru_stime, rss, error)

    def report(self, case: Table, mode: str, check: str, line: str, *, ok: bool) -> None:
        """Print the result of a check of a case in a mode, and collect it."""
        name = case["name"]
        key = f"{mode}.{check}"
        known_entry = known_issue(case, key)
        issue, intermittent = known_entry or (None, False)
        if ok and issue and intermittent:
            status = f"ok, known to fail at times {issue}"
        elif ok and issue:
            status = f"FIXED? {issue} is listed as known"
            self.fixed.append(f"{name} {key}")
        elif ok:
            status = "ok"
        elif issue:
            status = f"known {issue}"
            self.known.append(f"{name} {key}")
        else:
            status = "FAILED"
            self.failures.append(f"{name} {key}")
        print(f"  {mode:13} {check:6} {line:44} {status}", flush=True)

    def split_record(self, case: Table, modes: list[str]) -> None:
        """Check the output of the split record input in each mode."""
        for mode in modes:
            workdir = self.root / case["name"] / mode
            workdir.mkdir(parents=True)
            writes, records = split_record_input()
            expected = workdir / "expected"
            expected.write_bytes(b"".join(self.fmt(i) for i in records))
            args = ["--buffer-size=1KiB", "--max-message-size=2KiB"]
            r = self.run_hl(mode, args, workdir, writes, expected.stat().st_size)
            diff = r.error or first_difference(workdir / "out", expected)
            self.report(case, mode, "output", "" if not diff else str(diff), ok=not diff)

    def best_run(self, mode: str, args: list[str], workdir: Path, writes: Writes, diffs: list[str], size: str) -> Run:  # noqa: PLR0913, PLR0917 # The parts of a run, and where its differences go.
        """Return the fastest of several runs, which is the least disturbed by the rest of the machine.

        The first difference in the output, or the error of a run, is added to the differences, labeled by the size.
        """
        expected = expected_file(workdir, writes, mode, self.fmt)
        best = None
        for _ in range(self.profile["repeat"]):
            r = self.run_hl(mode, args, workdir, writes, expected.stat().st_size)
            if r.error:
                diffs.append(f"{size}: {r.error}")
                return r
            diff = first_difference(workdir / "out", expected)
            if diff and not diffs:
                diffs.append(f"{size}: at {diff[0]} expected {diff[1]!r}, got {diff[2]!r}")
            if best is None or r.cpu < best.cpu:
                best = Run(r.cpu, min(r.rss, best.rss) if best else r.rss)
            else:
                best.rss = min(best.rss, r.rss)
        if best is None:
            msg = "the profile repeats no runs"
            raise ValueError(msg)
        return best

    def scaled(self, case: Table, modes: list[str]) -> None:
        """Check the output, CPU time and peak memory of a case in each mode, at two sizes."""
        dim = case["scale"]
        runs: dict[str, list[tuple[int, Run]]] = {m: [] for m in modes}
        diffs: dict[str, list[str]] = {m: [] for m in modes}
        for step, mul in enumerate((1, self.factor)):
            s = dict(self.sizes)
            s[dim] *= mul
            if dim == "limit":
                s["line"] = max(s["line"], self.sizes["limit"] * self.factor * 2)
            workdir = self.root / case["name"] / str(step)
            workdir.mkdir(parents=True)
            writes = make_input(case["input"], s["line"], s["input"])
            args = [f"--max-message-size={s['limit']}"]
            for mode in modes:
                best = self.best_run(mode, args, workdir, writes, diffs[mode], f"{dim}={format_size(s[dim])}")
                runs[mode].append((s[dim], best))
            if not self.opts.keep:
                shutil.rmtree(workdir)

        for mode in modes:
            self.report(case, mode, "output", diffs[mode][0] if diffs[mode] else "", ok=not diffs[mode])
            if any(r.error for _, r in runs[mode]):
                continue
            (n0, a), (n1, b) = runs[mode]
            sizes_text = f"{dim} {format_size(n0)}→{format_size(n1)}"
            shown = f"{a.cpu:.2f}→{b.cpu:.2f} s"
            ok, text = ratio_check(max(a.cpu, 1e-3), b.cpu, case["cpu"], self.factor, self.slack, shown, CPU_NOISE)
            self.report(case, mode, "cpu", f"{sizes_text} {text}", ok=ok)
            growth = mode_growth(case["rss"], mode)
            ok, text = ratio_check(a.rss, b.rss, growth, self.factor, self.slack, f"{a.rss >> 20}→{b.rss >> 20} MiB")
            self.report(case, mode, "rss", f"{sizes_text} {text}", ok=ok)

    def case(self, case: Table) -> None:
        """Run a case in the modes selected."""
        if not re.search(self.opts.case, case["name"]):
            return
        modes = [m for m in case["modes"] if re.search(self.opts.mode, m)]
        if not modes:
            return
        print(f"{case['name']}: {case['about']}", flush=True)
        if case["input"] == "split-record":
            self.split_record(case, modes)
        else:
            self.scaled(case, modes)

    def summary(self) -> bool:
        """Print the summary of the checks, and return whether the test passed."""
        print()
        if self.known:
            print(f"known failures: {len(self.known)}")
        if self.fixed:
            print("passing checks still listed as known, remove them from stress-test.toml:")
            for f in self.fixed:
                print(f"  {f}")
        if self.failures:
            print("failed:")
            for f in self.failures:
                print(f"  {f}")
        return not (self.failures or self.fixed)


def main() -> None:
    """Run the stress test, and exit with 1 when it fails."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    ap.add_argument("--hl", type=executable, required=True, help="hl binary to test")
    ap.add_argument("--profile", default="quick", help="profile from stress-test.toml (default: quick)")
    ap.add_argument("--case", default="", help="run only cases whose name matches this regex")
    ap.add_argument("--mode", default="", help="run only modes whose name matches this regex")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="override a profile value")
    ap.add_argument("--keep", action="store_true", help="keep the work directory")
    opts = ap.parse_args()

    config = tomllib.loads(CASES.read_text(encoding="utf-8"))
    profile = config["profiles"][opts.profile]
    for item in opts.set:
        key, value = item.split("=", 1)
        if key not in profile:
            ap.error(f"unknown profile key: {key}")
        profile[key] = type(profile[key])(value)

    root = Path(tempfile.mkdtemp(prefix="hl-stress-"))
    try:
        stress = Stress(opts, profile, root)
        for case in config["cases"]:
            stress.case(case)
    finally:
        if opts.keep:
            print(f"work directory: {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)

    if not stress.summary():
        sys.exit(1)
    print("✅ stress test passed")


if __name__ == "__main__":
    main()
