#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Exercise the changes that a build makes to its sources, and Cap'n Proto regeneration, in disposable checkouts.

Cargo compiles the build script once, in the working tree as usual, and the tests run it in copies of the repository.
"""

import contextlib
import errno
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from typing import override

from lib.cmd import UTF8
from lib.git import isolated_env, own_files, run_git
from lib.jsonl import records

ROOT = Path(__file__).resolve().parent.parent
BINDINGS = Path("src/index_capnp.rs")
RECORD = Path(".build/capnp/index.capnp.json")
HINT = b"Run `just regenerate-capnp`"
SCHEMAS = Path("schema/json")
# Seconds after which a build that waits for the test is stuck.
TIMEOUT = 120
CONFIG = Path("etc/defaults/config.toml")
# The file that a build updates first.
FIRST_CONFIG = Path("etc/defaults/config-ecs.toml")
THEME = Path("etc/defaults/themes/hl-dark.toml")
TEST_THEME = Path("src/testing/assets/themes/test.toml")
# A user of each schema and its path to the schema.
USERS = {
    CONFIG: ("config.schema.json", "../../"),
    THEME: ("theme.schema.v1.json", "../../../"),
    TEST_THEME: ("theme.schema.v0.json", "../../../../"),
}


def build_script() -> str:
    """Build the working tree and return the path of its compiled build script."""
    command = ["cargo", "check", "--locked", "--message-format=json"]
    output = subprocess.run(command, cwd=ROOT, check=True, stdout=subprocess.PIPE, **UTF8).stdout
    for message in records(output):
        if message["reason"] != "compiler-artifact" or message["target"]["kind"] != ["custom-build"]:
            continue
        if Path(message["manifest_path"]).resolve() == ROOT / "Cargo.toml":
            path: str = message["filenames"][0]
            return path
    error = "Cargo did not report the build script"
    raise AssertionError(error)


class BuildCheckoutTest(unittest.TestCase):
    """Verify what an ordinary build changes in the checkout, and what it only checks."""

    script: str

    @classmethod
    @override
    def setUpClass(cls) -> None:
        """Compile the build script."""
        cls.script = build_script()

    @override
    def setUp(self) -> None:
        """Copy the files of the repository."""
        self.files = own_files(ROOT)
        self.checkout = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="hl-build-checkout-")))
        for path in self.files:
            dest = self.checkout / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / path, dest)
        self.env = isolated_env()
        for name in ("HL_REGENERATE_CAPNP", "HL_DEFAULTS"):
            self.env.pop(name, None)

    def _build(self, **env: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run([self.script], cwd=self.checkout, env=self.env | env, check=False, capture_output=True)

    def _check_built(self, **env: str) -> bytes:
        """Expect a successful build and return its output."""
        result = self._build(**env)
        if result.returncode != 0:
            self.fail(result.stderr.decode(errors="replace"))
        return result.stdout

    def _check_rejected(self, *messages: bytes, **env: str) -> None:
        """Expect a failed build that reports the messages and changes nothing."""
        before = self._contents()
        result = self._build(**env)
        if result.returncode == 0 or not all(message in result.stderr for message in messages):
            self.fail(f"Expected a failed build with {messages}:\n{result.stderr.decode(errors='replace')}")
        self._check_contents(before)

    def _contents(self) -> dict[Path, bytes]:
        return {path: (self.checkout / path).read_bytes() for path in self.files}

    def _check_contents(self, expected: dict[Path, bytes]) -> None:
        changed = [str(path) for path, content in self._contents().items() if content != expected[path]]
        if changed:
            self.fail(f"Unexpected contents of {changed}")

    def _first_line(self, path: Path) -> str:
        return (self.checkout / path).read_text(encoding="utf-8").split("\n", 1)[0]

    def _commit_checkout(self, branch: str) -> None:
        """Make the checkout a repository with one commit on a branch."""
        run_git(self.checkout, "init", "-q", "-b", branch)
        # Maintenance in the background could still write while the directory is removed.
        run_git(self.checkout, "config", "maintenance.auto", "false")
        run_git(self.checkout, "config", "gc.auto", "0")
        run_git(self.checkout, "add", ".")
        run_git(self.checkout, "commit", "-qm", "base")

    def _record_schemas(self) -> str:
        """Record the schemas of the checkout as released, since they may already differ, and return their URL."""
        url: str = tomllib.loads((self.checkout / "schema/released.toml").read_text(encoding="utf-8"))["url"]
        record = ["uv", "run", "--script", "scripts/record-released-schemas.py", url]
        subprocess.run(record, cwd=self.checkout, env=self.env, check=True)
        return url

    def test_capnp_regeneration_requires_opt_in(self) -> None:
        """Repair a stale record and verify an ordinary build accepts the repaired pair."""
        subprocess.run(["capnp", "--version"], check=True)
        self._check_built()

        record = self.checkout / RECORD
        current_record = json.loads(record.read_text(encoding="utf-8"))
        for field, value in (("source", "0" * 64), ("target", "0" * 64), ("generator", "0.0.0")):
            with self.subTest(stale_field=field):
                record.write_text(json.dumps(current_record | {field: value}), encoding="utf-8")
                self._check_rejected(HINT)

        # Regeneration can run in a container as another user, so it leaves the defaults as they are.
        theme = self.checkout / THEME
        current = theme.read_bytes()
        stale = re.sub(rb"(?m)^version = .*$", b'version = "0.0"', current, count=1)
        theme.write_bytes(stale)
        self._check_built(HL_REGENERATE_CAPNP="1")
        if theme.read_bytes() != stale:
            self.fail("Regeneration updated the defaults")
        theme.write_bytes(current)
        if json.loads(record.read_text(encoding="utf-8"))["generator"] != current_record["generator"]:
            self.fail("Regeneration left the stale generator version unchanged")
        self._check_built()

        (self.checkout / BINDINGS).write_bytes(b"\xff\n")
        self._check_rejected(HINT)

        self._check_built(HL_REGENERATE_CAPNP="1")
        self._check_built()

    def test_defaults_follow_schemas(self) -> None:
        """Update the references to a changed schema and restore them once the change is undone."""
        url = self._record_schemas()
        self._check_built()
        released = self._contents()
        times = {path: (self.checkout / path).stat().st_mtime_ns for path in self.files}
        self._check_built(HL_DEFAULTS="check")
        self._check_built()
        self._check_contents(released)
        if times != {path: (self.checkout / path).stat().st_mtime_ns for path in self.files}:
            self.fail("A build wrote files that were already right")

        for path, (name, _) in USERS.items():
            if self._first_line(path) != f"#:schema {url}{name}":
                self.fail(f"{path} does not refer to the released schema: {self._first_line(path)}")
            schema = self.checkout / SCHEMAS / name
            schema.write_bytes(released[SCHEMAS / name] + b"\n")
        self._check_rejected(*(path.name.encode() for path in USERS), b"Run `just check`", HL_DEFAULTS="check")
        self._check_built()
        for path, (name, up) in USERS.items():
            if self._first_line(path) != f"#:schema {up}{SCHEMAS.as_posix()}/{name}":
                self.fail(f"{path} does not refer to the changed schema: {self._first_line(path)}")
        self._check_built(HL_DEFAULTS="check")

        for name, _ in USERS.values():
            (self.checkout / SCHEMAS / name).write_bytes(released[SCHEMAS / name])
        # The path still names the right schema, as in a file that lands while a release with that schema is running.
        self._check_built(HL_DEFAULTS="check")
        self._check_built()
        self._check_contents(released)

        theme = self.checkout / THEME
        # Line endings of a checkout on Windows make no difference and stay as they are.
        crlf = released[THEME].replace(b"\n", b"\r\n")
        version = next(line for line in crlf.splitlines() if line.startswith(b"version = "))
        theme.write_bytes(crlf.replace(version, b'version = "0.0"'))
        self._check_rejected(b"expected `" + version + b"`", HL_DEFAULTS="check")
        self._check_built()
        if theme.read_bytes() != crlf:
            self.fail("The build did not restore the theme version alone")

        theme.write_bytes(released[THEME].replace(USERS[THEME][0].encode(), b"missing.schema.json", 1))
        self._check_rejected(b"Failed to read the schema that")

        self._check_rejected(b"Unexpected value", HL_DEFAULTS="unknown")

    @unittest.skipIf(os.name == "nt", "Windows has no named pipes in the file system")
    def test_edit_during_update_is_kept(self) -> None:
        """Stop the build instead of overwriting a file that was saved after the build read it."""
        self._record_schemas()
        self._check_built()
        expected = (self.checkout / FIRST_CONFIG).read_bytes() + b"# edit\n"
        result = self._build_with_changed_file(expected)
        if (self.checkout / FIRST_CONFIG).read_bytes() != expected:
            self.fail("The build overwrote the edit")
        if result.returncode == 0 or b"Build again" not in result.stderr:
            self.fail(f"Expected the build to stop:\n{result.stderr.decode(errors='replace')}")
        self._check_built()
        if not (self.checkout / FIRST_CONFIG).read_bytes().endswith(b"# edit\n"):
            self.fail("The next build dropped the edit")

    @unittest.skipIf(os.name == "nt", "Windows has no named pipes in the file system")
    def test_edit_of_accepted_file(self) -> None:
        """Stop the build for an edit made during an update also if the check accepts the reference as it was."""
        tag = self._record_schemas().split("/")[5]
        self._check_built()
        first = self.checkout / FIRST_CONFIG
        older = first.read_bytes().replace(f"/{tag}/".encode(), b"/v0.1.0/", 1)
        first.write_bytes(older)
        edited = older + b"# edit\n"
        result = self._build_with_changed_file(edited, change_schema=False)
        if result.returncode == 0 or b"Build again" not in result.stderr:
            self.fail(f"Expected the build to stop:\n{result.stderr.decode(errors='replace')}")
        if first.read_bytes() != edited:
            self.fail("The build overwrote the edit")

    @unittest.skipIf(os.name == "nt", "Windows has no named pipes in the file system")
    def test_update_by_another_build(self) -> None:
        """Accept a file that another build has updated the same way after this build read it."""
        url = self._record_schemas()
        self._check_built()
        name, up = USERS[CONFIG]
        content = (self.checkout / FIRST_CONFIG).read_bytes()
        updated = content.replace(f"{url}{name}".encode(), f"{up}{SCHEMAS.as_posix()}/{name}".encode())
        if updated == content:
            self.fail(f"{FIRST_CONFIG} does not refer to the released schema")
        result = self._build_with_changed_file(updated)
        if result.returncode != 0:
            self.fail(result.stderr.decode(errors="replace"))
        if (self.checkout / FIRST_CONFIG).read_bytes() != updated:
            self.fail("The build changed a file that was already right")

    def test_version_of_updating_build(self) -> None:
        """Mark the version as dirty in the build that updates the files of a clean checkout."""
        manifest = tomllib.loads((self.checkout / "Cargo.toml").read_text(encoding="utf-8"))
        if "-" not in manifest["workspace"]["package"]["version"]:
            self.skipTest("The version of a release does not show the state of the checkout")
        theme = self.checkout / THEME
        stale = re.sub(r"(?m)^version = .*$", 'version = "0.0"', theme.read_text(encoding="utf-8"), count=1)
        theme.write_text(stale, encoding="utf-8")
        self._commit_checkout("main")
        output = self._check_built().decode("utf-8")
        versions = [line for line in output.splitlines() if line.startswith("cargo:rustc-env=VERSION=")]
        if len(versions) != 1 or not versions[0].endswith(".dirty"):
            self.fail(f"Expected one dirty version: {versions}")

    def test_reference_to_older_release(self) -> None:
        """Accept an older release in check mode while the schema is unchanged, and update it in an ordinary build."""
        url = self._record_schemas()
        self._check_built()
        name, _ = USERS[CONFIG]
        config = self.checkout / CONFIG
        current = config.read_bytes()
        tag = url.split("/")[5]
        for other, accepted in (("v0.1.0", True), ("develop", False)):
            older = current.replace(f"/{tag}/".encode(), f"/{other}/".encode(), 1)
            config.write_bytes(older)
            if accepted:
                self._check_built(HL_DEFAULTS="check")
                if config.read_bytes() != older:
                    self.fail("The check changed the reference")
            else:
                self._check_rejected(b"config.toml", HL_DEFAULTS="check")
            self._check_built()
            if config.read_bytes() != current:
                self.fail(f"The build left the reference to {other}")

        # The record of a fork names the fork.
        repository = "/".join(url.split("/")[3:5])
        config.write_bytes(current.replace(f"/{repository}/".encode(), f"/{repository}-other/".encode(), 1))
        self._check_rejected(b"config.toml", HL_DEFAULTS="check")

        config.write_bytes(current.replace(f"/{tag}/".encode(), b"/v0.1.0/", 1))
        schema = self.checkout / SCHEMAS / name
        schema.write_bytes(schema.read_bytes() + b"\n")
        self._check_rejected(b"config.toml", HL_DEFAULTS="check")

    @unittest.skipIf(os.name == "nt", "Windows has no read-only directories")
    def test_read_only_sources(self) -> None:
        """Build from sources that cannot be written if the check accepts them, and fail otherwise."""
        tag = self._record_schemas().split("/")[5]
        self._check_built()
        config = self.checkout / CONFIG
        older = config.read_bytes().replace(f"/{tag}/".encode(), b"/v0.1.0/", 1)
        config.write_bytes(older)
        self.addCleanup(config.parent.chmod, 0o755)
        config.parent.chmod(0o555)
        self._check_built(HL_DEFAULTS="check")
        if b"could not update etc/defaults/config.toml" not in self._check_built():
            self.fail("The build did not report that it could not update the reference")
        if config.read_bytes() != older:
            self.fail("The build changed a file in a read-only directory")

        schema = self.checkout / SCHEMAS / USERS[CONFIG][0]
        schema.write_bytes(schema.read_bytes() + b"\n")
        self._check_rejected(b"It is outdated", b"config-ecs.toml:1: expected")

    def test_merge_of_records(self) -> None:
        """Keep the whole record of the target when both sides of a merge have changed it, and merge a change of one."""
        record = self.checkout / "schema/released.toml"
        original = record.read_text(encoding="utf-8")
        lines = original.splitlines(keepends=True)
        hashes = [index for index, line in enumerate(lines) if line.startswith('"')]
        target, source = (
            "".join(
                re.sub(r"/v[^/]+/", f"/{tag}/", re.sub(r'= "\w', '= "x', line) if index == changed else line)
                for index, line in enumerate(lines)
            )
            for tag, changed in (("v9.1.0", hashes[0]), ("v9.0.1", hashes[-1]))
        )
        self._commit_checkout("target")
        run_git(self.checkout, "switch", "-qc", "source")
        record.write_text(source, encoding="utf-8")
        run_git(self.checkout, "commit", "-qam", "source")
        run_git(self.checkout, "switch", "-qc", "unchanged", "target")
        run_git(self.checkout, "commit", "-q", "--allow-empty", "-m", "unchanged")
        run_git(self.checkout, "merge", "-q", "--no-edit", "source")
        if record.read_text(encoding="utf-8") != source:
            self.fail("A change of one side was not merged")

        run_git(self.checkout, "switch", "-q", "target")
        record.write_text(target, encoding="utf-8")
        run_git(self.checkout, "commit", "-qam", "target")
        merge = subprocess.run(
            ["git", "merge", "source"], cwd=self.checkout, env=self.env, check=False, capture_output=True
        )
        if merge.returncode == 0 or record.read_text(encoding="utf-8") != target:
            self.fail("The merge combined the two records")

    def test_hidden_files(self) -> None:
        """Skip the hidden files that other programs put next to the defaults."""
        # The attributes that macOS keeps in a file of its own on some file systems.
        (self.checkout / CONFIG.with_name(f"._{CONFIG.name}")).write_bytes(b"\x00\x05\x16\x07\xff")
        # The dangling symlink with which Emacs marks a file that has unsaved changes. It needs a privilege on Windows.
        with contextlib.suppress(OSError):
            (self.checkout / CONFIG.with_name(f".#{CONFIG.name}")).symlink_to("user@host.1234:5678")
        self._check_built(HL_DEFAULTS="check")

    def _build_with_changed_file(
        self, content: bytes, *, change_schema: bool = True
    ) -> subprocess.CompletedProcess[bytes]:
        """Build, and change the first file that uses the config schema after the build has read it.

        The schema is changed as well by default, which makes that file outdated.
        """
        schema = self.checkout / SCHEMAS / USERS[CONFIG][0]
        changed = schema.read_bytes() + (b"\n" if change_schema else b"")
        # The build reads a file and then its schema, so with a pipe as the schema it waits there until it is written.
        schema.unlink()
        os.mkfifo(schema)
        with subprocess.Popen(
            [self.script], cwd=self.checkout, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        ) as build:
            pipe = self._open_for_reader(schema, build)
            (self.checkout / FIRST_CONFIG).write_bytes(content)
            os.write(pipe, changed)
            # Later readers get a regular file.
            schema.unlink()
            schema.write_bytes(changed)
            os.close(pipe)
            try:
                _, errors = build.communicate(timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                # Otherwise, the end of the block would wait for it without a limit.
                build.kill()
                raise
        return subprocess.CompletedProcess(self.script, build.returncode, stderr=errors)

    def _open_for_reader(self, pipe: Path, build: subprocess.Popen[bytes]) -> int:
        """Open a named pipe for writing once the build has opened it for reading."""
        deadline = time.monotonic() + TIMEOUT
        while build.poll() is None and time.monotonic() < deadline:
            try:
                fd = os.open(pipe, os.O_WRONLY | os.O_NONBLOCK)
            except OSError as error:
                if error.errno != errno.ENXIO:
                    raise
                time.sleep(0.01)
            else:
                os.set_blocking(fd, True)
                return fd
        build.kill()
        message = "The build did not read the schema"
        raise AssertionError(message)


if __name__ == "__main__":
    os.chdir(ROOT)
    unittest.main()
