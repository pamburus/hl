"""Running a command that a person watches and may stop with Ctrl-C."""

import signal
import subprocess
from typing import IO

from lib.cmd import executable

# The status that a shell reports for a command that Ctrl-C has ended.
INTERRUPTED = 130


def attend(command: str, *args: str, stdout: IO[bytes] | None = None) -> int:
    """Run a command and return its status, waiting for its end also after Ctrl-C, as a shell does.

    The command gets the signal too, and may need a while to clean up or to stop a container. Without the handler,
    Python would kill it after a moment. Unlike an ignored signal, a handler is not inherited by the command. The status
    is not 0 after Ctrl-C, even if that of the command is, so that the caller does not go on.
    """
    interrupts: list[int] = []
    previous = signal.signal(signal.SIGINT, lambda number, _frame: interrupts.append(number))
    try:
        status = subprocess.run([str(executable(command)), *args], check=False, stdout=stdout).returncode
    finally:
        signal.signal(signal.SIGINT, previous)
    return status or (INTERRUPTED if interrupts else 0)
