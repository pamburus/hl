#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Run just recipes at the same time, and show the output of those that fail.

Usage: run-recipes.py <just> <recipe>...

Each recipe runs in a process of its own of the given just, at most one for each processor, in the given order. A line
tells when a recipe ends. All recipes run to the end, also when one fails. The output of each failed one follows last,
in one piece, with the names of the failed ones at the end. The exit status is 0 only if all recipes have passed.
"""

import asyncio
import contextlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from typing import IO

from lib.cmd import line_buffered, warn

USAGE_STATUS = 2
# The statuses that a shell reports for a process that the signal has ended.
INTERRUPTED = 130
TERMINATED = 143


async def finish(command: Sequence[str], log: IO[bytes]) -> int:
    """Run a command with its output in a file, and return its status, or stop it when the task is cancelled.

    Python scripts write UTF-8 to the file, which on Windows would otherwise get the encoding of the locale.
    """
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        env=os.environ | {"PYTHONIOENCODING": "utf-8"},
    )
    try:
        return await process.wait()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        await process.wait()
        raise


async def run(just: Sequence[str], recipe: str, log: IO[bytes], slots: asyncio.Semaphore) -> bool:
    """Run a recipe once it gets a slot, tell how it has ended, and return whether it has passed."""
    async with slots:
        start = time.monotonic()
        status = await finish((*just, recipe), log)
    passed = status == 0
    result = "✅" if passed else f"❌ exit status {status}:"
    print(f"{result} {recipe} ({time.monotonic() - start:.1f} s)")
    return passed


async def run_all(just: Sequence[str], recipes: Sequence[str], jobs: int) -> list[str]:
    """Run the recipes, then show the output of the failed ones, and return their names."""
    task = asyncio.current_task()
    if sys.platform != "win32" and task is not None:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    slots = asyncio.Semaphore(jobs)
    with contextlib.ExitStack() as stack:
        logs = {recipe: stack.enter_context(tempfile.TemporaryFile()) for recipe in recipes}
        async with asyncio.TaskGroup() as group:
            runs = {recipe: group.create_task(run(just, recipe, log, slots)) for recipe, log in logs.items()}
        failed = [recipe for recipe, ended in runs.items() if not ended.result()]
        for recipe in failed:
            print(f"\n❌ Output of {recipe}:\n")
            logs[recipe].seek(0)
            shutil.copyfileobj(logs[recipe], sys.stdout.buffer)
            sys.stdout.buffer.flush()
    return failed


def main(just: Sequence[str], recipes: Sequence[str], jobs: int) -> int:
    """Run the recipes and return the exit status."""
    line_buffered()
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    try:
        failed = asyncio.run(run_all(just, recipes, jobs))
    except KeyboardInterrupt:
        warn("Interrupted")
        return INTERRUPTED
    except asyncio.CancelledError:
        warn("Terminated")
        return TERMINATED
    if failed:
        warn(f"\n❌ Failed: {', '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    if not sys.argv[2:]:
        warn(f"Usage: {sys.argv[0]} <just> <recipe>...")
        sys.exit(USAGE_STATUS)
    sys.exit(main(sys.argv[1:2], sys.argv[2:], os.cpu_count() or 1))
