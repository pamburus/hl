#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.4", "types-pyyaml==6.0.12.20250915"]
# ///
"""Exercise the Cross installer with local archives and a stub source build."""

import hashlib
import os
import re
import subprocess
import tarfile
import tempfile
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/build.yml"
STUBS = r"""
# Older macOS versions provide shasum instead of sha256sum.
if ! command -v sha256sum >/dev/null; then
    sha256sum() { shasum -a 256 "$@"; }
fi
uname() { [[ "$1" != -s ]] && echo "$TEST_ARCH" || echo Linux; }
curl() {
    printf '%s\n' "${@: -1}" > "$CARGO_HOME/download"
    cp "$TEST_ARCHIVE" "${@: -2:1}"
}
tar() {
    printf 'extract\n' >> "$CARGO_HOME/extraction"
    command tar "$@"
}
cargo() { printf '%s\n' "$@" > "$CARGO_HOME/source-install"; }
"""


def expect(actual: object, expected: object, case: str) -> None:
    """Report a failed comparison with its installer case."""
    if actual != expected:
        message = f"{case}: expected {expected!r}, got {actual!r}"
        raise AssertionError(message)


def main() -> None:
    """Check both installation paths without reaching the network or crates.io."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["build"]["steps"]
    step = next(step for step in steps if step.get("name") == "Install Cross")
    script: str = step["run"]
    version: str = step["env"]["CROSS_VERSION"]

    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        archive = root / "fixture.tar.gz"
        with tarfile.open(archive, "w:gz") as bundle:
            for name in ("cross", "cross-util"):
                payload = root / name
                payload.write_text(f"fixture for {name}\n", encoding="utf-8")
                bundle.add(payload, arcname=name)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        verified_script, replacements = re.subn(r"(?m)^(\s*digest=)[0-9a-f]{64}$", rf"\g<1>{digest}", script)
        expect(replacements, 1, "digest pin")

        for case, installer, arch, filename, rehearsal in (
            ("verified", verified_script, "x86_64", archive, "true"),
            ("mismatch", script, "x86_64", archive, "true"),
            ("unavailable", verified_script, "x86_64", root / "missing", "true"),
            ("unsupported", verified_script, "aarch64", archive, "true"),
            ("unpinned-version", verified_script, "x86_64", archive, "true"),
            ("publishing", verified_script, "x86_64", archive, "false"),
        ):
            install_version = "0.0.0" if case == "unpinned-version" else version
            cargo_home = root / case
            cargo_home.mkdir()
            github_env = cargo_home / "github-env"
            result = subprocess.run(
                ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", STUBS + installer],
                env=os.environ
                | {
                    "CARGO_HOME": str(cargo_home),
                    "CROSS_VERSION": install_version,
                    "GITHUB_ENV": str(github_env),
                    "REHEARSAL": rehearsal,
                    "TEST_ARCH": arch,
                    "TEST_ARCHIVE": str(filename),
                },
                capture_output=True,
                text=True,
                check=False,
            )
            expect(result.returncode, 0, case + result.stdout + result.stderr)
            expect(github_env.read_text(encoding="utf-8"), "CARGO=cross\n", case)
            expect("failed SHA-256 verification" in result.stdout, case == "mismatch", case)

            download = cargo_home / "download"
            if case in {"verified", "mismatch", "unavailable"}:
                expect(
                    download.read_text(encoding="utf-8").strip(),
                    f"https://github.com/cross-rs/cross/releases/download/v{version}/cross-x86_64-unknown-linux-gnu.tar.gz",
                    case,
                )
            else:
                expect(download.exists(), expected=False, case=case)

            source_install = cargo_home / "source-install"
            extraction = cargo_home / "extraction"
            bin_dir = cargo_home / "bin"
            if case == "verified":
                expect(extraction.read_text(encoding="utf-8"), "extract\n", case)
                expect(source_install.exists(), expected=False, case=case)
                for name in ("cross", "cross-util"):
                    installed = bin_dir / name
                    expect(installed.read_bytes(), (root / name).read_bytes(), case)
                    expect(os.access(installed, os.X_OK), expected=True, case=f"{case}: {name} is executable")
            else:
                expect(extraction.exists(), expected=False, case=f"{case}: extracted archive")
                expect(bin_dir.exists(), expected=False, case=case)
                expect(
                    source_install.read_text(encoding="utf-8").splitlines(),
                    ["install", "cross", "--version", install_version, "--locked"],
                    case,
                )


if __name__ == "__main__":
    main()
