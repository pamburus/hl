#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["packaging==26.4", "pyyaml==6.0.5", "semver==3.2.2", "types-pyyaml==6.0.12.20261217"]
# ///
"""Checks scripts/forward-merge.py on a repository with two release lines, `stable` and `develop`.

The cases run in this order on the one repository, and each starts from the branches that the earlier ones left, as the
lines do over several forward merges.

* a merge of a dependency update on `stable`: the version of `develop` is bumped, and `Cargo.lock` takes the newer
  versions of `stable`, those that `stable` locked for a raised requirement, a new dependency, a dependency that an
  update brings in too and one of a feature that is not on by default, but keeps the newer ones of `develop`, one that
  a requirement of `develop` rejects and one it pinned in its manifest, and lists those not taken, with a git
  dependency that `stable` updated, but not a crate of the workspace that `stable` bumped, whose version becomes the
  next pre-release of the higher of its versions on the two lines, nor one that inherits the version of the release,
  which is bumped with it once; the merge runs with the variables that git sets for a hook
* competing dependency updates in the manifest, lock file, workflow, composite action, Python script and tool
  registry: each supported pin is resolved independently, and a mix of resolved and ambiguous pins still needs review
* the same merge into a line of the same minor: the script refuses it, and changes nothing; `--continue` refuses such
  a merge that `git merge` started too, and keeps the lock file that a person resolved
* the same merge into a line of a newer minor at a release, which has the versions of all the crates at least as high:
  each crate that `stable` changed gets the first pre-release of the next patch of its version; a registry that cannot
  be reached stops the merge, to be continued, also before the replay, with cargo's error, and an update after which
  cargo lowers another locked package is not taken
* a merge with local changes: the script refuses it, and keeps them
* a merge of a change on `up/stream/stable` that keeps its version, such as a CI workflow: the version of `develop` is
  kept, and the commit names the line without the remote, whose name has a slash; the same change into the line at a
  release, whose crates are all as high or higher, keeps the versions of all of them
* a merge of a line that is already merged: nothing is done
* a merge of a crate that both lines added since the merge base, which the source then raised: it gets the next
  pre-release of the higher version, and a version that the target set back in its lock file stays; a target that
  moves on right after the merge base is found, and a change staged while the copies are made, stop the start, and the
  change is kept, also in a file that the merge does not change, which it would otherwise take; a ref of the merge
  that is there, as of another forward merge, stops it and is kept; a conflict that git shows in no file stops it,
  also next to one in a file, as does one of a kind that git only reports on a path with a conflict, with git's
  messages, and the refs of the merge are removed; a file staged while the merge runs stops it before the commit; a
  start interrupted right after the merge is applied steps back, and a run interrupted right after cargo refreshed the
  lock file is undone by `git merge --abort`; a failed start whose undoing fails says what may be left, and one whose
  check of the index fails gives git's error and steps back; temporary worktrees that git does not remove are named,
  with how to forget them; an error that the script does not expect once the merge started gives the ways to go on; a
  start during a cherry-pick, also in a repository with the reftable backend, between the steps of a sequence, during
  a rebase or a `git am`, is refused; a source found by the text of its message, and one on a branch under the name
  HEAD, are merged; a source given as an expression is merged, with a failing hook that the steps of the script skip
* a merge of a crate that the source switched to the version of the workspace: the merge is made, and stops with the
  versions to set
* a merge whose resolution makes a crate that the source raised inherit the version of the workspace, or renames the
  release: `--continue` stops with the versions that differ from those of the merge, or the missing release, and leaves
  the changes staged
* a merge of a crate that the source removed: the merge removes it, with no version to check
* a merge with a conflict in the code, in a file whose name has a carriage return, and a real one in `Cargo.toml`, run
  from a subdirectory: one that git refuses to apply shows no conflicts, one whose messages cannot be shown stays in
  progress, and the script stops with the files to resolve, the carriage return escaped, and the ways to go on, rerere
  records the conflicts and applies a recorded resolution without adding it, the markers name the two sides,
  `--continue` refuses a change of a manifest that is not added, a target that moved, two sources, two merge bases and
  a target that moved right before the commit, which gives the ways to go on, a failed commit gives the same ways, and
  `--continue` finishes the merge, even after the line has moved on, leaving a line with the text of the old version
  that is not one, with the lock file in conflict, which it resolves, and a commit that fails once made, which gives
  no ways to go on
* a merge whose merge base cannot be found: git's error gives the ways to go on
* a merge that an untracked file stops: the script ends it, with the work tree as it was, and offers no `--continue`
* a merge that ignored files are in the way of, at the path of a file of the source, at that of a directory of it, in a
  directory where it has a file, and at the path of a file in other case where case is ignored: the script names them,
  does not start the merge, and keeps them
* a merge of a file whose name has a carriage return, where an ignored file has a newline in its place: the script
  starts the merge, and keeps the ignored file
* a merge whose manifests cannot be resolved: the script says so, gives the ways to go on, and an abort undoes it;
  once the manifest is fixed in a merge made again, `--continue` finishes it
* a merge with a change in the index that the work tree undoes: the script refuses it
* a merge with a hook that fails after git registers a worktree: no worktree is left registered
* the replay of a lock file with packages of the same name in two registries: it updates the one in the registry of
  the version wanted, an update that lowers the other one is not taken, and the summary tells the two apart

It needs the crates.io index, as `cargo update --precise` does.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from typing import Any

from lib.cmd import UTF8
from lib.fakes import add_command
from lib.git import fields, isolated_env, run_git

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "forward-merge.py"
# The check that the workflow makes of a merge before it publishes it.
CHECK = HERE / "check-merge-result.py"
MERGE_PARENTS = 2
# The root manifest of the release, which the cases change on each line.
MANIFEST = (HERE / "test-forward-merge.toml").read_text(**UTF8)
MAIN = 'fn main() { println!("base"); }\n'
# Metadata of the release with the text of its version line on develop, which cargo does not read.
METADATA = '\n[package.metadata.notes]\nversion = "0.37.0-alpha.44"\n'
# A pin on stable that cargo cannot resolve with the one of develop, `=1.0.6`.
PIN = '\n[build-dependencies]\nfnv = "=1.0.7"\n'
# The ways to go on with a merge that the script left in progress.
WAYS = ("--continue", "git merge --abort")
# A name of a file with a carriage return.
ODD = "notes\r.txt"
# Where the script keeps the refs of the merge.
MERGE_REFS = "refs/worktree/forward-merge/"
# The manifest of a crate of the workspace that inherits the version of the release.
COMMON = (HERE / "test-forward-merge-common.toml").read_text(**UTF8)
# The error of a merge whose work tree has other versions than the merge gives, before the differences.
DIFFERENT = (
    "the work tree has other versions than the merge gives, as when crates that it gives different versions inherit the"
    " version of the workspace; give them these versions:"
)
# The manifest of a crate that the release depends on through git.
DEPENDENCY = (HERE / "test-forward-merge-dep.toml").read_text(**UTF8)
PIN_WORKFLOW = ".github/workflows/pins.yml"
PIN_TOOLS = ".github/tool-versions.json"
PIN_COMPOSITE = ".github/actions/fixture/action.yml"
PIN_SCRIPT = "scripts/pin-fixture.py"
PIN_REPLACEMENT_JOB = ".github/workflows/replacement.yml"
PIN_REPLACEMENT_MATRIX = ".github/workflows/matrix-replacement.yml"
PIN_LOOKALIKE = "unrelated/Cargo.toml"
# What a stand-in of a tool starts with.
STAND_IN = """import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ARGS = sys.argv[1:]
# The arguments as text, each of them between spaces.
LINE = f" {' '.join(ARGS)} "
# The real tool runs without the stand-in on PATH, where uv puts a directory of its own before it.
SELF = Path(sys.argv[0])
PATHS = os.environ["PATH"].split(os.pathsep)
ENV = os.environ | {"PATH": os.pathsep.join(path for path in PATHS if Path(path) != SELF.parent)}
TOOL = shutil.which(SELF.name, path=ENV["PATH"])


def real(*args):
    return subprocess.run([TOOL, *args], env=ENV, check=False).returncode


def output(*args):
    return subprocess.run([TOOL, *args], env=ENV, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def append(path, text):
    with Path(path).open("a", encoding="utf-8", newline="") as file:
        file.write(text)


def fail(message, status):
    print(message, file=sys.stderr)
    sys.exit(status)


def report_conflicts(*records):
    print(*records, sep="\\0", end="\\0")
    sys.exit(1)


def interrupt():
    os.kill(os.getppid(), signal.SIGINT)


"""
# Runs the tool, and ends the stand-in if it fails.
RUN = "if status := real(*ARGS):\n    sys.exit(status)\n"


class StopError(Exception):
    """A case cannot go on, because the script failed."""

    def __init__(self, case: str, proc: subprocess.CompletedProcess[str]) -> None:
        """Describe the failure of the script in a case."""
        super().__init__(f"{case}: the script failed: {proc.stderr}")


class Repo:
    """A test repository, with the environment of the caller kept out of its commands."""

    def __init__(self, path: Path) -> None:
        """Make the environment of the commands in a directory."""
        self.path = path
        # Git in English, whose messages some checks match.
        self.env = isolated_env() | {"LC_ALL": "C"}

    def run(self, *args: str, cwd: str = "", env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        """Run a command in the repository, or in a directory in it, with more variables, returning its output.

        The output is read as bytes, so that a path keeps a carriage return, which text would make a newline.
        """
        env = self.env | (env or {})
        proc = subprocess.run(args, cwd=self.path / cwd, env=env, check=False, capture_output=True)
        return subprocess.CompletedProcess(
            args, proc.returncode, proc.stdout.decode(**UTF8), proc.stderr.decode(**UTF8)
        )

    def must(self, *args: str) -> str:
        """Run a command, returning its output, or exit with its errors if it fails."""
        proc = self.run(*args)
        if proc.returncode != 0:
            sys.exit(f"{' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout

    def git(self, *args: str) -> str:
        """Run git with the repository's test environment."""
        return run_git(self.path, *args, test_env=self.env)

    def git_path(self, name: str) -> Path:
        """Return the path of a file or a directory of git's own, for the worktree."""
        return self.path / self.git("rev-parse", "--git-path", name).strip()

    def read(self, path: str) -> str:
        """Read a file of the repository."""
        return (self.path / path).read_text(**UTF8)

    def write(self, path: str, text: str) -> None:
        """Write a file in the repository."""
        (self.path / path).write_text(text, **UTF8)

    def edit(self, path: str, old: str, new: str) -> None:
        """Replace text in a file of the repository."""
        self.write(path, self.read(path).replace(old, new, 1))

    def lock(self, *specs: str) -> None:
        """Set the locked versions of packages, each given as `name=new`, or `name@old=new` for one of several."""
        for spec in specs:
            package, version = spec.split("=")
            self.must("cargo", "update", "--quiet", "--package", package, "--precise", version)

    def commit(self, message: str) -> None:
        """Commit every change."""
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", message)

    def merge(self, *args: str, cwd: str = "", env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        """Run the forward-merge script, whose merges must pass the check that the workflow makes of them."""
        before = self.run("git", "rev-parse", "HEAD", cwd=cwd).stdout
        proc = self.run(str(SCRIPT), *args, cwd=cwd, env=env)
        head, *parents = self.run("git", "rev-list", "--parents", "-n", "1", "HEAD", cwd=cwd).stdout.split() or [""]
        # A person finishes a merge with --continue, and the workflow names a branch as the source.
        automatic = "--continue" not in args and bool(args) and re.fullmatch(r"[\w./-]+", args[0])
        if proc.returncode == 0 and automatic and head != before.strip() and len(parents) == MERGE_PARENTS:
            email = self.run("git", "show", "-s", "--format=%ce", head, cwd=cwd).stdout.strip()
            target, source = parents
            checked = self.run(
                sys.executable, str(CHECK), head, "--target", target, "--source", source, "--email", email, cwd=cwd
            )
            if checked.returncode != 0:
                case = "the check of a merge"
                raise StopError(case, checked)
        return proc

    def merged(
        self, case: str, *args: str, cwd: str = "", env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run the forward-merge script, which must succeed."""
        proc = self.merge(*args, cwd=cwd, env=env)
        if proc.returncode != 0:
            raise StopError(case, proc)
        return proc

    def subject(self) -> str:
        """Return the subject of the last commit."""
        return self.git("log", "-1", "--format=%s").strip()

    def packages(self) -> list[Any]:
        """Return the packages that `cargo metadata` reports for the working tree."""
        args = ("cargo", "metadata", "--format-version", "1", "--locked", "--all-features")
        return list(json.loads(self.must(*args))["packages"])

    def version(self) -> str:
        """Return the version of the release in the working tree."""
        return self.locked()["hl"]

    def locked(self) -> dict[str, str]:
        """Return the locked version of each package in the working tree."""
        return {entry["name"]: entry["version"] for entry in self.packages()}


def dependency(repo: Repo) -> Path:
    """Make a crate in a git repository of its own, which the release depends on, and return its path."""
    path = repo.path / "vendor" / "dep"
    add_crate(repo, "vendor/dep", DEPENDENCY)
    for args in (("init", "--quiet", "--initial-branch", "main"), ("add", "-A"), ("commit", "--quiet", "-m", "one")):
        repo.git("-C", str(path), *args)
    return path


def crates(repo: Repo) -> None:
    """Make the crates that the release depends on through their paths.

    They are a crate of the workspace, one that inherits its version, and one that the workspace excludes, which cargo
    reports with no source, as it does the members.
    """
    rename = DEPENDENCY.replace
    for name, manifest in (
        ("sub", rename('name = "dep"', 'name = "sub"')),
        ("common", COMMON),
        ("local", rename('name = "dep"', 'name = "local"')),
    ):
        add_crate(repo, name, manifest)


def init(repo: Repo) -> None:
    """Make the release v0.36.5, and the two lines from it."""
    repo.git("init", "--quiet", "--initial-branch", "develop")
    repo.write(".gitignore", "target\nvendor\n")
    dep = dependency(repo)
    repo.write(
        "Cargo.toml", MANIFEST.replace("[dependencies]\n", f'[dependencies]\ndep = {{ git = "{dep.as_uri()}" }}\n')
    )
    crates(repo)
    (repo.path / "src").mkdir()
    repo.write("src/main.rs", MAIN)
    repo.must("cargo", "generate-lockfile", "--quiet")
    repo.lock("fnv=1.0.6", "half=2.2.1", "itoa=1.0.10", "memchr=2.7.1", "smallvec=1.10.0", "scopeguard=1.1.0")
    repo.commit("chore: release v0.36.5")
    repo.git("tag", "v0.36.5")

    # A dependency update on stable, with a requirement raised and a dependency added, each locked below the newest, an
    # update of half, whose new version brings in cfg-if, which sorts before it, updates of fnv, smallvec and the
    # optional scopeguard, and a bump of a crate of the workspace.
    repo.git("switch", "--quiet", "--create", "stable")
    repo.edit("Cargo.toml", 'version = "0.36.5"', 'version = "0.36.6-alpha.1"')
    repo.edit("sub/Cargo.toml", 'version = "0.1.0"', 'version = "0.1.1"')
    repo.edit("local/Cargo.toml", 'version = "0.1.0"', 'version = "0.1.1"')
    repo.edit("Cargo.toml", 'itoa = "1"\n', 'itoa = "1.0.11"\nhex = "0.4"\n')
    repo.must("cargo", "update", "--workspace", "--quiet")
    repo.lock(
        "itoa=1.0.11",
        "hex=0.4.2",
        "memchr=2.7.2",
        "half=2.3.1",
        "cfg-if=1.0.0",
        "fnv=1.0.7",
        "smallvec=1.11.1",
        "scopeguard=1.2.0",
    )
    repo.git("-C", str(dep), "commit", "--quiet", "--allow-empty", "-m", "two")
    repo.must("cargo", "update", "--quiet", "--package", "dep")
    repo.commit("build(deps): update dependencies (#1)")

    # A feature on develop, which updates one of the packages further than stable, limits another one to its series,
    # and pins a third one in the manifest.
    repo.git("switch", "--quiet", "develop")
    repo.edit("Cargo.toml", 'version = "0.36.5"', 'version = "0.37.0-alpha.43"')
    repo.edit("Cargo.toml", "[dev-dependencies]\n", '[dev-dependencies]\nryu = "1"\n')
    repo.edit("Cargo.toml", 'fnv = "1"', 'fnv = "=1.0.6"')
    repo.edit("Cargo.toml", 'smallvec = "1"', 'smallvec = "~1.10"')
    repo.must("cargo", "update", "--workspace", "--quiet")
    repo.lock("memchr=2.7.4")
    repo.commit("feat: add something (#2)")


def ours(text: str) -> str:
    """Resolve the conflicts in a file with our side."""
    return re.sub(r"<{7}.*?\n(.*?)={7}\n.*?>{7}.*?\n", r"\1", text, flags=re.DOTALL)


def check(failures: list[str], case: str, what: str, actual: object, expected: object) -> None:
    """Record a failure if a value is not the expected one."""
    if actual != expected:
        failures.append(f"{case}: {what} is {actual!r}, expected {expected!r}")


def check_error(failures: list[str], case: str, message: str, proc: subprocess.CompletedProcess[str]) -> None:
    """Record a failure if the errors of a command do not have a message."""
    if message not in proc.stderr:
        failures.append(f"{case}: the errors do not have {message!r}: {proc.stderr}")


def check_interrupted(failures: list[str], case: str, proc: subprocess.CompletedProcess[str]) -> None:
    """Record a failure if the script itself was not interrupted, which Python shows in the last line of its errors."""
    check(failures, case, "the exit status", "failed" if proc.returncode else "succeeded", "failed")
    check(failures, case, "the last error", "".join(proc.stderr.splitlines()[-1:]), "KeyboardInterrupt")


def check_ways(
    failures: list[str], case: str, what: str, proc: subprocess.CompletedProcess[str], expected: tuple[str, ...] = WAYS
) -> None:
    """Record a failure if the errors of the script do not give the ways to go on, both of them by default."""
    ways = tuple(way for way in WAYS if way in proc.stderr)
    check(failures, case, what, ways, expected)


@contextmanager
def stand_in(repo: Repo, tool: str, before: str = "", after: str = "") -> Iterator[dict[str, str]]:
    """Put a Python script in place of a tool on PATH, and yield the variables that run with it.

    It runs the tool between the Python steps before it, which can exit instead, and those after it, which run if the
    tool succeeds. The steps have the names that `STAND_IN` defines.
    """
    with tempfile.TemporaryDirectory() as tmp:
        add_command(Path(tmp), tool, STAND_IN + before + RUN + after)
        yield {"PATH": f"{tmp}{os.pathsep}{repo.env.get('PATH', '')}"}


@contextmanager
def failing_conflicts() -> Iterator[tuple[dict[str, str], Path]]:
    """Yield the environment that makes conflict output fail and the path that records the failure.

    Python imports `sitecustomize` from PYTHONPATH at its start, which here wraps the errors of the script.
    """
    code = """import sys
from pathlib import Path


class Failing:
    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        if "CONFLICT" in text:
            Path(__file__).with_name("conflict-output-failed").touch()
            raise OSError("the errors cannot be written")
        return self.stream.write(text)

    def __getattr__(self, name):
        return getattr(self.stream, name)


sys.stderr = Failing(sys.stderr)
"""
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "sitecustomize.py").write_text(code, **UTF8)
        yield {"PYTHONPATH": tmp}, Path(tmp, "conflict-output-failed")


def merging(repo: Repo) -> bool:
    """Return whether a merge is in progress in the repository."""
    return repo.run("git", "rev-parse", "--verify", "--quiet", "MERGE_HEAD").returncode == 0


def check_merging(repo: Repo, failures: list[str], case: str, *, expected: bool) -> None:
    """Check whether a merge is in progress in the repository."""
    state = {True: "in progress", False: "none"}
    check(failures, case, "the merge", state[merging(repo)], state[expected])


@contextmanager
def failing_hook(repo: Repo, name: str) -> Iterator[None]:
    """Install a git hook that fails, and remove it at the end."""
    hook = repo.path / ".git" / "hooks" / name
    hook.write_text("#!/usr/bin/env -S uv run --script\nraise SystemExit(1)\n", **UTF8)
    hook.chmod(0o755)
    try:
        yield
    finally:
        hook.unlink()


def add_crate(repo: Repo, path: str, manifest: str) -> None:
    """Make a crate with a manifest and an empty library."""
    (repo.path / path / "src").mkdir(parents=True)
    repo.write(f"{path}/Cargo.toml", manifest)
    repo.write(f"{path}/src/lib.rs", "")


def check_late_commit_failure(repo: Repo, failures: list[str], case: str) -> None:
    """Finish the merge of stable with a commit that fails after it is made, which leaves no merge to go on with.

    The lock file is in conflict, as a merge leaves it when both lines changed it, which the script resolves itself.
    """
    lock = repo.git("rev-parse", "HEAD:Cargo.lock").strip()
    stages = "".join(f"100644 {lock} {stage}\tCargo.lock\0" for stage in (1, 2, 3))
    entries = f"0 {'0' * len(lock)}\tCargo.lock\0{stages}"
    subprocess.run(
        ["git", "update-index", "-z", "--index-info"], cwd=repo.path, env=repo.env, input=entries, check=True, **UTF8
    )
    after = 'if ARGS[0] == "commit":\n    sys.exit(1)\n'
    with stand_in(repo, "git", after=after) as env:
        proc = repo.merge("stable", "--into", "develop", "--continue", cwd="src", env=env)
    check(failures, case, "the exit status of a commit that fails once made", proc.returncode, 1)
    check_ways(failures, case, "the ways to go on after a commit that fails once made", proc, ())
    check_error(failures, case, "`git commit` failed after it made the merge commit ", proc)
    if merging(repo):
        failures.append(f"{case}: the merge with the lock file in conflict is not finished")
        # Ended, so that the cases after it run and report.
        repo.git("merge", "--abort")


def check_rerere(repo: Repo, failures: list[str], case: str) -> None:
    """Check rerere, which is on, and turn it off.

    It records the conflicts of the merge, as after `git merge`. A resolution recorded before is applied to the work
    tree of the same merge started again, and not added, even where rerere adds the resolutions it applies.
    """
    cache = repo.git_path("rr-cache")
    recorded = sorted(path.name for path in cache.glob("*/preimage")) if cache.is_dir() else []
    check(failures, case, "the conflicts that rerere recorded", "recorded" if recorded else "none", "recorded")
    resolved = MAIN.replace("base", "both")
    repo.write("src/main.rs", resolved)
    repo.git("rerere")
    repo.git("merge", "--abort")
    repo.git("config", "rerere.autoUpdate", "true")
    proc = repo.merge("stable", "--into", "develop", cwd="src")
    check(failures, case, "the exit status of the merge started again", proc.returncode, 3)
    reused = "reused" if repo.read("src/main.rs") == resolved else "not reused"
    check(failures, case, "the recorded resolution", reused, "reused")
    unmerged = "unmerged" if repo.git("ls-files", "--unmerged", "--", "src/main.rs") else "added"
    check(failures, case, "the file with the recorded resolution", unmerged, "unmerged")
    repo.git("config", "--unset", "rerere.autoUpdate")
    repo.git("config", "--unset", "rerere.enabled")


def check_odd_conflict(repo: Repo, failures: list[str], case: str) -> None:
    """Check that the file whose name has a carriage return conflicts under that name, which git output as bytes has."""
    found = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=U", "-z"],
        cwd=repo.path,
        env=repo.env,
        capture_output=True,
        check=True,
    )
    state = "in conflict" if ODD in fields(found.stdout.decode(**UTF8)) else "missing"
    check(failures, case, "the file with a carriage return", state, "in conflict")


def check_unshown_conflicts(repo: Repo, failures: list[str], case: str) -> None:
    """Check the merge of stable with conflicts that are not shown: when git refuses it, and when they cannot be.

    A merge that git refuses to apply is not started, so its conflicts are not shown. One whose messages cannot be
    shown stays in progress for a person, and is aborted at the end.
    """
    with stand_in(repo, "git", 'if ARGS[0] == "read-tree":\n    sys.exit(1)\n') as env:
        proc = repo.merge("stable", "--into", "develop", env=env)
    check(failures, case, "the exit status of a refused start", proc.returncode, 1)
    check_error(failures, case, "so the merge is not started", proc)
    shown = re.findall(r"^CONFLICT .*", proc.stderr, re.MULTILINE)
    check(failures, case, "the conflicts shown at a refused start", shown, [])
    check_merging(repo, failures, case, expected=False)
    with failing_conflicts() as (env, failed):
        repo.merge("stable", "--into", "develop", env=env)
        check(failures, case, "the injected conflict output failure", failed.exists(), expected=True)
    check_merging(repo, failures, case, expected=True)
    repo.git("merge", "--abort")


def check_refusals(repo: Repo, failures: list[str], case: str) -> None:
    """Check that --continue refuses a resolved merge in states it must not commit, which are undone after."""
    # A change of a manifest that is not added, which the merge would take with the changes of the script.
    repo.edit("Cargo.toml", "[dev-dependencies]\n", "[dev-dependencies]\n# not added\n")
    proc = repo.merge("stable", "--into", "develop", "--continue", cwd="src")
    check(failures, case, "the exit status with a change not added", proc.returncode, 1)
    check_error(failures, case, "add or undo the changes of these files that are not added:\n  Cargo.toml", proc)
    repo.git("checkout", "--", "Cargo.toml")
    # The target moves on while the conflicts are resolved, as by a commit made elsewhere, which --continue refuses.
    head = repo.git("rev-parse", "HEAD").strip()
    later = repo.git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "fix: change elsewhere").strip()
    repo.git("update-ref", "HEAD", later)
    proc = repo.merge("stable", "--into", "develop", "--continue", cwd="src")
    check(failures, case, "the exit status after the target moved", proc.returncode, 1)
    check_error(failures, case, f"the target moved from {head[:12]} to {later[:12]} during the merge", proc)
    repo.git("update-ref", "HEAD", head)
    # A merge of two commits at once, as `git merge` makes of two branches, which the script would commit both of.
    marker = repo.git_path("MERGE_HEAD")
    heads = marker.read_text(**UTF8)
    marker.write_text(heads + repo.git("rev-parse", "HEAD"), **UTF8)
    proc = repo.merge("stable", "--into", "develop", "--continue", cwd="src")
    check(failures, case, "the exit status with two sources", proc.returncode, 1)
    check_error(failures, case, "the merge in progress has 2 sources, and the script merges one", proc)
    marker.write_text(heads, **UTF8)
    # A history with two merge bases, which git would pick one of.
    after = """if ARGS[:2] == ["merge-base", "--all"]:
    real("rev-parse", "HEAD")
"""
    with stand_in(repo, "git", after=after) as env:
        proc = repo.merge("stable", "--into", "develop", "--continue", cwd="src", env=env)
    check(failures, case, "the exit status with two merge bases", proc.returncode, 1)
    check_error(failures, case, "the merge needs one merge base, and there are ", proc)
    # The target moves on after the checks, right before the commit, which --continue refuses, and can go on after.
    before = f"""if " update --workspace " in LINE:
    subprocess.run(["git", "update-ref", "HEAD", "{later}"], check=True)
"""
    with stand_in(repo, "cargo", before) as env:
        proc = repo.merge("stable", "--into", "develop", "--continue", cwd="src", env=env)
    check(failures, case, "the exit status after the target moved before the commit", proc.returncode, 1)
    check_error(failures, case, f"the target moved from {head[:12]} to {later[:12]} during the merge", proc)
    check_ways(failures, case, "the ways to go on after the target moved before the commit", proc)
    repo.git("update-ref", "HEAD", head)


def check_sources(failures: list[str]) -> None:
    """Check that the replay of a lock file tells apart packages of the same name in two registries, and two series."""
    case = "two registries"
    spec = importlib.util.spec_from_file_location("forward_merge", Path(__file__).with_name("forward-merge.py"))
    if spec is None or spec.loader is None:
        msg = "cannot load forward-merge.py"
        raise ImportError(msg)
    # Its functions, which are not typed for mypy here, and two of which the check replaces.
    script: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    check_pin_parsing(script, failures)
    index = "registry+https://github.com/rust-lang/crates.io-index"
    other = "registry+file:///other-index"
    locked = frozenset({("demo", "1.2.0", index), ("demo", "1.1.0", other)})
    wanted = frozenset({("demo", "1.2.1", other)})
    update = script.next_update(locked, wanted, locked | wanted, set())
    check(failures, case, "the update", update, ("demo", other, "1.1.0", "1.2.1"))
    # An update in the other registry that lowers the package of the same name in the first one.
    after = frozenset({("demo", "1.1.9", index), ("demo", "1.2.1", other)})
    taken = "refused" if script.lowered(locked, after, ("demo", other, "1.1.0")) else "taken"
    check(failures, case, "the update that lowers the other", taken, "refused")
    # An update of one series that lowers another series of the same package.
    before = frozenset({("demo", "0.7.3", index), ("demo", "0.8.5", index)})
    after = frozenset({("demo", "0.7.2", index), ("demo", "0.8.6", index)})
    taken = "refused" if script.lowered(before, after, ("demo", index, "0.8.5")) else "taken"
    check(failures, case, "the update that lowers another series", taken, "refused")
    # The same update, which raises its own series only.
    after = frozenset({("demo", "0.7.3", index), ("demo", "0.8.6", index)})
    taken = "refused" if script.lowered(before, after, ("demo", index, "0.8.5")) else "taken"
    check(failures, case, "the update of its own series", taken, "taken")
    # The summary of a version that cargo refused names only the versions of its own registry.
    found = frozenset({("demo", "1.0.0", index), ("demo", "1.5.0", other)})
    # The steps that call cargo and git give what they would.
    script.update_packages = lambda _wanted, _known: found
    script.stage = lambda: None
    _, skipped = script.replay_lock(found, frozenset(), found | {("demo", "1.2.0", index)})
    check(failures, case, "the version not taken", skipped, [f"`demo` ({index}) 1.2.0: the lock has 1.0.0"])


def check_pin_parsing(script: Any, failures: list[str]) -> None:  # noqa: ANN401 - loaded executable module
    """Check TOML token boundaries and compatibility of competing Cargo bounds."""
    case = "pin parsing"
    original = (HERE / "fixtures" / "forward-merge-comment.py.txt").read_text(**UTF8)
    check(failures, case, "escaped dependency stays manual", script.dependency_lines(PIN_SCRIPT, original), {})
    literal = original.replace(r"\u003d\u003d", "==")
    pins = script.dependency_lines(PIN_SCRIPT, literal)
    check(failures, case, "only the literal dependency is indexed", list(pins), [3])
    nested = (HERE / "fixtures" / "forward-merge-nested.py.txt").read_text(**UTF8)
    check(failures, case, "only the quoted root key is indexed", list(script.dependency_lines(PIN_SCRIPT, nested)), [1])
    base, target, source = (nested.replace("1.1.0", version) for version in ("1.0.0", "1.1.0", "1.2.0"))
    indexes = tuple(script.dependency_lines(PIN_SCRIPT, side) for side in (base, target, source))
    merged, _ = script.resolve_pin_conflicts(
        (base, target, source), indexes, script.version_order, ("target", "source")
    )
    check(failures, case, "the tool table stays conflicted", merged.conflicted, expected=True)
    for version in ("1.1.0", "1.2.0"):
        check(
            failures,
            case,
            f"the tool alternative {version}",
            f'\n# dependencies = ["demo=={version}"]' in merged.text,
            expected=True,
        )
    for left, right, expected in (
        ("0.0.2", "0.0.3", 1),
        ("^0.0.2", "^0.0.3", 1),
        ("~0.0.2", "~0.0.3", -1),
        ("~1.0.0-alpha.2", "~1", 1),
        ("~1.0.0", "~1.0.1", -1),
        ("0.1.2", "0.1.3", -1),
        ("0.0", "0.0.3", -1),
        ("^1.2.2", "^1.2.3-alpha.1", 1),
        ("^1.2.2-alpha.1", "^1.2.3-alpha.1", 1),
        ("^1.2.2-alpha.1", "^1.2.2-alpha.2", -1),
    ):
        target = script.cargo_pin(f'foo = "{left}"', "dependencies")
        source = script.cargo_pin(f'foo = "{right}"', "dependencies")
        actual = script.version_order(target.scheme, target.pins[0].version, source.pins[0].version)
        check(failures, case, f"{left} compared with {right}", actual, expected)


def check_staged_change(repo: Repo, failures: list[str], case: str, path: str, expected: str) -> None:
    """Check a change staged while the copies are made, right before the merge is applied, which the script keeps."""
    head = repo.git("rev-parse", "HEAD").strip()
    # Staged once, before the first `read-tree`, which applies the merge.
    done = repo.path / ".git" / "staged"
    before = f"""done = Path({str(done)!r})
if ARGS[0] == "read-tree" and not done.exists():
    done.touch()
    append({path!r}, "# staged\\n")
    real("add", {path!r})
"""
    with stand_in(repo, "git", before) as env:
        proc = repo.merge("backport-stable", "--into", "develop", env=env)
    done.unlink(missing_ok=True)
    check(failures, case, "the exit status", proc.returncode, 1)
    check_error(failures, case, expected, proc)
    check_merging(repo, failures, case, expected=False)
    kept = "kept" if repo.read(path).endswith("# staged\n") else "lost"
    check(failures, case, "the staged change", kept, "kept")
    staged = repo.git("diff", "--cached", "--name-only").split()
    check(failures, case, "the staged files", staged, [path])
    repo.git("reset", "--quiet", "--hard", head)


def check_existing_ref(repo: Repo, failures: list[str]) -> None:
    """Check a ref of the merge that is there, as of another forward merge that runs, which the script keeps."""
    case = "existing ref"
    head = repo.git("rev-parse", "HEAD").strip()
    ref = f"{MERGE_REFS}HEAD"
    repo.git("update-ref", ref, "HEAD~1")
    proc = repo.merge("backport-stable", "--into", "develop")
    check(failures, case, "the exit status", proc.returncode, 1)
    expected = "cannot be made, as while another forward merge runs in this worktree; once none runs, delete the refs"
    check_error(failures, case, f"`{ref}` {expected}", proc)
    check_merging(repo, failures, case, expected=False)
    kept = repo.git("rev-parse", "--verify", "--quiet", ref).strip()
    check(failures, case, "the ref that is there", kept, repo.git("rev-parse", "HEAD~1").strip())
    repo.git("update-ref", "-d", ref)
    # One under the name of a ref of the merge, as of a source whose name starts with that of this one.
    repo.git("update-ref", f"{ref}/0.36", "HEAD~1")
    proc = repo.merge("backport-stable", "--into", "develop")
    check(failures, case, "the exit status with a ref under the name", proc.returncode, 1)
    check_error(failures, case, f"`{ref}` {expected} under `{MERGE_REFS}`", proc)
    repo.git("update-ref", "-d", f"{ref}/0.36")
    check(failures, case, "the head", repo.git("rev-parse", "HEAD").strip(), head)


def check_message_conflict(repo: Repo, failures: list[str]) -> None:
    """Check a conflict that only git's messages tell, as of a directory one side renamed and the other added to."""
    case = "conflict in no file"
    head = repo.git("rev-parse", "HEAD").strip()
    source = "backport-stable'"
    repo.git("branch", source, "backport-stable")
    before = r"""if ARGS[0] == "merge-tree":
    kind = "CONFLICT (file location)"
    quoted = "'\\n'"
    report_conflicts(
        *(output("rev-parse", "HEAD^{tree}"), ""),
        *("1", "\n", kind, kind + ": moved \n\n"),
        *("1", quoted, kind, kind + ": moved " + quoted + "\n"),
        *("2", "'a renamed", "'a", "CONFLICT (rename/delete)"),
        "CONFLICT (rename/delete): 'a renamed to 'a renamed in " + ARGS[5] + ".\n",
    )
"""
    with stand_in(repo, "git", before) as env:
        proc = repo.merge(source, "--into", "develop", env=env)
    repo.git("branch", "-D", source)
    check(failures, case, "the exit status", proc.returncode, 3)
    check_error(
        failures,
        case,
        "in the index for a person:\n"
        "CONFLICT (file location): moved \\n\n"
        "  paths: '\\n'\n"
        "CONFLICT (file location): moved '\\n'\n"
        "  paths: \"'\\\\n'\"\n"
        f"CONFLICT (rename/delete): 'a renamed to 'a renamed in {MERGE_REFS.removeprefix('refs/')}{source}.\n"
        '  paths: "\'a renamed", "\'a"\n',
        proc,
    )
    check_merging(repo, failures, case, expected=False)
    left = repo.git("for-each-ref", MERGE_REFS).strip()
    check(failures, case, "the refs left", left, "")
    repo.git("reset", "--quiet", "--hard", head)
    # The same next to a conflict in a file, here the lock file, which the script resolves itself, on another path, and
    # of a kind that git only reports, on the path of the lock file.
    check_reported_conflict(repo, failures, case, "a", "CONFLICT (file location)")
    check_reported_conflict(repo, failures, case, "Cargo.lock", "CONFLICT (file in way of directory rename)")


def check_reported_conflict(repo: Repo, failures: list[str], case: str, path: str, kind: str) -> None:
    """Check that a conflict that git only reports stops the merge next to one in the lock file, with its message."""
    head = repo.git("rev-parse", "HEAD").strip()
    lock = repo.git("rev-parse", "HEAD:Cargo.lock").strip()
    text = f"{kind}: reported"
    before = rf"""if ARGS[0] == "merge-tree":
    report_conflicts(
        *(output("rev-parse", "HEAD^{{tree}}"), "100644 {lock} 2\tCargo.lock", ""),
        *("1", "Cargo.lock", "CONFLICT (contents)", "CONFLICT (content): Merge conflict in Cargo.lock\n"),
        *("1", "{path}", "{kind}", "{text}\n"),
    )
"""
    with stand_in(repo, "git", before) as env:
        proc = repo.merge("backport-stable", "--into", "develop", env=env)
    check(failures, case, f"the exit status with {kind} on {path}", proc.returncode, 3)
    check_error(failures, case, f"in the index for a person:\n{text}\n", proc)
    shown = re.findall(r"^CONFLICT.*", proc.stderr, re.MULTILINE)
    check(failures, case, f"the conflicts shown with {kind} on {path}", shown, [text])
    check_merging(repo, failures, case, expected=False)
    repo.git("reset", "--quiet", "--hard", head)


def run_restore(repo: Repo, command: str, tree: str, paths: Iterable[str], cwd: str) -> int:
    """Run the command that the script prints to restore files with unprintable names to a tree.

    Return its exit status, or 1 for any other text than the one expected. Nothing here reads the command as a shell
    does, so try a new form of it in a shell before changing the text here.
    """
    specs = [f":(top,literal){path}".encode(**UTF8) for path in paths]
    encoded = " ".join("'" + "".join(rf"\0{byte:03o}" for byte in spec) + "'" for spec in specs)
    restore = f"git restore --staged --source={tree} --pathspec-from-file=- --pathspec-file-nul"
    if command != rf"printf '%b\0' {encoded} | {restore}":
        return 1
    feed = b"".join(spec + b"\0" for spec in specs)
    return subprocess.run(restore.split(), cwd=repo.path / cwd, env=repo.env, input=feed, check=False).returncode


def check_late_staging(repo: Repo, failures: list[str]) -> None:
    """Check a file staged while the merge runs, which the commit of the merge would take."""
    case = "late staging"
    head = repo.git("rev-parse", "HEAD").strip()
    # A source that adds a file, which is staged with a change as well, so that only the merge has it.
    source = "late-stable"
    repo.git("switch", "--quiet", "--create", source, "backport-stable")
    repo.write(ODD, "source\n")
    repo.commit("docs: add notes (#13)")
    repo.git("switch", "--quiet", "-")
    # Also one whose name only ends as that of a manifest.
    before = f"""if " update --workspace " in LINE:
    append(".gitignore", "# staged\\n")
    append("notes-Cargo.toml", "")
    append({ODD!r}, "# staged\\n")
    subprocess.run(["git", "add", ".gitignore", "notes-Cargo.toml", {ODD!r}], check=True)
"""
    with stand_in(repo, "cargo", before) as env:
        proc = repo.merge(source, "--into", "develop", env=env)
    check(failures, case, "the exit status", proc.returncode, 1)
    files = f".gitignore\n  {ODD!r}\n  notes-Cargo.toml\n"
    check_error(
        failures, case, f"these files were staged while the merge ran, which the merge would take:\n  {files}", proc
    )
    check_merging(repo, failures, case, expected=True)
    # The command that the error gives restores the files in the index to the merge, and the work tree keeps them, so
    # that --continue then commits the merge without them. It is run from a subdirectory, which has a file of the same
    # name as one of them.
    found = re.search(r"with:\n  (.*git restore .*--source=([0-9a-f]+) .*)$", proc.stderr, re.MULTILINE)
    if found is None or not found[1].isprintable():
        failures.append(f"{case}: the error gives no printable command that restores the files to the merge")
    else:
        repo.write("src/.gitignore", "target\n")
        repo.git("add", "src/.gitignore")
        paths = (".gitignore", ODD, "notes-Cargo.toml")
        check(failures, case, "the restore exit status", run_restore(repo, found[1], found[2], paths, cwd="src"), 0)
        staged = repo.git("diff", "--cached", "--name-only", found[2], "--", *paths)
        check(failures, case, "the files staged after the restore", staged, "")
        kept = ["kept" if repo.read(path).endswith("# staged\n") else "lost" for path in (".gitignore", ODD)]
        check(failures, case, "the changes in the work tree after the restore", kept, ["kept", "kept"])
        proc = repo.merge(source, "--into", "develop", "--continue")
        check(failures, case, "the exit status after the restore", proc.returncode, 0)
        committed = repo.git("show", "HEAD:.gitignore", f"HEAD:{ODD}")
        check(failures, case, "the change in the merge", "taken" if "# staged" in committed else "left", "left")
        check(failures, case, "the file that the source added", repo.git("show", f"HEAD:{ODD}"), "source\n")
    if merging(repo):
        repo.git("merge", "--abort")
    repo.git("reset", "--quiet", "--hard", head)
    (repo.path / "notes-Cargo.toml").unlink(missing_ok=True)
    (repo.path / ODD).unlink(missing_ok=True)
    repo.git("branch", "--quiet", "-D", source)
    # One staged while resolving makes its worktrees, before cargo runs, in a run that starts the merge and with
    # --continue, which a person's own changes staged before it do not stop: at the first worktree after resolving
    # reads the target the merge was made from.
    resolving, done = repo.path / ".git" / "resolving", repo.path / ".git" / "staged"
    before = f"""resolving, done = Path({str(resolving)!r}), Path({str(done)!r})
if " rev-parse ORIG_HEAD " in LINE:
    resolving.touch()
elif " worktree add " in LINE and resolving.exists() and not done.exists():
    done.touch()
    append(".gitignore", "# staged\\n")
    real("add", ".gitignore")
"""
    for args in ((), ("--continue",)):
        with stand_in(repo, "git", before) as env:
            proc = repo.merge("backport-stable", "--into", "develop", *args, env=env)
        resolving.unlink(missing_ok=True)
        done.unlink(missing_ok=True)
        check(failures, case, f"the exit status of {args or 'a start'}", proc.returncode, 1)
        check_error(failures, case, "would take:\n  .gitignore\nrestore them", proc)
        check_merging(repo, failures, case, expected=True)
        repo.git("restore", "--staged", "--worktree", ".gitignore")
    repo.git("merge", "--abort")
    repo.git("reset", "--quiet", "--hard", head)


def check_interrupted_start(repo: Repo, failures: list[str]) -> None:
    """Check a start interrupted, as by Ctrl-C, right after the merge was applied, which steps back to the target."""
    case = "interrupted start"
    head = repo.git("rev-parse", "HEAD").strip()
    before = """marker = Path(os.environ["FAULT_MARKER"])
applied = marker.with_suffix(".applied")
if ARGS[:3] == ["read-tree", "-m", "-u"]:
    status = real(*ARGS)
    if status == 0:
        applied.touch()
    sys.exit(status)
if ARGS[:3] == ["diff-index", "--quiet", "--cached"] and applied.exists():
    interrupt()
    marker.touch()
    time.sleep(1)
"""
    with tempfile.TemporaryDirectory() as tmp, stand_in(repo, "git", before) as env:
        sent = Path(tmp, "interrupt-sent")
        proc = repo.merge("backport-stable", "--into", "develop", env=env | {"FAULT_MARKER": str(sent)})
        check(failures, case, "the interrupt sent during diff-index", sent.exists(), expected=True)
    check_interrupted(failures, case, proc)
    check_merging(repo, failures, case, expected=False)
    check(failures, case, "the changes", repo.git("status", "--porcelain"), "")
    repo.git("reset", "--quiet", "--hard", head)


def check_interrupted_resolve(repo: Repo, failures: list[str]) -> None:
    """Check a run interrupted right after cargo refreshed the lock file, which `git merge --abort` then undoes."""
    case = "interrupted resolve"
    head = repo.git("rev-parse", "HEAD").strip()
    after = """if " update --workspace " in LINE:
    interrupt()
    time.sleep(1)
"""
    with stand_in(repo, "cargo", after=after) as env:
        proc = repo.merge("backport-stable", "--into", "develop", env=env)
    check_interrupted(failures, case, proc)
    check_error(
        failures, case, "run again with the same arguments and --continue, or abort with `git merge --abort`", proc
    )
    check_merging(repo, failures, case, expected=True)
    repo.git("merge", "--abort")
    check(failures, case, "the changes after the abort", repo.git("status", "--porcelain"), "")
    repo.git("reset", "--quiet", "--hard", head)


def check_stray_changes(repo: Repo, failures: list[str]) -> None:
    """Check a merge whose copies have changes that the script did not make, which the merge does not take.

    Git can see a file as changed in a new checkout, as with a filter, which the stand-in makes so in each copy.
    """
    case = "stray changes"
    head = repo.git("rev-parse", "HEAD").strip()
    before = """if "set-version" in ARGS:
    root = Path(ARGS[ARGS.index("--manifest-path") + 1]).parent
    if (root / ".git").is_file():
        append(root / "src/main.rs", "// stray\\n")
        Path(os.environ["FAULT_MARKER"]).touch()
"""
    with tempfile.TemporaryDirectory() as tmp, stand_in(repo, "cargo", before) as env:
        written = Path(tmp, "stray-line-written")
        repo.merged(case, "backport-stable", "--into", "develop", env=env | {"FAULT_MARKER": str(written)})
        check(failures, case, "the injected stray line written to a copy", written.exists(), expected=True)
    stray = "taken" if "// stray" in repo.read("src/main.rs") else "left"
    check(failures, case, "the changes that the script did not make", stray, "left")
    repo.git("reset", "--quiet", "--hard", head)


def check_interrupted_commit(repo: Repo, failures: list[str]) -> None:
    """Check a run interrupted during the commit of the merge, as in a hook, which gives the ways to go on."""
    case = "interrupted commit"
    head = repo.git("rev-parse", "HEAD").strip()
    # The commit of the merge, of all the commands of git, starts with `commit` and runs in the work tree.
    before = """if ARGS[:2] == ["commit", "--quiet"]:
    interrupt()
    time.sleep(1)
    sys.exit(130)
"""
    with stand_in(repo, "git", before) as env:
        proc = repo.merge("backport-stable", "--into", "develop", env=env)
    check_interrupted(failures, case, proc)
    check_error(
        failures, case, "run again with the same arguments and --continue, or abort with `git merge --abort`", proc
    )
    check_merging(repo, failures, case, expected=True)
    repo.git("merge", "--abort")
    repo.git("reset", "--quiet", "--hard", head)


def check_failed_undo(repo: Repo, failures: list[str]) -> None:
    """Check a start that fails after the merge was applied, and whose undoing fails too."""
    case = "failed undo"
    head = repo.git("rev-parse", "HEAD").strip()
    before = """if ARGS[:2] in (["update-ref", "ORIG_HEAD"], ["reset", "--quiet"]):
    sys.exit(1)
"""
    with stand_in(repo, "git", before) as env:
        proc = repo.merge("backport-stable", "--into", "develop", env=env)
    check(failures, case, "the exit status", proc.returncode, 1)
    check_error(failures, case, "`git reset --merge` failed, so the work tree may have a part of the merge", proc)
    repo.git("reset", "--quiet", "--hard", head)


def check_failed_index_check(repo: Repo, failures: list[str]) -> None:
    """Check a start whose check of the index fails, which says so with git's error, and steps back to the target."""
    case = "failed index check"
    head = repo.git("rev-parse", "HEAD").strip()
    before = """if ARGS[:2] == ["diff-index", "--quiet"]:
    fail("fatal: broken index", 128)
"""
    with stand_in(repo, "git", before) as env:
        proc = repo.merge("backport-stable", "--into", "develop", env=env)
    check(failures, case, "the exit status", proc.returncode, 1)
    expected = "`git diff-index` failed while the merge was starting, so the merge is not started:\nfatal: broken index"
    check_error(failures, case, expected, proc)
    check_merging(repo, failures, case, expected=False)
    check(failures, case, "the changes", repo.git("status", "--porcelain"), "")
    repo.git("reset", "--quiet", "--hard", head)


def check_kept_worktrees(repo: Repo, failures: list[str]) -> None:
    """Check a merge whose temporary worktrees git does not remove, which it says, with how to forget them.

    A reset undoes the merge, whether it stopped on conflicts or was made.
    """
    case = "kept worktrees"
    head = repo.git("rev-parse", "HEAD").strip()
    before = """if ARGS[:2] == ["worktree", "remove"]:
    fail("fatal: failed to delete", 128)
"""
    with stand_in(repo, "git", before) as env:
        proc = repo.merge("backport-stable", "--into", "develop", env=env)
    check_error(failures, case, "was not removed; `git worktree prune` forgets it, after `git worktree unlock", proc)
    repo.git("worktree", "prune")
    check(failures, case, "the worktrees after a prune", len(repo.git("worktree", "list").splitlines()), 1)
    repo.git("reset", "--quiet", "--hard", head)


def check_unexpected_error(repo: Repo, failures: list[str]) -> None:
    """Check an error that the script does not expect once the merge started, which gives the ways to go on."""
    case = "unexpected error"
    head = repo.git("rev-parse", "HEAD").strip()
    # Cargo reports something that is not JSON on the work tree, which the script reads after the merge starts.
    before = """if ARGS[0] == "metadata" and " --manifest-path Cargo.toml " in LINE:
    print("not JSON")
    sys.exit()
"""
    with stand_in(repo, "cargo", before) as env:
        proc = repo.merge("backport-stable", "--into", "develop", env=env)
    check(failures, case, "the exit status", proc.returncode, 1)
    check_error(failures, case, "JSONDecodeError", proc)
    check_ways(failures, case, "the ways to go on", proc)
    check_merging(repo, failures, case, expected=True)
    repo.git("merge", "--abort")
    repo.git("reset", "--quiet", "--hard", head)


def check_pending_operation(repo: Repo, failures: list[str]) -> None:
    """Check a start while a cherry-pick is in progress, which the commit of the merge would end, so it is refused."""
    case = "pending cherry-pick"
    head = repo.git("rev-parse", "HEAD").strip()
    repo.git("update-ref", "CHERRY_PICK_HEAD", "HEAD")
    proc = repo.merge("backport-stable", "--into", "develop")
    repo.run("git", "update-ref", "-d", "CHERRY_PICK_HEAD")
    check(failures, case, "the exit status", proc.returncode, 2)
    check_error(failures, case, "finish the cherry-pick in progress first", proc)
    check_merging(repo, failures, case, expected=False)
    # A merge that was made anyway is undone, so that the cases after it run.
    repo.git("reset", "--quiet", "--hard", head)


def check_pending_in_linked_worktree(failures: list[str]) -> None:
    """Check a start during each other operation, in a linked worktree, which the commit of the merge would end.

    The repository has a ref backend that keeps the refs out of files, where git has it, and its path, which is in the
    paths of git's own files of a linked worktree, has a line separator and a carriage return in it. The refusal comes
    before any other step.
    """
    case = "pending in a linked worktree"
    with tempfile.TemporaryDirectory() as tmp:
        first = Repo(Path(tmp, "line\u2028separator\rreturn"))
        first.path.mkdir()
        # Git before 2.45, which the script still runs with, has no such backend, and the other checks run without it.
        made = first.run("git", "init", "--quiet", "--ref-format=reftable")
        if made.returncode != 0:
            if "ref-format" not in made.stderr:
                sys.exit(f"git init failed: {made.stderr.strip()}")
            first.git("init", "--quiet")
        first.git("commit", "--quiet", "--allow-empty", "-m", "one")
        other = Repo(Path(tmp, "linked"))
        first.git("worktree", "add", "--quiet", "--detach", str(other.path))
        other.git("update-ref", "CHERRY_PICK_HEAD", "HEAD")
        proc = other.merge("HEAD", "--into", "develop")
        check(failures, case, "the exit status", proc.returncode, 2)
        check_error(failures, case, "finish the cherry-pick in progress first", proc)
        other.git("update-ref", "-d", "CHERRY_PICK_HEAD")
        # The state of the other operations, in a directory of git's own, with a file in it for some.
        states = {
            "cherry-pick or revert": ("sequencer",),
            "rebase": ("rebase-merge",),
            "`git am`": ("rebase-apply", "applying"),
        }
        for name, (directory, *files) in states.items():
            path = other.git_path(directory)
            path.mkdir()
            for file in files:
                (path / file).touch()
            proc = other.merge("HEAD", "--into", "develop")
            shutil.rmtree(path)
            check(failures, f"{case}: {name}", "the exit status", proc.returncode, 2)
            check_error(failures, f"{case}: {name}", f"finish the {name} in progress first", proc)


def check_named_sources(repo: Repo, failures: list[str]) -> None:
    """Merge a source found by the text of its message, and one on a branch under the name HEAD."""
    case = "named sources"
    head = repo.git("rev-parse", "HEAD").strip()
    subject = "fix: a commit found by its message"
    found = repo.git("commit-tree", "backport-stable^{tree}", "-p", "backport-stable", "-m", subject).strip()
    repo.git("branch", "HEAD/stable", found)
    for source in (f":/^{subject}", "HEAD/stable"):
        proc = repo.merge(source, "--into", "develop")
        check(failures, case, f"the exit status of {source}", proc.returncode, 0)
        parent = repo.git("log", "-1", "--format=%P").split()[1:]
        check(failures, case, f"the source merged by {source}", parent, [found])
        repo.git("reset", "--quiet", "--hard", head)
    repo.git("branch", "--quiet", "-D", "HEAD/stable")


def merge_update(repo: Repo, failures: list[str]) -> None:
    """Merge the dependency update, and land the merge on develop."""
    case = "dependency update"
    repo.git("switch", "--quiet", "--create", "merge-1", "develop")
    # A hook of git sets these, which point git at the repository and its index from any directory.
    hook = {"GIT_DIR": str(repo.path / ".git"), "GIT_INDEX_FILE": str(repo.path / ".git" / "index")}
    proc = repo.merged(case, "stable", "--into", "develop", env=hook)
    check(failures, case, "the version", repo.version(), "0.37.0-alpha.44")
    requirements = repo.read("Cargo.toml")
    for name, version in (("itoa", "1.0.11"), ("hex", "0.4"), ("fnv", "=1.0.6")):
        check(failures, case, f"the {name} requirement", f'{name} = "{version}"' in requirements, expected=True)
    locked = repo.locked()
    for name, version in {
        "itoa": "1.0.11",
        "hex": "0.4.2",
        "memchr": "2.7.4",
        "half": "2.3.1",
        "cfg-if": "1.0.0",
        "fnv": "1.0.6",
        "smallvec": "1.10.0",
        "scopeguard": "1.2.0",
        "sub": "0.1.2-alpha.1",
        "local": "0.1.1",
        "common": "0.37.0-alpha.44",
    }.items():
        check(failures, case, f"the locked {name}", locked.get(name), version)
    versions, _, lock = proc.stdout.partition("- Package versions taken")
    check(
        failures,
        case,
        "the crates",
        re.findall(r"`(\S+)` (\S+) → (\S+)", versions),
        [("common", "0.37.0-alpha.43", "0.37.0-alpha.44"), ("sub", "0.1.0", "0.1.2-alpha.1")],
    )
    taken = re.findall(r"`(\S+)` (\S+) → (\S+)", lock)
    expected = [
        ("cfg-if", "none", "1.0.0"),
        ("half", "2.2.1", "2.3.1"),
        ("hex", "none", "0.4.2"),
        ("itoa", "1.0.10", "1.0.11"),
        ("scopeguard", "1.1.0", "1.2.0"),
    ]
    check(failures, case, "the versions taken", taken, expected)
    skipped = re.findall(r"^  - `(\S+)` (.*?): (.*)$", proc.stdout, re.MULTILINE)
    lock = repo.git("show", "stable:Cargo.lock")
    origin = re.search(r'^source = "(git\+\S+)"$', lock, re.MULTILINE)
    expected = [
        ("dep", f"0.1.0 {origin[1] if origin else '?'}", "not from a registry, so it is not replayed"),
        ("fnv", "1.0.7", "the lock has 1.0.6"),
        ("memchr", "2.7.2", "the lock has 2.7.4"),
        ("smallvec", "1.11.1", "the lock has 1.10.0"),
    ]
    check(failures, case, "the versions not taken", skipped, expected)
    check(failures, case, "the commit", repo.subject(), "build: merge stable into develop")
    repo.git("switch", "--quiet", "develop")
    repo.git("merge", "--quiet", "--ff-only", "merge-1")


def merge_refused(repo: Repo, failures: list[str]) -> None:
    """Merge the dependency update into a line of the same minor, which the script refuses before any change."""
    case = "same minor"
    repo.git("switch", "--quiet", "--create", "merge-release", "v0.36.5")
    proc = repo.merge("stable", "--into", "release/0.36")
    check(failures, case, "the exit status", proc.returncode, 1)
    found = re.findall(r"stable at (\S+) is not older than the target at (\S+):", proc.stderr)
    check(failures, case, "the versions refused", found, [("0.36.6-alpha.1", "0.36.5")])
    check_merging(repo, failures, case, expected=False)
    check(failures, case, "the changes", repo.git("status", "--porcelain"), "")

    # A merge of the same lines that `git merge` started, which --continue refuses too.
    repo.run("git", "merge", "--quiet", "--no-commit", "--no-ff", "stable")
    for path in fields(repo.git("diff", "--name-only", "--diff-filter=U", "-z")):
        repo.git("checkout", "--ours", "--", path)
        repo.git("add", "--", path)
    # A lock file that a person resolved, which the refusal keeps.
    lock = repo.read("Cargo.lock") + "# resolved\n"
    repo.write("Cargo.lock", lock)
    repo.git("add", "Cargo.lock")
    proc = repo.merge("stable", "--into", "release/0.36", "--continue")
    check(failures, case, "the exit status of --continue", proc.returncode, 1)
    check_error(failures, case, "MERGE_HEAD at 0.36.6-alpha.1 is not older than the target at 0.36.5", proc)
    kept = "kept" if repo.read("Cargo.lock") == lock else "replaced"
    check(failures, case, "the resolved lock file after the refusal", kept, "kept")
    repo.git("merge", "--abort")
    repo.git("switch", "--quiet", "develop")


def check_failing_steps(repo: Repo, failures: list[str]) -> None:
    """Check merges with a step that fails or is interrupted, each of which says how to go on, or steps back."""
    check_interrupted_commit(repo, failures)
    check_failed_undo(repo, failures)
    check_failed_index_check(repo, failures)
    check_kept_worktrees(repo, failures)
    check_unexpected_error(repo, failures)


def merge_backport(repo: Repo, failures: list[str]) -> None:
    """Merge a crate that both lines added since the merge base, as by a backport, and that the source then raised."""
    case = "backported crate"
    manifest = DEPENDENCY.replace('name = "dep"', 'name = "extra"')
    for line, version in (("develop", "0.1.0"), ("stable", "0.1.1")):
        repo.git("switch", "--quiet", "--create", f"backport-{line}", line)
        add_crate(repo, "extra", manifest)
        repo.edit("Cargo.toml", "[dependencies]\n", '[dependencies]\nextra = { path = "extra" }\n')
        repo.must("cargo", "update", "--workspace", "--quiet")
        repo.commit("feat: add a crate (#8)")
        if line == "develop":
            # A version that the target sets back in its lock file, which the source keeps from the merge base.
            repo.lock("memchr=2.7.0")
            repo.commit("fix: set memchr back (#12)")
        if version != "0.1.0":
            repo.edit("extra/Cargo.toml", 'version = "0.1.0"', f'version = "{version}"')
            repo.must("cargo", "update", "--workspace", "--quiet")
            repo.commit("fix: raise the crate (#9)")
    repo.git("switch", "--quiet", "backport-develop")
    head = repo.git("rev-parse", "HEAD").strip()

    # The target moves on right after the merge base is found, as by a commit made elsewhere.
    after = """if ARGS[0] == "merge-base":
    real("update-ref", "HEAD", output("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "moved"))
"""
    with stand_in(repo, "git", after=after) as env:
        proc = repo.merge("backport-stable", "--into", "develop", env=env)
    check(failures, "moved target", "the exit status", proc.returncode, 1)
    check_error(failures, "moved target", f"the target moved from {head[:12]} to ", proc)
    check_merging(repo, failures, "moved target", expected=False)
    repo.git("reset", "--quiet", "--hard", head)

    # A change staged while the copies are made: one that the merge changes too, which git refuses to replace, and one
    # that it does not change, which would go into the merge.
    check_staged_change(repo, failures, "refused start", "extra/Cargo.toml", "so the merge is not started")
    expected = "the index changed while the merge was starting, so the merge is not started"
    check_staged_change(repo, failures, "kept change", ".gitignore", expected)
    check_existing_ref(repo, failures)
    check_message_conflict(repo, failures)
    check_late_staging(repo, failures)
    check_stray_changes(repo, failures)
    check_failing_steps(repo, failures)
    check_pending_operation(repo, failures)
    check_pending_in_linked_worktree(failures)
    check_named_sources(repo, failures)
    check_interrupted_start(repo, failures)
    check_interrupted_resolve(repo, failures)

    old = repo.version()
    # A source given as an expression, which is not a valid name of a ref, a failing hook, which the steps of the script
    # skip, also when a caller names the hooks with `git -c`, and which the commit of the merge does not run, and
    # settings given to git, which the commit keeps.
    hooks = repo.path / ".git" / "hooks"
    settings = {
        "GIT_CONFIG_PARAMETERS": f"'core.hooksPath'='{hooks}'",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "i18n.commitEncoding",
        "GIT_CONFIG_VALUE_0": "ISO-8859-1",
    }
    with failing_hook(repo, "post-checkout"):
        repo.merged(case, "backport-stable^0", "--into", "develop", env=settings)
    check(failures, case, "the encoding", repo.git("log", "-1", "--format=%e").strip(), "ISO-8859-1")
    check(failures, case, "the version of extra", repo.locked().get("extra"), "0.1.2-alpha.1")
    check(failures, case, "the version that the target set back", repo.locked().get("memchr"), "2.7.0")
    check(failures, case, "the version", repo.version(), old)
    repo.git("switch", "--quiet", "develop")


def merge_inherit(repo: Repo, failures: list[str]) -> None:
    """Merge a crate that the source switched to the version of the workspace, below the target's version of it.

    The copy of the source gets the target's version of the crate, which is between the version of the workspace on
    the two lines, and the higher version of the workspace, which raises the crate too, so the lower version is set
    first. The merge is made, and stops for a person to set the versions. Retrying with a resolved lock file must
    preserve that resolution while the versions still prevent the merge.
    """
    case = "inherited version"
    repo.git("switch", "--quiet", "--create", "inherit-stable", "stable")
    manifest = repo.read("sub/Cargo.toml")
    repo.write("sub/Cargo.toml", re.sub(r'^version = ".*"$', "version.workspace = true", manifest, flags=re.MULTILINE))
    repo.must("cargo", "update", "--workspace", "--quiet")
    repo.commit("fix: give the crate the version of the workspace (#10)")
    repo.git("switch", "--quiet", "--create", "inherit-develop", "develop")
    manifest = repo.read("sub/Cargo.toml")
    repo.write("sub/Cargo.toml", re.sub(r'^version = ".*"$', 'version = "0.36.9"', manifest, flags=re.MULTILINE))
    repo.must("cargo", "update", "--workspace", "--quiet")
    repo.commit("chore: raise the crate (#11)")
    proc = repo.merge("inherit-stable", "--into", "develop")
    check(failures, case, "the exit status", proc.returncode, 1)
    check_error(failures, case, "the work tree has higher versions than the merge gives, `sub`", proc)
    check_error(failures, case, "; set them to `sub` 0.36.10-alpha.1\n", proc)
    check_merging(repo, failures, case, expected=True)

    case = "inherited version with a resolved lock file"
    repo.git("checkout", "HEAD", "--", "Cargo.lock")
    repo.must("cargo", "update", "--workspace", "--quiet")
    repo.git("add", "Cargo.lock")
    lock = repo.path / "Cargo.lock"
    resolved_lock = lock.read_bytes()
    staged = repo.git("write-tree")
    proc = repo.merge("inherit-stable", "--into", "develop", "--continue")
    check(failures, case, "the exit status", proc.returncode, 1)
    check_error(failures, case, "the work tree has higher versions than the merge gives, `sub`", proc)
    check(failures, case, "the work tree lock file is preserved", lock.read_bytes() == resolved_lock, expected=True)
    check(failures, case, "the staged resolution", repo.git("write-tree"), staged)
    check_merging(repo, failures, case, expected=True)
    repo.git("merge", "--abort")
    repo.git("switch", "--quiet", "develop")


def check_resolved_versions(
    repo: Repo, failures: list[str], case: str, edit: tuple[str, str, str], expected: str
) -> None:
    """Start the merge of `resolved-stable`, resolve its conflict with a manifest changed, and abort it at the end.

    The edit is the path of the manifest, the text to replace in it and the new text. `--continue` must stop with the
    differences from the versions that the merge gives, and leave the merge in progress with the changes staged.
    """
    proc = repo.merge("resolved-stable", "--into", "develop")
    check(failures, case, "the exit status of the start", proc.returncode, 3)
    repo.write("src/main.rs", MAIN.replace("base", "both"))
    repo.edit(*edit)
    repo.git("add", "src/main.rs", edit[0])
    head = repo.git("rev-parse", "HEAD").strip()
    proc = repo.merge("resolved-stable", "--into", "develop", "--continue")
    check(failures, case, "the exit status", proc.returncode, 1)
    check_error(failures, case, expected, proc)
    check_ways(failures, case, "the ways to go on", proc)
    check(failures, case, "HEAD", repo.git("rev-parse", "HEAD").strip(), head)
    check(failures, case, "the changes not staged", repo.git("diff", "--name-only"), "")
    check_merging(repo, failures, case, expected=True)
    # Ends the merge, or undoes it if the script committed it, so that the cases after it run and report.
    repo.git("reset", "--quiet", "--merge", head)


def merge_resolved(repo: Repo, failures: list[str]) -> None:
    """Continue a merge whose resolution leaves the manifests with other versions than the merge gives.

    The source raises `sub` above the version of the release, and the resolution either makes `sub` inherit the version
    of the workspace, which raising `sub` then raises for all the crates that inherit it, or renames the release.
    """
    repo.git("switch", "--quiet", "--create", "resolved-stable", "stable")
    repo.edit("sub/Cargo.toml", 'version = "0.1.1"', 'version = "0.40.0"')
    repo.edit("src/main.rs", "base", "stable")
    repo.must("cargo", "update", "--workspace", "--quiet")
    repo.commit("fix: raise the crate (#13)")
    repo.git("switch", "--quiet", "--create", "resolved-develop", "develop")
    repo.edit("src/main.rs", "base", "develop")
    repo.commit("feat: change the code (#14)")
    expected = f"{DIFFERENT}\n  `common` 0.40.1-alpha.1 → 0.37.0-alpha.44\n  `hl` 0.40.1-alpha.1 → 0.37.0-alpha.44\n"
    inherit = ("sub/Cargo.toml", 'version = "0.40.0"', "version.workspace = true")
    check_resolved_versions(repo, failures, "shared version", inherit, expected)
    expected = "error: the workspace has no package hl\n"
    renamed = ("Cargo.toml", '[package]\nname = "hl"', '[package]\nname = "hl2"')
    check_resolved_versions(repo, failures, "renamed release", renamed, expected)
    repo.git("switch", "--quiet", "develop")


def merge_removed(repo: Repo, failures: list[str]) -> None:
    """Merge a crate of the workspace that the source removed, which the merge removes too, without a version to set."""
    case = "removed crate"
    repo.git("switch", "--quiet", "--create", "removed-stable", "stable")
    repo.git("rm", "-r", "--quiet", "sub")
    repo.edit("Cargo.toml", 'sub = { path = "sub" }\n', "")
    repo.must("cargo", "update", "--workspace", "--quiet")
    repo.commit("fix: remove the crate (#15)")
    repo.git("switch", "--quiet", "--create", "removed-develop", "develop")
    old = repo.version()
    # The target changed the version of the crate, so its removal conflicts, and a person takes it.
    repo.merge("removed-stable", "--into", "develop")
    repo.git("rm", "-r", "--quiet", "--ignore-unmatch", "sub")
    if merging(repo):
        repo.merged(case, "removed-stable", "--into", "develop", "--continue")
    check(failures, case, "the merge", "done" if not merging(repo) else "in progress", "done")
    check(failures, case, "the crate", "removed" if "sub" not in repo.locked() else "kept", "removed")
    check(failures, case, "the version", repo.version(), old)
    repo.git("switch", "--quiet", "develop")


def merge_staged(repo: Repo, failures: list[str]) -> None:
    """Merge with a change in the index that the work tree undoes, which the script refuses."""
    case = "staged change"
    repo.git("switch", "--quiet", "--create", "merge-staged", "develop")
    repo.write("src/main.rs", MAIN.replace("base", "staged"))
    repo.git("add", "src/main.rs")
    (repo.path / "src" / "main.rs").write_text(repo.git("show", "HEAD:src/main.rs"), **UTF8)
    proc = repo.merge("stable", "--into", "develop")
    check(failures, case, "the exit status", proc.returncode, 2)
    check_error(failures, case, "commit or stash the local changes first", proc)
    # The same change in the work tree too, which only the index check finds.
    repo.write("src/main.rs", MAIN.replace("base", "staged"))
    proc = repo.merge("stable", "--into", "develop")
    check(failures, case, "the exit status with the work tree changed too", proc.returncode, 2)
    check(failures, case, "the change staged", repo.git("diff", "--cached", "--name-only"), "src/main.rs\n")
    repo.git("reset", "--quiet", "--hard")
    repo.git("switch", "--quiet", "develop")


def merge_hook(repo: Repo, failures: list[str]) -> None:
    """Merge with a `git worktree add` that fails after it registers a worktree, which is removed."""
    case = "failing worktree"
    repo.git("switch", "--quiet", "--create", "merge-hook", "develop")
    after = """if " worktree add " in LINE:
    sys.exit(1)
"""
    with stand_in(repo, "git", after=after) as env:
        proc = repo.merge("stable", "--into", "develop", env=env)
    check(failures, case, "the exit status", proc.returncode, 1)
    worktrees = re.findall(r"^worktree ", repo.git("worktree", "list", "--porcelain"), re.MULTILINE)
    check(failures, case, "the worktrees", len(worktrees), 1)
    repo.git("switch", "--quiet", "develop")


def merge_release(repo: Repo, failures: list[str]) -> None:
    """Merge the dependency update into a line of a newer minor at a release, whose crates are all as high or higher."""
    case = "release target"
    repo.git("switch", "--quiet", "--create", "release-0.37", "v0.36.5")
    repo.edit("Cargo.toml", 'version = "0.36.5"', 'version = "0.37.0"')
    repo.edit("sub/Cargo.toml", 'version = "0.1.0"', 'version = "0.1.1"')
    repo.must("cargo", "update", "--workspace", "--quiet")
    repo.commit("chore: release v0.37.0")
    repo.git("switch", "--quiet", "--create", "merge-release-0.37", "release-0.37")

    # A registry that cannot be reached, which refuses no version, so the merge stops to be continued.
    before = """if "--precise" in ARGS:
    fail("error: failed to query the registry: network unreachable", 101)
"""
    with stand_in(repo, "cargo", before) as env:
        proc = repo.merge("stable", "--into", "release/0.37", env=env)
    check(failures, "unreachable registry", "the exit status", proc.returncode, 1)
    check_error(failures, "unreachable registry", "failed to query the registry: network unreachable", proc)
    check_merging(repo, failures, "unreachable registry", expected=True)
    repo.git("merge", "--abort")

    # The same before the lock file is replayed, which cargo's error tells apart from manifests that do not resolve.
    before = """if " update --workspace " in LINE:
    fail("error: failed to query the registry: network unreachable", 101)
"""
    with stand_in(repo, "cargo", before) as env:
        proc = repo.merge("stable", "--into", "release/0.37", env=env)
    check(failures, "unreachable registry", "the exit status before the replay", proc.returncode, 1)
    check_error(failures, "unreachable registry", ":\nerror: failed to query the registry: network unreachable", proc)
    repo.git("merge", "--abort")

    # An update of fnv after which cargo lowers memchr too, as for a version that requires an older one of it, which the
    # newer version of the target wins over.
    after = """if "#fnv@" in LINE:
    sys.exit(real("update", "--quiet", "--package", "memchr", "--precise", "2.7.0"))
"""
    head = repo.git("rev-parse", "HEAD").strip()
    with stand_in(repo, "cargo", after=after) as env:
        proc = repo.merge("stable", "--into", "release/0.37", env=env)
    check(failures, "lowering update", "the exit status", proc.returncode, 0)
    check(failures, "lowering update", "the version of fnv", repo.locked().get("fnv"), "1.0.6")
    check(failures, "lowering update", "the version of memchr", repo.locked().get("memchr"), "2.7.2")
    listed = "listed" if "`fnv` 1.0.7: the lock has 1.0.6" in proc.stdout else "not listed"
    check(failures, "lowering update", "the update not taken", listed, "listed")
    repo.git("reset", "--quiet", "--hard", head)

    # Model an older maintained release forwarding to the current stable line.
    repo.git("switch", "--quiet", "--detach", head)
    repo.edit("Cargo.toml", 'version = "0.37.0"', 'version = "0.38.0-alpha.0"')
    repo.commit("build: start the next minor")
    repo.git("remote", "add", "release-fixture", ".")
    repo.git("update-ref", "refs/remotes/release-fixture/develop", "HEAD")
    repo.git("update-ref", "refs/remotes/release-fixture/stable", head)
    repo.git("update-ref", "refs/remotes/release-fixture/release/0.36", "stable")
    source = repo.git("rev-parse", "release-fixture/release/0.36").strip()
    repo.git("switch", "--quiet", "merge-release-0.37")

    repo.merged(case, "release-fixture/release/0.36", "--into", "stable")
    check(failures, case, "the merge parents", repo.git("log", "-1", "--format=%P").split(), [head, source])
    locked = repo.locked()
    for name, version in {"hl": "0.37.1-alpha.1", "common": "0.37.1-alpha.1", "sub": "0.1.2-alpha.1"}.items():
        check(failures, case, f"the version of {name}", locked.get(name), version)
    repo.git("switch", "--quiet", "develop")
    repo.git("remote", "remove", "release-fixture")


def merge_ci(repo: Repo, failures: list[str]) -> None:
    """Merge a change on stable that keeps its version, then merge it again."""
    case = "CI change"
    repo.git("switch", "--quiet", "stable")
    (repo.path / ".github").mkdir()
    repo.write(".github/ci.yml", "on: push\n")
    repo.commit("ci: add a workflow (#3)")
    repo.git("remote", "add", "up/stream", str(repo.path))
    repo.git("fetch", "--quiet", "up/stream")
    repo.git("switch", "--quiet", "--create", "merge-2", "develop")

    case = "local changes"
    head = repo.git("rev-parse", "HEAD").strip()
    lock = repo.read("Cargo.lock") + "# a local change\n"
    repo.write("Cargo.lock", lock)
    proc = repo.merge("up/stream/stable", "--into", "develop")
    check(failures, case, "the exit status", proc.returncode, 2)
    check(failures, case, "the local change", "kept" if repo.read("Cargo.lock") == lock else "lost", "kept")
    repo.git("reset", "--quiet", "--hard", head)

    case = "CI change"
    # The remote by its name, whose HEAD points to the line, which git names.
    repo.git("symbolic-ref", "refs/remotes/up/stream/HEAD", "refs/remotes/up/stream/stable")
    repo.merged(case, "up/stream", "--into", "develop")
    check(failures, case, "the workflow", repo.git("show", "HEAD:.github/ci.yml"), "on: push\n")
    check(failures, case, "the version", repo.version(), "0.37.0-alpha.44")
    check(failures, case, "the commit", repo.subject(), "build: merge stable into develop")

    case = "CI change into a release"
    repo.git("switch", "--quiet", "merge-release-0.37")
    repo.merged(case, "stable", "--into", "release/0.37")
    check(failures, case, "the workflow", repo.git("show", "HEAD:.github/ci.yml"), "on: push\n")
    check(failures, case, "the version", repo.version(), "0.37.1-alpha.1")
    check(failures, case, "the version of sub", repo.locked().get("sub"), "0.1.2-alpha.1")
    repo.git("switch", "--quiet", "merge-2")

    case = "already merged"
    head = repo.git("rev-parse", "HEAD")
    proc = repo.merge("stable", "--into", "develop")
    check(failures, case, "the exit status", proc.returncode, 0)
    check(failures, case, "HEAD", repo.git("rev-parse", "HEAD"), head)
    repo.git("switch", "--quiet", "develop")
    repo.git("merge", "--quiet", "--ff-only", "merge-2")


def write_context_fixtures(repo: Repo, workflow: str) -> None:
    """Prepare identical paths which later change outside a pin's identity."""
    repo.write(PIN_REPLACEMENT_JOB, workflow)
    repo.write(PIN_REPLACEMENT_MATRIX, workflow)
    (repo.path / PIN_LOOKALIKE).parent.mkdir()
    repo.write(PIN_LOOKALIKE, (HERE / "fixtures" / "forward-merge-lookalike.toml").read_text(**UTF8))


def merge_pins(repo: Repo, failures: list[str]) -> None:
    """Resolve adjacent pins with winners on both branches and retain a mixed merge for review."""
    base = repo.git("merge-base", "stable", "develop").strip()
    repo.git("switch", "--quiet", "--create", "pins-base", base)
    (repo.path / PIN_WORKFLOW).parent.mkdir(parents=True, exist_ok=True)
    original = (HERE / "fixtures" / "forward-merge-pins.yml").read_text(**UTF8)
    repo.write(PIN_WORKFLOW, original)
    write_context_fixtures(repo, original)
    tool_versions = (HERE / "fixtures" / "forward-merge-tool-versions.json").read_text(**UTF8)
    repo.write(PIN_TOOLS, tool_versions)
    (repo.path / PIN_COMPOSITE).parent.mkdir(parents=True)
    composite = (HERE / "fixtures" / "forward-merge-action.yml").read_text(**UTF8)
    repo.write(PIN_COMPOSITE, composite)
    (repo.path / PIN_SCRIPT).parent.mkdir(exist_ok=True)
    python = (HERE / "fixtures" / "forward-merge-script.py.txt").read_text(**UTF8)
    (repo.path / PIN_SCRIPT).write_bytes(python.replace("\n", "\r\n").encode(**UTF8))
    (repo.path / PIN_SCRIPT).chmod(0o755)
    repo.commit("add base action pins")

    for branch, start_at, sha, versions in (
        ("pins-stable", "stable", "b", ("1.10.0", "1.2.0", "2.0.0-rc.2")),
        ("pins-develop", "develop", "c", ("1.2.0", "1.10.0", "2.0.0-rc.10")),
    ):
        repo.git("switch", "--quiet", "--create", branch, start_at)
        repo.git("merge", "--quiet", "--no-ff", "--no-edit", "pins-base")
        text = original
        for name, before, after in zip(
            ("source", "target", "prerelease"), ("1.1.0", "1.1.0", "2.0.0-rc.1"), versions, strict=True
        ):
            text = text.replace(f"{name}@{'a' * 40} # v{before}", f"{name}@{sha * 40} # v{after}")
        text = text.replace('EXAMPLE_VERSION: "1.1.0"', f'EXAMPLE_VERSION: "{versions[0]}"')
        if branch == "pins-stable":
            text = text.replace("echo base", "echo source")
        ubuntu, windows = ("24.10", "2025") if sha == "b" else ("24.09", "2028")
        text = text.replace("ubuntu-24.04", f"ubuntu-{ubuntu}").replace("windows-2022", f"windows-{windows}")
        repo.write(PIN_WORKFLOW, text)
        repo.write(PIN_TOOLS, tool_versions.replace("1.1.0", versions[1]))
        action_version = "v2" if sha == "b" else "v3"
        repo.write(PIN_COMPOSITE, composite.replace("a" * 40, sha * 40).replace("# v1", f"# {action_version}"))
        build = "9" if sha == "b" else "10"
        updated = (
            python.replace("left==1.1.0", f"left=={versions[0]}")
            .replace("right==1.1.0", f"right=={versions[1]}")
            .replace("types-example==1.0.0.1", f"types-example==1.0.0.{build}")
        )
        one_sided = "source-only" if sha == "b" else "target-only"
        updated = updated.replace(f"{one_sided}==1.1.0", f"{one_sided}==1.2.0")
        (repo.path / PIN_SCRIPT).write_bytes(updated.replace("\n", "\r\n").encode(**UTF8))
        if start_at == "stable":
            itoa, memchr = "1.0.13", "2.7.2"
        else:
            itoa, memchr = "1.0.12", "2.7.4"
        repo.edit("Cargo.toml", 'memchr = "2"', f'memchr = "{memchr}"')
        repo.lock(f"memchr={memchr}")
        repo.edit("Cargo.toml", 'itoa = "1.0.11"', f'itoa = "{itoa}"')
        repo.lock(f"itoa={itoa}")
        repo.commit("update adjacent action pins")

    check_automatic_pins(repo, failures)
    check_mixed_pins(repo, failures)
    repo.git("switch", "--quiet", "develop")


def check_automatic_pins(repo: Repo, failures: list[str]) -> None:
    """Check that each supported format merges and reports comparable competing pins."""
    case = "automatic dependency pins"
    repo.git("switch", "--quiet", "--create", "pins-auto", "pins-develop")
    proc = repo.merge("pins-stable", "--into", "develop")
    check(failures, case, "automatic merge status", proc.returncode, 0)
    if proc.returncode:
        raise StopError(case, proc)
    merged = repo.read(PIN_WORKFLOW)
    for name, sha, version in (
        ("source", "b", "1.10.0"),
        ("target", "c", "1.10.0"),
        ("prerelease", "c", "2.0.0-rc.10"),
    ):
        check(
            failures,
            case,
            f"{name} keeps its SHA and annotation",
            f"{name}@{sha * 40} # v{version}" in merged,
            expected=True,
        )
        check(
            failures,
            case,
            f"{name} selection is reported",
            f"Selected example/{name}: v{version}" in proc.stderr,
            expected=True,
        )
    check(failures, case, "shared tool version", json.loads(repo.read(PIN_TOOLS))["fixture-tool"]["version"], "1.10.0")
    check(failures, case, "annotated tool version", 'EXAMPLE_VERSION: "1.10.0"' in merged, expected=True)
    check(failures, case, "direct runner version", "runs-on: windows-2028" in merged, expected=True)
    check(
        failures, case, "matrix runner version and comment", "os: ubuntu-24.10  # Runner image" in merged, expected=True
    )
    check(failures, case, "composite pin", f'composite@{"c" * 40}" # v3' in repo.read(PIN_COMPOSITE), expected=True)
    expected_python = (
        (HERE / "fixtures" / "forward-merge-script.py.txt")
        .read_text(**UTF8)
        .replace("left==1.1.0", "left==1.10.0")
        .replace("right==1.1.0", "right==1.10.0")
        .replace("types-example==1.0.0.1", "types-example==1.0.0.10")
        .replace("source-only==1.1.0", "source-only==1.2.0")
        .replace("target-only==1.1.0", "target-only==1.2.0")
        .replace("\n", "\r\n")
    )
    check(
        failures,
        case,
        "the Python pins and CRLF bytes",
        (repo.path / PIN_SCRIPT).read_bytes(),
        expected_python.encode(**UTF8),
    )
    for name, version in (("itoa", "1.0.13"), ("memchr", "2.7.4")):
        check(
            failures, case, f"{name} in Cargo.toml", f'{name} = "{version}"' in repo.read("Cargo.toml"), expected=True
        )
    # Cargo metadata --locked verifies the resulting lock also satisfies the new itoa lower bound.
    check(failures, case, "memchr in Cargo.lock", repo.locked().get("memchr"), "2.7.4")
    check(failures, case, "script mode", repo.git("ls-files", "-s", PIN_SCRIPT).split()[0], "100755")
    check(failures, case, "nonconflicting source edit", "echo source" in merged, expected=True)


def check_mixed_pins(repo: Repo, failures: list[str]) -> None:
    """Leave ambiguous and replaced pins in conflict alongside the automatic selections."""
    case = "mixed dependency pins"
    for branch, sha in (("pins-stable", "d"), ("pins-develop", "e")):
        repo.git("switch", "--quiet", branch)
        repo.edit(PIN_WORKFLOW, f"ambiguous@{'a' * 40} # v1.1.0", f"ambiguous@{sha * 40} # v1.2.0")
        ambiguous = (
            (f"fixture-uncomparable@{'a' * 40} # v1.1.0", f"fixture-uncomparable@{sha * 40} # v{sha}"),
            (
                f"original-action@{'a' * 40} # v1.1.0",
                f"{'replacement-action' if sha == 'd' else 'original-action'}@{sha * 40} # v1.2.0",
            ),
        )
        for before, after in ambiguous:
            repo.edit(PIN_WORKFLOW, before, after)
        script_path = repo.path / PIN_SCRIPT
        replacement = b"replaceable==1.2.0" if sha == "e" else b"replacement==1.2.0"
        script_path.write_bytes(script_path.read_bytes().replace(b"replaceable==1.1.0", replacement))
        change_pin_context(repo, sha)
        repo.commit("change ambiguous and replaced dependency pins")
    proc = repo.merge("pins-stable", "--into", "develop")
    check(failures, case, "manual merge status", proc.returncode, 3)
    check(
        failures,
        case,
        "the unmerged files",
        repo.git("diff", "--name-only", "--diff-filter=U").splitlines(),
        [PIN_REPLACEMENT_MATRIX, PIN_WORKFLOW, PIN_REPLACEMENT_JOB, PIN_SCRIPT, PIN_LOOKALIKE],
    )
    mixed = repo.read(PIN_WORKFLOW)
    check(
        failures, case, "selected pin survives the mixed merge", f"source@{'b' * 40} # v1.10.0" in mixed, expected=True
    )
    for sha in ("d", "e"):
        check(
            failures,
            case,
            f"ambiguous SHA {sha} remains visible",
            f"ambiguous@{sha * 40} # v1.2.0" in mixed,
            expected=True,
        )
    check(
        failures, case, "uncomparable versions remain conflicted", " # vd" in mixed and " # ve" in mixed, expected=True
    )
    check(
        failures, case, "package replacement remains conflicted", "example/replacement-action@" in mixed, expected=True
    )
    python = repo.read(PIN_SCRIPT)
    check(failures, case, "the adjacent Python pin was selected", "Selected left: 1.10.0" in proc.stderr, expected=True)
    for requirement in ("replaceable==1.2.0", "replacement==1.2.0", "left==1.10.0"):
        check(failures, case, requirement, requirement in python, expected=True)
    check(
        failures,
        case,
        "the replacement job is visible",
        "replacement:" in repo.read(PIN_REPLACEMENT_JOB),
        expected=True,
    )
    matrix = repo.read(PIN_REPLACEMENT_MATRIX)
    check(failures, case, "replacement matrix row", "target: replacement" in matrix, expected=True)
    for version in ("24.09", "24.10"):
        check(failures, case, f"matrix alternative {version}", f"ubuntu-{version}" in matrix, expected=True)
    check(failures, case, "the Cargo description stays conflicted", "Selected example:" in proc.stderr, expected=False)
    repo.git("merge", "--abort")


def change_pin_context(repo: Repo, sha: str) -> None:
    """Add conflicts whose version-like text lives in different semantic locations."""
    version = "1.2.0" if sha == "d" else "1.3.0"
    repo.edit(PIN_REPLACEMENT_JOB, f"source@{'a' * 40} # v1.1.0", f"source@{sha * 40} # v{version}")
    matrix_version = "24.09" if sha == "d" else "24.10"
    repo.edit(PIN_REPLACEMENT_MATRIX, "ubuntu-24.04", f"ubuntu-{matrix_version}")
    if sha == "d":
        repo.edit(PIN_REPLACEMENT_JOB, "  pins:", "  replacement:")
        repo.edit(PIN_REPLACEMENT_MATRIX, "target: original", "target: replacement")
    repo.edit(PIN_LOOKALIKE, 'example = "1.0.0"', f'example = "{version}"')


def merge_cargo_constraints(repo: Repo, failures: list[str]) -> None:
    """Exercise exact and minor-series choices against the actual Cargo lock resolver."""
    repo.git("init", "--quiet", "--initial-branch", "stable")
    manifest = (HERE / "fixtures" / "forward-merge-constraints.toml").read_text(**UTF8)
    repo.write("Cargo.toml", manifest)
    (repo.path / "src").mkdir()
    repo.write("src/lib.rs", "")
    repo.must("cargo", "generate-lockfile", "--quiet")
    repo.commit("initial Cargo constraints")
    for branch, release, minor, exact in (
        ("develop", "0.2.0", "1.4", "0.9.4"),
        ("stable", "0.1.0", "1.5", "0.9.5"),
    ):
        if branch == "develop":
            repo.git("switch", "--quiet", "--create", branch)
        else:
            repo.git("switch", "--quiet", branch)
        text = manifest.replace("0.1.0", release).replace("~1.3", f"~{minor}").replace("=0.9.3", f"={exact}")
        repo.write("Cargo.toml", text)
        repo.must("cargo", "update", "--workspace", "--quiet")
        repo.commit(f"update Cargo constraints on {branch}")
    repo.git("switch", "--quiet", "develop")
    case = "competing Cargo constraints"
    repo.merged(case, "stable", "--into", "develop")
    requirements = repo.read("Cargo.toml")
    for requirement in ('autocfg = "~1.4"', 'version_check = "=0.9.4"'):
        check(failures, case, requirement, requirement in requirements, expected=True)
    locked = repo.locked()
    check(failures, case, "retained minor series in Cargo.lock", locked["autocfg"].rsplit(".", 1)[0], "1.4")
    check(failures, case, "retained exact pin in Cargo.lock", locked["version_check"], "0.9.4")


def merge_conflict(repo: Repo, failures: list[str]) -> None:
    """Merge a fix that conflicts with develop in the code and in Cargo.toml, from a subdirectory."""
    case = "conflict"
    repo.git("switch", "--quiet", "stable")
    repo.edit(
        "Cargo.toml", 'version = "0.36.6-alpha.1"\nedition = "2021"', 'version = "0.36.6-alpha.2"\nedition = "2018"'
    )
    repo.edit("src/main.rs", "base", "stable")
    # A file whose name has a carriage return, which both lines add.
    repo.write(ODD, "stable\n")
    repo.must("cargo", "update", "--workspace", "--quiet")
    repo.commit("fix: correct something (#4)")
    repo.git("switch", "--quiet", "develop")
    repo.edit("Cargo.toml", 'edition = "2021"', 'edition = "2024"')
    # A line with the text of the version line, which the version of the merge must leave alone.
    repo.edit("Cargo.toml", "edition.workspace = true\n", f"edition.workspace = true\n{METADATA}")
    repo.edit("src/main.rs", "base", "develop")
    repo.write(ODD, "develop\n")
    repo.commit("feat: add more (#5)")
    repo.git("switch", "--quiet", "--create", "merge-3", "develop")

    check_unshown_conflicts(repo, failures, case)

    repo.git("config", "rerere.enabled", "true")
    proc = repo.merge("stable", "--into", "develop", cwd="src")
    check(failures, case, "the exit status", proc.returncode, 3)
    # Git's own messages also escape paths that would move the cursor.
    check_error(failures, case, f"CONFLICT (add/add): Merge conflict in notes\\r.txt\n  paths: {ODD!r}\n", proc)
    check(
        failures,
        case,
        "the files to resolve",
        re.findall(r"^  ([^ \n]+)$", proc.stderr, re.MULTILINE),
        ["Cargo.toml", repr(ODD), "src/main.rs"],
    )
    check_ways(failures, case, "the ways to go on", proc)
    check_odd_conflict(repo, failures, case)
    check_rerere(repo, failures, case)
    manifest = repo.read("Cargo.toml")
    markers = re.findall(r"^[<>]{7} (.*)$", manifest, re.MULTILINE)
    check(
        failures,
        case,
        "the markers in Cargo.toml",
        markers,
        [f"{MERGE_REFS.removeprefix('refs/')}HEAD", f"{MERGE_REFS.removeprefix('refs/')}stable"],
    )
    versions = re.findall(r'^version = "(.*)"$', manifest, re.MULTILINE)
    check(failures, case, "the versions in Cargo.toml", versions, ["0.37.0-alpha.44", "0.37.0-alpha.44"])

    repo.write("Cargo.toml", ours(manifest))
    repo.write("src/main.rs", MAIN.replace("base", "both"))
    repo.write(ODD, "both\n")
    repo.git("add", "Cargo.toml", "src/main.rs", ODD)
    check_refusals(repo, failures, case)
    # The line moves on while the conflicts are resolved, as after a fetch of a remote one.
    merged_head = repo.git("rev-parse", "stable").strip()
    later = repo.git("commit-tree", "stable^{tree}", "-p", "stable", "-m", "fix: correct more (#6)").strip()
    repo.git("update-ref", "refs/heads/stable", later)
    with failing_hook(repo, "commit-msg"):
        proc = repo.merge("stable", "--into", "develop", "--continue", cwd="src")
    check(failures, case, "the exit status of a failed commit", proc.returncode, 1)
    check_ways(failures, case, "the ways to go on after a failed commit", proc)
    check_late_commit_failure(repo, failures, case)
    check(failures, case, "the version", repo.version(), "0.37.0-alpha.45")
    kept = "kept" if METADATA in repo.read("Cargo.toml") else "changed"
    check(failures, case, "the metadata with the text of the old version", kept, "kept")
    check(failures, case, "the commit", repo.subject(), "build: merge stable into develop")
    check(failures, case, "the parents", repo.git("log", "-1", "--format=%P").split()[1:], [merged_head])
    repo.git("switch", "--quiet", "develop")
    repo.git("merge", "--quiet", "--ff-only", "merge-3")


def merge_unrelated(repo: Repo, failures: list[str]) -> None:
    """Go on with a merge of a commit that has no history in common with the target, so git finds no merge base."""
    case = "unrelated"
    repo.git("switch", "--quiet", "--create", "merge-unrelated", "develop")
    orphan = repo.git("commit-tree", "HEAD^{tree}", "-m", "an orphan").strip()
    repo.git("branch", "orphan", orphan)
    repo.write(".git/MERGE_HEAD", f"{orphan}\n")
    # The target that the merge would have started from, so that the script reaches the merge base.
    repo.git("update-ref", "ORIG_HEAD", "HEAD")
    proc = repo.merge("orphan", "--into", "develop", "--continue")
    check(failures, case, "the exit status", proc.returncode, 1)
    check_error(failures, case, f"`git merge-base --all {repo.git('rev-parse', 'HEAD').strip()} ", proc)
    check_ways(failures, case, "the ways to go on", proc)
    (repo.path / ".git" / "MERGE_HEAD").unlink()
    repo.git("switch", "--quiet", "develop")


def merge_blocked(repo: Repo, failures: list[str]) -> None:
    """Merge a file of stable over an untracked one, which the script refuses, leaving no merge to go on with."""
    case = "untracked file"
    repo.git("switch", "--quiet", "stable")
    repo.write("new.txt", "stable\n")
    repo.commit("fix: add a file (#7)")
    repo.git("switch", "--quiet", "--create", "merge-blocked", "develop")
    repo.write("new.txt", "local\n")
    proc = repo.merge("stable", "--into", "develop")
    check(failures, case, "the exit status", proc.returncode, 1)
    check_error(failures, case, "Untracked working tree file 'new.txt' would be overwritten by merge", proc)
    check_merging(repo, failures, case, expected=False)
    check(failures, case, "--continue", "offered" if "--continue" in proc.stderr else "not offered", "not offered")
    check(failures, case, "the changes", repo.git("status", "--porcelain"), "?? new.txt\n")
    check(failures, case, "the untracked file", repo.read("new.txt"), "local\n")
    (repo.path / "new.txt").unlink()
    repo.git("switch", "--quiet", "develop")


def merge_ignored(repo: Repo, failures: list[str]) -> None:
    """Merge files of stable over ignored ones, which the script refuses, leaving no merge to go on with.

    The files of stable are at the path of an ignored file, at that of an ignored directory, in a directory where an
    ignored file is, and at the path of an ignored file in other case, on a file system that ignores case, as git
    records in core.ignorecase, which is set for the case, so that it runs the same everywhere. An ignored file that is
    not in the way is not named.
    """
    case = "ignored file"
    repo.git("switch", "--quiet", "stable")
    (repo.path / "logs").mkdir()
    for path in ("notes.log", "cache", "logs/today.log", "shout.log"):
        repo.write(path, "stable\n")
    repo.commit("fix: add files that are ignored elsewhere (#7)")
    repo.git("switch", "--quiet", "--create", "merge-ignored", "develop")
    exclude = repo.git_path("info/exclude")
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("*.log\ncache\nlogs\n", **UTF8)
    ignorecase = repo.run("git", "config", "core.ignorecase").stdout.strip()
    repo.git("config", "core.ignorecase", "true")
    (repo.path / "cache").mkdir()
    local = ("notes.log", "other.log", "cache/kept", "logs", "SHOUT.log")
    for path in local:
        repo.write(path, "local\n")
    proc = repo.merge("stable", "--into", "develop")
    check(failures, case, "the exit status", proc.returncode, 1)
    expected = "the merge, so it is not started; move them away:\n  SHOUT.log\n  cache/kept\n  logs\n  notes.log\n"
    check_error(failures, case, expected, proc)
    check_merging(repo, failures, case, expected=False)
    check(failures, case, "--continue", "offered" if "--continue" in proc.stderr else "not offered", "not offered")
    check(failures, case, "the changes", repo.git("status", "--porcelain"), "")
    # A file that the merge replaced with a directory, or removed with its own directory, cannot be read.
    kept = {path: repo.read(path) if (repo.path / path).is_file() else None for path in local}
    check(failures, case, "the ignored files", kept, dict.fromkeys(local, "local\n"))
    repo.git("clean", "--quiet", "--force", "-d", "-X", "--", *local)
    exclude.unlink()
    if ignorecase:
        repo.git("config", "core.ignorecase", ignorecase)
    else:
        repo.git("config", "--unset", "core.ignorecase")
    repo.git("switch", "--quiet", "develop")


def merge_ignored_newline(repo: Repo, failures: list[str]) -> None:
    """Merge a file of stable whose name has a carriage return next to an ignored one with a newline in its place.

    The two are different files, so the script starts the merge, and keeps the ignored one.
    """
    case = "ignored file with a newline"
    incoming, ignored = "odd\r.log", "odd\n.log"
    repo.git("switch", "--quiet", "stable")
    repo.write(incoming, "stable\n")
    repo.commit("fix: add a file with a carriage return in its name (#7)")
    repo.git("switch", "--quiet", "--create", "merge-ignored-newline", "develop")
    exclude = repo.git_path("info/exclude")
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text("odd*.log\n", **UTF8)
    repo.write(ignored, "local\n")
    proc = repo.merge("stable", "--into", "develop")
    check(failures, case, "the exit status", proc.returncode, 0)
    check(failures, case, "the ignored files in the way", "named" if "in the way" in proc.stderr else "none", "none")
    check(
        failures, case, "the merged file", repo.read(incoming) if (repo.path / incoming).is_file() else None, "stable\n"
    )
    check(failures, case, "the ignored file", repo.read(ignored), "local\n")
    (repo.path / ignored).unlink()
    exclude.unlink()
    repo.git("switch", "--quiet", "develop")


def merge_unresolvable(repo: Repo, failures: list[str]) -> None:
    """Merge a requirement of stable that cargo cannot resolve with a pin of develop, and abort the merge."""
    case = "unresolvable"
    repo.git("switch", "--quiet", "stable")
    # Cargo resolves a requirement on fnv 1 to one version, and the pin of develop allows another one.
    repo.write("Cargo.toml", repo.read("Cargo.toml") + PIN)
    repo.must("cargo", "update", "--workspace", "--quiet")
    repo.commit("fix: require more (#8)")
    repo.git("switch", "--quiet", "--create", "merge-unresolvable", "develop")
    proc = repo.merge("stable", "--into", "develop")
    check(failures, case, "the exit status", proc.returncode, 1)
    check_error(failures, case, "cargo cannot resolve the dependencies", proc)
    check_ways(failures, case, "the ways to go on", proc)
    check(failures, case, "the abort", repo.run("git", "merge", "--abort").returncode, 0)
    check(failures, case, "the changes", repo.git("status", "--porcelain"), "")

    # The merge again, with the manifest fixed this time, which --continue finishes.
    repo.merge("stable", "--into", "develop")
    repo.write("Cargo.toml", repo.read("Cargo.toml").replace(PIN, ""))
    repo.git("add", "Cargo.toml")
    repo.merged(case, "stable", "--into", "develop", "--continue")
    check(failures, case, "the version", repo.version(), "0.37.0-alpha.45")
    repo.git("switch", "--quiet", "develop")


def prepare_fixture(repo: Repo) -> None:
    """Copy a pristine fixture if a cache path was supplied, or initialize a fresh repository."""
    start = monotonic()
    cache_path = os.environ.get("FORWARD_MERGE_FIXTURE")
    if not cache_path:
        init(repo)
        print(f"Initialized fixture in {monotonic() - start:.1f}s", flush=True)
        return
    cache = Path(cache_path).resolve()
    # The committed file:// URLs must resolve to the vendor repository at this exact path.
    if not cache.exists():
        cache.mkdir(parents=True)
        try:
            init(Repo(cache))
        except BaseException:
            shutil.rmtree(cache)
            raise
        print(f"Initialized cacheable fixture in {monotonic() - start:.1f}s", flush=True)
    else:
        print("Restored cached fixture", flush=True)
    shutil.copytree(cache, repo.path, dirs_exist_ok=True)


def main() -> int:
    """Run the test, and return the exit status."""
    failures: list[str] = []
    check_sources(failures)
    with tempfile.TemporaryDirectory() as constraints:
        try:
            merge_cargo_constraints(Repo(Path(constraints).resolve()), failures)
        except StopError as stop:
            failures.append(str(stop))
    with tempfile.TemporaryDirectory() as work:
        repo = Repo(Path(work).resolve())
        prepare_fixture(repo)
        start = monotonic()
        try:
            for case in (
                merge_update,
                merge_refused,
                merge_release,
                merge_ci,
                merge_pins,
                merge_backport,
                merge_inherit,
                merge_resolved,
                merge_removed,
                merge_conflict,
                merge_unrelated,
                merge_blocked,
                merge_ignored,
                merge_ignored_newline,
                merge_unresolvable,
                merge_staged,
                merge_hook,
            ):
                case(repo, failures)
        except StopError as stop:
            failures.append(str(stop))
        print(f"Ran fixture scenarios in {monotonic() - start:.1f}s", flush=True)
    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    print("✅ forward merges are as expected")
    return 0


if __name__ == "__main__":
    sys.exit(main())
