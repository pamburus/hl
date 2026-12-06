#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Checks which issues scripts/label-resolved-issues.py takes the label from, for squashed backports.

Each case is a squashed backport on a release line that records original commits with `git cherry-pick -x`, all of
them closing the same issue, and closes it too:

* one original reverted on the line, the other standing: the issue keeps the label, also when reopened
* one original released, the other standing: the issue keeps the label, also when reopened
* both originals reverted: the issue loses the label
* one original released, the other reverted: the issue loses the label when reopened
* both originals standing: the issue keeps the label, also when reopened
* one original only, released: the issue loses the label when reopened

It builds a repository with these commits in a temporary directory, with `origin/master`, `origin/develop` and
`origin/release/0.1` as local refs, and runs the script there in a dry run, once without a reopened issue and once with
each issue reopened. A stub of `gh` lists the issues as open and labeled.
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from lib.cmd import UTF8
from lib.git import isolated_env, run_git

SCRIPT = Path(__file__).resolve().with_name("label-resolved-issues.py")
# The issues of the cases, mapped to whether they lose the label without being reopened, and when reopened.
EXPECTED = {
    "1": (False, False),
    "2": (False, False),
    "3": (True, True),
    "4": (False, True),
    "5": (False, False),
    "6": (False, True),
}
# Lists every issue as open and labeled, as `gh issue list` with the script's `--jq` does.
GH_STUB = "#!/bin/sh\n" + "".join(f"echo '{number} true'\n" for number in EXPECTED)


class Repo:
    """A test repository with a stub of `gh`."""

    def __init__(self, path: Path) -> None:
        """Make the environment of the commands in a directory, keeping that of the caller out."""
        self.path = path
        bin_dir = path.parent / "bin"
        bin_dir.mkdir()
        gh = bin_dir / "gh"
        gh.write_text(GH_STUB, encoding="utf-8")
        gh.chmod(0o755)
        self.env = isolated_env()
        self.env["PATH"] = f"{bin_dir}:{self.env.get('PATH', '')}"
        self.path.mkdir()

    def git(self, *args: str) -> str:
        """Run a git command and return its output, exiting with its errors if it fails."""
        return run_git(self.path, *args, test_env=self.env).strip()

    def commit(self, message: str) -> str:
        """Make an empty commit and return its hash."""
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def backport(self, subject: str, *origins: str, closes: str) -> None:
        """Make a squashed backport of commits, as `git cherry-pick -x` records them, that closes an issue."""
        picks = "\n".join(f"(cherry picked from commit {origin})" for origin in origins)
        self.commit(f"{subject}\n\n{picks}\n\nCloses: #{closes}")

    def revert(self, commit: str) -> None:
        """Make a revert of a commit, with the line that `git revert` writes."""
        self.commit(f'Revert "fix: {commit[:7]}"\n\nThis reverts commit {commit}.')

    def unlabeled(self, reopened: str = "") -> set[str]:
        """Run the script in a dry run and return the issues it takes the label from."""
        out = self.path.parent / "output"
        out.write_text("", encoding="utf-8")
        env = self.env | {"DRY_RUN": "1", "REOPENED": reopened, "GITHUB_OUTPUT": str(out)}
        proc = subprocess.run([SCRIPT, "o/r"], cwd=self.path, env=env, check=False, capture_output=True, **UTF8)
        if proc.returncode != 0:
            sys.exit(f"{SCRIPT.name} failed: {proc.stdout}{proc.stderr}")
        output = out.read_text(encoding="utf-8")
        key, separator, numbers = output.partition("=")
        if key != "unlabeled" or not separator:
            sys.exit(f"{SCRIPT.name} wrote {output!r} to GITHUB_OUTPUT, expected unlabeled=<numbers>")
        return set(numbers.split())


def build(repo: Repo) -> None:
    """Make the release line with the backports of the cases."""
    repo.git("init", "-q", "-b", "master")
    base = repo.commit("chore: initial commit")
    released = repo.commit("fix: released\n\nCloses: #2\nCloses: #4\nCloses: #6")
    repo.git("update-ref", "refs/remotes/origin/master", released)
    repo.git("update-ref", "refs/remotes/origin/develop", released)

    # The originals of the backports, on a branch that the script does not scan.
    repo.git("switch", "-q", "-c", "originals", base)
    one = {number: repo.commit(f"fix: first of #{number}\n\nCloses: #{number}") for number in "1345"}
    two = {number: repo.commit(f"fix: second of #{number}\n\nCloses: #{number}") for number in "1235"}

    repo.git("switch", "-q", "-c", "release", released)
    repo.backport("fix: one reverted, one standing", one["1"], two["1"], closes="1")
    repo.backport("fix: one released, one standing", released, two["2"], closes="2")
    repo.backport("fix: both reverted", one["3"], two["3"], closes="3")
    repo.backport("fix: one released, one reverted", released, one["4"], closes="4")
    repo.backport("fix: both standing", one["5"], two["5"], closes="5")
    repo.backport("fix: released only", released, closes="6")
    for commit in (one["1"], one["3"], two["3"], one["4"]):
        repo.revert(commit)
    repo.git("update-ref", "refs/remotes/origin/release/0.1", "HEAD")


def main() -> int:
    """Run the cases and report those that fail."""
    tmp = Path(tempfile.mkdtemp())
    try:
        repo = Repo(tmp / "repo")
        build(repo)
        failures: list[str] = []
        expected = {number for number, (loses, _) in EXPECTED.items() if loses}
        actual = repo.unlabeled()
        if actual != expected:
            failures.append(f"no reopened issue: expected {sorted(expected)}, got {sorted(actual)}")
        for number, (_, loses_reopened) in EXPECTED.items():
            expected_reopened = (expected - {number}) | ({number} if loses_reopened else set())
            actual = repo.unlabeled(number)
            if actual != expected_reopened:
                failures.append(f"#{number} reopened: expected {sorted(expected_reopened)}, got {sorted(actual)}")
    finally:
        shutil.rmtree(tmp)
    if failures:
        print("❌ the resolved label is wrong:", *failures, sep="\n  ", file=sys.stderr)
        return 1
    print("✅ the resolved label is as expected")
    return 0


if __name__ == "__main__":
    sys.exit(main())
