"""Making the changes of the issue scripts, or printing them in a dry run."""

import subprocess
import sys
from collections.abc import Iterable


def by_number(numbers: Iterable[str]) -> list[str]:
    """Return issue numbers in numeric order."""
    return sorted(numbers, key=int)


class Edits:
    """Runs the commands that change issues, and records failures instead of stopping."""

    def __init__(self, *, dry_run: bool) -> None:
        """Make no changes but print them if `dry_run` is set."""
        self.dry_run = dry_run
        self.failed = False

    def apply(self, *args: str) -> None:
        """Run a command, or print it in a dry run, and record a failure."""
        if self.dry_run:
            print(f"  (dry run) {' '.join(args)}", flush=True)
            return
        sys.stdout.flush()
        if subprocess.run(args, check=False).returncode != 0:
            self.failed = True
