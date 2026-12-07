#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Exercise Taplo file selection through the schema recipe in isolated Git checkouts."""

import errno
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from lib.cmd import UTF8, passes_file_batches
from lib.git import isolated_env, run_git

ROOT = Path(__file__).absolute().parent.parent
MALFORMED = "src/testing/assets/fixtures/themes/malformed.toml"
UNKNOWN_ELEMENTS = "src/testing/assets/fixtures/themes/test-unknown-elements.toml"
THEME_SCHEMA = "schema/json/theme.schema.json"
SCHEMA_PROBE = "etc/defaults/themes/schema-probe.toml"


def checkout(path: Path) -> None:
    """Copy the schema recipe and its inputs, using a local theme schema without remote references."""
    for name in (
        ".taplo.toml",
        "justfile",
        "scripts/check-toml.py",
        "scripts/lib/cmd.py",
        "scripts/lib/git.py",
        MALFORMED,
    ):
        dest = path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, dest)

    for name in (THEME_SCHEMA, SCHEMA_PROBE):
        (path / name).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "schema/json/theme.schema.v0.json", path / THEME_SCHEMA)
    shutil.copy2(ROOT / MALFORMED, path / UNKNOWN_ELEMENTS)
    theme = path / "src/testing/assets/themes/test.toml"
    theme.parent.mkdir(parents=True)
    theme.write_text('tags = ["dark"]\n', encoding="utf-8")

    ignored = path / ".claude/worktrees/nested"
    ignored.mkdir(parents=True)
    shutil.copy2(ROOT / MALFORMED, ignored / "malformed.toml")
    (path / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    run_git(path, "init", "-q")
    run_git(path, "add", "--", ".gitignore", MALFORMED, UNKNOWN_ELEMENTS)


class TaploFiles(unittest.TestCase):
    """Check the production recipe with intentionally malformed fixtures and new TOML files."""

    def _check_schema(self, path: Path, error: str = "") -> None:
        proc = subprocess.run(
            ["just", "--set", "repository-state", "none", "--no-deps", "check-schema"],
            check=False,
            cwd=path,
            env=isolated_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **UTF8,
        )
        if proc.returncode != (1 if error else 0) or error not in proc.stdout:
            self.fail(proc.stdout)

    def test_git_files_and_theme_rules(self) -> None:
        """Skip ignored and excluded fixtures, check visible paths, and apply the theme schema."""
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("checkout", "checkout [lint]"):
                with self.subTest(checkout=name):
                    path = Path(tmp) / name
                    checkout(path)
                    self._check_schema(path)

                    visible = path / ("new [file].toml" if os.name == "nt" else "new [file]\rname.toml")
                    shutil.copy2(ROOT / MALFORMED, visible)
                    self._check_schema(path, "invalid TOML")
                    visible.unlink()

                    (path / SCHEMA_PROBE).write_text("unknown = true\n", encoding="utf-8")
                    self._check_schema(path, "unknown")


class ArgumentLimits(unittest.TestCase):
    """Exercise batch retries without depending on the host's command-line limit."""

    def test_both_batches_contribute_to_status(self) -> None:
        """Check that both batches get the same options and either failure is reported."""
        root = Path("checkout")
        args = ("taplo", "check", "--config", ".taplo.toml", "--")
        files = ["first.toml", "last.toml"]
        expected = [
            call(*args, *files, cwd=root),
            call(*args, files[0], cwd=root),
            call(*args, files[1], cwd=root),
        ]
        for first, second in ((True, True), (False, True), (True, False)):
            outcomes = [OSError(errno.E2BIG, "argument list too long"), first, second]
            with (
                self.subTest(first=first, second=second),
                patch("lib.cmd.passes", side_effect=outcomes) as run,
            ):
                ok = passes_file_batches(*args, files=files, cwd=root)
                if ok != (first and second) or run.call_args_list != expected:
                    self.fail(f"Unexpected result {ok} for calls {run.call_args_list}")


if __name__ == "__main__":
    unittest.main()
