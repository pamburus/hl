#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Generate or check the README help and log screenshots using hl from the current checkout."""

import argparse
import subprocess
import sys
from pathlib import Path

from lib.git import env as git_env

ROOT = Path(__file__).resolve().parent.parent
ASSETS = Path("docs/assets")
PREVIEW_COLUMNS = 112
SCREENSHOT_SAMPLE = "cafe.log"


def hl_env() -> dict[str, str]:
    """Return the environment without the HL_* variables of the user."""
    # Clap can display values of environment-backed arguments in the help. HL_DEFAULTS is for the build script.
    return {key: value for key, value in git_env().items() if not key.startswith("HL_") or key == "HL_DEFAULTS"}


def hl(*args: str, env: dict[str, str]) -> bytes:
    """Capture the output of hl without a terminal, the configuration file or the HL_* variables of the user."""
    result = subprocess.run(
        ["cargo", "run", "--quiet", "--locked", "--bin", "hl", "--", "--config", "-", "-P", *args],
        input=b"",
        capture_output=True,
        check=False,
        cwd=ROOT,
        env=hl_env() | env,
    )
    sys.stderr.buffer.write(result.stderr)
    result.check_returncode()
    return result.stdout


def cli_help(color: str, columns: int) -> bytes:
    """Capture help with a fixed wrap width."""
    return hl("--help", f"--color={color}", env={"COLUMNS": str(columns)})


def sample_log() -> bytes:
    """Capture the sample log as hl shows it by default."""
    # A directory that does not exist hides the custom themes of the user, as in contrib/bin/screenshot.py. The
    # build of hl does not get it, since it would also hide the settings of the compiler cache.
    return hl(
        "--color=always",
        "--ascii=never",
        "--time-format=%T",
        f"sample/{SCREENSHOT_SAMPLE}",
        env={"XDG_CONFIG_HOME": str(ROOT / "target" / "no-config")},
    )


def termframe(config: str, title: str, mode: str, output: bytes, *args: str) -> bytes:
    """Render terminal output as an SVG in a mode with one of the configuration files in build/."""
    return subprocess.check_output(
        [
            "termframe",
            *("--config", "-"),
            *("--config", "build/termframe-fonts.toml"),
            *("--config", f"build/{config}"),
            *("--title", title),
            *("--mode", mode),
            *args,
        ],
        input=b"\r\n".join(output.splitlines()) + b"\r\n",
        cwd=ROOT,
        env=git_env(),
    )


def render_assets() -> dict[Path, bytes]:
    """Render the help previews and the log screenshots, each pair from the same output, and a plain-text help."""
    subprocess.run([sys.executable, "contrib/bin/setup.py", "screenshots"], cwd=ROOT, env=git_env(), check=True)
    # Build hl before its output is captured, so that the progress of a build shows.
    subprocess.run(["cargo", "build", "--locked", "--bin", "hl"], cwd=ROOT, env=hl_env(), check=True)
    plain = cli_help("never", 100)
    colored = cli_help("always", PREVIEW_COLUMNS)
    log = sample_log()
    assets = {ASSETS / "help.txt": b"".join(line.rstrip(b" \t") + b"\n" for line in plain.splitlines())}
    for mode in ("dark", "light"):
        assets[ASSETS / f"help-{mode}.svg"] = termframe(
            "readme-help.toml", "hl --help", mode, colored, "--width", str(PREVIEW_COLUMNS)
        )
        assets[ASSETS / f"screenshot-{mode}.svg"] = termframe(
            "screenshot.toml", f"hl sample/{SCREENSHOT_SAMPLE}", mode, log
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
            print(f"Missing tracked README asset: {path.as_posix()}")
        elif existing.read_bytes() != expected:
            print(f"Stale README asset: {path.as_posix()}")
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
