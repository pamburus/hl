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
NESTED_SCHEMA_PROBE = "etc/defaults/themes/nested/schema-probe.toml"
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
                    probe = path / SCHEMA_PROBE
                    shutil.copy2(path / TEST_THEME, probe)
                    self._check_schema(path)

                    visible = path / ("new [file].toml" if os.name == "nt" else "new [file]\rname.toml")
                    shutil.copy2(ROOT / MALFORMED, visible)
                    self._check_schema(path, "invalid TOML")
                    run_git(path, "add", "--", visible.name)
                    self._check_schema(path, "invalid TOML")
                    visible.unlink()

                    probe.write_text("unknown = true\n", encoding="utf-8")
                    self._check_schema(path, "'unknown' was unexpected")
                    probe.unlink()

                    nested_probe = path / NESTED_SCHEMA_PROBE
                    nested_probe.parent.mkdir()
                    nested_probe.write_text("unknown = true\n", encoding="utf-8")
                    run_git(path, "add", "--", NESTED_SCHEMA_PROBE)
                    self._check_schema(path, "'unknown' was unexpected")
                    alternate = path / "alternate.taplo.toml"
                    alternate.write_text(
                        (path / ".taplo.toml").read_text(encoding="utf-8").split("[[rule]]", 1)[0],
                        encoding="utf-8",
                    )
                    with patch.dict(os.environ, TAPLO_CONFIG=alternate.name):
                        self._check_schema(path)
                    nested_probe.unlink()

                    permissive = path / "schema/json/permissive.json"
                    permissive.write_text("{}", encoding="utf-8")
                    probe.write_text(
                        "#:schema ../../../schema/json/permissive.json\nunknown = true\n", encoding="utf-8"
                    )
                    self._check_schema(path)
                    probe.unlink()

                    # Rename through a distinct path so the case change also works on case-insensitive filesystems.
                    (path / "etc").rename(path / "renamed-etc")
                    (path / "renamed-etc").rename(path / "ETC")
                    uppercase_probe = path / SCHEMA_PROBE.replace("etc/", "ETC/", 1)
                    uppercase_probe.write_text("unknown = true\n", encoding="utf-8")
                    self._check_schema(path)

                    if name == "checkout":
                        (path / TEST_THEME).write_text("unknown = true\n", encoding="utf-8")
                        self._check_schema(path, "unknown")

    @unittest.skipIf(os.name == "nt", "Unix paths with literal backslashes only")
    def test_theme_rule_in_checkout_with_backslashes(self) -> None:
        """Apply the configured theme schema when the checkout path contains backslashes."""
        with tempfile.TemporaryDirectory() as tmp:
            names = (
                r"check\out",
                r"check\out [lint]",
                r"check\.\out",
                r"check\..\out",
                r"check\\out",
                r"check#tag\out",
                r"check\out?tag\more#end\fragment",
                r"check\.?tag\out",
                r"check\..#tag\out",
                "check\\out\tname",
                "check\\out\nname",
                "check#tag\\out\rname",
            )
            for name in names:
                with self.subTest(checkout=name):
                    path = Path(tmp) / name
                    checkout(path)
                    probe = path / SCHEMA_PROBE
                    shutil.copy2(path / TEST_THEME, probe)
                    self._check_schema(path)
                    probe.write_text("unknown = true\n", encoding="utf-8")
                    self._check_schema(path, "'unknown' was unexpected")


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
