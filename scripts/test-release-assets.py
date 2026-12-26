#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.5", "types-pyyaml==6.0.12.20261217"]
# ///
"""Check staged release verification and retry behavior with local fixtures."""

import base64
import gzip
import hashlib
import io
import json
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import Mock, call, patch

import yaml
from lib.git import isolated_env, run_git

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/verify-release-assets.py"
BADGES_SCRIPT = "scripts/set-readme-badges.py"
RECORD_SCRIPT = "scripts/record-released-schemas.py"
RECORD = "schema/released.toml"
VERSION_SCRIPT = "scripts/set-release-version.py"
CHECK = "Check what the prepared commit changes"
REPOSITORY = "pamburus/hl"
SCHEMA_URL = f"https://raw.githubusercontent.com/{REPOSITORY}/{{}}/schema/json/"
RELEASE_ID = 123
RELEASE = f"repos/{REPOSITORY}/releases/{RELEASE_ID}"
VERSION = "0.36.7"
TAG = f"v{VERSION}"
COMMIT = "a" * 40
MARKER = f"<!-- hl-release-commit: {COMMIT} -->"
ASSETS = (
    "hl-linux-arm64-gnu.tar.gz",
    "hl-linux-arm64-musl.tar.gz",
    "hl-linux-x86_64-gnu.tar.gz",
    "hl-linux-x86_64-musl.tar.gz",
    "hl-macos-arm64.tar.gz",
    "hl-macos-x86_64.tar.gz",
    "hl-macos.tar.gz",
    "hl-windows-arm64.zip",
    "hl-windows.zip",
)


def expect(actual: object, expected: object) -> None:
    """Report unexpected results independently of Python optimization."""
    if actual != expected:
        message = f"Expected {expected!r}, got {actual!r}"
        raise AssertionError(message)


def stage(directory: Path, manifest: Path) -> subprocess.CompletedProcess[str]:
    """Run the staging command used in the release workflow, with the matrix that its yq reads."""
    build = yaml.safe_load((ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8"))
    return subprocess.run(
        [sys.executable, str(SCRIPT), "stage", VERSION, str(directory), str(manifest)],
        input=json.dumps(build["jobs"]["build"]["strategy"]["matrix"]),
        check=False,
        capture_output=True,
        text=True,
    )


def nix_hashes(text: str) -> tuple[list[str], dict[str, str]]:
    """Read the versions and the hashes from the file that the binary package reads."""
    versions = re.findall(r'^  "([^"]+)" = \{$', text, re.MULTILINE)
    return versions, dict(re.findall(r'^    "([^"]+)" = "([^"]+)";$', text, re.MULTILINE))


def write_archive(path: Path) -> None:
    """Package a small payload in the distribution format for this target."""
    payload = path.name.encode()
    if path.suffix == ".zip":
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("hl.exe", payload)
    else:
        with tarfile.open(path, "w:gz") as archive:
            member = tarfile.TarInfo("hl")
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))


def test_staging(directory: Path, manifest: Path) -> dict[str, str]:
    """Require all nine staged archives before writing either set of digests."""
    for name in ASSETS:
        write_archive(directory / name)
    missing = directory / "hl-windows.zip"
    missing.unlink()
    incomplete = stage(directory, manifest)
    expect(incomplete.returncode, 1)
    expect("hl-windows.zip" in incomplete.stderr, expected=True)
    expect(incomplete.stdout, "")
    expect(manifest.exists(), expected=False)

    missing.write_bytes(b"corrupted archive")
    corrupt = stage(directory, manifest)
    expect(corrupt.returncode, 1)
    expect(corrupt.stderr.startswith("Invalid release archive hl-windows.zip:"), expected=True)
    expect(manifest.exists(), expected=False)

    write_archive(missing)
    truncated = directory / ASSETS[0]
    member = tarfile.TarInfo("hl")
    member.size = 4096
    truncated.write_bytes(gzip.compress(member.tobuf() + b"partial payload"))
    corrupt = stage(directory, manifest)
    expect(corrupt.returncode, 1)
    expect(corrupt.stderr.startswith(f"Invalid release archive {truncated.name}:"), expected=True)
    expect(manifest.exists(), expected=False)

    write_archive(truncated)
    result = stage(directory, manifest)
    result.check_returncode()
    checksums = {name: hashlib.sha256((directory / name).read_bytes()) for name in ASSETS}
    expected = {name: f"sha256:{checksum.hexdigest()}" for name, checksum in checksums.items()}
    nix_assets = (
        "hl-linux-arm64-musl.tar.gz",
        "hl-linux-x86_64-musl.tar.gz",
        "hl-macos-arm64.tar.gz",
        "hl-macos-x86_64.tar.gz",
    )
    hashes = {name: "sha256-" + base64.b64encode(checksums[name].digest()).decode() for name in nix_assets}
    expect(nix_hashes(result.stdout), ([VERSION], hashes))
    expect(json.loads(manifest.read_text(encoding="utf-8")), expected)
    return expected


def test_nix_format() -> None:
    """Write the hashes of the last release as they are in the repository, where nixfmt checks the format."""
    text = (ROOT / "nix/binary-hashes.nix").read_text(encoding="utf-8")
    (version,), hashes = nix_hashes(text)
    expect(runpy.run_path(str(SCRIPT))["nix_expression"](version, hashes), text)


def test_next_version(directory: Path) -> None:
    """Set the version of hl in both files, and change neither when one does not have it."""
    directory.mkdir()
    texts = {name: (ROOT / name).read_text(encoding="utf-8") for name in ("Cargo.toml", "Cargo.lock")}
    current = tomllib.loads(texts["Cargo.toml"])["workspace"]["package"]["version"]

    def run(version: str) -> tuple[int, dict[str, str]]:
        result = subprocess.run(
            [sys.executable, str(ROOT / VERSION_SCRIPT), version], cwd=directory, check=False, capture_output=True
        )
        return result.returncode, {name: (directory / name).read_text(encoding="utf-8") for name in texts}

    for name, text in texts.items():
        (directory / name).write_text(text, encoding="utf-8")
    field = 'version = "{}"\n'
    status, changed = run("99.0.0-alpha.0")
    expect(status, 0)
    for name, text in texts.items():
        before, after = text.splitlines(keepends=True), changed[name].splitlines(keepends=True)
        pairs = [pair for pair in zip(before, after, strict=True) if pair[0] != pair[1]]
        expect(pairs, [(field.format(current), field.format("99.0.0-alpha.0"))])
    expect(run("latest"), (1, changed))
    (directory / "Cargo.lock").write_text("version = 4\n", encoding="utf-8")
    expect(run("99.0.0"), (1, changed | {"Cargo.lock": "version = 4\n"}))


def test_credentials(jobs: dict[str, Any]) -> None:
    """Give the keys of the app only to the job that publishes, which sets up no tools."""
    finalize = jobs["finalize-release"]
    expect(finalize["environment"], {"name": "automation", "deployment": False})
    expect(finalize["permissions"], {"actions": "read"})
    for name, job in jobs.items():
        expect("secrets." in json.dumps(job), name == "finalize-release")
    used = [step for step in finalize["steps"] if "uses" in step]
    expect(
        {step["uses"].split("@")[0] for step in used},
        {"actions/create-github-app-token", "actions/checkout", "actions/download-artifact"},
    )
    tokens = [step["with"] for step in used if step["uses"].startswith("actions/create-github-app-token@")]
    expect(
        [
            (token["repositories"], {key: value for key, value in token.items() if key.startswith("permission-")})
            for token in tokens
        ],
        [
            ("${{ github.event.repository.name }}", {"permission-contents": "write"}),
            ("action-hub", {"permission-actions": "write"}),
        ],
    )
    # The scripts run with the Python of the runner, so they cannot have dependencies.
    commands = "\n".join(step.get("run", "") for step in finalize["steps"])
    scripts = set(re.findall(r"scripts/[\w-]+\.py", commands))
    # They come from the prepared commit: its checkout, or `git show` once another commit is checked out.
    direct = set(re.findall(r"python3 (scripts/[\w-]+\.py)", commands))
    shown = set(re.findall(r'git show "\$PREPARED_SHA:(scripts/[\w-]+\.py)"', commands))
    expect((direct, shown), ({"scripts/verify-release-assets.py"}, {BADGES_SCRIPT, VERSION_SCRIPT}))
    expect(direct | shown, scripts)
    for script in scripts:
        expect("# dependencies = []\n" in (ROOT / script).read_text(encoding="utf-8"), expected=True)
    expect(re.findall(r"\b(?:cargo|nix|nixfmt|uvx?) [a-z-]", commands), [])


def test_prepared_changes(repository: Path, step: dict[str, Any]) -> None:
    """Refuse a prepared commit that changes anything but what the preparation of a release changes."""
    repository.mkdir()
    run_git(repository, "init")
    reference = "#:schema https://raw.githubusercontent.com/pamburus/hl/{}/schema/json/theme.schema.v1.json\n"
    files = {
        "Cargo.toml": '[workspace.package]\nversion = "{}"\n\n[profile.release]\nlto = true\n',
        "Cargo.lock": '[[package]]\nname = "hl"\nversion = "{}"\n',
        "README.md": "[ci-img]: https://example.org/badge.svg?branch={}\nText\n",
        "etc/theme.toml": reference + 'name = "theme"\n',
        "schema/theme.schema.json": '{{"id": "{}"}}\n',
        RECORD: f'url = "{SCHEMA_URL}"\n\n[sha256]\n"theme.schema.v1.json" = "{COMMIT[:32] * 2}"\n',
        "scripts/tool.py": 'print(1)\nversion = "1"\n',
        "tools/Cargo.lock": 'version = "1"\n',
    }

    def write(version: str, changes: dict[str, str]) -> None:
        for name, text in ({name: text.format(version) for name, text in files.items()} | changes).items():
            (repository / name).parent.mkdir(parents=True, exist_ok=True)
            (repository / name).write_text(text, encoding="utf-8")
        run_git(repository, "add", ".")
        run_git(repository, "commit", "-m", version)

    def check(released: str, prepared: str = "", version: str = "1.0.0", repo: str = REPOSITORY) -> bool:
        env = isolated_env() | {name: step["env"][name] for name in ("EXPECTED_LINE", "EXPECTED_RECORD_LINE")}
        env |= {
            "GITHUB_REPOSITORY": repo,
            "PREPARED_SHA": prepared or run_git(repository, "rev-parse", "HEAD").strip(),
            "VERSION": version,
            "GITHUB_SHA": released,
        }
        command = ["bash", "-euo", "pipefail", "-c", step["run"]]
        result = subprocess.run(command, cwd=repository, env=env, check=False, capture_output=True, text=True)
        # A refusal is one of the step, not of a command that it runs wrongly.
        expect((result.returncode == 0, result.stderr), ("::error::" not in result.stdout, ""))
        return result.returncode == 0

    write("1.0.0-alpha.1", {})
    released = run_git(repository, "rev-parse", "HEAD").strip()
    manifest = files["Cargo.toml"].format("1.0.0")
    record = files[RECORD].format("v1.0.0")
    accepted: dict[str, str] = {}
    for changes, expected in (
        (accepted, True),
        ({"schema/theme.schema.json": '{\n  "id": "1.0.0"\n}\n'}, True),
        ({RECORD: record.replace("aaaa", "bbbb")}, True),
        ({RECORD: record.replace("pamburus", "other")}, False),
        ({RECORD: record + 'evil = "1"\n'}, False),
        # The lines of the record belong only there.
        ({"etc/theme.toml": files["etc/theme.toml"].format("1.0.0") + record.splitlines()[0] + "\n"}, False),
        ({"etc/theme.toml": files["etc/theme.toml"].format("1.0.0") + record.splitlines()[-1] + "\n"}, False),
        ({RECORD: record + files["etc/theme.toml"].format("1.0.0").splitlines()[0] + "\n"}, False),
        ({"scripts/tool.py": 'print(2)\nversion = "1"\n'}, False),
        ({"scripts/tool.py": 'print(1)\nversion = "2"\n'}, False),
        ({"tools/Cargo.lock": 'version = "2"\n'}, False),
        ({"README.md": files["README.md"].format("1.0.0") + "\0\n"}, False),
        ({"Cargo.toml": manifest.replace('"1.0.0"\n', '"1.0.0"\0evil\n')}, False),
        ({"Cargo.toml": manifest + "evil = 1\n", "README.md": "\0\n" + files["README.md"].format("1.0.0")}, False),
        ({"new.toml": 'version = "1.0.0"\n'}, False),
        ({"Cargo.toml": manifest.replace("lto = true\n", "")}, False),
        ({"Cargo.toml": manifest + "++ evil\n"}, False),
        ({"Cargo.toml": manifest + '[patch.crates-io]\nserde = { git = "https://example.org" }\n'}, False),
        ({"etc/theme.toml": reference.format("1.0.0").replace("pamburus", "other") + 'name = "theme"\n'}, False),
    ):
        run_git(repository, "checkout", "-q", "--detach", released)
        write("1.0.0", changes)
        expect((changes, check(released)), (changes, expected))
    # The first release of a fork replaces the references of this repository, and only with its own.
    fork = "someone/hl.fork"
    names = ("etc/theme.toml", RECORD)
    for changed, referenced, repo, expected in (
        (names, fork, fork, True),
        (names, fork, REPOSITORY, False),
        (names, fork, "other/hl.fork", False),
        (names[:1], "someone/hlXfork", fork, False),
        (names[1:], "someone/hlXfork", fork, False),
    ):
        run_git(repository, "checkout", "-q", "--detach", released)
        write("1.0.0", {name: files[name].format("1.0.0").replace(REPOSITORY, referenced) for name in changed})
        expect((changed, referenced, repo, check(released, repo=repo)), (changed, referenced, repo, expected))
    # The checkout prefers a branch and `git show` a tag, so only the commit itself may name the prepared one.
    run_git(repository, "checkout", "-q", "--detach", released)
    write("1.0.0", {})
    run_git(repository, "tag", "prepared")
    for version, expected in (("1.0.0", True), ("1.0.1", False), ("1.x[$(touch evil)].0", False)):
        expect((version, check(released, version=version)), (version, expected))
    expect((repository / "evil").exists(), expected=False)
    expect(check(released, "prepared"), expected=False)
    run_git(repository, "checkout", "-q", "-b", "prepared", released)
    write("1.0.0", {"scripts/tool.py": "print(2)\n"})
    expect(check(released, "prepared"), expected=False)
    expect(check(released, run_git(repository, "rev-parse", "refs/tags/prepared").strip()), expected=False)
    run_git(repository, "checkout", "-q", "--detach", released)
    write("1.0.0", {})
    (repository / "scripts/tool.py").chmod(0o755)
    run_git(repository, "commit", "-a", "--amend", "--no-edit")
    expect(check(released), expected=False)
    run_git(repository, "checkout", "-q", "--detach", released)
    run_git(repository, "commit", "--allow-empty", "-m", "another commit")
    write("1.0.0", {})
    expect(check(released), expected=False)


def test_released_schemas(root: Path) -> None:
    """Record the schemas as they are when the action has pinned them, whatever their line endings are."""
    action = yaml.safe_load((ROOT / ".github/actions/prepare-release/action.yml").read_text(encoding="utf-8"))
    steps = {step["name"]: step for step in action["runs"]["steps"]}
    names = list(steps)
    pin = "Update schema references in TOML files"
    step = "Record the schemas of the release"
    expect(names.index("Update schema references in JSON schema files") < names.index(step), expected=True)

    schemas = root / "schema/json"
    schemas.mkdir(parents=True)
    (root / "scripts").mkdir()
    shutil.copy(ROOT / RECORD_SCRIPT, root / RECORD_SCRIPT)
    (schemas / "a.schema.json").write_bytes(b"{\r\n}\r\n")
    (schemas / "b.schema.v1.json").write_bytes(b"{\n}")
    theme = root / "theme.toml"
    # A fork starts with the references of this repository. Both steps have to agree on the URL there too.
    for repository in ("someone/fork", REPOSITORY):
        theme.write_text(f"#:schema {SCHEMA_URL.format('v0.36.6')}a.schema.json\n", encoding="utf-8")
        env = isolated_env() | {"GITHUB_REPOSITORY": repository, "VERSION": VERSION}
        for name in (pin, step):
            command = steps[name]["run"].replace("${{ github.repository }}", repository)
            subprocess.run(
                ["bash", "-euo", "pipefail", "-c", command], cwd=root, env=env, check=True, capture_output=True
            )
        url = tomllib.loads((root / RECORD).read_text(encoding="utf-8"))["url"]
        expect(theme.read_text(encoding="utf-8"), f"#:schema {url}a.schema.json\n")
    digest = hashlib.sha256(b"{\n}\n").hexdigest()
    expect(
        tomllib.loads((root / RECORD).read_text(encoding="utf-8")),
        {"url": SCHEMA_URL.format(TAG), "sha256": {"a.schema.json": digest, "b.schema.v1.json": digest}},
    )


def test_uploads(directory: Path, manifest: Path, digests: dict[str, str]) -> None:
    """Repair a partial draft and verify an immutable release without touching it."""
    sync = runpy.run_path(str(SCRIPT))["sync"]
    args = (REPOSITORY, RELEASE_ID, (TAG, COMMIT), directory, manifest)
    assets = [
        {"id": index, "name": name, "state": "uploaded", "digest": digest}
        for index, (name, digest) in enumerate(digests.items(), start=1)
    ]
    first = ASSETS[0]
    partial = [dict(assets[0], state="starter", digest=None), *assets[1:]]
    draft = Mock(
        side_effect=[
            release_response(partial, draft=True),
            "",
            "",
            release_response(assets, draft=True),
        ]
    )
    with patch.dict(sync.__globals__, api=draft):
        sync(*args)
    expect(
        draft.call_args_list,
        [
            call(RELEASE),
            call("--method", "DELETE", f"repos/{REPOSITORY}/releases/assets/1"),
            call(
                "--method",
                "POST",
                "--header",
                "Content-Type: application/octet-stream",
                "--input",
                str(directory / first),
                f"https://uploads.github.com/{RELEASE}/assets?name={first}",
            ),
            call(RELEASE),
        ],
    )

    upload_error = subprocess.CalledProcessError(1, "gh api")
    failed_upload = Mock(side_effect=[release_response(assets[1:], draft=True), upload_error])
    with patch.dict(sync.__globals__, api=failed_upload):
        try:
            sync(*args)
        except subprocess.CalledProcessError as error:
            expect(error, upload_error)
        else:
            message = "A failed upload passed asset verification"
            raise AssertionError(message)
    expect(failed_upload.call_count, 2)

    published = Mock(return_value=release_response(assets, draft=False))
    with patch.dict(sync.__globals__, api=published):
        sync(*args)
    published.assert_called_once_with(RELEASE)

    wrong_digest = dict(assets[0], digest="sha256:" + "0" * 64)
    incorrect_draft = Mock(
        side_effect=[
            release_response(assets[1:], draft=True),
            "",
            release_response([wrong_digest, *assets[1:]], draft=True),
        ]
    )
    incomplete_release = Mock(return_value=release_response(assets[1:], draft=False))
    for response in (incorrect_draft, incomplete_release):
        with patch.dict(sync.__globals__, api=response):
            try:
                sync(*args)
            except SystemExit as err:
                expect(str(err), f"Release assets are missing or have different SHA-256 digests: {first}")
            else:
                message = "Incomplete or mismatched release passed asset verification"
                raise AssertionError(message)
    incomplete_release.assert_called_once_with(RELEASE)


def release_response(assets: list[dict[str, Any]], *, draft: bool) -> str:
    """Build the release response returned by the REST fixture."""
    return json.dumps({"tag_name": TAG, "body": MARKER, "draft": draft, "assets": assets})


def badge_branches(readme: str) -> list[str]:
    """List the branches that the CI and coverage badges show."""
    return re.findall(r"(?m)^\[(?:ci|cov)-img\]: .*\bbranch[=/]([^/?&\s]+)", readme)


def expect_badges(repository: Path, revision: str, branch: str) -> None:
    """Require both badges of the README at a revision, or in the index when it is empty, to show the branch."""
    expect(badge_branches(run_git(repository, "show", f"{revision}:README.md")), [branch, branch])


def prepare_badges(repository: Path) -> None:
    """Run the step that points the README badges at master for a release."""
    action = yaml.safe_load((ROOT / ".github/actions/prepare-release/action.yml").read_text(encoding="utf-8"))
    step = next(step for step in action["runs"]["steps"] if step["name"] == "Point README badges at master")
    subprocess.run(["bash", "-euo", "pipefail", "-c", step["run"]], cwd=repository, check=True, capture_output=True)


def release_repository(root: Path) -> tuple[Path, str, str]:
    """Create a prepared release with a bare origin."""
    repository = root / "repo"
    repository.mkdir(parents=True)
    origin = root / "origin.git"
    run_git(root, "init", "--bare", str(origin))
    run_git(repository, "init")
    run_git(repository, "remote", "add", "origin", str(origin))

    hashes = repository / "nix/binary-hashes.nix"
    hashes.parent.mkdir()
    hashes.write_text("{}\n", encoding="utf-8")
    # The release steps have to find the badges of the real README, here as it is on develop.
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    (repository / "README.md").write_text(readme, encoding="utf-8")
    for helper in ("build/ci/check-release-promotion.sh", BADGES_SCRIPT, VERSION_SCRIPT):
        (repository / helper).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / helper, repository / helper)
    subprocess.run([sys.executable, BADGES_SCRIPT, "develop"], cwd=repository, check=True)
    run_git(repository, "add", ".")
    expect_badges(repository, "", "develop")
    run_git(repository, "commit", "-m", "Base")
    base = run_git(repository, "rev-parse", "HEAD").strip()
    run_git(repository, "push", "origin", "HEAD:refs/heads/stable")
    run_git(repository, "commit", "--allow-empty", "-m", f"chore(release): bump version to {VERSION}")
    prepared = run_git(repository, "rev-parse", "HEAD").strip()
    return repository, base, prepared


def test_recover_preparation(
    root: Path, jobs: dict[str, Any], build_steps: list[dict[str, Any]], prepare: dict[str, str], subject: str
) -> None:
    """Find the same prepared revision on a full rerun and refuse a conflicting tag."""
    repository, base, _ = release_repository(root)
    run_git(repository, "checkout", "--detach", base)
    branch = "release-prep-123-1"
    recovery_output = root / "recovery-output"
    recovery_env = isolated_env() | {
        "PREPARATION_SUBJECT": subject,
        "GITHUB_RUN_ID": "123",
        "GITHUB_SHA": base,
        "GITHUB_OUTPUT": str(recovery_output),
    }
    recovery_command = ["bash", "-euo", "pipefail", "-c", prepare["recover"]]
    subprocess.run(recovery_command, cwd=repository, env=recovery_env, check=True, capture_output=True)
    fresh = recovery_output.read_text(encoding="utf-8")
    expect(fresh, f"branch={branch}\n")

    (repository / "Cargo.toml").write_text(f'[workspace.package]\nversion = "{VERSION}"\n', encoding="utf-8")
    (repository / "Cargo.lock").touch()
    prepare_badges(repository)
    commit_output = root / "commit-output"
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", prepare["commit"]],
        cwd=repository,
        env=recovery_env | {"VERSION": VERSION, "TEMP_BRANCH": branch, "GITHUB_OUTPUT": str(commit_output)},
        check=True,
        capture_output=True,
    )
    prepared = run_git(repository, "rev-parse", "HEAD").strip()
    expect_badges(repository, prepared, "master")
    committed = dict(line.split("=", 1) for line in commit_output.read_text(encoding="utf-8").splitlines())
    verify_prepared_checkout(jobs, build_steps, fresh, prepared, commit_outputs=committed)
    recovery_output.unlink()
    subprocess.run(recovery_command, cwd=repository, env=recovery_env, check=True, capture_output=True)
    preparation = f"branch={branch}\nsha={prepared}\nversion={VERSION}\n"
    recovered = recovery_output.read_text(encoding="utf-8")
    expect(recovered, preparation)
    verify_prepared_checkout(jobs, build_steps, recovered, prepared, commit_outputs={})

    run_git(repository, "commit", "--allow-empty", "-m", "Record release hashes")
    run_git(repository, "push", "origin", "HEAD:refs/heads/release-stage-123")
    recovery_output.unlink()
    subprocess.run(recovery_command, cwd=repository, env=recovery_env, check=True, capture_output=True)
    recovered = recovery_output.read_text(encoding="utf-8")
    expect(recovered, f"{preparation}staged=true\n")
    verify_staged_routing(jobs, recovered)
    run_git(repository, "tag", TAG)
    recovery_output.unlink()
    subprocess.run(recovery_command, cwd=repository, env=recovery_env, check=True, capture_output=True)
    expect(recovery_output.read_text(encoding="utf-8"), f"{preparation}staged=true\ntagged=true\n")

    run_git(repository, "tag", "-f", TAG, prepared)
    conflict = subprocess.run(
        recovery_command,
        cwd=repository,
        env=recovery_env,
        check=False,
        capture_output=True,
        text=True,
    )
    expect(conflict.returncode, 1)
    expect(conflict.stdout.strip(), f"::error::Existing tag {TAG} does not match this release")


def test_regenerated_preparation(root: Path, available: str, verify: str) -> None:
    """Recognize live notes and reject a rebuilt preparation that changes the tree."""
    repository, base, _ = release_repository(root)
    hashes = repository / "nix/binary-hashes.nix"
    prepared_contents = "{ version = {}; }\n"
    hashes.write_text(prepared_contents, encoding="utf-8")
    run_git(repository, "commit", "--amend", "--no-edit", "-a")
    prepared = run_git(repository, "rev-parse", "HEAD").strip()
    run_git(repository, "checkout", "--detach", base)
    env = isolated_env() | {
        "GITHUB_OUTPUT": str(root / "notes-output"),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_RUN_ID": "123",
        "PREPARED_SHA": prepared,
    }
    output = root / "notes-output"
    stubs = 'gh() { printf "%s\\n" "$TEST_ARTIFACTS"; }\n'
    notes = {"name": "release-notes", "expired": False}
    for artifacts, expected in (([notes], "true"), ([dict(notes, expired=True)], "false"), ([], "false")):
        output.unlink(missing_ok=True)
        subprocess.run(
            ["bash", "-euo", "pipefail", "-c", stubs + available],
            env=env | {"TEST_ARTIFACTS": json.dumps([{"artifacts": artifacts}])},
            check=True,
            capture_output=True,
        )
        expect(output.read_text(encoding="utf-8"), f"available={expected}\n")
    command = ["bash", "-euo", "pipefail", "-c", verify]
    hashes.write_text(prepared_contents, encoding="utf-8")
    subprocess.run(command, cwd=repository, env=env, check=True, capture_output=True)
    hashes.write_text("# Unexpected change\n", encoding="utf-8")
    result = subprocess.run(command, cwd=repository, env=env, check=False, capture_output=True, text=True)
    expect(result.returncode, 1)
    expect("Regenerated preparation differs" in result.stdout, expected=True)


def test_stage_commit(root: Path, shell: str) -> None:
    """Reuse the same staged commit and refuse a conflicting public tag."""
    repository, _, prepared = release_repository(root)
    hashes = repository / "nix/binary-hashes.nix"
    output = root / "tag-output"
    env = isolated_env() | {"GITHUB_OUTPUT": str(output), "GITHUB_RUN_ID": "123", "RELEASE_TAG": TAG}
    command = ["bash", "-euo", "pipefail", "-c", shell]
    staged_ref = "refs/heads/release-stage-123"
    hashes.write_text("{ version = {}; }\n", encoding="utf-8")
    subprocess.run(command, cwd=repository, env=env, check=True, capture_output=True)
    staged = run_git(repository, "ls-remote", "origin", staged_ref).split()[0]
    expect(output.read_text(encoding="utf-8"), f"sha={staged}\ntagged=\n")
    expect(run_git(repository, "ls-remote", "--tags", "origin", TAG), "")

    run_git(repository, "checkout", "--detach", prepared)
    hashes.write_text("{ version = {}; }\n", encoding="utf-8")
    output.unlink()
    subprocess.run(command, cwd=repository, env=env, check=True, capture_output=True)
    expect(output.read_text(encoding="utf-8"), f"sha={staged}\ntagged=\n")
    expect(run_git(repository, "ls-remote", "origin", staged_ref).strip(), f"{staged}\t{staged_ref}")

    run_git(repository, "push", "origin", f"{prepared}:refs/tags/{TAG}")
    hashes.write_text("{ version = {}; }\n", encoding="utf-8")
    output.unlink()
    mismatch = subprocess.run(command, cwd=repository, env=env, check=False, capture_output=True, text=True)
    expect(mismatch.returncode, 1)
    expect(mismatch.stdout.strip(), "::error::Existing tag or staging ref does not match this release")
    expect(output.exists(), expected=False)


def test_release_identity(root: Path, shell: str) -> None:
    """Check the real draft selector against independent tag and marker mismatches."""
    output = root / "draft-output"
    env = isolated_env() | {
        "GITHUB_OUTPUT": str(output),
        "GITHUB_REPOSITORY": REPOSITORY,
        "RELEASE_TAG": TAG,
        "TAG_SHA": COMMIT,
        "TAGGED": "",
        "GITHUB_RUN_ID": "123",
        "PREPARED_SHA": "b" * 40,
    }
    release = {
        "id": RELEASE_ID,
        "tag_name": TAG,
        "body": f"{MARKER}\n<!-- hl-release-run: 123 {env['PREPARED_SHA']} -->",
        "draft": True,
        "prerelease": False,
        "target_commitish": COMMIT,
    }
    for candidate in (
        release,
        dict(release, body=""),
        dict(release, tag_name="v0.36.8"),
        dict(release, body=MARKER),
        dict(release, target_commitish="master"),
        dict(release, prerelease=True),
        dict(release, draft=False),
    ):
        output.unlink(missing_ok=True)
        stub = 'gh() { [[ "$2" == --paginate ]] && printf "%s\n" "$TEST_RELEASES"; }\n'
        result = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", stub + shell],
            env=env | {"TEST_RELEASES": json.dumps([[candidate]])},
            check=False,
            capture_output=True,
            text=True,
        )
        if candidate == release:
            result.check_returncode()
            expect(output.read_text(encoding="utf-8"), f"id={RELEASE_ID}\n")
        else:
            expect(result.returncode, 5)
            expect(output.exists(), expected=False)


def test_draft_creation(root: Path, shell: str) -> None:
    """Use the creation response even while the release list omits the draft."""
    notes = root / "release-notes"
    notes.mkdir()
    (notes / "RELEASE_NOTES.md").write_text("Release notes\n", encoding="utf-8")
    output = root / "create-draft-output"
    stubs = r"""
    gh() {
        if [[ "$*" == "api --paginate --slurp repos/$GITHUB_REPOSITORY/releases?per_page=100" ]]; then
            echo '[[]]'
        elif [[ "$1 $2" == "api repos/$GITHUB_REPOSITORY/releases" ]]; then
            shift 2
            local body= fields=() expected=(
                "-f tag_name=$RELEASE_TAG" "-f target_commitish=$TAG_SHA" "-f name=$RELEASE_TAG"
                "-F draft=true" "-f make_latest=false" "-F prerelease=$TEST_PRERELEASE"
            )
            while (( $# )); do
                if [[ "$1 $2" == "-F body=@"* && -z "$body" ]]; then
                    body=${2#body=@}
                else
                    fields+=("$1 $2")
                fi
                shift 2
            done
            diff <(printf '%s\n' "${expected[@]}" | sort) <(printf '%s\n' "${fields[@]}" | sort) || return 99
            cat "${body:?}" > "$RUNNER_TEMP/created-body"
            printf '%s\n' "$TEST_CREATED_RELEASE"
        else
            return 99
        fi
    }
    """
    env = isolated_env() | {
        "GITHUB_OUTPUT": str(output),
        "GITHUB_REPOSITORY": REPOSITORY,
        "TAG_SHA": COMMIT,
        "RUNNER_TEMP": str(root),
        "GITHUB_RUN_ID": "123",
        "PREPARED_SHA": "b" * 40,
        "TEST_CREATED_RELEASE": json.dumps({"id": RELEASE_ID}),
        "TAGGED": "",
    }
    command = ["bash", "-euo", "pipefail", "-c", stubs + shell]
    for tag, prerelease in ((TAG, "false"), (f"{TAG}-alpha.1", "true")):
        output.unlink(missing_ok=True)
        subprocess.run(
            command,
            env=env | {"RELEASE_TAG": tag, "TEST_PRERELEASE": prerelease},
            check=True,
            capture_output=True,
            text=True,
        )
        expect(output.read_text(encoding="utf-8"), f"id={RELEASE_ID}\n")
        expect(
            (root / "created-body").read_text(encoding="utf-8"),
            f"Release notes\n\n\n{MARKER}\n<!-- hl-release-run: 123 {env['PREPARED_SHA']} -->\n",
        )


def test_retry_history(root: Path, shell: str) -> None:
    """Recognize prior dispatch, finalization and cleanup across job history pages."""
    output = root / "history-output"
    command = [
        "bash",
        "-euo",
        "pipefail",
        "-c",
        'gh() { [[ "$2 $3" == "--paginate --slurp" ]] && printf "%s\\n" "$TEST_PAGES"; }\n' + shell,
    ]
    dispatch = {"name": "Trigger publish workflow to distribute release", "conclusion": "success"}
    finalized = {"name": "Finalize", "conclusion": "success", "run_attempt": 1, "steps": [dispatch]}
    cleanup = {"name": "Clean Up", "conclusion": "success", "run_attempt": 2}
    for jobs, expected in (
        ([dict(finalized, run_attempt=3), dict(cleanup, conclusion="failure")], ("false", "false", "false")),
        ([dict(finalized, conclusion="failure")], ("false", "false", "true")),
        ([finalized, cleanup], ("true", "true", "true")),
    ):
        output.unlink(missing_ok=True)
        env = isolated_env() | {
            "GITHUB_OUTPUT": str(output),
            "GITHUB_REPOSITORY": REPOSITORY,
            "GITHUB_RUN_ATTEMPT": "3",
            "GITHUB_RUN_ID": "123",
            "TEST_PAGES": json.dumps([{"jobs": []}, {"jobs": jobs}]),
        }
        subprocess.run(command, env=env, check=True, capture_output=True, text=True)
        fields = ("finalized", "cleaned", "dispatched")
        expect(
            output.read_text(encoding="utf-8").splitlines(), [f"{k}={v}" for k, v in zip(fields, expected, strict=True)]
        )


def test_stale_cleanup(root: Path, shell: str, subject: str) -> None:
    """Delete only an abandoned preparation and its own empty, untagged draft."""
    repository, base, prepared = release_repository(root)
    branch = "release-prep-321-1"
    ref = f"refs/heads/{branch}"
    stage_ref = "refs/heads/release-stage-321"
    run_git(repository, "commit", "--allow-empty", "-m", "Release hashes")
    staged = run_git(repository, "rev-parse", "HEAD").strip()
    events = root / "cleanup-events"
    stubs = r"""
    date() { echo 2026-11-01T00:00:00Z; }
    gh() {
        case "$*" in
            "api repos/$GITHUB_REPOSITORY/actions/runs/321") echo "$TEST_RUN" ;;
            "api --paginate --slurp repos/$GITHUB_REPOSITORY/actions/runs/321/artifacts?per_page=100")
                printf '[{"artifacts":[{"expired":%s}]}]\n' "$TEST_EXPIRED"
                ;;
            "api --paginate --slurp repos/$GITHUB_REPOSITORY/releases?per_page=100") echo "$TEST_DRAFTS" ;;
            "api repos/$GITHUB_REPOSITORY/releases/123") echo "$TEST_CURRENT_DRAFT" ;;
            "api --method DELETE repos/$GITHUB_REPOSITORY/releases/123") echo 123 >> "$EVENTS" ;;
            *) return 99 ;;
        esac
    }
    """
    draft = {
        "id": RELEASE_ID,
        "tag_name": TAG,
        "draft": True,
        "target_commitish": staged,
        "assets": [],
        "body": f"<!-- hl-release-commit: {staged} -->\n<!-- hl-release-run: 321 {prepared} -->",
    }
    unrelated = [
        dict(draft, id=456, body=MARKER),
        dict(draft, id=789, body="Legacy release notes", target_commitish="master"),
    ]
    run = {
        "path": ".github/workflows/release.yml",
        "event": "workflow_dispatch",
        "head_sha": base,
        "updated_at": "2026-10-01T00:00:00Z",
        "status": "completed",
    }
    for fields, expired, tagged, current, removed in (
        ({}, True, False, {}, True),
        ({}, False, False, {}, False),
        ({}, True, True, {}, False),
        ({}, True, False, {"assets": [{"name": "hl.tar.gz"}]}, False),
        ({}, True, False, {"draft": False}, False),
        ({}, True, False, {"target_commitish": "master"}, False),
        ({}, True, False, {"body": MARKER}, False),
        ({"status": "in_progress"}, True, False, {}, False),
        ({"updated_at": "2026-11-30T00:00:00Z"}, True, False, {}, False),
        ({"head_sha": COMMIT}, True, False, {}, False),
    ):
        run_git(repository, "push", "origin", f"{prepared}:{ref}", f"{staged}:{stage_ref}")
        if tagged:
            run_git(repository, "push", "origin", f"HEAD:refs/tags/{TAG}")
        events.unlink(missing_ok=True)
        env = isolated_env() | {
            "EVENTS": str(events),
            "GITHUB_REPOSITORY": REPOSITORY,
            "GITHUB_RUN_ID": "123",
            "PREPARATION_SUBJECT": subject,
            "TEST_RUN": json.dumps(run | fields),
            "TEST_EXPIRED": json.dumps(expired),
            "TEST_DRAFTS": json.dumps([[draft, *unrelated]]),
            "TEST_CURRENT_DRAFT": json.dumps(draft | current),
        }
        subprocess.run(
            ["bash", "-euo", "pipefail", "-c", stubs + shell], cwd=repository, env=env, check=True, capture_output=True
        )
        expect(run_git(repository, "ls-remote", "origin", ref).strip(), "" if removed else f"{prepared}\t{ref}")
        expect(
            run_git(repository, "ls-remote", "origin", stage_ref).strip(), "" if removed else f"{staged}\t{stage_ref}"
        )
        expect(events.exists(), removed)
        if removed:
            expect(events.read_text(encoding="utf-8"), f"{RELEASE_ID}\n")
        if tagged:
            run_git(repository, "push", "origin", "--delete", f"refs/tags/{TAG}")


def publication_repository(root: Path, target: str, stage_ref: str) -> tuple[Path, str, str, str, str]:
    """Set up release-line refs, the published Latest refs, and a staged commit."""
    repository, base, prepared = release_repository(root)
    run_git(repository, "push", "origin", f"{base}:refs/heads/{target}")
    latest = base
    if target.startswith("release/"):
        run_git(repository, "checkout", "--detach", base)
        run_git(repository, "commit", "--allow-empty", "-m", "Release from a newer line")
        latest = run_git(repository, "rev-parse", "HEAD").strip()
        run_git(repository, "checkout", "--detach", prepared)
    run_git(repository, "push", "origin", f"{latest}:refs/heads/master", f"{latest}:refs/tags/latest")
    (repository / "Cargo.toml").write_text(f'[workspace.package]\nversion = "{VERSION}"\n', encoding="utf-8")
    lock = f'[[package]]\nname = "hl"\nversion = "{VERSION}"\n'
    (repository / "Cargo.lock").write_text(lock, encoding="utf-8")
    prepare_badges(repository)
    run_git(repository, "add", ".")
    run_git(repository, "commit", "-m", "Release hashes")
    commit = run_git(repository, "rev-parse", "HEAD").strip()
    run_git(repository, "push", "origin", f"{commit}:{stage_ref}")
    return repository, base, prepared, commit, latest


def test_publication(
    root: Path, steps: tuple[str, str], target: str, version: str, *, change_live_helper: bool
) -> None:
    """Exercise atomic rejection and recovery after the pushed branches advance."""
    stage_ref = "refs/heads/release-stage-123"
    repository, base, prepared, commit, latest = publication_repository(root, target, stage_ref)
    tag = f"v{version}"
    tag_ref = f"refs/tags/{tag}"
    prerelease = "-" in version
    promote = target in {"stable", "develop"} and not prerelease
    branch_ref = f"refs/heads/{target}"
    attempts = root / "publication-attempts"
    stubs = r"""
    git() {
        if [[ -n "${ADVANCED_SHA:-}" && "$1" == ls-remote && "${5:-}" == refs/heads/release-stage-123 ]]; then
            command git --git-dir "$TEST_REMOTE" update-ref "$ADVANCED_REF" "$ADVANCED_SHA" "$TAG_SHA"
        fi
        if [[ "${FAIL_CLEANUP_LOOKUP:-false}" == true &&
              "$*" == "ls-remote --refs origin refs/heads/release-stage-123" ]]; then
            return 91
        fi
        command git "$@"
    }
    gh() {
        if [[ "$*" == "api $TEST_ENDPOINT" ]]; then
            printf '%s\n' "$RELEASE"
        elif [[ "$*" == "api --method PATCH $TEST_ENDPOINT -F draft=false -f make_latest=false --silent" ]]; then
            [[ "$(git ls-remote --refs origin "refs/tags/v$VERSION")" == "$TAG_SHA"$'\t'"refs/tags/v$VERSION" ]]
            echo publish >> "$ATTEMPTS"
            return "$PUBLISH_STATUS"
        elif [[ "$*" == "api --method PATCH $TEST_ENDPOINT -f make_latest=true --silent" ]]; then
            [[ "$TEST_LATEST" == true && "$(git ls-remote --refs origin refs/tags/latest | cut -f1)" == "$TAG_SHA" ]]
            echo promote >> "$ATTEMPTS"
            return "$PROMOTE_STATUS"
        else
            return 99
        fi
    }
    """
    release = {
        "tag_name": tag,
        "body": f"<!-- hl-release-commit: {commit} -->\n<!-- hl-release-run: 123 {prepared} -->",
        "target_commitish": commit,
        "prerelease": prerelease,
        "draft": True,
    }
    env = isolated_env() | {
        "ATTEMPTS": str(attempts),
        "VERSION": version,
        "TAG_SHA": commit,
        "RELEASE_ID": str(RELEASE_ID),
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_RUN_ID": "123",
        "PREPARED_SHA": prepared,
        "TARGET_BRANCH": target,
        "TEST_ENDPOINT": RELEASE,
        "TEST_LATEST": json.dumps(promote),
        "RELEASE": json.dumps(release),
    }
    upload, publish = steps
    command = ["bash", "-euo", "pipefail", "-c", stubs + publish]
    if change_live_helper:
        assert_prepared_promotion_policy(repository, command, env, base, prepared)
        return
    if target == "stable":
        assert_upload_gate(repository, upload, command, env, base)
        assert_master_promotion_gate(repository, command, env, base)
    hook = root / "origin.git/hooks/update"
    hook.write_text(f'#!/bin/sh\n[ "$1" != "{branch_ref}" ]\n', encoding="utf-8")
    hook.chmod(0o755)
    rejected = subprocess.run(
        command, cwd=repository, env=env | {"PUBLISH_STATUS": "0"}, check=False, capture_output=True, text=True
    )
    expect(rejected.returncode, 1)
    expect("hook declined" in rejected.stderr, expected=True)
    expect(attempts.exists(), expected=False)
    expect(run_git(repository, "ls-remote", "origin", tag_ref), "")
    for ref, sha in (
        (branch_ref, base),
        ("refs/heads/stable", base),
        ("refs/heads/master", latest),
        ("refs/tags/latest", latest),
    ):
        expect(run_git(repository, "ls-remote", "origin", ref).split()[0], sha)

    hook.unlink()
    if target == "stable":
        assert_post_push_verification(repository, command, env, base)
        expect(attempts.exists(), expected=False)
    unpublished = subprocess.run(
        command, cwd=repository, env=env | {"PUBLISH_STATUS": "1"}, check=False, capture_output=True
    )
    expect(unpublished.returncode, 1)
    expect(attempts.read_text(encoding="utf-8"), "publish\n")
    advance_stable = target == "stable" or (target == "develop" and not prerelease)
    # The stable case has rewound its branch to the release. On develop, the next version starts on top of stable.
    after_release = run_git(repository, "rev-parse", "HEAD^").strip() if target == "develop" else commit
    expected_refs = {
        tag_ref: commit,
        stage_ref: commit,
        "refs/heads/stable": after_release if advance_stable else base,
        "refs/heads/master": latest,
        "refs/tags/latest": latest,
    }
    for ref, sha in expected_refs.items():
        expect(run_git(repository, "ls-remote", "origin", ref).split()[0], sha)
    if target == "develop" and not prerelease:
        assert_develop_transition(repository, command, env, commit, branch_ref)
        expect(attempts.read_text(encoding="utf-8"), "publish\n")
    assert_publication_retry(repository, command, env, stage_ref, promote=promote)


def assert_prepared_promotion_policy(
    repository: Path, command: list[str], env: dict[str, str], base: str, prepared: str
) -> None:
    """A concurrent edit on the target must not change the scripts of the in-flight release."""
    run_git(repository, "checkout", "--detach", base)
    (repository / "build/ci/check-release-promotion.sh").write_text("exit 89\n", encoding="utf-8")
    for script in (BADGES_SCRIPT, VERSION_SCRIPT):
        (repository / script).write_text("raise SystemExit(89)\n", encoding="utf-8")
    run_git(repository, "commit", "-am", "Change the scripts for later releases")
    run_git(repository, "push", "origin", f"HEAD:refs/heads/{env['TARGET_BRANCH']}")
    run_git(repository, "checkout", "--detach", prepared)
    subprocess.run(
        command,
        cwd=repository,
        env=env | {"PUBLISH_STATUS": "0", "PROMOTE_STATUS": "0"},
        check=True,
        capture_output=True,
        text=True,
    )
    expect(Path(env["ATTEMPTS"]).read_text(encoding="utf-8"), "publish\npromote\n")
    expect(run_git(repository, "ls-remote", "origin", "refs/heads/master").split()[0], env["TAG_SHA"])


def assert_master_promotion_gate(repository: Path, command: list[str], env: dict[str, str], base: str) -> None:
    """The release check must refuse to publish while master has unmerged automation."""
    master_ref = "refs/heads/master"
    master = run_git(repository, "commit-tree", f"{base}^{{tree}}", "-p", base, "-m", "Master automation").strip()
    run_git(repository, "push", "origin", f"{master}:{master_ref}")
    rejected = subprocess.run(
        command, cwd=repository, env=env | {"PUBLISH_STATUS": "0"}, check=False, capture_output=True, text=True
    )
    expect(rejected.returncode, 1)
    expect("Merge master automation" in rejected.stderr, expected=True)
    expect(Path(env["ATTEMPTS"]).exists(), expected=False)
    expect(run_git(repository, "ls-remote", "origin", f"refs/tags/v{env['VERSION']}"), "")
    expect(run_git(repository, "ls-remote", "origin", "refs/heads/stable").split()[0], base)
    run_git(repository, "push", "--force", "origin", f"{base}:{master_ref}")


def assert_upload_gate(repository: Path, upload: str, command: list[str], env: dict[str, str], base: str) -> None:
    """The real upload step must block all public ref writes on verification failure."""
    verifier = repository / "scripts/verify-release-assets.py"
    verifier.write_text(
        """import os, sys
names = ("GITHUB_REPOSITORY", "RELEASE_ID", "RELEASE_TAG", "TAG_SHA")
temp = os.environ["RUNNER_TEMP"]
files = [f"{temp}/release-binaries", f"{temp}/release-asset-digests.json"]
sys.exit(87 if sys.argv[1:] == ["sync", *(os.environ[name] for name in names), *files] else 99)
""",
        encoding="utf-8",
    )
    failed = subprocess.run(
        [*command[:-1], f"(\n{upload}\n)\n{command[-1]}"],
        cwd=repository,
        env=env
        | {
            "RELEASE_TAG": f"v{env['VERSION']}",
            "RUNNER_TEMP": str(repository.parent),
            "PUBLISH_STATUS": "0",
            "PROMOTE_STATUS": "0",
        },
        check=False,
        capture_output=True,
    )
    expect(run_git(repository, "ls-remote", "origin", f"refs/tags/v{env['VERSION']}"), "")
    expect(run_git(repository, "ls-remote", "origin", "refs/heads/stable").split()[0], base)
    expect(Path(env["ATTEMPTS"]).exists(), expected=False)
    expect(failed.returncode, 87)


def assert_post_push_verification(repository: Path, command: list[str], env: dict[str, str], base: str) -> None:
    """A Git hook can change a branch after accepting the atomic push."""
    commit = env["TAG_SHA"]
    tag_ref = f"refs/tags/v{env['VERSION']}"
    branch_ref = f"refs/heads/{env['TARGET_BRANCH']}"
    hook = repository.parent / "origin.git/hooks/post-receive"
    hook.write_text(f"#!/bin/sh\ngit update-ref {branch_ref} {base}\n", encoding="utf-8")
    hook.chmod(0o755)
    result = subprocess.run(
        command, cwd=repository, env=env | {"PUBLISH_STATUS": "0"}, check=False, capture_output=True, text=True
    )
    hook.unlink()
    expect(result.returncode, 1)
    expect(f"Remote ref {branch_ref} differs from the atomic push" in result.stdout, expected=True)
    expect(run_git(repository, "rev-parse", "HEAD^").strip(), commit)
    expect_badges(repository, commit, "master")
    expect_badges(repository, "HEAD", "stable")
    expect(run_git(repository, "ls-remote", "origin", tag_ref).split()[0], commit)
    retry = subprocess.run(command, cwd=repository, env=env | {"PUBLISH_STATUS": "0"}, check=False, capture_output=True)
    expect(retry.returncode, 1)
    run_git(repository, "push", "origin", f"{commit}:{branch_ref}")
    assert_snapshot_fast_forward(repository, command, env, branch_ref)


def assert_snapshot_fast_forward(repository: Path, command: list[str], env: dict[str, str], branch_ref: str) -> None:
    """The retry can verify an advertised commit that was absent at the earlier fetch."""
    commit = env["TAG_SHA"]
    remote = repository.parent / "origin.git"
    tree = run_git(remote, "rev-parse", f"{commit}^{{tree}}").strip()
    advanced = run_git(remote, "commit-tree", tree, "-p", commit, "-m", "Concurrent fast-forward").strip()
    attempts = repository.parent / "concurrent-publication-attempts"
    result = subprocess.run(
        command,
        cwd=repository,
        env=env
        | {
            "ADVANCED_SHA": advanced,
            "ADVANCED_REF": branch_ref,
            "TEST_REMOTE": str(remote),
            "ATTEMPTS": str(attempts),
            "PUBLISH_STATUS": "87",
        },
        check=False,
        capture_output=True,
    )
    expect(result.returncode, 87)
    expect(attempts.read_text(encoding="utf-8"), "publish\n")
    expect(run_git(repository, "ls-remote", "origin", branch_ref).split()[0], advanced)
    run_git(repository, "push", "--force", "origin", f"{commit}:{branch_ref}")


def assert_develop_transition(
    repository: Path, command: list[str], env: dict[str, str], commit: str, branch_ref: str
) -> None:
    """Preserving the version tag alone cannot replace the next-minor transition."""
    transition = run_git(repository, "rev-parse", "HEAD").strip()
    expect(run_git(repository, "log", "-1", "--format=%s").strip(), "chore(release): start version 0.37.0-alpha.0")
    for name in ("Cargo.toml", "Cargo.lock"):
        expect('version = "0.37.0-alpha.0"\n' in run_git(repository, "show", f"HEAD:{name}"), expected=True)
    for revision, branch in ((commit, "master"), (f"{transition}^", "stable"), (transition, "develop")):
        expect_badges(repository, revision, branch)
    prior_stable = run_git(repository, "rev-parse", f"{env['PREPARED_SHA']}^").strip()
    for ref, accepted, rewind in (
        (branch_ref, transition, commit),
        ("refs/heads/stable", commit, prior_stable),
    ):
        run_git(repository, "push", "--force", "origin", f"{rewind}:{ref}")
        result = subprocess.run(
            command, cwd=repository, env=env | {"PUBLISH_STATUS": "0"}, check=False, capture_output=True, text=True
        )
        expect(result.returncode, 1)
        expect("Release-line updates are missing" in result.stdout, expected=True)
        run_git(repository, "push", "origin", f"{accepted}:{ref}")
    assert_snapshot_fast_forward(repository, command, env, "refs/heads/stable")


def assert_publication_retry(
    repository: Path, command: list[str], env: dict[str, str], stage_ref: str, *, promote: bool
) -> None:
    """Accept later fast-forwards and clean up matching staging refs after publication."""
    attempts = Path(env["ATTEMPTS"])
    branch_ref = f"refs/heads/{env['TARGET_BRANCH']}"
    run_git(repository, "commit", "--allow-empty", "-m", "Subsequent branch update")
    run_git(repository, "push", "origin", f"HEAD:{branch_ref}")
    before_retry = run_git(repository, "ls-remote", "--refs", "origin")
    retry = subprocess.run(
        command,
        cwd=repository,
        env=env | {"PUBLISH_STATUS": "0", "PROMOTE_STATUS": "1"},
        check=False,
        capture_output=True,
    )
    expect(retry.returncode, 1 if promote else 0)
    expected_attempts = "publish\npublish\n"
    expected = {ref: sha for sha, ref in map(str.split, before_retry.splitlines())}
    published = env | {"RELEASE": json.dumps(json.loads(env["RELEASE"]) | {"draft": False})}
    if promote:
        expected["refs/heads/master"] = env["TAG_SHA"]
        expected["refs/tags/latest"] = env["TAG_SHA"]
        expect(attempts.read_text(encoding="utf-8"), expected_attempts + "promote\n")
        expect(
            run_git(repository, "ls-remote", "--refs", "origin").splitlines(),
            [f"{sha}\t{ref}" for ref, sha in sorted(expected.items())],
        )
        subprocess.run(
            command, cwd=repository, env=published | {"PROMOTE_STATUS": "0"}, check=True, capture_output=True
        )
        expected_attempts += "promote\npromote\n"
    expect(attempts.read_text(encoding="utf-8"), expected_attempts)
    del expected[stage_ref]
    expect(
        run_git(repository, "ls-remote", "--refs", "origin").splitlines(),
        [f"{sha}\t{ref}" for ref, sha in sorted(expected.items())],
    )

    if not promote:
        assert_cleanup_lookup_failure(repository, command, published, stage_ref)
        for sha in (expected[branch_ref], env["TAG_SHA"]):
            run_git(repository, "push", "--force", "origin", f"{sha}:{stage_ref}")
            subprocess.run(command, cwd=repository, env=published, check=True, capture_output=True)
            expected_stage = "" if sha == env["TAG_SHA"] else f"{sha}\t{stage_ref}"
            expect(run_git(repository, "ls-remote", "origin", stage_ref).strip(), expected_stage)
        expect(attempts.read_text(encoding="utf-8"), expected_attempts)


def assert_cleanup_lookup_failure(repository: Path, command: list[str], env: dict[str, str], stage_ref: str) -> None:
    """Retry a failed remote lookup instead of treating it as an absent staging branch."""
    commit = env["TAG_SHA"]
    run_git(repository, "push", "origin", f"{commit}:{stage_ref}")
    result = subprocess.run(
        command, cwd=repository, env=env | {"FAIL_CLEANUP_LOOKUP": "true"}, check=False, capture_output=True
    )
    expect(result.returncode, 91)
    expect(run_git(repository, "ls-remote", "origin", stage_ref).strip(), f"{commit}\t{stage_ref}")


def retry_gate(condition: str, context: dict[str, Any]) -> bool:
    """Evaluate the workflow's comparisons and boolean operators using jq."""
    expression = (
        condition.replace("&&", "and")
        .replace("||", "or")
        .replace("!cancelled()", "(.cancelled | not)")
        .replace("'", '"')
    )
    expression = re.sub(
        r"\b(?:github|needs|steps)(?:\.[\w-]+)+",
        lambda match: "." + "".join(f"[{json.dumps(key)}]" for key in match[0].split(".")),
        expression,
    )
    result = subprocess.run(
        ["jq", expression],
        input=json.dumps(context),
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout) is True


def verify_staged_routing(jobs: dict[str, Any], recovery: str) -> None:
    """Follow the real workflow mapping from recovery output to job conditions."""
    values = dict(line.split("=", 1) for line in recovery.splitlines())
    mapping = jobs["prepare-release"]["outputs"]["staged"]
    output_name = mapping.removeprefix("${{ steps.recover.outputs.").removesuffix(" }}")
    context = {
        "cancelled": False,
        "needs": {
            "prepare-release": {"result": "success", "outputs": {"staged": values[output_name]}},
            "build": {"result": "skipped"},
        },
    }
    expect(retry_gate(jobs["build"]["if"], context), expected=False)
    expect(retry_gate(jobs["finalize-release"]["if"], context), expected=True)


def resolve_ref(ref: str, context: dict[str, Any]) -> str:
    """Resolve a literal ref or a workflow expression with dotted lookups and fallbacks."""
    if not ref.startswith("${{ "):
        return ref
    for lookup in ref.removeprefix("${{ ").removesuffix(" }}").split(" || "):
        value: Any = context
        for key in lookup.split("."):
            value = value.get(key, {})
        if value:
            return str(value)
    return ""


def verify_prepared_checkout(
    jobs: dict[str, Any],
    build_steps: list[dict[str, Any]],
    recovery: str,
    prepared: str,
    *,
    commit_outputs: dict[str, str],
) -> None:
    """Follow preparation outputs through the checkout refs used by Build and Finalize."""
    recovered = dict(line.split("=", 1) for line in recovery.splitlines())
    steps = {"recover": {"outputs": recovered}, "commit": {"outputs": commit_outputs}}
    mapping = jobs["prepare-release"]["outputs"]["prepared-sha"]
    sha = resolve_ref(mapping, {"steps": steps})
    expect(sha, prepared)
    context = {"needs": {"prepare-release": {"outputs": {"prepared-sha": sha}}}}

    build_ref = resolve_ref(jobs["build"]["with"]["ref"], context)
    expect(build_ref, prepared)
    build_checkout = next(
        step for step in reversed(build_steps) if step.get("uses", "").startswith("actions/checkout@")
    )
    build_context = {"inputs": {"ref": build_ref}, "github": {"sha": COMMIT}}
    expect(resolve_ref(build_checkout["with"]["ref"], build_context), prepared)

    finalize = jobs["finalize-release"]["steps"]
    finalize_checkout = next(step for step in finalize if step.get("uses", "").startswith("actions/checkout@"))
    expect(resolve_ref(finalize_checkout["with"]["ref"], context), prepared)


def test_retry_routing(jobs: dict[str, Any]) -> None:
    """Route reruns according to the tagged, finalized, dispatched and cleaned outcomes."""
    for tagged, staged, finalized, cleaned, build_result, cancelled, expected in (
        (False, False, False, False, "success", False, (True, True, True)),
        (False, True, False, False, "skipped", False, (False, True, True)),
        (True, False, False, False, "skipped", False, (False, True, True)),
        (False, False, False, False, "failure", False, (True, False, False)),
        (False, False, True, False, "skipped", False, (False, False, True)),
        (False, False, True, True, "skipped", False, (False, False, False)),
        (True, True, False, False, "skipped", True, (False, False, False)),
    ):
        context = {
            "cancelled": cancelled,
            "needs": {
                "prepare-release": {
                    "result": "success",
                    "outputs": {
                        name: json.dumps(value)
                        for name, value in (
                            ("tagged", tagged),
                            ("staged", staged),
                            ("finalized", finalized),
                            ("cleaned", cleaned),
                        )
                    },
                },
                "build": {"result": build_result},
                "finalize-release": {"result": "success" if expected[1] else "skipped"},
            },
        }
        expect(
            tuple(retry_gate(jobs[name]["if"], context) for name in ("build", "finalize-release", "cleanup")), expected
        )
    prepare_history = next(step for step in jobs["prepare-release"]["steps"] if step.get("id") == "history")
    finalize_history = next(step for step in jobs["finalize-release"]["steps"] if step.get("id") == "history")
    expect(prepare_history, finalize_history)
    finalization = jobs["finalize-release"]["steps"][1:]
    for history, should_finalize, should_dispatch in (
        ({}, True, True),
        ({"finalized": "false", "dispatched": "false"}, True, True),
        ({"finalized": "false", "dispatched": "true"}, True, False),
        ({"finalized": "true", "dispatched": "true"}, False, False),
    ):
        context = {
            "github": {"ref_name": "develop"},
            "steps": {"history": {"outputs": history}},
        }
        for step in finalization:
            dispatches = "HUB_TOKEN" in step.get("env", {}) or step.get("id") == "generate-hub-token"
            expect(retry_gate(step["if"], context), should_dispatch if dispatches else should_finalize)


def test_notes_routing(steps: list[dict[str, Any]]) -> None:
    """Regenerate missing notes on an untagged retry without rewriting the branch."""
    gates = {step["name"]: step.get("if", "") for step in steps}
    names = (
        "Check for the staged release notes",
        "Prepare release",
        "Check regenerated preparation",
        "Stage release notes",
        "Commit version update",
    )
    order = [list(gates).index(name) for name in names]
    expect(order, sorted(order))
    for sha, tagged, available, expected in (
        ("", "", "", (False, True, False, True, True)),
        (COMMIT, "", "true", (True, False, False, False, False)),
        (COMMIT, "", "false", (True, True, True, True, False)),
        (COMMIT, "true", "", (False, False, False, False, False)),
    ):
        context = {
            "steps": {
                "history": {"outputs": {"finalized": ""}},
                "recover": {"outputs": {"sha": sha, "tagged": tagged}},
                "notes": {"outputs": {"available": available}},
                "prepare": {"outcome": "success" if expected[1] else "skipped"},
            },
        }
        expect(tuple(retry_gate(gates[name], context) for name in names), expected)


def test_workflow(root: Path) -> None:
    """Keep both release gates ahead of their respective remote writes."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    preparation = jobs["prepare-release"]
    subject = preparation["env"]["PREPARATION_SUBJECT"]
    test_credentials(jobs)
    test_retry_routing(jobs)
    test_notes_routing(preparation["steps"])
    steps = jobs["finalize-release"]["steps"]
    stage_notes = next(step for step in preparation["steps"] if step["name"] == "Stage release notes")
    download_notes = next(step for step in steps if step["name"] == "Download staged release notes")
    expect(stage_notes["with"]["name"], download_notes["with"]["name"])
    names = [step["name"] for step in steps]
    test_prepared_changes(root / "prepared", next(step for step in steps if step["name"] == CHECK))
    # No script of the prepared commit runs before the check of it.
    expect(any("scripts/" in step.get("run", "") for step in steps[: names.index(CHECK)]), expected=False)
    gates = [
        "Generate GitHub App Token for action-hub",
        CHECK,
        "Verify staged assets and generate Nix binary hashes",
        "Stage and verify the release commit",
        "Find or create the draft for the verified commit",
        "Upload and verify the release archives",
        "Advance and verify release refs before publishing",
    ]
    indices = [names.index(gate) for gate in gates]
    expect(indices, sorted(indices))
    prepare = {step["id"]: step["run"] for step in preparation["steps"] if "run" in step and "id" in step}
    recovery_root = root / "recover"
    recovery_root.mkdir()
    build = yaml.safe_load((ROOT / jobs["build"]["uses"]).read_text(encoding="utf-8"))
    test_recover_preparation(recovery_root, jobs, build["jobs"]["build"]["steps"], prepare, subject)
    regenerated_root = root / "regenerated"
    regenerated_root.mkdir()
    verify = next(step["run"] for step in preparation["steps"] if step["name"] == "Check regenerated preparation")
    test_regenerated_preparation(regenerated_root, prepare["notes"], verify)
    test_stage_commit(root, steps[indices[3]]["run"])
    test_release_identity(root, steps[indices[4]]["run"])
    test_draft_creation(root, steps[indices[4]]["run"])
    test_retry_history(root, prepare["history"])
    cleanup_root = root / "cleanup"
    cleanup_root.mkdir()
    cleanup = next(step["run"] for step in preparation["steps"] if step["name"] == "Remove stale release preparation")
    test_stale_cleanup(cleanup_root, cleanup, subject)
    publication = (steps[indices[5]]["run"], steps[indices[6]]["run"])
    test_publication(root / "stable-publication", publication, "stable", VERSION, change_live_helper=False)
    for target in ("stable", "develop"):
        test_publication(root / f"prepared-scripts-{target}", publication, target, VERSION, change_live_helper=True)
    test_publication(root / "develop-publication", publication, "develop", VERSION, change_live_helper=False)
    test_publication(
        root / "prerelease-publication", publication, "develop", f"{VERSION}-alpha.1", change_live_helper=False
    )
    test_publication(root / "older-publication", publication, "release/0.36", VERSION, change_live_helper=False)


def main() -> None:
    """Check publication gates using generated archives and mocked GitHub responses."""
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        test_workflow(root)
        directory = root / "archives"
        directory.mkdir()
        manifest = directory.parent / "manifest.json"
        digests = test_staging(directory, manifest)
        test_uploads(directory, manifest, digests)
        test_nix_format()
        test_released_schemas(root / "released-schemas")
        test_next_version(root / "next-version")


if __name__ == "__main__":
    main()
