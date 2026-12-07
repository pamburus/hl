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
from typing import override
from unittest.mock import call, patch

from lib.cmd import UTF8, passes_file_batches
from lib.git import isolated_env, run_git

ROOT = Path(__file__).absolute().parent.parent
MALFORMED = "src/testing/assets/fixtures/themes/malformed.toml"
UNKNOWN_ELEMENTS = "src/testing/assets/fixtures/themes/test-unknown-elements.toml"
THEME_SCHEMA = "schema/json/theme.schema.json"
SCHEMA_PROBE = "etc/defaults/themes/schema-probe.toml"
TEST_THEME = "src/testing/assets/themes/test.toml"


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
    theme = path / TEST_THEME
    theme.parent.mkdir(parents=True)
    theme.write_text('tags = ["dark"]\n', encoding="utf-8")

    ignored = path / ".claude/worktrees/nested"
    ignored.mkdir(parents=True)
    shutil.copy2(ROOT / MALFORMED, ignored / "malformed.toml")
    (path / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    run_git(path, "init", "-q")
    run_git(path, "add", "--", ".gitignore", MALFORMED, UNKNOWN_ELEMENTS)


def check_schema(path: Path) -> subprocess.CompletedProcess[str]:
    """Run the Taplo part of the production schema recipe in a fixture checkout."""
    return subprocess.run(
        ["just", "--set", "repository-state", "none", "--no-deps", "check-schema"],
        check=False,
        cwd=path,
        env=isolated_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **UTF8,
    )


class TaploFiles(unittest.TestCase):
    """Check the production recipe with intentionally malformed fixtures and new TOML files."""

    def _check_schema(self, path: Path, error: str = "") -> None:
        proc = check_schema(path)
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
                    run_git(path, "add", "--", visible.name)
                    self._check_schema(path, "invalid TOML")
                    visible.unlink()

                    # Taplo 0.10 builds Windows document URLs with a leading slash before the drive letter,
                    # which its configured schema globs do not match. The explicit schema check still works.
                    if os.name != "nt":
                        probe = path / SCHEMA_PROBE
                        probe.write_text("unknown = true\n", encoding="utf-8")
                        self._check_schema(path, "unknown")
                        probe.unlink()

                    if name == "checkout":
                        (path / TEST_THEME).write_text("unknown = true\n", encoding="utf-8")
                        self._check_schema(path, "unknown")


@unittest.skipUnless(os.name == "nt", "Windows drive-letter paths only")
class WindowsConfiguredTheme(unittest.TestCase):
    """Exercise the known failure on Windows without masking setup or unrelated recipe errors."""

    @override
    def setUp(self) -> None:
        """Run Taplo and distinguish the known result from unrelated failures."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "checkout"
            checkout(path)
            (path / SCHEMA_PROBE).write_text("unknown = true\n", encoding="utf-8")
            self.result = check_schema(path)
        output = self.result.stdout
        schema_rejected = self.result.returncode == 1 and "'unknown' was unexpected" in output
        if SCHEMA_PROBE not in output or (self.result.returncode != 0 and not schema_rejected):
            self.fail(output)

    # https://github.com/pamburus/hl/issues/2133
    @unittest.expectedFailure
    def test_configured_theme_rule_on_windows(self) -> None:
        """Check that Windows also rejects theme properties outside the configured schema."""
        if self.result.returncode == 0:
            self.fail("Taplo accepted an unknown default-theme property")


class WindowsCommandLineTooLongError(OSError):
    """Simulate the CreateProcess error on any host."""

    winerror = 206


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
        limits = (
            OSError(errno.E2BIG, "argument list too long"),
            WindowsCommandLineTooLongError(errno.EINVAL, "WinError"),
        )
        for limit in limits:
            for first, second in ((True, True), (False, True), (True, False)):
                with (
                    self.subTest(limit=limit, first=first, second=second),
                    patch("lib.cmd.passes", side_effect=[limit, first, second]) as run,
                ):
                    ok = passes_file_batches(*args, files=files, cwd=root)
                    if ok != (first and second) or run.call_args_list != expected:
                        self.fail(f"Unexpected result {ok} for calls {run.call_args_list}")


if __name__ == "__main__":
    unittest.main()
