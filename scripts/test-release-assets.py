#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.4", "types-pyyaml==6.0.12.20261206"]
# ///
"""Check staged release verification and retry behavior with local fixtures."""

import base64
import gzip
import hashlib
import io
import json
import re
import runpy
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import Mock, call, patch

import yaml
from lib.git import isolated_env, run_git

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/verify-release-assets.py"
REPOSITORY = "pamburus/hl"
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
    """Run the staging command used in the release workflow."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), "stage", VERSION, str(directory), str(manifest)],
        check=False,
        capture_output=True,
        text=True,
    )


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
    nix_hashes = {name: "sha256-" + base64.b64encode(checksums[name].digest()).decode() for name in nix_assets}
    expect(json.loads(result.stdout), {VERSION: nix_hashes})
    expect(json.loads(manifest.read_text(encoding="utf-8")), expected)
    return expected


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


def release_repository(root: Path) -> tuple[Path, str, str]:
    """Create a prepared release with a bare origin."""
    repository = root / "repo"
    repository.mkdir()
    origin = root / "origin.git"
    run_git(root, "init", "--bare", str(origin))
    run_git(repository, "init")
    run_git(repository, "remote", "add", "origin", str(origin))

    hashes = repository / "nix/binary-hashes.nix"
    hashes.parent.mkdir()
    hashes.write_text("{}\n", encoding="utf-8")
    run_git(repository, "add", ".")
    run_git(repository, "commit", "-m", "Base")
    base = run_git(repository, "rev-parse", "HEAD").strip()
    run_git(repository, "push", "origin", "HEAD:refs/heads/stable")
    run_git(repository, "commit", "--allow-empty", "-m", f"chore(release): bump version to {VERSION}")
    prepared = run_git(repository, "rev-parse", "HEAD").strip()
    return repository, base, prepared


def test_recover_preparation(root: Path, recover: str, subject: str) -> None:
    """Find the same prepared revision on a full rerun and refuse a conflicting tag."""
    repository, base, prepared = release_repository(root)
    branch = "release-prep-123-1"
    recovery_output = root / "recovery-output"
    recovery_env = isolated_env() | {
        "PREPARATION_SUBJECT": subject,
        "GITHUB_RUN_ID": "123",
        "GITHUB_SHA": base,
        "GITHUB_OUTPUT": str(recovery_output),
    }
    recovery_command = ["bash", "-euo", "pipefail", "-c", recover]
    subprocess.run(recovery_command, cwd=repository, env=recovery_env, check=True, capture_output=True)
    expect(recovery_output.read_text(encoding="utf-8"), f"branch={branch}\n")
    run_git(repository, "push", "origin", f"HEAD:refs/heads/{branch}")
    recovery_output.unlink()
    subprocess.run(recovery_command, cwd=repository, env=recovery_env, check=True, capture_output=True)
    preparation = f"branch={branch}\nsha={prepared}\nversion={VERSION}\n"
    expect(recovery_output.read_text(encoding="utf-8"), preparation)

    run_git(repository, "commit", "--allow-empty", "-m", "Record release hashes")
    run_git(repository, "tag", TAG)
    recovery_output.unlink()
    subprocess.run(recovery_command, cwd=repository, env=recovery_env, check=True, capture_output=True)
    expect(recovery_output.read_text(encoding="utf-8"), f"{preparation}tagged=true\n")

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


def test_tag_step(root: Path, shell: str) -> None:
    """Run the tag step against a bare remote, including an externally moved tag."""
    repository, base, prepared = release_repository(root)
    hashes = repository / "nix/binary-hashes.nix"
    output = root / "tag-output"
    env = isolated_env() | {"GITHUB_OUTPUT": str(output), "RELEASE_TAG": TAG, "TARGET_BRANCH": "stable"}
    command = ["bash", "-euo", "pipefail", "-c", shell]
    hashes.write_text("{ version = {}; }\n", encoding="utf-8")
    subprocess.run(command, cwd=repository, env=env, check=True, capture_output=True)
    tagged = run_git(repository, "rev-parse", TAG).strip()
    expect(output.read_text(encoding="utf-8"), f"sha={tagged}\n")
    run_git(repository, "checkout", "--detach", prepared)
    hashes.write_text("{ version = {}; }\n", encoding="utf-8")
    run_git(repository, "push", "--force", "origin", f"{prepared}:refs/tags/{TAG}")
    output.unlink()
    mismatch = subprocess.run(command, cwd=repository, env=env, check=False, capture_output=True, text=True)
    expect(mismatch.returncode, 1)
    expect(mismatch.stdout.strip(), f"::error::Remote tag {TAG} does not point to {tagged}")
    expect(output.exists(), expected=False)

    run_git(repository, "restore", "--staged", "--worktree", "nix/binary-hashes.nix")
    run_git(repository, "checkout", "--detach", base)
    hashes.write_text("{ other_version = {}; }\n", encoding="utf-8")
    run_git(repository, "commit", "-am", "Conflicting stable update")
    run_git(repository, "push", "origin", "HEAD:refs/heads/stable")
    run_git(repository, "checkout", "--detach", prepared)
    hashes.write_text("{ version = {}; }\n", encoding="utf-8")
    new_tag = "v0.36.8"
    conflict = subprocess.run(
        command,
        cwd=repository,
        env=env | {"RELEASE_TAG": new_tag},
        check=False,
        capture_output=True,
        text=True,
    )
    expect(conflict.returncode, 1)
    expect(conflict.stdout.splitlines()[-1], f"::error::Release {new_tag} cannot be merged into stable")
    expect(run_git(repository, "ls-remote", "--tags", "origin", new_tag), "")
    expect(output.exists(), expected=False)


def test_release_identity(root: Path, shell: str) -> None:
    """Check the real draft selector against independent tag and marker mismatches."""
    output = root / "draft-output"
    env = isolated_env() | {
        "GITHUB_OUTPUT": str(output),
        "GITHUB_REPOSITORY": REPOSITORY,
        "RELEASE_TAG": TAG,
        "TAG_SHA": COMMIT,
    }
    release = {"id": RELEASE_ID, "tag_name": TAG, "body": MARKER, "draft": True}
    for candidate in (
        release,
        dict(release, body=""),
        dict(release, tag_name="v0.36.8"),
        dict(release, tag_name="v0.36.8", draft=False),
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
        "target_commitish": COMMIT,
        "assets": [],
        "body": f"{MARKER}\n<!-- hl-release-run: 321 {prepared} -->",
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
        run_git(repository, "push", "origin", f"HEAD:{ref}")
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
        expect(events.exists(), removed)
        if removed:
            expect(events.read_text(encoding="utf-8"), f"{RELEASE_ID}\n")
        if tagged:
            run_git(repository, "push", "origin", "--delete", f"refs/tags/{TAG}")


def test_publication(root: Path, shell: str) -> None:
    """Keep release branches and Latest behind their respective gates."""
    events = root / "release-events"
    stubs = r"""
    gh() {
        if [[ "$2" == --method ]]; then
            [[ "$3" == PATCH && "$4" == "$TEST_ENDPOINT" ]] || return 99
            case " $* " in
                *" -f make_latest=false "*)
                    [[ " $* " == *" -F draft=false "* ]] || return 94
                    echo publish >> "$EVENTS"
                    if [[ "$PUBLISH_STATUS" == 0 ]]; then PUBLIC=true; fi
                    return "$PUBLISH_STATUS"
                    ;;
                *" -f make_latest=true "*)
                    [[ "$PUBLIC" == true ]] || return 98
                    echo promote >> "$EVENTS"
                    ;;
                *) return 97 ;;
            esac
        else
            [[ "$2" == "$TEST_ENDPOINT" ]] || return 96
            printf '%s\n' "$RELEASE"
        fi
    }
    git() {
        case "$1 $2" in
            "merge-base --is-ancestor")
                case "$3" in
                    v*) return 1 ;;
                    origin/stable) return "$STABLE_DIVERGED" ;;
                    refs/tags/latest) return "${OLDER_RELEASE:-0}" ;;
                esac
                ;;
            "push --dry-run") echo dry-run >> "$EVENTS" ;;
            "push --atomic")
                [[ "$PUBLIC" == true ]] || return 95
                if [[ "$4" == +refs/tags/latest ]]; then
                    echo latest-refs >> "$EVENTS"
                else
                    echo push >> "$EVENTS"
                    return "$PUSH_STATUS"
                fi
                ;;
        esac
    }
    """
    release = {"tag_name": TAG, "body": MARKER, "prerelease": False, "draft": True}
    env = isolated_env() | {
        "EVENTS": str(events),
        "VERSION": VERSION,
        "TAG_SHA": COMMIT,
        "RELEASE_ID": str(RELEASE_ID),
        "GITHUB_REPOSITORY": REPOSITORY,
        "TEST_ENDPOINT": RELEASE,
    }
    command = ["bash", "-euo", "pipefail", "-c", stubs + shell]
    for publish_status, push_status, expected in (
        (1, 0, ["dry-run", "publish"]),
        (0, 1, ["dry-run", "publish", "push"]),
        (0, 0, ["dry-run", "publish", "push", "latest-refs", "promote"]),
    ):
        events.unlink(missing_ok=True)
        result = subprocess.run(
            command,
            env=env
            | {
                "TARGET_BRANCH": "stable",
                "RELEASE": json.dumps(release),
                "PUBLIC": "false",
                "PUBLISH_STATUS": str(publish_status),
                "PUSH_STATUS": str(push_status),
            },
            check=False,
            capture_output=True,
            text=True,
        )
        expect(result.returncode, publish_status or push_status)
        expect(events.read_text(encoding="utf-8").splitlines(), expected)
        if push_status:
            expect("Recovering after the release refs change" in result.stdout, expected=True)

    events.unlink()
    retry = subprocess.run(
        command,
        env=env
        | {
            "TARGET_BRANCH": "stable",
            "RELEASE": json.dumps(dict(release, draft=False)),
            "PUBLIC": "true",
            "PUSH_STATUS": "0",
        },
        check=False,
        capture_output=True,
        text=True,
    )
    retry.check_returncode()
    expect(events.read_text(encoding="utf-8").splitlines(), ["dry-run", "push", "latest-refs", "promote"])

    events.unlink()
    subprocess.run(
        command,
        env=env
        | {
            "TARGET_BRANCH": "release/0.36",
            "RELEASE": json.dumps(release),
            "PUBLIC": "false",
            "PUBLISH_STATUS": "0",
            "PUSH_STATUS": "0",
            "OLDER_RELEASE": "1",
        },
        check=True,
        capture_output=True,
        text=True,
    )
    expect(events.read_text(encoding="utf-8").splitlines(), ["dry-run", "publish", "push"])

    for draft in (True, False):
        events.unlink(missing_ok=True)
        result = subprocess.run(
            command,
            env=env
            | {
                "TARGET_BRANCH": "develop",
                "RELEASE": json.dumps(dict(release, draft=draft)),
                "PUBLIC": str(not draft).lower(),
                "STABLE_DIVERGED": "1",
            },
            check=False,
            capture_output=True,
            text=True,
        )
        expect(result.returncode, 1)
        expect("Recovering after the release refs change" in result.stdout, expected=True)
        expect(events.exists(), expected=False)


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


def test_retry_routing(jobs: dict[str, Any]) -> None:
    """Route reruns according to the tagged, finalized, dispatched and cleaned outcomes."""
    for tagged, finalized, cleaned, build_result, cancelled, expected in (
        (False, False, False, "success", False, (True, True, True)),
        (True, False, False, "skipped", False, (False, True, True)),
        (False, False, False, "failure", False, (True, False, False)),
        (False, True, False, "skipped", False, (False, False, True)),
        (False, True, True, "skipped", False, (False, False, False)),
        (True, False, False, "skipped", True, (False, False, False)),
    ):
        context = {
            "cancelled": cancelled,
            "needs": {
                "prepare-release": {
                    "result": "success",
                    "outputs": {
                        name: json.dumps(value)
                        for name, value in (("tagged", tagged), ("finalized", finalized), ("cleaned", cleaned))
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
        expect(
            [retry_gate(step["if"], context) for step in finalization],
            [should_finalize] * (len(finalization) - 1) + [should_dispatch],
        )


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
    test_retry_routing(jobs)
    test_notes_routing(preparation["steps"])
    steps = jobs["finalize-release"]["steps"]
    stage_notes = next(step for step in preparation["steps"] if step["name"] == "Stage release notes")
    download_notes = next(step for step in steps if step["name"] == "Download staged release notes")
    expect(stage_notes["with"]["name"], download_notes["with"]["name"])
    names = [step["name"] for step in steps]
    gates = [
        "Verify staged assets and generate Nix binary hashes",
        "Push and verify the release tag",
        "Find or create the release for the verified tag",
        "Upload and verify the release archives",
        "Publish release and advance release branches",
    ]
    indices = [names.index(gate) for gate in gates]
    expect(indices, sorted(indices))
    prepare = {step["id"]: step["run"] for step in preparation["steps"] if "run" in step and "id" in step}
    recovery_root = root / "recover"
    recovery_root.mkdir()
    test_recover_preparation(recovery_root, prepare["recover"], subject)
    regenerated_root = root / "regenerated"
    regenerated_root.mkdir()
    verify = next(step["run"] for step in preparation["steps"] if step["name"] == "Check regenerated preparation")
    test_regenerated_preparation(regenerated_root, prepare["notes"], verify)
    test_tag_step(root, steps[indices[1]]["run"])
    test_release_identity(root, steps[indices[2]]["run"])
    test_draft_creation(root, steps[indices[2]]["run"])
    test_retry_history(root, prepare["history"])
    cleanup_root = root / "cleanup"
    cleanup_root.mkdir()
    cleanup = next(step["run"] for step in preparation["steps"] if step["name"] == "Remove stale release preparation")
    test_stale_cleanup(cleanup_root, cleanup, subject)
    test_publication(root, steps[indices[4]]["run"])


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


if __name__ == "__main__":
    main()
