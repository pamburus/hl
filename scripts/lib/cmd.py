"""Running commands from the scripts."""

import errno
import io
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import Final, TypedDict


class Text(TypedDict):
    """The arguments of `subprocess.run` that decode the output of a command."""

    encoding: str
    errors: str


# UTF-8 whatever the locale, with the bytes that are not UTF-8 kept as surrogates, as in file names.
UTF8: Final = Text(encoding="utf-8", errors="surrogateescape")
# UTF-8 for text shown to people, such as error messages, with the bytes that are not UTF-8 shown as escapes, which a
# strict stdout can print, unlike surrogates.
SHOWN: Final = Text(encoding="utf-8", errors="backslashreplace")
# CreateProcess reports WinError 206 if the command line exceeds its length limit.
WINERROR_COMMAND_LINE_TOO_LONG = 206


def executable(name: str) -> Path:
    """Return the absolute path of an executable that is given by its path or by a name found on PATH.

    A path relative to the current directory stays one, though `Path` drops its leading `./`.
    """
    return Path(shutil.which(name) or name).absolute()


def installed(name: str) -> str:
    """Return the path of an executable that a dependency of the running uv script installs, or exit if there is none.

    Such an executable is in the environment of the script, which is not on PATH unless the script runs with `uv run`.
    """
    bin_dir = sysconfig.get_path("scripts")
    path = shutil.which(name, path=bin_dir)
    if path is None:
        print(f"{name} is not installed in {bin_dir}", file=sys.stderr)
        sys.exit(1)
    return path


def _run(
    args: tuple[str, ...], *, quiet: bool, env: dict[str, str] | None = None, timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a command and capture its output, after what has been printed to stdout, in `env` if it is given."""
    sys.stdout.flush()
    return subprocess.run(
        args,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL if quiet else None,
        env=env,
        timeout=timeout,
        **UTF8,
    )


def try_output(*args: str, quiet: bool = False, timeout: float | None = None) -> str | None:
    """Return the output of a command, or None if it fails or takes longer than `timeout` seconds.

    The command writes its errors to stderr, unless `quiet` is set.
    """
    try:
        proc = _run(args, quiet=quiet, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        if not quiet:
            warn(str(error))
        return None
    return proc.stdout if proc.returncode == 0 else None


def output(*args: str, env: dict[str, str] | None = None) -> str:
    """Return the output of a command, which writes its errors to stderr, or exit with its status if it fails.

    The command runs in `env` if it is given.
    """
    proc = _run(args, quiet=False, env=env)
    if proc.returncode != 0:
        sys.exit(proc.returncode)
    return proc.stdout


def passes(*args: str | Path, cwd: Path, stdin: str | None = None, env: dict[str, str] | None = None) -> bool:
    """Run a command in a directory, after what has been printed to stdout, and return whether it succeeds.

    The command writes its output and errors where this script does, as a linter does for what it reports. It reads
    `stdin` if it is given, such as a list of files too long for a command line, and runs in `env` if it is given.
    """
    sys.stdout.flush()
    return (
        subprocess.run([str(arg) for arg in args], check=False, cwd=cwd, input=stdin, env=env, **UTF8).returncode == 0
    )


def passes_file_batches(*args: str | Path, files: list[str], cwd: Path) -> bool:
    """Run a command on every file, splitting the invocation if the OS rejects its argument list."""
    try:
        return passes(*args, *files, cwd=cwd)
    except OSError as error:
        too_long = error.errno == errno.E2BIG or getattr(error, "winerror", None) == WINERROR_COMMAND_LINE_TOO_LONG
        if len(files) <= 1 or not too_long:
            raise

    middle = len(files) // 2
    first = passes_file_batches(*args, files=files[:middle], cwd=cwd)
    second = passes_file_batches(*args, files=files[middle:], cwd=cwd)
    return first and second


def succeeds(*args: str) -> bool:
    """Return whether a command succeeds, discarding its output and errors."""
    return subprocess.run(args, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def warn(message: str) -> None:
    """Print a message to stderr, after what has been printed to stdout."""
    sys.stdout.flush()
    print(message, file=sys.stderr, flush=True)


def line_buffered() -> None:
    """Flush stdout at the end of each line, so that a log keeps its lines in order with those of stderr."""
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)
