"""Fake commands for tests: Python scripts that take the place of commands on PATH, without a shell."""

import sys
from pathlib import Path

# What quotes of `env -S` in a shebang need in the place of a character.
ESCAPES = str.maketrans({"\\": r"\\", '"': r"\"", "$": r"\$", " ": r"\_"})


def add_command(directory: Path, name: str, source: str) -> None:
    """Add a fake command to a directory on PATH, a script that the Python running the test runs.

    The command finds its own path in `sys.argv[0]`, without an extension also on Windows. There, programs start the
    batch file next to the script, and the sh that runs the lines of recipes starts the script by its shebang.
    """
    path = directory / name
    if sys.platform == "win32":
        path.with_suffix(".cmd").write_text(f'@"{sys.executable}" "%~dpn0" %*\n', encoding="utf-8")
        # env takes a path with an equals sign for a variable, and nice, which changes nothing with 0, does not.
        interpreter = f'-S /usr/bin/nice -n 0 "{Path(sys.executable).as_posix().translate(ESCAPES)}"'
    else:
        # A shebang does not take every path, so env finds a link on PATH. Windows needs a privilege to make one.
        interpreter = "fake-python"
        python = directory / interpreter
        python.unlink(missing_ok=True)
        python.symlink_to(sys.executable)
    path.write_text(f"#!/usr/bin/env {interpreter}\n{source}", encoding="utf-8", newline="\n")
    path.chmod(0o755)
