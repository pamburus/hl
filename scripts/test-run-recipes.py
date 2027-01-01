#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Check how run-recipes.py runs recipes at the same time and reports the ones that fail.

A Python program stands in for just, so the test needs neither just nor a shell.
"""

import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import override

SCRIPT = Path(__file__).absolute().with_name("run-recipes.py")

# What the stand-in for just does for each recipe, in an empty directory. `first` and `second` pass only if they run at
# the same time, each waiting for the file of the other. `endless` takes some time to end when it is asked to, and
# leaves a file only then.
JUST = """
import signal, sys, time
from pathlib import Path

def stop(*_):
    time.sleep(0.5)
    Path("stopped").touch()
    sys.exit(1)

def meet(own, other):
    Path(own).touch()
    deadline = time.monotonic() + 30
    while not Path(other).exists():
        if time.monotonic() > deadline:
            sys.exit(f"{other} has not started")
        time.sleep(0.01)

match sys.argv[1]:
    case "first":
        meet("first", "second")
    case "second":
        meet("second", "first")
    case "quiet":
        print("the output of quiet")
    case "broken":
        print("to stdout", flush=True)
        print("to stderr", file=sys.stderr, flush=True)
        sys.exit(69)
    case "worse":
        sys.stdout.buffer.write(b"not UTF-8: \\xff\\n")
        sys.exit(1)
    case "reader":
        sys.exit(len(sys.stdin.read()))
    case "endless":
        signal.signal(signal.SIGTERM, stop)
        Path("started").touch()
        time.sleep(60)
    case "check":
        print("✅")
"""

# Runs main() of the script with the stand-in for just, which is a command with an argument.
RUN = """
import runpy, sys
from pathlib import Path
script, just, jobs, *recipes = sys.argv[1:]
sys.path.insert(0, str(Path(script).parent))
sys.exit(runpy.run_path(script)["main"]([sys.executable, just], recipes, int(jobs)))
"""


def expect(actual: object, expected: object, output: bytes = b"") -> None:
    """Fail with both values, and the output of the script, when they differ."""
    if actual != expected:
        message = f"Expected {expected!r}, got {actual!r}. Output: {output!r}"
        raise AssertionError(message)


class RunRecipesTest(unittest.TestCase):
    """Runs the script with a stand-in for just in an empty directory."""

    @override
    def setUp(self) -> None:
        """Write the stand-in for just."""
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root / "just.py").write_text(JUST, encoding="utf-8")

    def start(self, *recipes: str, jobs: int = 2) -> subprocess.Popen[bytes]:
        """Start the script with an encoding of the output that has no ✅, as a file can have it on Windows."""
        process = subprocess.Popen(
            [sys.executable, "-c", RUN, str(SCRIPT), "just.py", str(jobs), *recipes],
            cwd=self.root,
            env=os.environ | {"PYTHONIOENCODING": "cp1252"},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def run_recipes(self, *recipes: str, jobs: int = 2) -> tuple[int, bytes]:
        """Run the script and return its status and output."""
        process = self.start(*recipes, jobs=jobs)
        out, _ = process.communicate(timeout=60)
        return process.returncode, out.replace(b"\r\n", b"\n")

    def test_runs_at_the_same_time(self) -> None:
        """Recipes that wait for each other pass."""
        status, out = self.run_recipes("first", "second")
        expect(status, 0, out)

    def test_passed_recipes_show_only_their_names(self) -> None:
        """The output of a recipe that passes is left out."""
        status, out = self.run_recipes("quiet")
        expect(status, 0, out)
        expect(re.sub(r"\(\d+\.\d s\)", "(TIME)", out.decode()), "✅ quiet (TIME)\n")

    def test_failures_come_last_in_one_piece(self) -> None:
        """The other recipes still run, then the whole output of each failed one follows, and the names end it."""
        status, out = self.run_recipes("broken", "worse", "quiet", jobs=1)
        expect(status, 1, out)
        expected = (
            "❌ exit status 69: broken (TIME)\n"
            "❌ exit status 1: worse (TIME)\n"
            "✅ quiet (TIME)\n"
            "\n❌ Output of broken:\n\n"
            "to stdout\nto stderr\n"
            "\n❌ Output of worse:\n\n"
            "not UTF-8: "
        ).encode() + b"\xff\n\n\xe2\x9d\x8c Failed: broken, worse\n"
        expect(re.sub(rb"\(\d+\.\d s\)", b"(TIME)", out), expected)

    def test_recipes_write_utf8(self) -> None:
        """A recipe can print characters that the encoding of the locale does not have."""
        status, out = self.run_recipes("check")
        expect(status, 0, out)

    def test_recipes_get_no_input(self) -> None:
        """A recipe that reads its input gets its end at once, instead of waiting for the terminal."""
        status, out = self.run_recipes("reader")
        expect(status, 0, out)

    @unittest.skipIf(sys.platform == "win32", "Windows has no signal that asks a process to end")
    def test_stops_the_recipes_when_it_is_stopped(self) -> None:
        """A signal that ends the script ends its recipes too, and it waits for them."""
        for number, expected in ((signal.SIGINT, 130), (signal.SIGTERM, 143)):
            with self.subTest(signal=number.name):
                started = self.root / "started"
                stopped = self.root / "stopped"
                started.unlink(missing_ok=True)
                stopped.unlink(missing_ok=True)
                process = self.start("endless")
                deadline = time.monotonic() + 30
                while not started.exists():
                    if time.monotonic() > deadline:
                        self.fail("The recipe has not started")
                    time.sleep(0.01)
                process.send_signal(number)
                # The recipe holds no end of the pipe, so only the end of the script closes it.
                process.communicate(timeout=30)
                expect(process.returncode, expected)
                expect(stopped.exists(), expected=True)


if __name__ == "__main__":
    unittest.main()
