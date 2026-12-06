#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3", "types-pyyaml==6.0.12.20250915"]
# ///
"""Run the forward-merge fixtures and check the workflow policy against local Git repositories."""

import json
import os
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
        launcher.write_text(
            "#!/usr/bin/env python3\nimport runpy\nimport sys\n"
            f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
            f"runpy.run_path({__file__!r})['mock_gh']()\n",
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


def mock_gh() -> None:
    """Dispatch the fake GitHub CLI installed in the fixture's PATH."""
    if os.environ["MOCK_MODE"] == "review":
        mock_review(sys.argv[1:])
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


if __name__ == "__main__":
    main()
