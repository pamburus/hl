#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Generate or check README help using hl from the current checkout."""

import argparse
import subprocess
import sys
from pathlib import Path

from lib.git import env as git_env

ROOT = Path(__file__).resolve().parent.parent
ASSETS = Path("docs/assets")
PREVIEW_COLUMNS = 112


def cli_help(color: str, columns: int) -> bytes:
    """Capture help with a fixed wrap width and without a terminal or user settings."""
    # Clap can display values of environment-backed arguments in the help.
    env = {key: value for key, value in git_env().items() if not key.startswith("HL_")}
    env["COLUMNS"] = str(columns)
    result = subprocess.run(
        [
            "cargo",
            "run",
            "--quiet",
            "--locked",
            "--bin",
            "hl",
            "--",
            "--config",
            "-",
            "-P",
            "--help",
            f"--color={color}",
        ],
        input=b"",
        capture_output=True,
        check=False,
        cwd=ROOT,
        env=env,
    )
    sys.stderr.buffer.write(result.stderr)
    result.check_returncode()
    return result.stdout


def render_assets() -> dict[Path, bytes]:
    """Render both previews from the same ANSI help and capture a plain-text copy."""
    # termframe also loads configuration when the setup helper probes its version.
    env = git_env() | {"TERMFRAME_CONFIG": "-"}
    subprocess.run([sys.executable, "contrib/bin/setup.py", "screenshots"], cwd=ROOT, env=env, check=True)
    plain = cli_help("never", 100)
    colored = cli_help("always", PREVIEW_COLUMNS)
    terminal_input = b"\r\n".join(colored.splitlines()) + b"\r\n"
    assets = {ASSETS / "help.txt": b"".join(line.rstrip(b" \t") + b"\n" for line in plain.splitlines())}
    for mode in ("dark", "light"):
        assets[ASSETS / f"help-{mode}.svg"] = subprocess.check_output(
            [
                "termframe",
                "--config",
                "-",
                "--config",
                "build/readme-help.toml",
                "--width",
                str(PREVIEW_COLUMNS),
                "--title",
                "hl --help",
                "--mode",
                mode,
            ],
            input=terminal_input,
            cwd=ROOT,
            env=env,
        )
    return assets


def check_assets(assets: dict[Path, bytes]) -> bool:
    """Report absent, untracked, and stale assets without writing them."""
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--", *assets], cwd=ROOT, env=git_env())
    tracked_names = set(tracked.decode("utf-8").split("\0"))
    clean = True
    for path, expected in assets.items():
        existing = ROOT / path
        if path.as_posix() not in tracked_names or not existing.is_file():
            print(f"Missing tracked README help asset: {path.as_posix()}")
        elif existing.read_bytes() != expected:
            print(f"Stale README help asset: {path.as_posix()}")
        else:
            continue
        clean = False
    if not clean:
        print("Run `just readme-help` and commit the regenerated assets.")
    return clean


def main() -> None:
    """Run the requested generation or drift check."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="regenerate in memory and compare with tracked assets")
    options = parser.parse_args()
    assets = render_assets()
    if options.check:
        if not check_assets(assets):
            raise SystemExit(1)
    else:
        (ROOT / ASSETS).mkdir(parents=True, exist_ok=True)
        for path, content in assets.items():
            (ROOT / path).write_bytes(content)


if __name__ == "__main__":
    main()
