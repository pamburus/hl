#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Checks the release notes that git-cliff makes with cliff.toml, for each way a change can land on a release line.

* a squashed pull request, `<title> (#N)`
* a commit pushed straight to the line, with no pull request
* a pull request landed as a merge commit, with the subject `Merge pull request #N from ...`, signed, as GitHub signs
  them
* a pull request landed as a merge commit, with the pull request title as the subject, `<title> (#N)`, and with a
  merge of the line into the pull request branch
* nested pull requests: a feature branch with pull requests merged into it, with either subject, and one squashed
  into it
* a `Regressed-by` fix of a pull request in the release, squashed, and in a merge-commit pull request with another
  commit
* a chain of `Regressed-by` fixes of such a fix, each with its commit before that of the fix it repairs
* a `Regressed-by` fix of a pull request in an earlier release
* a `Regressed-by` fix of a pull request with no commits of its own, only a nested one
* a `Regressed-by` fix that names itself, and two fixes that name each other, each with a fix of it
* a `Regressed-by` fix of both a pull request and a fix in such a cycle
* a cycle of `Regressed-by` fixes that fixes a fix in another cycle, and one that fixes a pull request
* a `Regressed-by` repair of an internal regression, which is no fix
* a forward merge of a release line, with a squashed pull request, a merge-commit pull request and a commit with no
  pull request on that line
* a branch merged without a pull request

A pull request landed with rebase and merge is not covered: its commits keep no number, as cliff-merged-pr.py says.

It builds a repository with these changes in a temporary directory, renders the notes of the release, and compares them
with the expected notes below. It renders them a second time with a range that ends at the release tag while HEAD is on
another branch, with CLIFF_TIP set to that tag. A warning of the preprocessor fails the test. With `--print`, it prints
the notes of the first rendering instead, to update the expected ones.

It also checks the arguments that cliff-changes.py gives git-cliff for untagged historical commits and an unpushed HEAD
that moves during the GitHub probe.
"""

import argparse
import difflib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from lib.cmd import UTF8, executable
from lib.fakes import add_command
from lib.git import isolated_env, run_git
from lib.versions import tool_version

ROOT = Path(__file__).resolve().parent.parent
PREPROCESSOR = "scripts/cliff-merged-pr.py"
# The stand-ins for the commands that cliff-changes.py calls after resolving the range.
TOOLS = {
    "cargo": """
print('{"packages":[{"name":"hl","version":"0.0.5"}]}')
""",
    "gh": """
import os, subprocess, sys

if sys.argv[1] == "auth":
    print("test-token")
elif sys.argv[1] == "api" and os.environ["MOVE_HEAD_TO"]:
    subprocess.run(["git", "switch", "--quiet", "--detach", os.environ["MOVE_HEAD_TO"]], check=True)
    print("No commit found for SHA")
    sys.exit(1)
""",
    "bat": """
import sys

print("bat", *sys.argv[1:], flush=True)
sys.stdout.write(sys.stdin.read())
""",
    "git-cliff": """
import os, subprocess, sys

args = sys.argv[1:]
print(os.environ["CLIFF_TIP"], *args, sep="\\n", flush=True)
if args[2:3] == ["--offline"]:
    sys.exit(subprocess.run([os.environ["REAL_GIT_CLIFF"], *args], check=False).returncode)
sys.exit(int(os.environ.get("CLIFF_STATUS", "0")))
""",
}
EXPECTED = """

## Added

- Added squashed feature by @ in #10, #16, #35, #60, #28, #29
- Added first merged feature by @ in #11, #17, #39, #40
- Added outer feature by @ in #13, #36, #20
- Added inner merged feature by @ in #14, #19
- Added inner title-merged feature by @ in #21
- Added follow-up feature by @ in #17
- Added feature nested in a pull request with no commits of its own by @ in #26

## Fixed

- Bump foo from 1.0.0 to 1.1.0 in #scope by @ in #81
- Bump foo from 1.1.0 to 1.2.0 in #other by @ in #82
- Reject bump foo from 1.0.0 to 2.0.0 in #scope by @ in #63, #64
- Correct second merged change by @ in #11, #17, #39, #40
- Correct inner squashed change by @ in #15
- Crash in pull request with no commits of its own by @ in #27
- Crash in self-named fix by @ in #30
- Crash in fix of self-named fix by @ in #31
- Crash in first fix of a cycle by @ in #32
- Crash in second fix of a cycle by @ in #33
- Crash in fix of first fix of a cycle by @ in #34
- Crash in first fix of a second cycle by @ in #37
- Crash in second fix of a second cycle by @ in #38
- Correct release-line squashed change by @ in #23
- Correct release-line merged change by @ in #24
- Correct release-line direct change by @ in #22
- Crash from earlier release by @ in #18
- Crash from earlier and this release by @ in #60
- Correct local branch change
- Handle input in #tag by @ in #61, #62

## Performance

- Speed up first title-merged change by @ in #12
- Speed up second title-merged change by @ in #12

## Documentation

- Describe direct change

## Other

- Change develop meanwhile
- Repair build of outer feature by @ in #36

## Dependencies

- Bump foo from 1.0.0 to 1.2.0 by @ in #65, #66
- Bump foo from 1.2.0 to 1.3.0 in #scope by @ in #67


**Full Changelog**: https://github.com///compare/v0.0.1...v0.0.2"""


def paragraphs(messages: tuple[str, ...]) -> list[str]:
    """Return the arguments that give git a message of these paragraphs."""
    return [arg for message in messages for arg in ("-m", message)]


class Repo:
    """A test repository, whose commits are each a minute later than the one before.

    So the order of the commits does not depend on how git-cliff breaks ties.
    """

    def __init__(self, path: Path) -> None:
        """Make the environment of the commands in a directory, keeping that of the caller out."""
        self.path = path
        self.time = 946684800
        self.env = isolated_env()

    def run(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        """Run a command in the repository, returning its output and errors."""
        return subprocess.run(
            args,
            cwd=self.path,
            env=self.env | (env or {}),
            check=False,
            capture_output=True,
            **UTF8,
        )

    def git(self, *args: str) -> None:
        """Run a git command, exiting with its errors if it fails."""
        run_git(self.path, *args, test_env=self.env)

    def tick(self) -> None:
        """Move the time of the next commit a minute on."""
        self.time += 60
        self.env["GIT_AUTHOR_DATE"] = self.env["GIT_COMMITTER_DATE"] = f"@{self.time} +0000"

    def commit(self, *messages: str) -> None:
        """Make an empty commit with a message of paragraphs."""
        self.tick()
        self.git("commit", "-q", "--allow-empty", *paragraphs(messages))

    def merge(self, branch: str, *messages: str, signed: bool = False) -> None:
        """Merge a branch with a merge commit and a message of paragraphs."""
        self.tick()
        args = ["-S"] if signed else []
        self.git("merge", "-q", "--no-ff", *args, branch, *paragraphs(messages))

    def switch(self, *args: str) -> None:
        """Switch to a branch."""
        self.git("switch", "-q", *args)

    def render(self, *args: str, env: dict[str, str] | None = None) -> str:
        """Return the notes of the release that git-cliff renders, exiting if it fails or the preprocessor warns."""
        proc = self.run("git-cliff", "--tag=v0.0.2", *args, env=env)
        if proc.returncode != 0:
            sys.exit(proc.stderr)
        warnings = [line for line in proc.stderr.splitlines() if "cliff-merged-pr:" in line]
        if warnings:
            sys.exit("\n".join(warnings))
        return proc.stdout.rstrip("\n")


def init(repo: Repo) -> None:
    """Make the repository with the configuration of git-cliff and the release before."""
    (repo.path / "scripts").mkdir()
    shutil.copy(ROOT / "cliff.toml", repo.path)
    shutil.copy(ROOT / PREPROCESSOR, repo.path / PREPROCESSOR)
    repo.git("init", "-q", "-b", "develop")
    # GitHub signs the merges it makes, and with log.showSignature git prints the signature check before the subject.
    key = repo.path / ".git" / "signing-key"
    proc = repo.run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(key))
    if proc.returncode != 0:
        sys.exit(proc.stderr)
    repo.git("config", "gpg.format", "ssh")
    repo.git("config", "user.signingkey", str(key))
    repo.git("config", "log.showSignature", "true")
    repo.git("add", "-A")
    repo.commit("chore: initial commit")
    repo.commit("feat: add feature in earlier release (#5)")
    repo.git("tag", "v0.0.1")


def land_on_line(repo: Repo) -> None:
    """Land changes on develop in each way: squashed, pushed, and merged with either subject."""
    # A squashed pull request.
    repo.commit("feat: add squashed feature (#10)")

    # A commit with no pull request.
    repo.commit("docs: describe direct change")

    # A merge-commit pull request with the default subject, signed.
    repo.switch("-c", "pr11")
    repo.commit("feat: add first merged feature")
    repo.commit("fix: correct second merged change")
    repo.switch("develop")
    repo.merge("pr11", "Merge pull request #11 from user/pr11", "Add merged feature", signed=True)

    # A merge-commit pull request with the title as the subject, and a merge of develop into it.
    repo.switch("-c", "pr12")
    repo.commit("perf: speed up first title-merged change")
    repo.switch("develop")
    repo.commit("chore: change develop meanwhile")
    repo.switch("pr12")
    repo.merge("develop", "Merge branch 'develop' into pr12")
    repo.commit("perf: speed up second title-merged change")
    repo.switch("develop")
    repo.merge("pr12", "perf(follow): use less CPU (#12)", "Closes: #9")


def nest(repo: Repo) -> None:
    """Land pull requests merged into feature branches, and fixes of regressions from pull requests in the release."""
    # Nested pull requests: #14 merged with the default subject, #21 merged with the title as the subject, and #15
    # squashed into the feature branch of #13.
    repo.switch("-c", "feature")
    repo.commit("feat: add outer feature")
    repo.switch("-c", "pr14")
    repo.commit("feat: add inner merged feature")
    repo.switch("feature")
    repo.merge("pr14", "Merge pull request #14 from user/pr14")
    repo.commit("fix: correct inner squashed change (#15)")
    repo.switch("-c", "pr21")
    repo.commit("feat: add inner title-merged feature")
    repo.switch("feature")
    repo.merge("pr21", "feat: add inner title-merged pull request (#21)")
    repo.switch("develop")
    repo.merge("feature", "Merge pull request #13 from user/feature")

    # A squashed fix of a regression from #10, and a chain of fixes of regressions from that fix, each before the fix
    # it repairs, as a backport out of order makes it.
    repo.commit("fix: crash in fix of fix of squashed feature (#29)", "Regressed-by: #28")
    repo.commit("fix: crash in fix of squashed feature (#28)", "Regressed-by: #16")
    repo.commit("fix: crash in squashed feature (#16)", "Regressed-by: #10")

    # A merge-commit pull request with a fix of a regression from #11 and another change.
    repo.switch("-c", "pr17")
    repo.commit("fix: crash in first merged feature", "Regressed-by: #11")
    repo.commit("feat: add follow-up feature")
    repo.switch("develop")
    repo.merge("pr17", "Merge pull request #17 from user/pr17")

    # A pull request #25 with no commits of its own, only #26 merged into it, and a squashed fix of a regression from
    # #25. No line carries #25, so the fix gets a line of its own.
    repo.switch("-c", "feature2")
    repo.switch("-c", "pr26")
    repo.commit("feat: add feature nested in a pull request with no commits of its own")
    repo.switch("feature2")
    repo.merge("pr26", "Merge pull request #26 from user/pr26")
    repo.switch("develop")
    repo.merge("feature2", "Merge pull request #25 from user/feature2")
    repo.commit("fix: crash in pull request with no commits of its own (#27)", "Regressed-by: #25")

    # A squashed fix that names itself, as a typo in its footer makes it, and a fix of it. Following the footers back
    # leads to no pull request with a commit that is no such fix, so each keeps a line of its own.
    repo.commit("fix: crash in self-named fix (#30)", "Regressed-by: #30")
    repo.commit("fix: crash in fix of self-named fix (#31)", "Regressed-by: #30")

    # Two squashed fixes that name each other, and a fix of one of them, each with a line of its own for the same
    # reason.
    repo.commit("fix: crash in first fix of a cycle (#32)", "Regressed-by: #33")
    repo.commit("fix: crash in second fix of a cycle (#33)", "Regressed-by: #32")
    repo.commit("fix: crash in fix of first fix of a cycle (#34)", "Regressed-by: #32")

    # A squashed fix of both #10 and a fix in that cycle, listed on the line of #10 only.
    repo.commit("fix: crash in squashed feature and in a cycle (#35)", "Regressed-by: #33", "Regressed-by: #10")

    # Two squashed fixes that name each other, one of which also fixes a fix in the first cycle, each with a line of
    # its own.
    repo.commit("fix: crash in first fix of a second cycle (#37)", "Regressed-by: #38", "Regressed-by: #32")
    repo.commit("fix: crash in second fix of a second cycle (#38)", "Regressed-by: #37")

    # Two squashed fixes that name each other, one of which also fixes #11, both listed on the line of #11.
    repo.commit("fix: crash in first fix of a reached cycle (#39)", "Regressed-by: #40", "Regressed-by: #11")
    repo.commit("fix: crash in second fix of a reached cycle (#40)", "Regressed-by: #39")

    # A squashed repair of an internal regression from #13. It is no fix, so it keeps its line, and is listed on the
    # line of #13 too.
    repo.commit("build: repair build of outer feature (#36)", "Regressed-by: #13")


def merge_forward(repo: Repo) -> None:
    """Land the changes of a release line with a forward merge."""
    # A forward merge of a release line into develop, made on a branch from develop and landed as pull request #22. The
    # release line has a squashed pull request #23, a merge-commit pull request #24 and a commit with no pull request,
    # which gets the number of the forward merge.
    repo.switch("-c", "release/0.0", "v0.0.1")
    repo.commit("fix: correct release-line squashed change (#23)")
    repo.switch("-c", "pr24")
    repo.commit("fix: correct release-line merged change")
    repo.switch("release/0.0")
    repo.merge("pr24", "Merge pull request #24 from user/pr24")
    repo.commit("fix: correct release-line direct change")
    repo.switch("develop")
    repo.switch("-c", "merge/release-0.0-into-develop")
    repo.merge("release/0.0", "Merge branch 'release/0.0' into merge/release-0.0-into-develop")
    repo.switch("develop")
    repo.merge("merge/release-0.0-into-develop", "Merge pull request #22 from user/merge/release-0.0-into-develop")


def fix_regressions(repo: Repo) -> None:
    """Land fixes of regressions from nested pull requests and an earlier release, and a branch with no pull request."""
    # Squashed fixes of regressions from the inner and the outer of the nested pull requests.
    repo.commit("fix: crash in inner merged feature (#19)", "Regressed-by: #14")
    repo.commit("fix: crash in outer feature (#20)", "Regressed-by: #13")

    # A squashed fix of a regression from a pull request in an earlier release.
    repo.commit("fix: crash from earlier release (#18)", "Regressed-by: #5")

    # A fix with both causes keeps its own line and is linked from the in-release cause.
    repo.commit("fix: crash from earlier and this release (#60)", "Regressed-by: #5", "Regressed-by: #10")

    # A branch merged without a pull request.
    repo.switch("-c", "topic")
    repo.commit("fix: correct local branch change")
    repo.switch("develop")
    repo.merge("topic", "Merge branch 'topic' into develop")

    # Scoped and unscoped subjects that contain part of the rendered PR suffix.
    repo.commit("fix: handle input in #tag (#61)")
    repo.commit("fix: crash in input handling (#62)", "Regressed-by: #61")
    repo.commit("fix(parser): reject bump foo from 1.0.0 to 2.0.0 in #scope (#63)")
    repo.commit("fix(parser): crash when rejecting a bump (#64)", "Regressed-by: #63")

    # Qualifiers distinguish subjects that otherwise look like dependency bumps.
    repo.commit("fix(parser): bump foo from 1.0.0 to 1.1.0 in #scope (#81)")
    repo.commit("fix(parser): bump foo from 1.1.0 to 1.2.0 in #other (#82)")

    # Dependency bumps still combine into a single version range.
    repo.commit("build(deps): bump foo from 1.0.0 to 1.1.0 (#65)")
    repo.commit("build(deps): bump foo from 1.1.0 to 1.2.0 (#66)")
    repo.commit("build(deps): bump foo from 1.2.0 to 1.3.0 in #scope (#67)")


def differs(case: str, actual: str) -> bool:
    """Print how the notes differ from the expected ones, and return whether they do."""
    if actual == EXPECTED:
        return False
    print(f"{case}: the release notes differ from the expected ones (- expected, + actual):", file=sys.stderr)
    diff = difflib.unified_diff(EXPECTED.splitlines(), actual.splitlines(), "expected", "actual", lineterm="")
    print("\n".join(diff), file=sys.stderr)
    return True


def version_note() -> str:
    """Return a note on the version of git-cliff, because another version may render the notes differently."""
    pinned = tool_version("git-cliff")
    used = subprocess.run(["git-cliff", "--version"], check=False, capture_output=True, **UTF8).stdout.split()
    if used[1:2] != [pinned]:
        return f"Note: rendered with git-cliff {' '.join(used[1:2])}, while CI and the release workflow use {pinned}"
    return ""


def check_changes(repo: Repo) -> bool:
    """Check the range and heading passed by just changes, with stand-ins for GitHub, Cargo and git-cliff."""
    tools = repo.path / "bin"
    tools.mkdir()
    for name, source in TOOLS.items():
        add_command(tools, name, source)
    env = {
        "PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', os.defpath)}",
        "MOVE_HEAD_TO": "",
        "REAL_GIT_CLIFF": str(executable("git-cliff")),
    }
    historical = []
    for layout, version in (("package", "0.0.3"), ("workspace", "0.0.4")):
        shutil.copyfile(ROOT / "scripts" / f"test-release-notes-{layout}.toml", repo.path / "Cargo.toml")
        repo.git("add", "Cargo.toml")
        repo.commit(f"chore: use {layout} manifest")
        historical.append((repo.run("git", "rev-parse", "HEAD").stdout.strip(), version))
    repo.commit("feat: add unpushed release-note marker (#123)")
    head = repo.run("git", "rev-parse", "HEAD").stdout.strip()
    script = str(ROOT / "scripts" / "cliff-changes.py")

    failed = False
    for end, version in historical:
        proc = repo.run(sys.executable, script, "v0.0.1", end, env=env)
        if proc.returncode != 0 or proc.stdout.splitlines() != [end, f"--tag=v{version}", f"v0.0.1..{end}"]:
            print(
                f"historical commit {end}: unexpected git-cliff arguments or failure\n{proc.stdout}{proc.stderr}",
                file=sys.stderr,
            )
            failed = True

    end, version = historical[0]
    proc = repo.run(sys.executable, script, "--bat", "v0.0.1", end, env=env)
    shown = ["bat --language=md --paging=never", end, f"--tag=v{version}", f"v0.0.1..{end}"]
    if proc.returncode != 0 or proc.stdout.splitlines() != shown:
        print(f"notes shown with bat: unexpected output or failure\n{proc.stdout}{proc.stderr}", file=sys.stderr)
        failed = True
    status = 3
    proc = repo.run(sys.executable, script, "--bat", "v0.0.1", end, env=env | {"CLIFF_STATUS": str(status)})
    if proc.returncode != status:
        print(f"notes shown with bat: a failure of git-cliff ends with {proc.returncode}", file=sys.stderr)
        failed = True

    proc = repo.run(sys.executable, script, "v0.0.1", env=env | {"MOVE_HEAD_TO": historical[0][0]})
    if (
        proc.returncode != 0
        or proc.stdout.splitlines()[:4] != [head, "--tag=v0.0.5", f"v0.0.1..{head}", "--offline"]
        or "Added unpushed release-note marker by @ in #123" not in proc.stdout
        or "warning: GitHub does not have HEAD" not in proc.stderr
    ):
        print(f"unpushed HEAD: unexpected git-cliff arguments or notes\n{proc.stdout}{proc.stderr}", file=sys.stderr)
        failed = True
    return failed


def main() -> int:
    """Run the test, and return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--print", action="store_true", help="print the notes instead of checking them")
    opts = parser.parse_args()

    with tempfile.TemporaryDirectory() as work:
        repo = Repo(Path(work).resolve())
        for step in (init, land_on_line, nest, merge_forward, fix_regressions):
            step(repo)
        actual = repo.render("v0.0.1..HEAD")
        if opts.print:
            print(actual)
            return 0
        failed = differs("range ending at HEAD", actual)

        # The same release, rendered with HEAD on another branch, which git-cliff does not see.
        repo.git("tag", "v0.0.2")
        repo.switch("-c", "elsewhere", "v0.0.1")
        repo.commit("chore: change another branch")
        actual = repo.render("v0.0.1..v0.0.2", env={"CLIFF_TIP": "v0.0.2", "pr": "42"})
        failed = differs("range ending at a tag, with CLIFF_TIP", actual) or failed
        failed = check_changes(repo) or failed

    if failed:
        if note := version_note():
            print(note, file=sys.stderr)
        return 1
    print("✅ release notes are as expected")
    return 0


if __name__ == "__main__":
    sys.exit(main())
