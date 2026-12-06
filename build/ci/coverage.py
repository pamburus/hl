#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Runs the tests and hl with coverage, prints the summary and writes the report to target/lcov.info."""

import contextlib
import hashlib
import inspect
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import IO, Final, NoReturn, TypedDict

WINDOWS = sys.platform == "win32"
EXE_SUFFIX = ".exe" if WINDOWS else ""

COVERAGE_DIR = Path("target/coverage")
MAIN_EXECUTABLE = str(COVERAGE_DIR / "debug" / f"hl{EXE_SUFFIX}")
LLVM_PROFILE_PATTERN = "test-*.profraw"
PROFDATA_FILE = "target/coverage.profdata"
HL = [MAIN_EXECUTABLE, "--config", "-"]

# The tries and the pause of waiting for a message of hl.
WAIT_TRIES = 200
WAIT_PAUSE = 0.05
# The tries and the pause of interrupting hl until it exits.
INTERRUPT_TRIES = 10
INTERRUPT_PAUSE = 0.1

# The exit status of a process that a signal ends, as a shell reports it.
SIGNAL_STATUS = 128


class Text(TypedDict):
    """The arguments of `subprocess.run` that decode the output of a command."""

    encoding: str
    errors: str


# UTF-8 whatever the locale, with the bytes that are not UTF-8 kept as surrogates, as in file names. A copy of the one
# in scripts/lib/cmd.py, which the scripts here cannot import.
UTF8: Final = Text(encoding="utf-8", errors="surrogateescape")

# The delimiter tests, with the arguments after the fixture, and the hash of the output.
FIXTURE = "src/testing/assets/fixtures/delimiter/combined.log"
DELIMITERS = [
    # Default (no options): parses jsonl, logfmt, pretty; shows prefixed and pretty-stripped raw
    ([], "e8fa6e11738adb14ae4dbaa6bdc76778fac74c079cdb144da04bf2ab963ddd69"),
    # --delimiter auto: same as default
    (["--delimiter=auto"], "e8fa6e11738adb14ae4dbaa6bdc76778fac74c079cdb144da04bf2ab963ddd69"),
    # --delimiter crlf: parses first jsonl entry only; everything else is raw
    (["--delimiter=crlf"], "38597e9ed4d0b26d28eabc1f2f82006b76731fe56c9a3f9c301c1f1327d0d1d2"),
    # --delimiter newline: parses jsonl, logfmt; shows prefixed, pretty, pretty-stripped raw
    (["--delimiter=newline"], "b6b8befa4872f54ca321e3618e83ad46f6543f82cb378cf3c9051b0c85dca9fc"),
    # --input-format json: parses only json entries (jsonl, pretty, pretty-stripped)
    (["--input-format=json"], "3466aeccb479e6d925fdc96319db8de4343813c87fff6cf38c461dcb9dec47f0"),
    # --input-format json --delimiter auto: same as above
    (
        ["--input-format=json", "--delimiter=auto"],
        "3466aeccb479e6d925fdc96319db8de4343813c87fff6cf38c461dcb9dec47f0",
    ),
    # --input-format json --delimiter crlf: shows first jsonl entry only
    (
        ["--input-format=json", "--delimiter=crlf"],
        "588779f9f3294429ea8c0b2132b81e862b53041f9dc85beddd40158a223171b8",
    ),
    # --input-format json --delimiter newline: shows first jsonl entry only
    (
        ["--input-format=json", "--delimiter=newline"],
        "588779f9f3294429ea8c0b2132b81e862b53041f9dc85beddd40158a223171b8",
    ),
    # --input-format json --allow-prefix: parses jsonl and prefixed json entries
    (
        ["--input-format=json", "--allow-prefix"],
        "28c4157badd62d80e185ad48e04b263f8e3623ff354598e736976b408f8011bb",
    ),
    # --input-format logfmt: parses only logfmt entry
    (["--input-format=logfmt"], "bef7a37564bcf3fbe1182a0877e1d2cc3d7bfc762f6d823e71c6bd2e6a744ad8"),
    # --input-format logfmt --delimiter auto: same as above
    (
        ["--input-format=logfmt", "--delimiter=auto"],
        "bef7a37564bcf3fbe1182a0877e1d2cc3d7bfc762f6d823e71c6bd2e6a744ad8",
    ),
    # --input-format logfmt --delimiter crlf: shows nothing
    (
        ["--input-format=logfmt", "--delimiter=crlf"],
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    ),
    # --input-format logfmt --delimiter newline: same as 'auto' above
    (
        ["--input-format=logfmt", "--delimiter=newline"],
        "bef7a37564bcf3fbe1182a0877e1d2cc3d7bfc762f6d823e71c6bd2e6a744ad8",
    ),
    # --input-format logfmt --allow-prefix: same as above
    (
        ["--input-format=logfmt", "--allow-prefix"],
        "bef7a37564bcf3fbe1182a0877e1d2cc3d7bfc762f6d823e71c6bd2e6a744ad8",
    ),
    # --allow-prefix: parses jsonl, logfmt, prefixed, space-prefixed; shows pretty raw
    (["--allow-prefix"], "87f593c84d77286a7accaafb2e546e476adbace3356c53e121600264ef965378"),
    # --allow-prefix --delimiter auto: same as above
    (["--allow-prefix", "--delimiter=auto"], "87f593c84d77286a7accaafb2e546e476adbace3356c53e121600264ef965378"),
    # --allow-prefix --delimiter crlf: parses first jsonl entry only; everything else is raw
    (["--allow-prefix", "--delimiter=crlf"], "38597e9ed4d0b26d28eabc1f2f82006b76731fe56c9a3f9c301c1f1327d0d1d2"),
    # --allow-prefix --delimiter newline: same as 'auto' above
    (
        ["--allow-prefix", "--delimiter=newline"],
        "87f593c84d77286a7accaafb2e546e476adbace3356c53e121600264ef965378",
    ),
    # Special delimiters: single test each
    (["--delimiter=lf"], "b6b8befa4872f54ca321e3618e83ad46f6543f82cb378cf3c9051b0c85dca9fc"),
    (["--delimiter=cr"], "38597e9ed4d0b26d28eabc1f2f82006b76731fe56c9a3f9c301c1f1327d0d1d2"),
    (["--delimiter=nul"], "38597e9ed4d0b26d28eabc1f2f82006b76731fe56c9a3f9c301c1f1327d0d1d2"),
]


class TestError(Exception):
    """A failed check, with where it failed."""


def fail(message: str, *, level: int = 2) -> NoReturn:
    """Raise a TestError with the message and where it failed, which is the caller of a check by default."""
    frame = inspect.stack()[level]
    msg = f"{frame.filename}:{frame.lineno}: {message}"
    raise TestError(msg)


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
        check=False,
        stdout=subprocess.PIPE,
        **UTF8,
    )
    tests = [
        filename
        # Only LF ends a record: splitlines() would also split at U+2028, which JSON strings may hold unescaped.
        for message in map(json.loads, filter(None, proc.stdout.split("\n")))
        if (message.get("profile") or {}).get("test") is True
        for filename in message["filenames"]
        if "dSYM" not in filename and not filename.endswith(".pdb")
    ]
    return [MAIN_EXECUTABLE, *tests]


def profiles() -> list[Path]:
    """Return the profiles that the runs wrote."""
    return sorted(COVERAGE_DIR.glob(LLVM_PROFILE_PATTERN))


def clean() -> None:
    """Remove the profiles of earlier runs."""
    for path in profiles():
        path.unlink()


def hl(
    *args: str, stdin: bytes | None = None, env: dict[str, str] | None = None, check: bool = True, quiet: bool = False
) -> bytes:
    """Run hl with the arguments and return its output.

    hl reads the standard input of the script unless `stdin` is given. A failure raises unless `check` is false, and
    the errors are discarded if `quiet` is set.
    """
    proc = subprocess.run(
        [*HL, *args],
        check=check,
        input=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL if quiet else None,
        env=os.environ | (env or {}),
    )
    return proc.stdout


def head(lines: int, *args: str, env: dict[str, str], stderr: bool = False) -> None:
    """Run hl as `| head -n <lines>` does, which stops reading after the lines, and ignore its status."""
    with subprocess.Popen(
        [*HL, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if stderr else None,
        env=os.environ | env,
    ) as proc:
        assert proc.stdout is not None  # noqa: S101 # Set by stdout=PIPE.
        for _ in range(lines):
            if not proc.stdout.readline():
                break
        proc.stdout.close()


def check_hash(data: bytes, expected: str) -> None:
    """Check the SHA-256 hash of the data."""
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        fail(f"Hash mismatch: expected {expected}, got {actual}")


def wait_for(path: Path, pattern: str) -> None:
    """Wait until a file contains a text."""
    for _ in range(WAIT_TRIES):
        if pattern in path.read_text(encoding="utf-8", errors="replace"):
            return
        time.sleep(WAIT_PAUSE)
    fail(f"Timed out waiting for '{pattern}' in {path}")


def expect_exit(proc: subprocess.Popen[bytes], expected: int) -> None:
    """Wait for a process to exit and check its status, as a shell reports it."""
    status = proc.wait()
    if proc.stdin:
        proc.stdin.close()
    if status < 0:
        status = SIGNAL_STATUS - status
    if status != expected:
        fail(f"Exit code mismatch: expected {expected}, got {status}")


def expect_log(path: Path, pattern: str) -> None:
    """Check that a file contains a text."""
    if pattern not in path.read_text(encoding="utf-8", errors="replace"):
        fail(f"Missing '{pattern}' in {path}")


def start(
    args: Sequence[str], err: Path, *, stdin: int | IO[bytes] | None, running: contextlib.ExitStack
) -> subprocess.Popen[bytes]:
    """Start hl with debug messages, which it writes to a file, to be stopped when `running` closes."""
    with err.open("wb") as stderr:
        proc = subprocess.Popen(
            [*HL, "--color=never", *args],
            stdin=stdin,
            stdout=subprocess.DEVNULL,
            stderr=stderr,
            env=os.environ | {"HL_DEBUG_LOG": "debug"},
        )
    running.callback(stop, proc)
    return proc


def stop(proc: subprocess.Popen[bytes]) -> None:
    """Kill a process if it is still running, and wait for it."""
    if proc.poll() is None:
        proc.kill()
        proc.wait()
    if proc.stdin:
        proc.stdin.close()


def test_signals() -> None:
    """Check how hl handles signals."""
    # A failed check leaves no hl running.
    with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as running:
        log = Path(tmp) / "app.log"
        err = Path(tmp) / "err"
        log.write_text('{"level":"info","msg":"test"}\n', encoding="utf-8")
        follow = ["--follow", "--paging=never", str(log)]

        # SIGTERM in follow mode exits right away with success
        proc = start(follow, err, stdin=subprocess.DEVNULL, running=running)
        wait_for(err, "signal handler configured")
        proc.send_signal(signal.SIGTERM)
        expect_exit(proc, 0)
        expect_log(err, "received SIGTERM")
        expect_log(err, "shutdown complete on signal 15")

        # SIGINT in follow mode exits right away with success
        proc = start(follow, err, stdin=subprocess.DEVNULL, running=running)
        wait_for(err, "signal handler configured")
        proc.send_signal(signal.SIGINT)
        expect_exit(proc, 0)
        expect_log(err, "received SIGINT")

        # SIGTERM is not subject to --interrupt-ignore-count
        # The standard input is a pipe that stays open, so that hl waits for input.
        proc = start(["-P", "--interrupt-ignore-count=3"], err, stdin=subprocess.PIPE, running=running)
        wait_for(err, "signal handler configured")
        proc.send_signal(signal.SIGTERM)
        expect_exit(proc, SIGNAL_STATUS + signal.SIGTERM)

        # SIGINT is ignored up to --interrupt-ignore-count times
        proc = start(["-P", "--interrupt-ignore-count=2"], err, stdin=subprocess.PIPE, running=running)
        wait_for(err, "signal handler configured")
        proc.send_signal(signal.SIGINT)
        wait_for(err, "interrupt ignored")
        if "shutdown complete" in err.read_text(encoding="utf-8", errors="replace"):
            fail("Exited on an ignored interrupt", level=1)
        for _ in range(INTERRUPT_TRIES):
            proc.send_signal(signal.SIGINT)
            time.sleep(INTERRUPT_PAUSE)
            if "shutdown complete on signal 2" in err.read_text(encoding="utf-8", errors="replace"):
                break
        expect_exit(proc, SIGNAL_STATUS + signal.SIGINT)


def test() -> None:
    """Run the tests and hl."""
    # Also builds the executable run by the integration tests and below.
    # A separate `cargo build` would replace it with a build without the features enabled by dev-dependencies,
    # which the coverage data of the integration tests does not match.
    subprocess.run(["cargo", "test", "--tests", "--workspace"], check=True)
    hl()
    hl("--help")
    hl("--help=short", "--color=never")
    hl("--help=long", "-c", "--paging=never")
    head(1, "--help", "--color=always", "--paging=always", env={})
    hl("--config=etc/defaults/config-k8s.toml")
    hl("--config=etc/defaults/config-ecs.toml")
    hl("--shell-completions=bash")
    hl("--man-page")
    hl("--list-themes")
    hl("--list-themes=dark,16color")
    hl("sample/prometheus.log", "-P", "--theme=frostline", "--color=always")
    hl("sample/prometheus.log", "-P", "-o", os.devnull, env={"HL_DEBUG_LOG": "info"})
    hl("--concurrency=4", stdin=b"\n")
    hl("sample/prometheus.log", "-P", "-q", "level=x", stdin=b"level=info\n", check=False, quiet=True)
    pager = ["sample/prometheus.log", "--paging=always"]
    head(1, *pager, env={"HL_PAGER": "/nonexistent/pager/command", "HL_DEBUG_LOG": "debug"}, stderr=True)
    head(5, *pager, env={"HL_PAGER": "cat", "HL_DEBUG_LOG": "debug"}, stderr=True)
    head(3, *pager, env={"PAGER": "cat"}, stderr=True)
    # Test stdin as explicit file argument (-) and follow mode without pager
    record = b'{"level":"info","msg":"test"}\n'
    hl("-", "--color=never", stdin=record)
    hl("--follow", "--paging=never", "--color=never", stdin=record)
    # Test NUL pager delimiter
    hl(*pager, env={"HL_PAGER": "cat", "HL_PAGER_DELIMITER": "nul"})
    # Test multiple records in a single CRLF-delimited chunk (covers inter-record delimiter path)
    records = b'{"level":"info","msg":"a"}\n{"level":"info","msg":"b"}\r\n'
    hl("--delimiter=crlf", "--color=never", stdin=records)
    # Test signal handling. On Windows, hl handles Ctrl-C console events only, which a script cannot send, and kill
    # terminates the process without letting it handle anything.
    if not WINDOWS:
        test_signals()

    # Test delimiter options with combined fixture containing all log formats
    # The status of hl is not checked, as in a shell pipeline, only its output.
    for args, expected in DELIMITERS:
        check_hash(hl("-P", "--color=never", FIXTURE, *args, check=False), expected)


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
    os.environ["MAIN_EXECUTABLE"] = MAIN_EXECUTABLE
    os.environ.pop("HL_PAGER", None)
    os.environ.pop("PAGER", None)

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

        test()
        merge(bin_dir)
        summary = ["--show-region-summary=false", "--show-branch-summary=false", "--summary-only"]
        subprocess.run([llvm_cov, "report", *summary, *flags], check=True)
        with Path("target/lcov.info").open("wb") as lcov:
            subprocess.run([llvm_cov, "export", "--format=lcov", *flags], check=True, stdout=lcov)
    except subprocess.CalledProcessError as e:
        sys.exit(e.returncode)
    except TestError as e:
        print(e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
