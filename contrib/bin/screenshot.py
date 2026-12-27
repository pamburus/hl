#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Makes screenshots of a sample in extra/screenshot/<theme>/<mode>.svg with termframe, for one theme or all of a mode.

Clones https://github.com/pamburus/hl-extra to extra/ if it is not there yet, and sets up the pinned termframe
executable before rendering. HL_EXTRA_DIR names another directory for the clone.
"""

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from setup import run, setup_termframe, tools_bin

HL_SRC = Path(__file__).absolute().parent.parent.parent
EXTRA_DIR = os.environ.get("HL_EXTRA_DIR") or "extra"
EXTRA = HL_SRC / EXTRA_DIR
HL = HL_SRC / "target" / "debug" / ("hl.exe" if sys.platform == "win32" else "hl")

# The termframe themes that match the hl themes, which use the theme of build/screenshot.toml otherwise.
TERMFRAME_THEMES = {
    "ayu-dark-24": "ayu",
    "ayu-light-24": "ayu-light",
    "ayu-mirage-24": "ayu-mirage",
    "one-dark-24": "one-half-dark",
    "one-light-24": "one-half-light",
}


def bold(text: str) -> str:
    """Return text in bold for a terminal."""
    return f"\x1b[1m{text}\x1b[m"


def clone_extra() -> None:
    """Clone hl-extra unless there is a clone already, which is used as it is, since it may hold unfinished work."""
    if (EXTRA / ".git").exists():
        return
    if EXTRA.exists():
        try:
            EXTRA.rmdir()
        except OSError:
            sys.exit(f"{EXTRA} is in the way: it is not a clone of hl-extra and not an empty directory")
    print(f"cloning hl-extra into {bold(EXTRA_DIR)}", flush=True)
    EXTRA.parent.mkdir(parents=True, exist_ok=True)
    # Git leaves an incomplete clone behind when it is stopped during the checkout, so the clone gets its name last.
    with tempfile.TemporaryDirectory(prefix="extra-", suffix=".tmp", dir=EXTRA.parent) as tmp:
        clone = Path(tmp) / "clone"
        # With gh, the remote uses the protocol that the user has set up for pushing. The old screenshots, which take
        # most of the download, are left out, but not their commits: a fork that is behind refuses a shallow clone.
        # Git is quiet except for errors, because its messages name the temporary directory.
        run("gh", "repo", "clone", "pamburus/hl-extra", str(clone), "--", "--quiet", "--filter=blob:none")
        clone.rename(EXTRA)


def screenshot(mode: str, sample: str, theme: str, termframe_theme: str | None) -> None:
    """Make the screenshot of a sample in a mode with a theme, or exit with the status of termframe if it fails."""
    if termframe_theme == "auto":
        termframe_theme = TERMFRAME_THEMES.get(theme)

    out = EXTRA / "screenshot" / theme
    out.mkdir(parents=True, exist_ok=True)

    message = f"generating screenshot for {bold(sample)} sample and {bold(mode)} mode with {bold(theme)} theme"
    if termframe_theme:
        message += f" and {bold(termframe_theme)} termframe theme"
    print(message, flush=True)

    run(
        "termframe",
        *("--config", "-"),
        *("--config", str(HL_SRC / "build" / "termframe-fonts.toml")),
        *("--config", str(HL_SRC / "build" / "screenshot.toml")),
        f"--title=hl sample/{sample}",
        f"--mode={mode}",
        *([f"--theme={termframe_theme}"] if termframe_theme else []),
        *("-o", str(out / f"{mode}.svg")),
        "--",
        str(HL),
        *("--config", "-"),
        f"--theme={theme}",
        "--time-format=%T",
        "-P",
        str(HL_SRC / "sample" / sample),
    )


def main() -> None:
    """Make the screenshots that the arguments ask for."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("mode", help="light or dark")
    parser.add_argument("sample", help="the file in sample/")
    parser.add_argument("theme", nargs="?", default="all", help="the hl theme, or all of the mode (default: all)")
    parser.add_argument(
        "termframe_theme",
        nargs="?",
        default="auto",
        help="the termframe theme, or auto for the one that matches the hl theme (default: auto)",
    )
    args = parser.parse_args()

    clone_extra()

    if args.theme == "all":
        # A directory that does not exist hides the custom themes of the user, except on Windows, where hl does not read
        # this variable. To be replaced with a filter of --list-themes: https://github.com/pamburus/hl/issues/2686
        env = os.environ | {"XDG_CONFIG_HOME": str(HL_SRC / "target" / "no-config")}
        themes = subprocess.run(
            [str(HL), f"--list-themes={args.mode}"],
            check=True,
            env=env,
            stdout=subprocess.PIPE,
            encoding="utf-8",
            errors="surrogateescape",
        ).stdout.split()
    else:
        themes = [args.theme]
    os.environ["PATH"] = os.pathsep.join((str(tools_bin()), *os.get_exec_path()))
    setup_termframe()
    for theme in themes:
        screenshot(args.mode, args.sample, theme, args.termframe_theme)


if __name__ == "__main__":
    main()
