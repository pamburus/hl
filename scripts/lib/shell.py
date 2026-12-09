"""Recognize the shell scripts checked by ShellCheck."""

import re
from pathlib import Path
from typing import IO

# The first line of a script that a shell checked by shellcheck runs, directly or through `env` with its options.
SHEBANG = re.compile(r"#!\s*(\S*/env\s+(-\S*\s+)*|\S*/)(sh|bash|dash|ksh)(\s|$)")


def has_shell_shebang(file: IO[bytes]) -> bool | None:
    """Recognize a shell from the first-line prefix, or return None at end of stream."""
    line = file.readline(256)
    return SHEBANG.match(line.decode("utf-8", errors="replace")) is not None if line else None


def is_script(path: Path) -> bool:
    """Return whether a file is a `.sh` file or starts with the shebang of a shell that shellcheck checks."""
    if path.suffix == ".sh":
        return True
    with path.open("rb") as file:
        return has_shell_shebang(file) is True
