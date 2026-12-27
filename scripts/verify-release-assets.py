#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Record the staged release's digests and verify the uploaded archives."""

import argparse
import base64
import gzip
import hashlib
import json
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def check_archive(path: Path) -> None:
    """Require the packaged binary and validate the compression stream."""
    try:
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                has_binary = any(
                    PurePosixPath(entry.filename).name == "hl.exe" and entry.file_size for entry in archive.infolist()
                )
                if has_binary and archive.testzip() is None:
                    return
        else:
            with gzip.open(path, "rb") as stream, tarfile.open(fileobj=stream, mode="r|") as archive:
                has_binary = False
                # Advancing through every member makes tarfile read its declared payload.
                for entry in archive:
                    if entry.name == "hl" and entry.isfile() and entry.size:
                        has_binary = True
                # Reading to EOF checks the gzip trailer even when tar stops at its end marker.
                while stream.read(1024 * 1024):
                    pass
                if has_binary:
                    return
    except (OSError, EOFError, tarfile.TarError, zipfile.BadZipFile) as error:
        sys.exit(f"Invalid release archive {path.name}: {error}")
    sys.exit(f"Invalid release archive {path.name}: missing or corrupt binary")


def nix_expression(version: str, hashes: dict[str, str]) -> str:
    """Write the hashes of a version as nixfmt formats them."""
    lines = "".join(f'    "{name}" = "{digest}";\n' for name, digest in sorted(hashes.items()))
    return f'{{\n  "{version}" = {{\n{lines}  }};\n}}\n'


def stage(directory: Path, version: str, manifest: Path) -> None:
    """Verify the archives of the build matrix, read as JSON, and write the release digests and print the Nix ones."""
    matrix = json.load(sys.stdin)
    asset_by_target = {entry["name"]: entry["asset"] for entry in matrix["include"]}
    expected = {asset_by_target[target] for target in matrix["name"]}
    if not expected or len(expected) != len(matrix["name"]):
        sys.exit("Release build matrix must produce a distinct archive for each target")

    archives = {entry.name for entry in directory.iterdir() if entry.is_file()}
    if archives != expected:
        sys.exit(
            f"Staged release assets differ from the matrix. Missing: {sorted(expected - archives)}. "
            f"Unexpected: {sorted(archives - expected)}."
        )

    nix_assets = set(json.loads((ROOT / "nix/binary-assets.json").read_text(encoding="utf-8")).values())
    if not nix_assets or nix_assets - expected:
        sys.exit("Nix binary assets must be a nonempty subset of the release build matrix")

    digests = {}
    hashes = {}
    for name in sorted(expected):
        path = directory / name
        check_archive(path)
        with path.open("rb") as archive:
            checksum = hashlib.file_digest(archive, "sha256")
        digests[name] = "sha256:" + checksum.hexdigest()
        if name in nix_assets:
            hashes[name] = "sha256-" + base64.b64encode(checksum.digest()).decode("ascii")

    manifest.write_text(json.dumps(digests), encoding="utf-8")
    print(nix_expression(version, hashes), end="")


def api(*args: str) -> str:
    """Call GitHub through the CLI with the workflow's token."""
    return subprocess.run(["gh", "api", *args], check=True, text=True, stdout=subprocess.PIPE).stdout


def get_assets(
    endpoint: str, tag: str, commit: str, expected: dict[str, str]
) -> tuple[bool, dict[str, dict[str, Any]]]:
    """Read the identified release and reject ambiguous or unexpected assets."""
    release = json.loads(api(endpoint))
    if release["tag_name"] != tag or f"<!-- hl-release-commit: {commit} -->" not in (release["body"] or ""):
        sys.exit(f"Release does not match the verified tag and commit: {tag} at {commit}")
    assets = {asset["name"]: asset for asset in release["assets"]}
    if len(assets) != len(release["assets"]):
        sys.exit("Release has duplicate asset names")
    if extras := assets.keys() - expected.keys():
        sys.exit(f"Release has unexpected assets: {', '.join(sorted(extras))}")
    return release["draft"], assets


def matches(asset: dict[str, Any], digest: str) -> bool:
    """Recognize a completed upload of the expected bytes."""
    return asset.get("state") == "uploaded" and asset.get("digest") == digest


def sync(repository: str, release_id: int, identity: tuple[str, str], directory: Path, manifest: Path) -> None:
    """Upload missing or mismatched assets to this draft and check all digests."""
    expected: dict[str, str] = json.loads(manifest.read_text(encoding="utf-8"))
    endpoint = f"repos/{repository}/releases/{release_id}"
    tag, commit = identity
    draft, assets = get_assets(endpoint, tag, commit, expected)
    if draft:
        for name, digest in expected.items():
            existing = assets.get(name, {})
            if matches(existing, digest):
                continue
            if existing:
                api("--method", "DELETE", f"repos/{repository}/releases/assets/{existing['id']}")
            api(
                "--method",
                "POST",
                "--header",
                "Content-Type: application/octet-stream",
                "--input",
                str(directory / name),
                f"https://uploads.github.com/{endpoint}/assets?name={name}",
            )
        _, assets = get_assets(endpoint, tag, commit, expected)

    if mismatches := [name for name, digest in expected.items() if not matches(assets.get(name, {}), digest)]:
        sys.exit(f"Release assets are missing or have different SHA-256 digests: {', '.join(mismatches)}")


def main() -> None:
    """Stage local archives or synchronize an identified draft release."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    staging = commands.add_parser("stage")
    staging.add_argument("version")
    upload = commands.add_parser("sync")
    upload.add_argument("repository")
    upload.add_argument("release_id", type=int)
    upload.add_argument("tag")
    upload.add_argument("commit")
    for command in (staging, upload):
        command.add_argument("directory", type=Path)
        command.add_argument("manifest", type=Path)
    args = parser.parse_args()
    if args.command == "stage":
        stage(args.directory, args.version, args.manifest)
    else:
        sync(args.repository, args.release_id, (args.tag, args.commit), args.directory, args.manifest)


if __name__ == "__main__":
    main()
