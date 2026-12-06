#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3", "types-pyyaml==6.0.12.20250915"]
# ///
"""Run the forward-merge fixtures and check the workflow policy against local Git repositories."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml
from lib.git import isolated_env

ROOT = Path(__file__).resolve().parent.parent
BRANCH = "merge/stable-into-develop"
REF = f"refs/heads/{BRANCH}"
CONFLICT_BRANCH = "merge/conflict-stable-into-develop"
CONFLICT_REF = f"refs/heads/{CONFLICT_BRANCH}"
BOT_EMAIL = "bot@example.org"
PERSON_EMAIL = "person@example.org"


def require(condition: bool, message: str) -> None:  # noqa: FBT001 - the condition is the assertion under test
    """Fail with the violated fixture expectation."""
    if not condition:
        raise AssertionError(message)


def run(
    *args: str, cwd: Path, env: dict[str, str] | None = None, stdin: str | None = None, success: bool = True
) -> str:
    """Run one fixture command and include its output if the result differs from the expectation."""
    result = subprocess.run(args, cwd=cwd, env=env, input=stdin, capture_output=True, text=True, check=False)
    if (result.returncode == 0) != success:
        message = f"{args}: unexpected exit {result.returncode}\n{result.stdout}{result.stderr}"
        raise RuntimeError(message)
    return result.stdout.strip()


def check_review_triggers() -> None:
    """Keep review runs separate from validation and preserve the approval queue."""
    workflows = ROOT / ".github/workflows"
    checks = yaml.load((workflows / "repository-checks.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    ci = yaml.load((workflows / "ci.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    approval = yaml.load((workflows / "forward-merge-approval.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    require("pull_request_review" not in checks["on"], "reviews must not rerun repository checks")
    require("pull_request_review" not in ci["on"], "reviews must not rerun the forward-merge tests")
    require(
        set(approval["on"]["pull_request_review"]["types"]) >= {"submitted", "dismissed"},
        "the approval workflow must observe both a submitted review and a dismissed approval",
    )
    pull_request = approval["on"]["pull_request"]
    require(pull_request["branches"] == ["develop"], "approval must only run on PRs targeting develop")
    lifecycle = {"opened", "reopened", "synchronize", "edited", "ready_for_review"}
    require(set(pull_request["types"]) >= lifecycle, "approval must run on PR changes, including retargeting")
    job = approval["jobs"]["approval"]
    require(
        job.get("if") == "github.event.pull_request.base.ref == 'develop'", "approval must skip non-develop reviews"
    )
    require(job["name"] == "${{ 'Approval' }}", "a skipped check must have a different label from Approval")
    concurrency = job["concurrency"]
    require(
        concurrency["group"] == "forward-merge-approval-${{ github.event.pull_request.number }}-${{ github.sha }}",
        "each PR revision must have its own approval queue",
    )
    require(concurrency.get("queue", "single") == "single", "keep at most one pending approval check per revision")
    require(
        concurrency.get("cancel-in-progress", "false") == "false", "approval checks must not interrupt running checks"
    )

    publisher = yaml.load((workflows / "forward-merge.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    steps = {step["id"]: step for step in publisher["jobs"]["forward-merge"]["steps"] if "id" in step}
    require(steps["conflict"]["if"] == "steps.merge.outputs.conflict == 'true'", "only conflicts open a tracking draft")
    require(steps["publish"]["if"] == "steps.merge.outputs.merged == 'true'", "only a clean merge is attested")


def workflow_step(workflow: str, job: str, selector: str, value: str) -> str:
    """Extract the exact command GitHub Actions runs."""
    path = ROOT / ".github/workflows" / f"{workflow}.yml"
    steps = yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    script: str = next(step["run"] for step in steps if step.get(selector) == value)
    return script


class Repo:
    """An isolated checkout, bare remote and mocked GitHub CLI."""

    def __init__(self, path: Path, mode: str) -> None:
        """Set up a fixture without using the caller's Git or GitHub configuration."""
        self.path = path
        self.output = path / "output"
        self.env = isolated_env()
        for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            self.env.pop(key)
        python_bin = Path(sys.executable).parent
        self.env.update(
            PATH=os.pathsep.join((str(path), str(python_bin), self.env["PATH"])),
            MOCK_MODE=mode,
            GITHUB_EVENT_PATH=str(path / "event.json"),
            GITHUB_OUTPUT=str(self.output),
            GITHUB_REPOSITORY="owner/test",
            REPO="owner/test",
            BRANCH=BRANCH,
            SOURCE="stable",
            TARGET="develop",
            BOT_EMAIL=BOT_EMAIL,
            BOT_NAME="test[bot]",
            EVENT_REF="",
            EVENT_HEAD="",
        )
        launcher = path / "gh"
        mock = (
            "import runpy; import sys; "
            f"sys.path.insert(0, {str(ROOT / 'scripts')!r}); "
            f"runpy.run_path({__file__!r})['mock_gh']()"
        )
        # The publisher's uv environment can prepend a different Python to PATH.
        launcher.write_text(
            f'#!/usr/bin/env bash\nexec {shlex.join((sys.executable, "-c", mock))} "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.email(BOT_EMAIL)
        self.git("config", "commit.gpgSign", "false")
        self.git("init", "-q", "--bare", "remote.git")
        self.git("remote", "add", "origin", str(path / "remote.git"))

    def git(self, *args: str, success: bool = True) -> str:
        """Run Git in the fixture checkout."""
        return run("git", *args, cwd=self.path, env=self.env, success=success)

    def rev(self, ref: str = "HEAD") -> str:
        """Resolve a local revision."""
        return self.git("rev-parse", ref)

    def remote_head(self) -> str:
        """Read the branch from the bare repository without refreshing the tracking ref."""
        return self.git("--git-dir=remote.git", "rev-parse", REF)

    def email(self, address: str) -> None:
        """Set the fixture committer email."""
        self.git("config", "user.email", address)

    def commit(self, message: str) -> None:
        """Commit the fixture's changes or create an empty commit."""
        self.git("commit", "-qm", message, "--allow-empty")

    def push(self, target: str, source: str = "HEAD", remote: str = "origin") -> None:
        """Push a fixture revision, including rewinds used in tests."""
        self.git("push", "-q", remote, f"+{source}:{target}")

    def bash(self, script: str, *, success: bool = True, **env: str) -> str:
        """Execute production Bash through the same options the workflow uses."""
        return run("bash", "-euo", "pipefail", cwd=self.path, env=self.env | env, stdin=script, success=success)

    def write(self, path: str, value: object) -> None:
        """Write a response for the mock CLI."""
        (self.path / path).write_text(json.dumps(value), encoding="utf-8")

    def touch(self, path: str) -> None:
        """Record a mock CLI action."""
        (self.path / path).touch()

    def exists(self, path: str) -> bool:
        """Return whether a fixture marker exists."""
        return (self.path / path).exists()

    def routing(self, check: str, expected: str) -> set[str]:
        """Check the forward-merge workflow classification and return its outputs."""
        self.output.write_text("", encoding="utf-8")
        self.bash(check)
        outputs = set(self.output.read_text(encoding="utf-8").splitlines())
        require(f"{expected}=true" in outputs, 'f"{expected}=true" in outputs')
        require(
            outputs.isdisjoint({f"{route}=true" for route in ("merge", "cleanup", "manual") if route != expected}),
            'outputs.isdisjoint({f"{route}=true" for route in ("merge", "cleanup", "manual") if route != expected})',
        )
        return outputs


def mock_review(args: list[str]) -> None:
    """Reply to the approval policy with the current fixture responses."""
    match args:
        case ["api", "--paginate", "--slurp", endpoint] if endpoint.endswith("/statuses"):
            if endpoint.split("/")[-2] == "2" * 40:
                print(Path("statuses.json").read_text(encoding="utf-8"))
            else:
                print("[[]]")
        case ["api", "--paginate", "--slurp", endpoint] if endpoint.endswith("/pulls/1/reviews"):
            print(Path("reviews.json").read_text(encoding="utf-8"))
        case ["api", endpoint, "--jq", expression] if endpoint.endswith("/collaborators/reviewer/permission"):
            print(run("jq", expression, "permission.json", cwd=Path.cwd()))
        case _:
            sys.exit(1)


def mock_attestation(args: list[str]) -> None:
    """Check the staging push and the attestation payload."""
    cwd = Path.cwd()
    match args:
        case ["api", "--paginate", "--slurp", endpoint] if endpoint.endswith("/statuses"):
            approved = Path("approved").read_text(encoding="utf-8").splitlines()
            statuses = (
                [{"context": "forward-merge/automatic", "state": "success", "creator": {"id": 234988995}}]
                if endpoint.split("/")[-2] in approved
                else []
            )
            print(json.dumps([statuses]))
        case ["api", "--method", "POST", endpoint, *fields]:
            require("context=forward-merge/automatic" in fields, '"context=forward-merge/automatic" in fields')
            require(
                f"description=develop:{os.environ['EXPECTED_BASE']}" in fields,
                "f\"description=develop:{os.environ['expected_base']}\" in fields",
            )
            run("git", "--git-dir=remote.git", "cat-file", "-e", f"{endpoint.split('/')[-1]}^{{commit}}", cwd=cwd)
            require(
                run("git", "--git-dir=remote.git", "rev-parse", REF, cwd=cwd) == os.environ["PREVIOUS"],
                'run("git", "--git-dir=remote.git", "rev-parse", REF, cwd=cwd) == os.environ["PREVIOUS"]',
            )
            Path("attested").touch()
        case _:
            sys.exit(1)


def mock_publish(args: list[str]) -> None:
    """Mock PR operations and require the status to be published before the branch changes."""
    cwd = Path.cwd()
    match args:
        case ["pr", "create", *options]:
            require(options[options.index("--head") + 1] == BRANCH, "clean publication must use the automatic branch")
            require("--draft" not in options, "automatic merges must not be drafts")
            print("https://example.org/pull/3")
        case ["pr", "list", *_]:
            print(1)
        case ["pr", "view", *options]:
            if "state" not in options:
                print("true")
                return
            if Path("recreate").exists():
                run("git", "--git-dir=remote.git", "show-ref", "--verify", "--quiet", REF, cwd=cwd, success=False)
                run("git", "push", "-q", "./remote.git", f"HEAD:{BRANCH}", cwd=cwd)
            print("OPEN")
        case ["pr", "merge", *options] if "--disable-auto" in options:
            Path("disarmed").touch()
        case ["pr", "comment", *_]:
            if not Path("recreate").exists():
                require(Path("disarmed").exists(), 'Path("disarmed").exists()')
                run("git", "push", "-q", "./remote.git", f"HEAD:{BRANCH}", cwd=cwd)
        case ["pr", "close", *_]:
            Path("closed").touch()
        case _:
            sys.exit(1)


def mock_conflict(args: list[str]) -> None:
    """Model the draft API and its races against the real fixture remote."""
    cwd = Path.cwd()
    draft = cwd / "draft.md"
    match args:
        case ["api", "-X", "GET", "repos/owner/test/pulls", *fields]:
            branch = os.environ["CONFLICT_BRANCH"]
            require(
                f"head=owner:{branch}" in fields and "base=develop" in fields, "draft lookup must scope head and base"
            )
            pulls = []
            if draft.exists():
                head = run("git", "--git-dir=remote.git", "rev-parse", f"refs/heads/{branch}", cwd=cwd)
                pulls = [
                    {
                        "number": 2,
                        "draft": os.environ.get("DRAFT_STATE", "draft") == "draft",
                        "user": {"login": os.environ.get("DRAFT_AUTHOR", "test[bot]")},
                        "head": {"sha": head},
                        "auto_merge": None if os.environ.get("DRAFT_DISARMED") else {},
                    }
                ]
            print(json.dumps(pulls))
        case ["api", "--method", "POST", "repos/owner/test/pulls", *fields]:
            branch = os.environ["CONFLICT_BRANCH"]
            require(not draft.exists(), "publication must not create a second open draft")
            require(
                {f"head={branch}", "base=develop", "draft=true", "body=@-"}.issubset(fields),
                "draft publication must use the reserved conflict branch and the develop base",
            )
            if (cwd / "fail-create").exists():
                (cwd / "fail-create").unlink()
                sys.exit(1)
            ref = f"refs/heads/{branch}"
            head = run("git", "--git-dir=remote.git", "rev-parse", ref, cwd=cwd)
            if (cwd / "race-create").exists():
                head = run(
                    "git",
                    "-c",
                    f"user.email={PERSON_EMAIL}",
                    "commit-tree",
                    f"{head}^{{tree}}",
                    "-p",
                    head,
                    "-m",
                    "concurrent draft creation work",
                    cwd=cwd,
                )
                run("git", "push", "-q", "./remote.git", f"{head}:{ref}", cwd=cwd)
                (cwd / "created-race-head").write_text(head, encoding="utf-8")
            draft.write_text(sys.stdin.read(), encoding="utf-8")
            print(json.dumps({"number": 2, "head": {"sha": head}}))
        case ["pr", "merge", "2", *options] if "--disable-auto" in options:
            (cwd / "draft-disarmed").touch()
            with draft.open("a", encoding="utf-8") as body:
                body.write("\nMaintainer notes\n")
            race = cwd / "race-push"
            if race.exists():
                run("git", "push", "-q", "./remote.git", f"{race.read_text(encoding='utf-8')}:{CONFLICT_REF}", cwd=cwd)
        case ["pr", "close", "2", *options] if "--delete-branch" not in options:
            draft.rename(cwd / "withdrawn-draft.md")
        case _:
            mock_publish(args)


def mock_gh() -> None:
    """Dispatch the fake GitHub CLI installed in the fixture's PATH."""
    if os.environ["MOCK_MODE"] == "review":
        mock_review(sys.argv[1:])
    elif os.environ["MOCK_MODE"] == "conflict":
        mock_conflict(sys.argv[1:])
    elif sys.argv[1] == "api":
        mock_attestation(sys.argv[1:])
    else:
        mock_publish(sys.argv[1:])


def close_forward_merge(repo: Repo) -> None:
    """Check cleanup leases, manual work detection, and the attestation order."""
    check = workflow_step("forward-merge", "forward-merge", "id", "check")
    cleanup = workflow_step("forward-merge", "forward-merge", "id", "cleanup")
    publish = workflow_step("forward-merge", "forward-merge", "id", "publish")
    repo.commit("base")
    repo.push("develop")
    repo.commit("merge")
    repo.push(BRANCH)
    repo.email(PERSON_EMAIL)
    repo.commit("fix")

    # A push between inspection and deletion must survive the failed lease.
    repo.bash(cleanup, success=False, number="1", head=repo.rev(f"origin/{BRANCH}"))
    require(repo.exists("disarmed") and not repo.exists("closed"), "automatic merge was disarmed and PR stayed open")
    require(repo.remote_head() == repo.rev(), "remote kept the expected fixture commit")

    # As long as the PR is open, its branch may reappear even after a successful deletion.
    repo.push(REF, "HEAD^", "./remote.git")
    repo.touch("recreate")
    require(
        "::warning::Pull request #1 is still open" in repo.bash(cleanup, number="1", head=repo.rev(f"origin/{BRANCH}")),
        "cleanup must report that the recreated PR is still open",
    )
    require(not repo.exists("closed"), 'not repo.exists("closed")')
    require(repo.remote_head() == repo.rev(), "remote kept the expected fixture commit")

    # A human source commit belongs to the normal bot merge. Only unique work needs protection.
    check_branch_routing(repo, check)
    check_publish(repo, publish)


def check_branch_routing(repo: Repo, check: str) -> None:
    """Classify automatic and manual changes, including old stable ancestry."""
    repo.git("switch", "-qc", "source", "origin/develop")
    repo.commit("source")
    repo.push("stable")
    repo.git("switch", "-qc", "candidate", "origin/develop")
    repo.email(BOT_EMAIL)
    repo.git("merge", "-q", "--no-ff", "-m", "merge", "source")
    repo.push(BRANCH)
    approved = repo.rev()
    (repo.path / "approved").write_text(f"{approved}\n")
    repo.routing(check, "merge")

    repo.email(PERSON_EMAIL)
    repo.commit("fix")
    repo.push(BRANCH)
    repo.routing(check, "manual")
    repo.git("switch", "-qc", "target", "origin/develop")
    repo.commit("advance")
    repo.push("develop")
    repo.git("switch", "-q", "candidate")
    repo.routing(check, "manual")
    repo.email(BOT_EMAIL)
    repo.commit("follow-up")
    repo.push(BRANCH)
    repo.routing(check, "manual")

    # Rebuilding the original bot merge is safe even after the target advances.
    repo.push(REF, "HEAD~2")
    repo.routing(check, "merge")

    repo.git("switch", "-q", "--detach", f"origin/{BRANCH}")
    repo.git("-c", "user.email=", "commit", "-q", "--amend", "--no-edit")
    repo.push(BRANCH)
    repo.routing(check, "manual")

    # A push from a person is manual even with bot metadata or a previous attestation.
    repo.git("-c", f"user.email={BOT_EMAIL}", "commit", "-qm", "manual edit with bot email", "--allow-empty")
    repo.push(BRANCH)
    (repo.path / "approved").write_text(f"{approved}\n{repo.rev()}\n")
    repo.env.update(EVENT_REF=REF, EVENT_HEAD=repo.rev())
    repo.routing(check, "manual")
    repo.env.update(EVENT_REF="", EVENT_HEAD="")
    (repo.path / "approved").write_text(f"{approved}\n")
    repo.routing(check, "manual")

    repo.git("switch", "-q", "target")
    repo.git("merge", "-q", "--no-ff", "-m", "land source", "source")
    repo.push("develop")
    repo.routing(check, "manual")

    repo.push(REF, approved)
    require(
        f"head={approved}" in repo.routing(check, "cleanup"), 'f"head={approved}" in repo.routing(check, "cleanup")'
    )


def check_publish(repo: Repo, publish: str) -> None:
    """Check the order of the attestation and the branch update."""
    repo.git("switch", "-qC", "candidate", "origin/develop")
    repo.commit("advance target again")
    expected_base = repo.rev()
    repo.git("merge", "-q", "--no-ff", "-m", "rebuild forward merge", f"origin/{BRANCH}")
    repo.output.write_text("", encoding="utf-8")
    repo.bash(
        publish,
        PREVIOUS=repo.rev(f"origin/{BRANCH}"),
        EXPECTED_BASE=expected_base,
        GITHUB_RUN_ID="10",
        GITHUB_RUN_ATTEMPT="1",
        GITHUB_SERVER_URL="https://example.org",
    )
    require(repo.exists("attested"), 'repo.exists("attested")')
    require(
        f"head={repo.rev()}" in repo.output.read_text(encoding="utf-8").splitlines(),
        'f"head={repo.rev()}" in repo.output.read_text(encoding="utf-8").splitlines()',
    )
    require(repo.remote_head() == repo.rev(), "remote kept the expected fixture commit")
    repo.git(
        "--git-dir=remote.git", "show-ref", "--verify", "--quiet", "refs/heads/attest/forward-merge-10-1", success=False
    )


def conflicting_release_lines(repo: Repo) -> None:
    """Create source and target branches that both change the same manifest line."""
    path = repo.path / "Cargo.toml"
    path.write_text('version = "0.1.0"\n', encoding="utf-8")
    repo.git("add", path.name)
    repo.commit("common base")
    common = repo.rev()
    path.write_text('version = "0.2.0"\n', encoding="utf-8")
    repo.git("add", path.name)
    repo.commit("target")
    repo.push("develop")
    repo.git("switch", "--detach", common)
    path.write_text('version = "0.1.1"\n', encoding="utf-8")
    repo.git("add", path.name)
    repo.commit("source")
    repo.push("refs/heads/stable")


def check_conflict_publication(repo: Repo) -> None:
    """Exercise the workflow's conflict and clean routes using the archived publisher."""
    merge = workflow_step("forward-merge", "forward-merge", "id", "merge")
    publish = workflow_step("forward-merge", "forward-merge", "id", "conflict")
    conflicting_release_lines(repo)

    tools = repo.path / "scripts"
    (tools / "lib").mkdir(parents=True)
    for file in ("__init__.py", "cmd.py"):
        shutil.copy2(ROOT / "scripts/lib" / file, tools / "lib")
    shutil.copy2(ROOT / "scripts/publish-forward-merge-conflict.py", tools)
    helper = tools / "forward-merge.py"
    helper.write_text(
        '#!/usr/bin/env bash\nif [[ "${SIMULATE_CONFLICT}" == true ]]; then\n'
        "  printf 'error: resolve and add these files:\\n  Cargo.toml\\n' >&2\n  exit 3\nfi\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    repo.git("add", "scripts")
    repo.commit("fixture workflow tools")
    repo.env.update(
        CONFLICT_BRANCH=CONFLICT_BRANCH,
        GITHUB_SERVER_URL="https://example.org",
        GITHUB_RUN_ID="10",
        GITHUB_STEP_SUMMARY=str(repo.path / "summary"),
        GITHUB_WORKFLOW_SHA=repo.rev(),
        RUNNER_TEMP=str(repo.path),
    )

    repo.bash(merge, SIMULATE_CONFLICT="true")
    require(repo.output.read_text(encoding="utf-8").splitlines() == ["conflict=true"], "conflicts take the draft route")
    repo.touch("fail-create")
    repo.bash(publish, success=False)
    tracking = f"origin/{CONFLICT_BRANCH}"
    source = repo.rev("origin/stable")
    target = repo.rev("origin/develop")
    require(repo.rev(tracking) == source, "published draft branch must point directly to the source commit")
    repo.bash(publish)
    require(repo.rev(tracking) == source, "retry must reuse the already published source commit")
    conflict = repo.git("merge-tree", "--write-tree", target, tracking, success=False)
    require("CONFLICT (content): Merge conflict in Cargo.toml" in conflict, "draft must expose the branch conflict")
    draft = repo.path / "draft.md"
    report = draft.read_text(encoding="utf-8")
    for expected in (
        repo.rev("origin/stable"),
        target,
        "Cargo.toml",
        "/actions/runs/10",
        "/docs/guidelines/branches-and-versioning.md#fixes-for-released-lines",
        "maintainer account",
        "Forward Merge / Approval",
    ):
        require(expected in report, f"draft report must include {expected}")

    require(
        report.index("### Resolve the conflicts") < report.index("<details>") < report.index("Cargo.toml"),
        "the draft must show the resolution steps before the collapsible diagnostics",
    )
    check_conflict_ownership(repo, publish, tracking, report)
    check_conflict_refresh(repo, publish, tracking)
    repo.output.write_text("", encoding="utf-8")
    repo.bash(merge, SIMULATE_CONFLICT="false")
    require(
        repo.output.read_text(encoding="utf-8").splitlines() == ["merged=true"], "clean merges take the usual route"
    )
    repo.push(BRANCH)
    pr = workflow_step("forward-merge", "forward-merge", "id", "pr")
    repo.output.write_text("", encoding="utf-8")
    repo.bash(pr, NUMBER="")
    require(repo.output.read_text(encoding="utf-8").splitlines() == ["number=3"], "clean publication opens a normal PR")


def check_conflict_ownership(repo: Repo, publish: str, tracking: str, report: str) -> None:
    """Preserve the prior head if the PR is ready or was created by a maintainer."""
    source = repo.rev(tracking)
    draft = repo.path / "draft.md"
    repo.git("switch", "--detach", "origin/stable")
    repo.commit("stable advances before the next publication")
    repo.push("stable")
    for state, author, disarmed in (("ready", "test[bot]", "true"), ("draft", "maintainer", "")):
        repo.bash(publish, GITHUB_RUN_ID="11", DRAFT_STATE=state, DRAFT_AUTHOR=author, DRAFT_DISARMED=disarmed)
        require(repo.rev(tracking) == source, f"publication must preserve the head of a {state} PR by {author}")
        require(draft.read_text(encoding="utf-8") == report, "publication must preserve the existing PR description")
        require(not repo.exists("draft-disarmed"), "publication must preserve maintainer-owned auto-merge settings")


def check_legacy_migration(repo: Repo, publish: str, tracking: str) -> None:
    """Replace empty legacy reports while preserving commits that change files."""
    draft = repo.path / "draft.md"
    repo.git("switch", "--detach", "origin/develop")
    subject = "Track conflicts merging stable into develop"
    path = repo.path / "Cargo.toml"
    path.write_text('version = "0.2.1"\n', encoding="utf-8")
    repo.git("add", path.name)
    repo.commit(subject)
    repo.push(CONFLICT_REF)
    nonempty = repo.rev()
    repo.bash(publish, GITHUB_RUN_ID="11", DRAFT_DISARMED="true")
    require(repo.rev(tracking) == nonempty, "legacy report metadata must not authorize rewriting file changes")

    repo.git("switch", "--detach", "origin/develop")
    repo.commit(subject)
    repo.push(CONFLICT_REF)
    repo.bash(publish, GITHUB_RUN_ID="11")
    require(repo.rev(tracking) == repo.rev("origin/stable"), "the old empty draft branch must migrate")
    require(repo.exists("draft-disarmed"), "publication must disable auto-merge")
    require("Maintainer notes" in draft.read_text(encoding="utf-8"), "migration must preserve the edited description")


def check_conflict_refresh(repo: Repo, publish: str, tracking: str) -> None:
    """Protect maintainer files, description edits, and concurrent work."""
    draft = repo.path / "draft.md"
    check_legacy_migration(repo, publish, tracking)

    repo.git("switch", "--detach", "origin/stable")
    repo.commit("new source change")
    repo.push("stable")
    body = draft.read_text(encoding="utf-8")
    repo.bash(publish, GITHUB_RUN_ID="12", DRAFT_DISARMED="true")
    require(repo.rev(tracking) == repo.rev("origin/stable"), "draft must advance directly to the latest source")
    require(draft.read_text(encoding="utf-8") == body, "refresh must preserve the draft description")

    repo.git("switch", "--detach", "origin/develop")
    repo.email(PERSON_EMAIL)
    repo.git("merge", "--no-commit", "--no-ff", tracking, success=False)
    repo.git("checkout", "--ours", "--", "Cargo.toml")
    repo.git("add", "Cargo.toml")
    repo.commit("resolve the forward merge")
    concurrent = repo.rev()
    repo.git("switch", "--detach", "origin/stable")
    repo.commit("another source change")
    repo.push("stable")
    repo.email(BOT_EMAIL)
    race = repo.path / "race-push"
    race.write_text(concurrent, encoding="utf-8")
    repo.bash(publish, success=False, GITHUB_RUN_ID="13")
    require(
        repo.git("--git-dir=remote.git", "rev-parse", CONFLICT_REF) == concurrent,
        "the stale lease must preserve the concurrent push",
    )
    race.unlink()
    repo.git("fetch", "-q", "origin")
    repo.bash(publish, GITHUB_RUN_ID="14", DRAFT_DISARMED="true")
    require(repo.rev(tracking) == concurrent, "an open draft must preserve independent maintainer work")
    repo.push("develop", concurrent)
    repo.bash(publish, GITHUB_RUN_ID="15", DRAFT_DISARMED="true")
    require(repo.rev(tracking) == concurrent, "migration must preserve a resolution that already reached develop")
    draft.rename(repo.path / "closed-draft.md")
    repo.bash(publish, GITHUB_RUN_ID="16")
    require(
        not draft.exists() and repo.rev(tracking) == concurrent, "closed draft with maintainer work must stay closed"
    )

    repo.touch("race-create")
    branch = "merge/conflict-create-race"
    repo.bash(publish, CONFLICT_BRANCH=branch, GITHUB_RUN_ID="17")
    require(not draft.exists() and repo.exists("withdrawn-draft.md"), "draft with a raced head must be withdrawn")
    created = (repo.path / "created-race-head").read_text(encoding="utf-8")
    require(repo.git("--git-dir=remote.git", "rev-parse", f"refs/heads/{branch}") == created, "preserve the raced head")


def event(repo: Repo, head: str, base: str, branch: str, *, bot: bool = False, fork: bool = False) -> None:  # noqa: PLR0913 - event varies both actor and source repository
    """Write a develop PR event for the policy scripts."""
    repo.write(
        "event.json",
        {
            "pull_request": {
                "number": 1,
                "author_association": "OWNER",
                "head": {"sha": head, "ref": branch, "repo": {"full_name": "fork/test" if fork else "owner/test"}},
                "base": {"sha": base, "ref": "develop"},
                "user": {
                    "id": 234988995 if bot else 123,
                    "login": "missionis[bot]" if bot else "maintainer",
                    "type": "Bot" if bot else "User",
                },
            }
        },
    )


def attest(repo: Repo, base: str, creator: int) -> None:
    """Publish a mocked automatic forward-merge attestation."""
    repo.write(
        "statuses.json",
        [
            [],
            [
                {
                    "context": "forward-merge/automatic",
                    "state": "success",
                    "description": f"develop:{base}",
                    "creator": {"id": creator},
                }
            ],
        ],
    )


def review(repo: Repo, head: str, state: str = "APPROVED", user_type: str = "User") -> None:
    """Set the latest review of the fixture's second user."""
    repo.write(
        "reviews.json",
        [
            [
                {
                    "id": 1,
                    "state": state,
                    "commit_id": head,
                    "author_association": "COLLABORATOR",
                    "user": {"id": 456, "login": "reviewer", "type": user_type},
                }
            ]
        ],
    )


def check_review_policy(repo: Repo, approval_step: str) -> None:
    """Check the attestation, reviewer permissions, dismissal, and stable ancestry policy."""
    scripts = ROOT / "build/ci"
    verified = f'bash "{scripts / "verified-forward-merge.sh"}"'
    policy = f'bash "{scripts / "check-forward-merge-review.sh"}"'
    base, head, edited = "1" * 40, "2" * 40, "3" * 40
    event(repo, head, base, BRANCH, bot=True)
    attest(repo, base, 234988995)
    repo.bash(verified)
    repo.bash(policy)
    event(repo, head, edited, BRANCH, bot=True)
    repo.bash(verified, success=False)
    event(repo, edited, base, BRANCH, bot=True)
    repo.bash(verified, success=False)
    repo.bash(policy, success=False)
    event(repo, head, base, BRANCH, bot=True)
    attest(repo, base, 123)
    repo.bash(verified, success=False)
    repo.bash(policy, success=False)

    event(repo, edited, base, "merge/manual-stable-into-develop/conflict")
    repo.bash(verified, success=False)
    repo.write("reviews.json", [[]])
    repo.bash(policy, success=False)
    review(repo, head)
    repo.bash(policy, success=False)
    review(repo, edited)
    repo.write("permission.json", {"permission": "read"})
    repo.bash(policy, success=False)
    repo.write("permission.json", {"permission": "write"})
    repo.bash(policy)
    review(repo, edited, "DISMISSED")
    repo.bash(policy, success=False)
    review(repo, edited, user_type="Bot")
    repo.bash(policy, success=False)

    check_protected_checkout(repo, approval_step, scripts)


def check_protected_checkout(repo: Repo, approval_step: str, scripts: Path) -> None:
    """Prove the real workflow steps load protected policy even with a permissive PR checkout."""
    codeql = workflow_step("codeql", "analyze", "name", "Check for a verified automatic forward merge")
    policy_dir = repo.path / "build/ci"
    policy_dir.mkdir(parents=True)
    names = ("verified-forward-merge.sh", "check-forward-merge-review.sh")
    for name in names:
        shutil.copyfile(scripts / name, policy_dir / name)
    repo.git("add", "build")
    repo.commit("protected policy")
    repo.push("stable")
    for name in names:
        (policy_dir / name).write_text("exit 0\n", encoding="utf-8")
    repo.output.write_text("", encoding="utf-8")

    base, head, edited = "1" * 40, "2" * 40, "3" * 40
    event(repo, edited, base, BRANCH, bot=True)
    repo.bash(codeql)
    require(repo.output.read_text(encoding="utf-8") == "", 'repo.output.read_text(encoding="utf-8") == ""')
    repo.bash(approval_step, success=False)
    event(repo, head, base, BRANCH, bot=True)
    attest(repo, base, 234988995)
    repo.bash(codeql)
    require(
        "verified=true" in repo.output.read_text(encoding="utf-8").splitlines(),
        '"verified=true" in repo.output.read_text(encoding="utf-8").splitlines()',
    )
    repo.bash(approval_step)

    common = repo.rev()
    repo.commit("develop")
    develop = repo.rev()
    repo.commit("feature")
    for branch in ("feature", BRANCH, "merge/manual-stable-into-develop/conflict"):
        event(repo, repo.rev(), develop, branch, fork=True)
        repo.bash(approval_step)

    repo.git("switch", "--detach", "-q", common)
    repo.commit("stable")
    older_stable = repo.rev()
    repo.commit("stable advances")
    repo.push("stable")
    repo.git("switch", "--detach", "-q", develop)
    repo.git("merge", "-q", "--no-ff", older_stable, "-m", "Merge older stable")
    manual = repo.rev()
    event(repo, manual, develop, "resolve/stable-conflict")
    review(repo, develop)
    repo.bash(approval_step, success=False)
    review(repo, manual)
    repo.bash(approval_step)
    review(repo, manual, "DISMISSED")
    repo.bash(approval_step, success=False)


def main() -> None:
    """Run the generator scenarios and the tests of the live workflow steps."""
    check_review_triggers()
    print("Running forward-merge repository scenarios", flush=True)
    result = subprocess.run(
        [str(ROOT / "scripts/test-forward-merge.py")], cwd=ROOT, capture_output=True, text=True, check=False
    )
    if result.returncode:
        print(f"Failed forward-merge repository scenarios (exit {result.returncode})")
        print("::group::Diagnostics for test-forward-merge.py")
        print(result.stdout, end="")
        print(result.stderr, end="")
        print("\n::endgroup::", flush=True)
        sys.exit(result.returncode)
    print(result.stdout, end="", flush=True)

    print("Running forward-merge cleanup and approval policy checks", flush=True)
    with tempfile.TemporaryDirectory() as scratch:
        close_forward_merge(Repo(Path(scratch).resolve(), "publish"))
    with tempfile.TemporaryDirectory() as scratch:
        approval = workflow_step(
            "forward-merge-approval", "approval", "name", "Check forward-merge review requirements"
        )
        check_review_policy(Repo(Path(scratch).resolve(), "review"), approval)
    print("Passed forward-merge cleanup and approval policy checks")
    print("Running forward-merge conflict publication checks", flush=True)
    with tempfile.TemporaryDirectory() as scratch:
        check_conflict_publication(Repo(Path(scratch).resolve(), "conflict"))
    print("Passed forward-merge conflict publication checks")


if __name__ == "__main__":
    main()
