#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Exercise the commit to the branch of a dependency update."""

import base64
import contextlib
import io
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest import TestCase
from unittest import main as run_tests
from unittest.mock import patch

main = runpy.run_path(str(Path(__file__).with_name("commit-to-update.py")))["main"]
HEAD, NEWER = "a" * 40, "b" * 40
BRANCH = "renovate/update"
PULL: dict[str, Any] = {
    "user": {"login": "renovate[bot]"},
    "head": {"repo": {"full_name": "o/r"}, "sha": HEAD},
    "base": {"ref": "develop"},
}
COMMITTED = "writer: gh api graphql --input - --jq .data.createCommitOnBranch.commit.url"


def expect(actual: object, expected: object) -> None:
    """Raise an error with both values when a test expectation fails."""
    if actual != expected:
        msg = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(msg)


class CommitTest(TestCase):
    """Check when the script commits, and what."""

    def run_main(
        self, pull: dict[str, Any], *, accepted: bool = True, remote: str = HEAD
    ) -> tuple[int, list[str], str]:
        """Return the status, the commands that write, and the request of the commit."""
        calls: list[str] = []
        sent = ""

        def command(args: tuple[str, ...], **kwargs: Any) -> subprocess.CompletedProcess[str]:  # noqa: ANN401 - as in run
            nonlocal sent
            token = (kwargs["env"] or os.environ)["GH_TOKEN"]
            if args[0] == "git":
                expect(args[1:], ("ls-remote", "https://host/o/r", f"refs/heads/{BRANCH}"))
                return subprocess.CompletedProcess(args, 0, f"{remote}\trefs/heads/{BRANCH}\n" if remote else "")
            if "graphql" in args:
                calls.append(f"{token}: {' '.join(args)}")
                sent = kwargs["input"]
                return subprocess.CompletedProcess(args, 0 if accepted else 1, "")
            expect((token, f"head=o:{BRANCH}" in args), ("reader", True))
            return subprocess.CompletedProcess(args, 0, json.dumps([pull] if pull else []))

        tokens = {"GH_TOKEN": "reader", "WRITE_TOKEN": "writer"}
        with TemporaryDirectory() as directory:
            file = Path(directory) / "a=b"
            file.write_bytes(b"new\r\n")
            args = ["--target", "stable|develop", "--message", "headline\n\nbody\n", BRANCH, HEAD, f"Cargo.toml={file}"]
            with (
                patch.dict(os.environ, tokens | {"GITHUB_REPOSITORY": "o/r", "GITHUB_SERVER_URL": "https://host"}),
                patch.object(sys, "argv", ["commit-to-update.py", *args]),
                patch("subprocess.run", command),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                return main(), calls, sent

    def test_commit(self) -> None:
        """The commit has the files and the message, and applies only to the head that they were made for."""
        status, calls, sent = self.run_main(PULL)
        expect((status, calls), (0, [COMMITTED]))
        expect(
            json.loads(sent)["variables"]["input"],
            {
                "branch": {"repositoryNameWithOwner": "o/r", "branchName": BRANCH},
                "expectedHeadOid": HEAD,
                "message": {"headline": "headline", "body": "body"},
                "fileChanges": {
                    "additions": [{"path": "Cargo.toml", "contents": base64.b64encode(b"new\r\n").decode()}]
                },
            },
        )

    def test_changed_update(self) -> None:
        """Nothing happens when the pull request is not the update that the files were made for."""
        for case, pull in (
            ("closed", {}),
            ("new head", PULL | {"head": PULL["head"] | {"sha": NEWER}}),
            ("somebody else", PULL | {"user": {"login": "person"}}),
            ("deleted fork", PULL | {"head": PULL["head"] | {"repo": None}}),
            ("another target", PULL | {"base": {"ref": "develop-2"}}),
        ):
            with self.subTest(case=case):
                expect(self.run_main(pull), (0, [], ""))

    def test_refused_commit(self) -> None:
        """A refused commit is an error only while the branch still has the head."""
        for remote, status in ((HEAD, 1), (NEWER, 0), ("", 0)):
            with self.subTest(remote=remote):
                expect(self.run_main(PULL, accepted=False, remote=remote)[:2], (status, [COMMITTED]))


if __name__ == "__main__":
    run_tests()
