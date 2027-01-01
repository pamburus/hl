#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Exercise Taplo file selection through the schema recipe in isolated Git checkouts."""

import errno
import os
import shutil
import socketserver
import subprocess
import tempfile
import threading
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import override
from unittest.mock import call, patch

from lib.cmd import UTF8, passes_file_batches
from lib.git import isolated_env, run_git

ROOT = Path(__file__).absolute().parent.parent
MALFORMED = "src/testing/assets/fixtures/themes/malformed.toml"
UNKNOWN_ELEMENTS = "src/testing/assets/fixtures/themes/test-unknown-elements.toml"
CONFIG = "etc/defaults/config.toml"
THEME = "etc/defaults/themes/hl-dark.toml"
TEST_THEMES = ("src/testing/assets/themes/test.toml", "src/testing/assets/fixtures/themes/test.toml")
NESTED_THEME = "etc/defaults/themes/nested/theme.toml"
# A file that uses a schema which is not in the repository.
FOREIGN = "build/readme-help-window.toml"
UNEXPECTED = "'unknown' was unexpected"


def checkout(path: Path) -> None:
    """Copy the schema recipe and its inputs, with the schemas of the repository and a file for each of them."""
    for name in (
        ".taplo.toml",
        "build/ci/tooling.just",
        "justfile",
        "tombi.toml",
        "scripts/check-toml.py",
        "scripts/lib/cmd.py",
        "scripts/lib/git.py",
        "schema/json/config.schema.json",
        "schema/json/theme.schema.v0.json",
        "schema/json/theme.schema.v1.json",
        MALFORMED,
        CONFIG,
        THEME,
        FOREIGN,
        *TEST_THEMES,
    ):
        dest = path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, dest)
    shutil.copy2(ROOT / MALFORMED, path / UNKNOWN_ELEMENTS)

    ignored = path / ".claude/worktrees/nested"
    ignored.mkdir(parents=True)
    shutil.copy2(ROOT / MALFORMED, ignored / "malformed.toml")
    (path / ".gitignore").write_text(".claude/\n", encoding="utf-8")
    run_git(path, "init", "-q")
    run_git(path, "add", "--", ".gitignore", MALFORMED, UNKNOWN_ELEMENTS)


def add_unknown_key(path: Path) -> None:
    """Add a key that no schema of hl allows after the `#:schema` line of a file."""
    directive, rest = path.read_text(encoding="utf-8").split("\n", 1)
    path.write_text(f"{directive}\nunknown = true\n{rest}", encoding="utf-8")


def run_proxied(path: Path, *args: str, proxy: str) -> subprocess.CompletedProcess[str]:
    """Run a command in a fixture checkout with all its requests going to a proxy."""
    env = {name: value for name, value in isolated_env().items() if name.upper() != "NO_PROXY"}
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env |= {name: proxy, name.lower(): proxy}
    return subprocess.run(
        args, check=False, cwd=path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **UTF8
    )


@contextmanager
def refusing_proxy() -> Iterator[tuple[str, list[str]]]:
    """Run a proxy that refuses every request, and yield its URL and the requests it got."""
    requests: list[str] = []

    class Handler(socketserver.StreamRequestHandler):
        @override
        def handle(self) -> None:
            requests.append(self.rfile.readline().decode(**UTF8))
            self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_address[1]}", requests
        finally:
            server.shutdown()


class TaploFiles(unittest.TestCase):
    """Check the production recipe with intentionally malformed fixtures and new TOML files."""

    def _check_schema(self, path: Path, error: str = "") -> None:
        """Run the Taplo part of the recipe, which must download nothing whether or not it finds an error."""
        with refusing_proxy() as (proxy, requests):
            command = ("just", "--set", "repository-state", "none", "--no-deps", "check-schema")
            proc = run_proxied(path, *command, proxy=proxy)
        if (proc.returncode == 0) == bool(error) or error not in proc.stdout or requests:
            self.fail(f"{requests}\n{proc.stdout}")

    def test_git_files(self) -> None:
        """Skip ignored and excluded fixtures, and check the other files in any checkout path."""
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
                    # A configuration of the user, which could exclude files, makes no difference.
                    config = Path(tmp) / "taplo.toml"
                    config.write_text('exclude = ["**"]\n', encoding="utf-8")
                    with patch.dict(os.environ, TAPLO_CONFIG=str(config)):
                        self._check_schema(path, "invalid TOML")

    def test_schemas(self) -> None:
        """Check each kind of file against its schema in the checkout, whatever its `#:schema` line names."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "checkout"
            checkout(path)
            (path / NESTED_THEME).parent.mkdir()
            for name in (CONFIG, THEME, NESTED_THEME, *TEST_THEMES):
                with self.subTest(file=name):
                    file = path / name
                    shutil.copy2(ROOT / (THEME if name == NESTED_THEME else name), file)
                    self._check_schema(path)
                    add_unknown_key(file)
                    self._check_schema(path, UNEXPECTED)
                    file.write_text(file.read_text(encoding="utf-8").split("\n", 1)[1], encoding="utf-8")
                    self._check_schema(path, UNEXPECTED)
                    file.unlink()
                    if name != NESTED_THEME:
                        self._check_schema(path, "No file to check with")
                        shutil.copy2(ROOT / name, file)

            unlisted = path / "src/testing/assets/fixtures/themes/new.toml"
            shutil.copy2(ROOT / TEST_THEMES[0], unlisted)
            self._check_schema(path, "new.toml uses theme.schema.v0.json")
            unlisted.unlink()

            # The schema decides, not the file: the same file fails once its schema no longer allows it.
            (path / "schema/json/theme.schema.v1.json").write_text('{"required": ["missing"]}', encoding="utf-8")
            self._check_schema(path, "missing")

    def test_proxy_notices_downloads(self) -> None:
        """Verify that Taplo would send its downloads to the proxy with which the other tests notice them."""
        with tempfile.TemporaryDirectory() as tmp, refusing_proxy() as (proxy, requests), patch.dict(os.environ):
            # A configuration of the user could turn the schemas off.
            os.environ.pop("TAPLO_CONFIG", None)
            shutil.copy2(ROOT / FOREIGN, tmp)
            run_proxied(Path(tmp), "taplo", "check", "--no-auto-config", Path(FOREIGN).name, proxy=proxy)
            if "CONNECT raw.githubusercontent.com:443 HTTP/1.1" not in map(str.strip, requests):
                self.fail(f"The proxy got no request for the schema: {requests}")

    @unittest.skipIf(os.name == "nt", "Unix paths with characters that Windows does not allow in names")
    def test_unusual_checkout_paths(self) -> None:
        """Find the schemas and the files when the checkout path contains characters that URLs or globs interpret."""
        with tempfile.TemporaryDirectory() as tmp:
            names = (
                "hl #2% $HOME`x`\\",
                r"check\out [lint]",
                r"check\..\out",
                r"check\out?tag\more#end\fragment",
                "check\\out\tname",
                "check#tag\\out\rname",
                "check{a,b}\nname",
            )
            for name in names:
                with self.subTest(checkout=name):
                    path = Path(tmp) / name
                    checkout(path)
                    self._check_schema(path)
                    add_unknown_key(path / THEME)
                    self._check_schema(path, UNEXPECTED)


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
