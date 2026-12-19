#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Runs the tests with coverage, prints the summary and writes the report to target/lcov.info."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Final, TypedDict

WINDOWS = sys.platform == "win32"
EXE_SUFFIX = ".exe" if WINDOWS else ""

COVERAGE_DIR = Path("target/coverage")
MAIN_EXECUTABLE = str(COVERAGE_DIR / "debug" / f"hl{EXE_SUFFIX}")
LLVM_PROFILE_PATTERN = "test-*.profraw"
PROFDATA_FILE = "target/coverage.profdata"


class Text(TypedDict):
    """The arguments of `subprocess.run` that decode the output of a command."""

    encoding: str
    errors: str


# UTF-8 whatever the locale, with the bytes that are not UTF-8 kept as surrogates, as in file names. A copy of the one
# in scripts/lib/cmd.py, which the scripts here cannot import.
UTF8: Final = Text(encoding="utf-8", errors="surrogateescape")


def output(*args: str) -> str:
    """Return the output of a command, which writes its errors to stderr, or raise if it fails."""
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, **UTF8).stdout


def llvm_bin() -> Path:
    """Return the directory of the LLVM tools of the toolchain."""
    host = re.search(r"^host: (.*)$", output("rustc", "-vV"), re.MULTILINE)
    if host is None:
        msg = "rustc -vV prints no host"
        raise RuntimeError(msg)
    return Path(output("rustc", "--print=sysroot").strip()) / "lib" / "rustlib" / host[1] / "bin"


def ignored() -> list[str]:
    """Return the regular expressions of the files that the coverage leaves out."""
    # The repository root without symbolic links, as in the paths of the coverage data, with forward slashes.
    root = Path.cwd().resolve().as_posix()
    # The repository root, with the characters that have a special meaning in a regular expression escaped.
    root_regex = re.sub(r"[\]\[.*^$+?(){}|\\]", r"\\\g<0>", root)
    patterns = [
        "/.cargo/",
        "/.rustup/",
        "/target/coverage/debug/",
        "rustc/.*/library/",
        r"_capnp\.rs$",
        r"/tests\.rs$",
        # The integration tests of every crate.
        f"^{root_regex}/(.*/)?tests/",
        "/crates/styled-help/src/",
    ]
    # The paths of the coverage data use backslashes on Windows, so each `/` matches either path separator.
    return [pattern.replace("/", "[/\\]") for pattern in patterns]


def executables() -> list[str]:
    """Return the executables whose coverage is reported, building the tests."""
    proc = subprocess.run(
        ["cargo", "test", "--workspace", "--tests", "--no-run", "--message-format=json"],
        check=True,
        stdout=subprocess.PIPE,
        **UTF8,
    )
    tests = [
        message["executable"]
        # Only LF ends a record: splitlines() would also split at U+2028, which JSON strings may hold unescaped.
        for message in map(json.loads, filter(None, proc.stdout.split("\n")))
        if (message.get("profile") or {}).get("test") is True
        if message.get("executable")
    ]
    return [MAIN_EXECUTABLE, *tests]


def profiles() -> list[Path]:
    """Return the profiles that the runs wrote."""
    return sorted(COVERAGE_DIR.glob(LLVM_PROFILE_PATTERN))


def clean() -> None:
    """Remove the profiles of earlier runs."""
    for path in profiles():
        path.unlink()


def merge(bin_dir: Path) -> None:
    """Merge the profiles."""
    found = profiles()
    if not found:
        sys.exit(f"The runs wrote no profiles matching {COVERAGE_DIR / LLVM_PROFILE_PATTERN}")
    proc = subprocess.run(
        [str(bin_dir / f"llvm-profdata{EXE_SUFFIX}"), "merge", "-o", PROFDATA_FILE, "-sparse", *map(str, found)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **UTF8,
    )
    if out := proc.stdout.rstrip("\n"):
        print(out, file=sys.stderr, flush=True)
    if proc.returncode != 0:
        # Detected by its error rather than by the target, so that the hint goes away once the bug is fixed.
        if "symbol name is empty" in proc.stdout:
            release = re.search(r"^release: (.*)$", output("rustc", "-vV"), re.MULTILINE)
            print(
                f"{__file__}: The profiles have no function names, as with"
                " https://github.com/rust-lang/rust/issues/150123, which breaks coverage on aarch64-pc-windows-msvc."
                " Try the x86_64 toolchain, which runs emulated, for example:"
                f" RUSTUP_TOOLCHAIN={release[1] if release else ''}-x86_64-pc-windows-msvc",
                file=sys.stderr,
            )
        sys.exit(proc.returncode)


def main() -> None:
    """Run everything with coverage and report it."""
    os.environ["RUSTFLAGS"] = "-C instrument-coverage"
    os.environ["CARGO_TARGET_DIR"] = str(COVERAGE_DIR)
    # Keep caching, but skip worktree seeding until kache ships a fix for kunobi-ninja/kache#2290.
    os.environ["KACHE_SEED_INCREMENTAL"] = "0"
    # llvm-cov uses the coverage map and needs no debug information.
    os.environ["CARGO_PROFILE_DEV_DEBUG"] = "0"
    # Cargo can run instrumented build scripts from dependency directories.
    profile_dir = str(COVERAGE_DIR.resolve())
    profile_name = "test-%m-%p.profraw"
    if "%" in profile_dir:
        # LLVM inserts TMPDIR for %t without interpreting tokens in the inserted path.
        COVERAGE_DIR.mkdir(parents=True, exist_ok=True)
        os.environ["TMPDIR"] = profile_dir
        os.environ["LLVM_PROFILE_FILE"] = f"%t{profile_name}"
    else:
        os.environ["LLVM_PROFILE_FILE"] = str(Path(profile_dir) / profile_name)

    try:
        bin_dir = llvm_bin()
        flags = [
            *(f"--ignore-filename-regex={pattern}" for pattern in ignored()),
            f"--instr-profile={PROFDATA_FILE}",
        ]
        clean()
        for executable in executables():
            flags += ["-object", executable]
        llvm_cov = str(bin_dir / f"llvm-cov{EXE_SUFFIX}")

        subprocess.run(["cargo", "test", "--tests", "--workspace"], check=True)
        merge(bin_dir)
        summary = ["--show-region-summary=false", "--show-branch-summary=false", "--summary-only"]
        subprocess.run([llvm_cov, "report", *summary, *flags], check=True)
        with Path("target/lcov.info").open("wb") as lcov:
            subprocess.run([llvm_cov, "export", "--format=lcov", *flags], check=True, stdout=lcov)
    except subprocess.CalledProcessError as e:
        sys.exit(e.returncode)


if __name__ == "__main__":
    main()
