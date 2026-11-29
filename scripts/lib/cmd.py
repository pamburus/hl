"""Running commands from the scripts."""

import io
import shutil
import subprocess
import sys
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


def executable(name: str) -> Path:
    """Return the absolute path of an executable that is given by its path or by a name found on PATH.

    A path relative to the current directory stays one, though `Path` drops its leading `./`.
    """
    return Path(shutil.which(name) or name).absolute()


def _run(args: tuple[str, ...], *, quiet: bool) -> subprocess.CompletedProcess[str]:
    """Run a command and capture its output, after what has been printed to stdout."""
    sys.stdout.flush()
    return subprocess.run(
        args,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL if quiet else None,
        **UTF8,
    )


def try_output(*args: str, quiet: bool = False) -> str | None:
    """Return the output of a command, or None if it fails.

    The command writes its errors to stderr, unless `quiet` is set.
    """
    proc = _run(args, quiet=quiet)
    return proc.stdout if proc.returncode == 0 else None


def output(*args: str) -> str:
    """Return the output of a command, which writes its errors to stderr, or exit with its status if it fails."""
    proc = _run(args, quiet=False)
    if proc.returncode != 0:
        sys.exit(proc.returncode)
    return proc.stdout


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
