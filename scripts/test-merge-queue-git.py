#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.5", "types-pyyaml==6.0.12.20261217"]
# ///
"""Check how the merge queue updates branches with Git, and run the steps of its workflow with Bash."""

import os
import runpy
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar, override
from unittest import TestCase, main
from unittest.mock import Mock, patch

import yaml
from lib.git import isolated_env, run_git

tests = runpy.run_path(str(Path(__file__).resolve().with_name("test-merge-queue.py")))
ENABLED, GitHub, Kind, NOW, PAIRS, SCRIPTS = (
    tests[name] for name in ("ENABLED", "GitHub", "Kind", "NOW", "PAIRS", "SCRIPTS")
)
conversation, expect, pull_request, queue, thread, warning = (
    tests[name] for name in ("conversation", "expect", "pull_request", "queue", "thread", "warning")
)
WARNING_CALLS = ("START_WARNING", "ADD_WARNING", "SUBMIT_WARNING", "DELETE_WARNING", "RESOLVE", "UNRESOLVE", "REPLY")


@contextmanager
def quiet_errors() -> Iterator[None]:
    """Show what this process and those that it starts write to the standard error only after a failure."""
    with tempfile.TemporaryFile("w+", encoding="utf-8") as file:
        sys.stderr.flush()
        saved = os.dup(2)
        os.dup2(file.fileno(), 2)
        failed = True
        try:
            yield
            failed = False
        finally:
            sys.stderr.flush()
            os.dup2(saved, 2)
            os.close(saved)
            if failed:
                file.seek(0)
                sys.stderr.write(file.read())


class StepTest(TestCase):
    """Check when the workflow starts a timer and the next run."""

    def run_step(self, job: str, name: str, gh: str, **variables: str) -> tuple[int, str, list[str]]:
        """Run a step with a stand-in for gh, and return its exit status, its output and the calls of gh."""
        workflow = yaml.safe_load((SCRIPTS.parent / ".github/workflows/merge-queue.yml").read_text(encoding="utf-8"))
        script = next(step["run"] for step in workflow["jobs"][job]["steps"] if step.get("name") == name)
        with tempfile.TemporaryDirectory() as temp:
            calls, result = Path(temp) / "calls", Path(temp) / "output"
            result.touch()
            for program, text in (("gh", f'echo "$@" >> "{calls}"\n{gh}'), ("sleep", "")):
                path = Path(temp) / program
                path.write_text(f"#!/bin/sh\n{text}\n", encoding="utf-8")
                path.chmod(0o755)
            fixed = {"PATH": f"{temp}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(result), "CALLS": str(calls)}
            environment = os.environ | fixed | {"GITHUB_REPOSITORY": "o/r", "GITHUB_REF_NAME": "other"} | variables
            command = ["bash", "-e", "-c", script]
            proc = subprocess.run(command, check=False, env=environment, stdout=subprocess.DEVNULL)
            made = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
            return proc.returncode, result.read_text(encoding="utf-8"), made

    def test_timer(self) -> None:
        """No timer starts only when the queues are surely empty or another one waits surely."""
        for waiting, gh, expected in (
            ("false", "echo 0", "timer=none\n"),
            ("true", "echo 1", "timer=waits\n"),
            ("true", "echo 0", ""),
            ("true", "exit 1", ""),
            ("", "echo 0", ""),
        ):
            with self.subTest(waiting=waiting, gh=gh):
                code, result, _ = self.run_step("advance", "Check whether no timer is needed", gh, WAITING=waiting)
                expect((code, result), (0, expected))

    def test_next_run(self) -> None:
        """The next run starts on the default branch, also after failed requests, but never without a wait timer."""
        first = """[ "$(wc -l < "$CALLS")" -gt 1 ] || { echo '{"status":"502"}'; exit 1; }"""
        for gh, code, runs in (
            ("echo 15", 0, 1),
            (f"{first}; echo 15", 0, 1),
            ("echo 0", 1, 0),
            (f"{first}; echo 0", 1, 0),
            ("exit 1", 1, 0),
            ('[ "$1" = api ] && echo 15 || [ "$(wc -l < "$CALLS")" -gt 3 ]', 0, 3),
        ):
            with self.subTest(gh=gh):
                found, _, calls = self.run_step("timer", "Start the next run", gh, DEFAULT_BRANCH="trunk")
                expect((found, sum(call.startswith("workflow run") for call in calls)), (code, runs))
                expect(sum("--ref trunk " in call for call in calls), runs)


class UpdateTest(TestCase):
    """Check the update of a branch, in a new repository."""

    template: ClassVar[Path]
    head: ClassVar[str]
    source: ClassVar[str]
    target: ClassVar[str]

    @override
    @classmethod
    def setUpClass(cls) -> None:
        """Make a remote whose target branch has moved to the next version, and a shallow clone of it."""
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.template = Path(temp.name)
        made = cls()
        made.remote = cls.template / "remote"
        made.remote.mkdir()
        run_git(made.remote, "init", "--quiet", "--initial-branch=stable")
        made.bump("0.1.0-alpha.3")
        run_git(made.remote, "switch", "--quiet", "--create", "fix/1")
        cls.head = made.commit("src/change.rs")
        run_git(made.remote, "switch", "--quiet", "--create", "source", "stable")
        cls.source = made.commit("source")
        run_git(made.remote, "switch", "--quiet", "stable")
        cls.target = made.bump("0.1.0-alpha.4")
        run_git(made.remote, "clone", "--quiet", "--depth=1", made.remote.as_uri(), str(cls.template / "clone"))

    @override
    def setUp(self) -> None:
        """Copy both repositories, which takes less time than to make them, and go to the clone."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        shutil.copytree(self.template, temp.name, symlinks=True, dirs_exist_ok=True)
        self.remote, self.clone = Path(temp.name) / "remote", Path(temp.name) / "clone"
        run_git(self.clone, "remote", "set-url", "origin", self.remote.as_uri())
        environment = patch.dict(
            os.environ, isolated_env() | {"GIT_AUTHOR_NAME": "queue", "GIT_COMMITTER_NAME": "queue"}, clear=True
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.clone)

    def commit(self, name: str, text: str = "") -> str:
        """Commit a file in the remote and return the commit."""
        path = self.remote / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text or f"{name}\n", encoding="utf-8")
        run_git(self.remote, "add", "--all")
        run_git(self.remote, "commit", "--quiet", "--message", name)
        return run_git(self.remote, "rev-parse", "HEAD").strip()

    def bump(self, version: str, dependencies: str = "") -> str:
        """Commit a version of the workspace in the remote and return the commit."""
        manifest = f'[workspace.package]\nedition = "2024"\nversion = "{version}"\n\n[dependencies]\n{dependencies}'
        lock = "".join(
            f'[[package]]\nname = "{name}"\nversion = "{number}"\n\n'
            for name, number in (("fswap", "0.1.0"), ("hl", version))
        )
        (self.remote / "Cargo.lock").write_text(lock, encoding="utf-8")
        return self.commit("Cargo.toml", manifest)

    def version(self, revision: str) -> list[str]:
        """Return the lines with a version of the manifest and the lock file at a revision of the remote."""
        files = (run_git(self.remote, "show", f"{revision}:{name}") for name in ("Cargo.toml", "Cargo.lock"))
        return [line.split('"')[1] for text in files for line in text.splitlines() if line.startswith("version")]

    @staticmethod
    def push(pr: Any, *, unchanged: bool = True) -> None:  # noqa: ANN401 - the class is from the script
        """Update the branch of a pull request, which GitHub shows as unchanged or not."""
        github = GitHub("o/r", PAIRS)
        with patch.object(github, "unchanged", return_value=unchanged):
            github.update(pr)

    def update(self, branch: str, head: str, **changes: Any) -> list[str]:  # noqa: ANN401 - as pull_request
        """Update a pull request until it is up to date, and return the reasons for which it leaves."""
        github = GitHub("o/r", PAIRS)
        pr = pull_request(branch=branch, head=head, **changes)
        with (
            patch.object(github, "leave") as leave,
            patch.object(github, "unchanged", return_value=True),
            patch("builtins.print"),
        ):
            step = queue["branch_step"](pr, github)
            if step:
                github.take(pr, step)
            if step and step.kind is Kind.UPDATE:
                # The update leaves nothing to do, so that the pull request goes on to its checks.
                updated = replace(pr, head=run_git(self.remote, "rev-parse", branch).strip())
                expect(queue["branch_step"](updated, github), None)
        return [call.args[1].reason for call in leave.call_args_list]

    def test_newer_rust(self) -> None:
        """A pull request changes the minimum Rust version when it declares another one than its target."""
        declared = "[package]\nrust-version = "
        run_git(self.remote, "switch", "--quiet", "--create", "rust", "stable")
        heads = [self.commit("Cargo.toml", f'{declared}"1.{minor}"\n') for minor in (88, 95)]
        run_git(self.remote, "branch", "--force", "stable", heads[0])
        github = GitHub("o/r", PAIRS)
        expect([github.changes_rust(pull_request(head=head)) for head in heads], [False, True])

    def test_version_of_a_change(self) -> None:
        """A change of the program gets the next version of its target, unless it brings an allowed one."""
        for name, target, version, expected in (
            ("src/app.rs", "stable", "", "0.1.0-alpha.5"),
            ("src/app.rs", "stable", "0.1.0-alpha.5", "0.1.0-alpha.5"),
            ("src/app.rs", "stable", "0.1.0-alpha.7", "0.1.0-alpha.5"),
            ("src/app.rs", "stable", "0.1.0-alpha.3", "0.1.0-alpha.5"),
            ("src/app.rs", "develop", "0.2.0-alpha.1", "0.2.0-alpha.1"),
            ("src/app.rs", "develop", "1.0.0-alpha.1", "1.0.0-alpha.1"),
            ("src/testing/assets/index/golden.txt", "stable", "", "0.1.0-alpha.5"),
            ("src/app/tests.rs", "stable", "", "0.1.0-alpha.4"),
            ("docs/x.md", "stable", "", "0.1.0-alpha.4"),
            ("src/app.rs", "master", "", "0.1.0-alpha.4"),
        ):
            with self.subTest(name=name, target=target, version=version):
                for branch in ("master", "develop"):
                    run_git(self.remote, "branch", "--force", branch, self.target)
                run_git(self.remote, "switch", "--quiet", "--force-create", "topic", self.target)
                head = self.commit(name, f"{name} {target} {version}\n")
                if version:
                    head = self.bump(version)
                run_git(self.remote, "switch", "--quiet", "stable")
                expect(self.update("topic", head, target=target), [])
                expect(self.version("topic"), [expected, "0.1.0", expected])

    def test_version_that_is_not_allowed(self) -> None:
        """The pull request leaves, and the comment names the versions that it can have, but not its own."""
        run_git(self.remote, "branch", "--force", "develop", self.target)
        message = "its version is no next step from that of its target branch, which can be"
        for target, allowed in (
            ("stable", "0.1.0-alpha.5"),
            ("develop", "0.1.0-alpha.5 or 0.2.0-alpha.1 or 1.0.0-alpha.1"),
        ):
            with self.subTest(target=target):
                run_git(self.remote, "switch", "--quiet", "--force-create", "topic", self.target)
                head = self.bump("99.0.0")
                run_git(self.remote, "switch", "--quiet", "stable")
                expect(self.update("topic", head, target=target), [f"{message} {allowed}"])

    def test_reason_for_another_version(self) -> None:
        """The reason fits a pull request without a new version as well as one with a wrong number."""
        for version in ("", "0.1.0-alpha.7"):
            with self.subTest(version=version):
                run_git(self.remote, "switch", "--quiet", "--force-create", "topic", self.target)
                head = self.bump(version) if version else self.commit("src/app.rs")
                run_git(self.remote, "switch", "--quiet", "stable")
                reason = GitHub("o/r", PAIRS).outdated(pull_request(branch="topic", head=head))
                expect(reason, "it needs the next version of its target branch")

    def test_first_version_after_a_release(self) -> None:
        """After a release, a change gets the first pre-release of the next patch."""
        released = self.bump("0.1.0")
        run_git(self.remote, "switch", "--quiet", "--create", "topic")
        head = self.commit("build.rs")
        run_git(self.remote, "switch", "--quiet", "stable")
        expect(self.update("topic", head), [])
        expect(self.version("topic")[0], "0.1.1-alpha.1")
        # The merge keeps the change of the version out of the message of a squash merge.
        expect(run_git(self.remote, "log", "-1", "--format=%P", "topic").split(), [head, released])

    def test_equal_bumps(self) -> None:
        """A change whose bump the target has reached in the meantime gets another version."""
        run_git(self.remote, "switch", "--quiet", "fix/1")
        self.commit("src/app.rs")
        head = self.bump("0.1.0-alpha.4")
        run_git(self.remote, "switch", "--quiet", "stable")
        expect(self.update("fix/1", head), [])
        expect(self.version("fix/1")[0], "0.1.0-alpha.5")

    def test_coming_back_after_a_bump(self) -> None:
        """The version that the queue has set does not conflict when the target has moved on by more than one."""
        run_git(self.remote, "switch", "--quiet", "--create", "topic")
        head = self.commit("src/app.rs")
        run_git(self.remote, "switch", "--quiet", "stable")
        expect(self.update("topic", head), [])
        expect(self.version("topic")[0], "0.1.0-alpha.5")
        self.bump("0.1.0-alpha.6")
        expect(self.update("topic", run_git(self.remote, "rev-parse", "topic").strip()), [])
        expect(self.version("topic"), ["0.1.0-alpha.7", "0.1.0", "0.1.0-alpha.7"])

    def test_version_without_an_order(self) -> None:
        """A version that the queue cannot order takes only its pull request out, also when it is up to date."""
        run_git(self.remote, "switch", "--quiet", "--create", "topic")
        head = self.bump("0.1.0-rc.1")
        run_git(self.remote, "switch", "--quiet", "stable")
        expect(
            self.update("topic", head), ["the queue cannot tell the order of its version or that of its target branch"]
        )

    def test_manifest_that_no_parser_accepts(self) -> None:
        """A manifest that breaks the parser takes only its pull request out as well."""
        for line in ("a = " + "1" * 5000, "a = " + "[" * 100000):
            with self.subTest(line=line[:10]):
                run_git(self.remote, "switch", "--quiet", "--force-create", "topic", "stable")
                head = self.bump("0.1.0-alpha.5", line)
                run_git(self.remote, "switch", "--quiet", "stable")
                [reason] = self.update("topic", head)
                expect("Cargo.toml is not valid" in reason, expected=True)
        run_git(self.remote, "switch", "--quiet", "--force-create", "topic", "stable")
        head = self.bump("1" * 5000 + ".0.0")
        run_git(self.remote, "switch", "--quiet", "stable")
        [reason] = self.update("topic", head)
        expect("cannot tell the order" in reason, expected=True)

    def test_route(self) -> None:
        """The route of the forward merges comes from the pairs and the versions of the lines."""
        for branch, version in (("release/0.0", "0.0.3"), ("release/0.2", "0.2.0"), ("develop", "0.3.0-alpha.1")):
            run_git(self.remote, "switch", "--quiet", "--create", branch, "stable")
            self.bump(version)
        for branch, expected in (
            ("master", ["stable", "develop"]),
            ("stable", ["develop"]),
            ("develop", []),
            ("release/0.0", ["stable", "develop"]),
            ("release/0.2", ["develop"]),
            ("release/9.9", []),
            ("feature/x", []),
        ):
            with self.subTest(branch), patch("builtins.print"):
                expect(GitHub("o/r", PAIRS).route(branch), expected)
        # Without a version of stable, nothing tells where the forward merges of an older release go.
        run_git(self.remote, "switch", "--quiet", "stable")
        for manifest in ("[package]\n", 'workspace = "x"\n', "["):
            self.commit("Cargo.toml", manifest)
            with self.subTest(manifest), patch("builtins.print"):
                expect(GitHub("o/r", PAIRS).route("release/0.0"), [])

    def test_merges_of_the_workflow(self) -> None:
        """The queue leaves the merges of the forward-merge workflow alone, and only sees whether they are behind."""
        run_git(self.remote, "switch", "--quiet", "--create", "topic")
        head = self.commit("src/app.rs")
        run_git(self.remote, "switch", "--quiet", "stable")
        pr = pull_request(branch="topic", head=head, forward=True, remade=True)
        expect(GitHub("o/r", PAIRS).outdated(pr), None)
        self.commit("other")
        expect(GitHub("o/r", PAIRS).outdated(pr) is not None, expected=True)

    def test_manifest_that_does_not_merge(self) -> None:
        """A clean merge that gives an invalid manifest takes only its pull request out."""
        lines = 'a = "1"\n\n\n\n\n\nm = "1"\n'
        self.bump("0.1.0-alpha.4", lines)
        run_git(self.remote, "switch", "--quiet", "--create", "topic")
        head = self.bump("0.1.0-alpha.4", f'{lines}z = "1"\n')
        run_git(self.remote, "switch", "--quiet", "stable")
        self.bump("0.1.0-alpha.4", f'z = "1"\n{lines}')
        reasons = self.update("topic", head)
        expect(["not valid" in reason for reason in reasons], [True])
        expect(run_git(self.remote, "rev-parse", "topic").strip(), head)

    def test_update(self) -> None:
        """An update merges the target into the branch and leaves the work tree alone."""
        self.push(pull_request(1, head=self.head))
        expect(run_git(self.remote, "log", "-1", "--format=%P", "fix/1").split(), [self.head, self.target])
        expect(run_git(self.remote, "log", "-1", "--format=%an, %cn", "fix/1").strip(), "test, queue")
        files = run_git(self.remote, "ls-tree", "--name-only", "fix/1").split()
        expect(files, ["Cargo.lock", "Cargo.toml", "src"])
        expect((self.clone / "src/change.rs").exists(), expected=False)

    def test_pull_request_that_changed(self) -> None:
        """The branch of a pull request that has just left the queue, or has another target, is not updated."""
        self.push(pull_request(1, head=self.head), unchanged=False)
        expect(run_git(self.remote, "rev-parse", "fix/1").strip(), self.head)

    def fork(self, *names: str, **changes: Any) -> Any:  # noqa: ANN401 - the class is from the script
        """Return a pull request of a fork that changes some files."""
        run_git(self.remote, "switch", "--quiet", "fix/1")
        for name in names:
            self.commit(name)
        head = run_git(self.remote, "rev-parse", "HEAD").strip()
        return pull_request(head=head, fork=True, enabled=None, **changes)

    @staticmethod
    def ask_about(pr: Any, page: dict[str, Any], *, refused: tuple[str, ...] = ()) -> list[str]:  # noqa: ANN401 - the class is from the script
        """Return what the queue changes to bring the conversations about a pull request up to date."""
        github = GitHub("o/r", PAIRS)
        calls: list[str] = []

        def mutate(query: str, *, env: dict[str, str] | None = None, **variables: str) -> dict[str, Any]:
            name = next(name for name in WARNING_CALLS if queue[name] == query)
            # GitHub refuses these to the app of the queue, and a review has to come from it.
            expect((env or {}).get("GH_TOKEN"), "lander" if "RESOLVE" in name else None)
            about = "commit" if pr.head[:8] in variables.get("body", "") and name == "ADD_WARNING" else name
            shown = variables.get("path") or variables.get("id") or variables["head"]
            calls.append(f"{about} {shown}")
            added = None if variables.get("path") in refused else {"id": "T"}
            return {
                "addPullRequestReview": {"pullRequestReview": {"id": "new"}},
                "addPullRequestReviewThread": {"thread": added},
            }

        def lookup(path: str) -> dict[str, str] | None:
            login = path.split("/")[-2]
            return {"permission": "write" if login == "owner" else "read"} if login != "app" else None

        with (
            patch.object(github, "query", return_value=[{"pullRequest": page}]),
            patch.object(github, "pages", return_value=[]),
            patch.object(github, "mutate", side_effect=mutate),
            patch.object(github, "write", side_effect=lambda path, *_: calls.append(path)),
            patch.dict(GitHub.take.__globals__, {"lookup": lookup}),
            patch.dict(os.environ, {"AUTOMERGE_TOKEN": "lander"}),
            patch("builtins.print"),
        ):
            github.ask_about(pr)
            found = github.details(pr, NOW)
            calls.append(f"asked={found.asked} open={found.open_threads or (found.asked and not found.confirmed)}")
        return calls

    def test_reminder_outside_the_queue(self) -> None:
        """Nothing goes on by itself without auto-merge, so the comment that says so does not stay."""
        pr = self.fork("src/a.rs")
        comment = {"id": 5, "body": queue["WAITING_MARK"], "user": {"login": "missionis[bot]"}}
        page = conversation(threads=(thread("T1", warning(pr.head), by="owner"),))
        for enabled, expected in ((None, ["issues/comments/5"]), (ENABLED, [])):
            github, calls = GitHub("o/r", PAIRS), Mock()
            with (
                self.subTest(enabled=enabled),
                patch.object(github, "query", return_value=[{"pullRequest": page}]),
                patch.object(github, "pages", return_value=[[comment]]),
                patch.object(github, "settled", return_value=True),
                patch.object(github, "write", calls),
            ):
                github.ask_about(replace(pr, enabled=enabled))
                expect([call.args[0] for call in calls.call_args_list], expected)

    def test_conversations_about_a_fork(self) -> None:
        """Each commit gets a conversation, and each sensitive file another one. They replace those of an old commit."""
        label = "issues/1/labels"
        pr = self.fork("src/a.rs")
        start = f"START_WARNING {pr.head}"
        expect(
            self.ask_about(pr, conversation()),
            [start, "commit src/a.rs", "SUBMIT_WARNING new", "asked=False open=False"],
        )
        pr = self.fork("build.rs", "scripts/a.py")
        start = f"START_WARNING {pr.head}"
        added = ["commit build.rs", "ADD_WARNING scripts/a.py", "ADD_WARNING build.rs", "SUBMIT_WARNING new"]
        expect(self.ask_about(pr, conversation()), [label, start, *added, "asked=False open=False"])
        labeled = replace(pr, labels=frozenset({queue["SENSITIVE_LABEL"]}))
        # What an interrupted run has left goes first, and nobody but the app can have started one.
        pending = conversation({"id": "R1"}, threads=(thread("T1", warning(pr.head, state="PENDING")),))
        expect(self.ask_about(labeled, pending)[:2], ["DELETE_WARNING R1", start])
        other = warning(pr.head, author={"__typename": "User", "login": "missionis"})
        by_other = conversation(threads=(thread("T1", other, by="owner"),))
        expect(self.ask_about(labeled, by_other), [start, *added, "asked=False open=False"])
        older = warning("older")
        old = conversation(threads=(thread("T1", older), thread("T2", older, by="owner")))
        expect(self.ask_about(labeled, old), [start, *added, "RESOLVE T1", "asked=False open=True"])
        # Nothing sensitive is left.
        clean = pull_request(head=self.head, fork=True, labels=labeled.labels)
        done = conversation(threads=(thread("T1", warning(self.head), by="owner"),))
        expect(self.ask_about(clean, done), [f"{label}/external%3A%20sensitive%20changes", "asked=True open=False"])

    def test_changes_that_the_queue_does_not_take(self) -> None:
        """The rule about workflows looks at all commits of a fork together, and counts a removed file too."""

        def acceptable(pr: Any) -> bool:  # noqa: ANN401 - the class is from the script
            github = GitHub("o/r", PAIRS)
            page = {"pullRequest": conversation()}
            with patch.object(github, "query", return_value=[page]), patch.object(github, "pages", return_value=[]):
                return bool(github.details(pr, NOW).acceptable)

        expect(acceptable(self.fork("src/a.rs")), expected=True)
        expect(acceptable(self.fork(".github/workflows/a.yml", "src/b.rs")), expected=False)
        run_git(self.remote, "switch", "--quiet", "stable")
        self.commit(".github/b.yml")
        run_git(self.remote, "switch", "--quiet", "--create", "removal")
        run_git(self.remote, "rm", "--quiet", ".github/b.yml")
        run_git(self.remote, "commit", "--quiet", "--message", "remove")
        head = run_git(self.remote, "rev-parse", "HEAD").strip()
        run_git(self.remote, "update-ref", "refs/heads/fix/1", head)
        expect(acceptable(pull_request(head=head, fork=True)), expected=False)

    def test_version_of_a_fork(self) -> None:
        """The next version alone is not sensitive, but any other change of the same files is."""

        def flagged(version: str, dependencies: str = "", lock: tuple[str, str] = ("", "")) -> list[str]:
            run_git(self.remote, "switch", "--quiet", "--force-create", "fix/1", self.head)
            head = self.bump(version, dependencies)
            if lock[0]:
                text = (self.remote / "Cargo.lock").read_text(encoding="utf-8")
                head = self.commit("Cargo.lock", text.replace(*lock))
            calls = self.ask_about(pull_request(head=head, fork=True, enabled=None), conversation())
            return [call.removeprefix("ADD_WARNING ") for call in calls if call.startswith("ADD_WARNING")]

        expect(flagged("0.1.0-alpha.4"), [])
        expect(flagged("0.1.0-alpha.4", 'serde = "1"\n'), ["Cargo.toml"])
        expect(flagged("0.1.0-alpha.3", 'serde = "1"\n'), ["Cargo.toml"])
        expect(flagged("0.1.0-alpha.4", lock=('"fswap"', '"other"')), ["Cargo.lock"])
        # The version of another package.
        expect(flagged("0.1.0-alpha.4", lock=('"0.1.0"', '"0.2.0"')), ["Cargo.lock"])
        # The lock file has another version than the manifest.
        expect(flagged("0.1.0-alpha.4", lock=("alpha.4", "alpha.9")), ["Cargo.lock"])
        # A jump, a release, the version before, and what is no version or uses the digits of other scripts.
        jumps = ("99.0.0", "0.1.0-alpha.5", "0.1.0-alpha.999999999", "0.1.0", "0.1.0-alpha.2", "00.1.0-alpha.04")
        for version in (*jumps, "0.1.0-x", "0.1", "", "0.1.\u0661", "1" * 5000 + ".0.0"):
            with self.subTest(version=version):
                expect(flagged(version), ["Cargo.lock", "Cargo.toml"])

    def test_manifests_that_cannot_be_read(self) -> None:
        """No content of a fork keeps the warnings about its other files away, or breaks the run."""
        labels = frozenset({queue["SENSITIVE_LABEL"]})

        def flagged(head: str) -> list[str]:
            pr = pull_request(head=head, fork=True, enabled=None, labels=labels)
            return [call for call in self.ask_about(pr, conversation()) if call.startswith("ADD_WARNING")]

        def removed() -> None:
            run_git(self.remote, "switch", "--quiet", "--force-create", "fix/1", self.head)
            self.commit("build.rs")
            run_git(self.remote, "rm", "--quiet", "Cargo.toml")

        for text in ("a = " + "1" * 5000, "a = " + "[" * 100000, "[", "\0"):
            with self.subTest(text=text[:10]):
                removed()
                expect(flagged(self.commit("Cargo.toml", text)), ["ADD_WARNING build.rs", "ADD_WARNING Cargo.toml"])
        removed()
        expect(
            flagged(self.commit("Cargo.toml/x")),
            ["ADD_WARNING build.rs", "ADD_WARNING Cargo.toml", "ADD_WARNING Cargo.toml/x"],
        )
        removed()
        (self.remote / "Cargo.toml").symlink_to("src")
        expect(flagged(self.commit("src/b.rs")), ["ADD_WARNING build.rs", "ADD_WARNING Cargo.toml"])
        removed()
        run_git(self.remote, "update-index", "--add", "--cacheinfo", f"160000,{self.head},Cargo.toml")
        run_git(self.remote, "commit", "--quiet", "--message", "module")
        head = run_git(self.remote, "rev-parse", "HEAD").strip()
        expect(flagged(head), ["ADD_WARNING build.rs", "ADD_WARNING Cargo.toml"])
        run_git(self.remote, "reset", "--quiet", "--hard")

    def test_change_of_the_target(self) -> None:
        """The changes depend on the target, so the conversations are replaced, also for the same head."""
        pr = self.fork("src/a.rs")
        page = conversation(threads=(thread("T1", warning(pr.head, "master")),))
        started = [f"START_WARNING {pr.head}", "commit src/a.rs", "SUBMIT_WARNING new"]
        expect(self.ask_about(pr, page), [*started, "RESOLVE T1", "asked=False open=True"])

    def test_names_that_github_refuses(self) -> None:
        """The name of one file cannot keep the conversations about the others away, and none is lost."""
        pr = self.fork("build.rs", "scripts/a.py", labels=frozenset({queue["SENSITIVE_LABEL"]}))
        calls = self.ask_about(pr, conversation(), refused=("scripts/a.py",))
        added = ["commit build.rs", "ADD_WARNING scripts/a.py", "ADD_WARNING build.rs", "ADD_WARNING build.rs"]
        expect(calls[1:-1], [*added, "SUBMIT_WARNING new"])
        # Without any, nothing is submitted, so the queue does not take the pull request.
        calls = self.ask_about(pr, conversation(), refused=("scripts/a.py", "build.rs"))
        expect(("SUBMIT_WARNING new" in calls, calls[-1]), (False, "asked=False open=False"))

    def test_branch_without_a_common_history(self) -> None:
        """An outsider can push such a branch, which is no reason for a failed run."""
        run_git(self.remote, "switch", "--quiet", "--orphan", "other")
        pr = pull_request(head=self.commit("build.rs"), fork=True, enabled=None)
        run_git(self.remote, "update-ref", "refs/heads/fix/1", pr.head)
        expect(self.ask_about(pr, conversation()), ["asked=False open=False"])

    def test_who_resolves_a_conversation(self) -> None:
        """A conversation is settled only when somebody with write access has resolved it."""
        pr = self.fork("src/a.rs")
        for by, expected in (
            (None, ["asked=True open=True"]),
            ("owner", ["asked=True open=False"]),
            ("author", ["REPLY T1", "UNRESOLVE T1", "asked=True open=True"]),
            # Such as the queue itself, when the author has pushed an earlier commit again.
            ("app", ["REPLY T1", "UNRESOLVE T1", "asked=True open=True"]),
        ):
            with self.subTest(by=by):
                page = conversation(threads=(thread("T1", warning(pr.head), by=by),))
                expect(self.ask_about(pr, page), expected)
        # The author can resolve it again and again, but gets only one reply, which nobody else can write for the queue.
        for kind, expected in (("Bot", []), ("User", ["REPLY T1"])):
            reply = {"body": queue["REOPENED"], "author": {"__typename": kind, "login": "missionis"}}
            page = conversation(threads=(thread("T1", warning(pr.head), by="author", replies=(reply,)),))
            expect(self.ask_about(pr, page), [*expected, "UNRESOLVE T1", "asked=True open=True"])
        # Any other conversation is settled when it is resolved, whoever did it.
        others = (thread("T1", warning(pr.head), by="owner"), thread("T2", None, by="author"))
        page = conversation(threads=others)
        expect(self.ask_about(pr, page), ["asked=True open=False"])

    def test_names_of_authors(self) -> None:
        """No name of an author breaks an update, and one that git does not accept is left out."""
        for number, (name, expected) in enumerate((("A\u2028B\u0085C\fD", None), ("Ä. Ö", None), (".", "queue"))):
            with self.subTest(name=name):
                branch = f"names/{number}"
                run_git(self.remote, "switch", "--quiet", "--create", branch, self.head)
                environment = isolated_env() | {"GIT_AUTHOR_NAME": name}
                tree = run_git(self.remote, "rev-parse", "HEAD^{tree}").strip()
                raw = f"tree {tree}\nparent {self.head}\nauthor {name} <a@example.invalid> 1 +0000\n"
                raw += "committer test <t@example.invalid> 1 +0000\n\nx\n"
                head = queue["checked_git"](
                    "-C", str(self.remote), "hash-object", "-t", "commit", "-w", "--stdin", text=raw
                )
                run_git(self.remote, "reset", "--quiet", "--hard", head.strip(), test_env=environment)
                run_git(self.remote, "switch", "--quiet", "stable")
                expect(self.update(branch, head.strip()), [])
                expect(run_git(self.remote, "log", "-1", "--format=%an", branch).rstrip("\n"), expected or name)

    def test_forward_merge(self) -> None:
        """A resolved forward merge is made again as a merge of the two lines, with its resolution."""
        run_git(self.remote, "switch", "--quiet", "--create", "resolution", self.head)
        run_git(self.remote, "merge", "--quiet", "--no-ff", "--no-commit", self.source)
        (self.remote / "source").write_text("resolved\n", encoding="utf-8")
        run_git(self.remote, "commit", "--quiet", "--all", "--message", "Resolve")
        head = run_git(self.remote, "rev-parse", "HEAD").strip()
        # The target has the first parent of the resolution, and has moved on.
        run_git(self.remote, "switch", "--quiet", "stable")
        run_git(self.remote, "merge", "--quiet", "--no-edit", self.head)
        target = run_git(self.remote, "rev-parse", "HEAD").strip()
        pr = pull_request(branch="resolution", head=head, forward=True)
        self.push(pr)
        expect(run_git(self.remote, "log", "-1", "--format=%P %s", "resolution"), f"{target} {self.source} Resolve\n")
        expect(run_git(self.remote, "show", "resolution:source"), "resolved\n")
        expect(self.version("resolution")[0], "0.1.0-alpha.4")

    def test_forward_merge_without_a_merge(self) -> None:
        """A forward merge whose last commit is not a merge of the two lines goes back to its author."""
        expect(len(self.update("fix/1", self.head, forward=True)), 1)
        expect(run_git(self.remote, "rev-parse", "fix/1").strip(), self.head)

    def test_conflict(self) -> None:
        """A target that has just moved into a conflict takes the pull request out."""
        self.commit("src/change.rs", "another\n")
        expect(self.update("fix/1", self.head), ["it has conflicts with its target branch"])
        expect(run_git(self.remote, "rev-parse", "fix/1").strip(), self.head)

    def test_conflict_without_files(self) -> None:
        """A conflict for which git lists no files, such as that of a split directory, is not a clean merge."""
        run_git(self.remote, "switch", "--quiet", "--create", "split", "stable")
        for name in ("old/a", "old/b"):
            self.commit(name)
        run_git(self.remote, "branch", "adds")
        for name in ("a", "b"):
            (self.remote / f"new-{name}").mkdir()
            run_git(self.remote, "mv", f"old/{name}", f"new-{name}/{name}")
        run_git(self.remote, "commit", "--quiet", "--message", "split")
        run_git(self.remote, "switch", "--quiet", "adds")
        head = self.commit("old/c")
        run_git(self.remote, "switch", "--quiet", "stable")
        expect(len(self.update("adds", head, target="split")), 1)
        expect(run_git(self.remote, "rev-parse", "adds").strip(), head)

    def test_branch_that_moved(self) -> None:
        """An update never replaces a commit that the queue has not seen, and leaves it to the next run."""
        run_git(self.remote, "switch", "--quiet", "fix/1")
        moved = self.commit("more")
        run_git(self.remote, "switch", "--quiet", "stable")
        # Git reports the push that it rejects.
        with patch("builtins.print"), quiet_errors():
            self.push(pull_request(1, head=self.head))
            expect(run_git(self.remote, "rev-parse", "fix/1").strip(), moved)


if __name__ == "__main__":
    main()
