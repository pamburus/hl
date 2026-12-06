#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Makes screenshots of a sample in extra/screenshot/<theme>/<mode>.svg with termframe, for one theme or all of a mode.

termframe is installed with cargo if it is not found.
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

HL_SRC = Path(__file__).absolute().parent.parent.parent
HL = HL_SRC / "target" / "debug" / ("hl.exe" if sys.platform == "win32" else "hl")

DEFAULT_TERMFRAME_THEME = "one-double"
# The termframe themes that match the hl themes, which use the default termframe theme otherwise.
TERMFRAME_THEMES = {
    "ayu-dark-24": "ayu",
    "ayu-light-24": "ayu-light",
    "ayu-mirage-24": "ayu-mirage",
    "one-dark-24": "one-half-dark",
    "one-light-24": "one-half-light",
}
FONT_FAMILY = (
    "JetBrains Mono, Fira Code, Cascadia Code, Source Code Pro, Consolas, Menlo, Monaco, DejaVu Sans Mono, monospace"
)


def bold(text: str) -> str:
    """Return text in bold for a terminal."""
    return f"\x1b[1m{text}\x1b[m"


def termframe() -> str:
    """Return the termframe command, installing termframe if it is not found."""
    if found := shutil.which("termframe"):
        return found
    install_root = HL_SRC / "target" / "termframe"
    executable = install_root / "bin" / ("termframe.exe" if sys.platform == "win32" else "termframe")
    if executable.is_file():
        return str(executable)
    status = subprocess.run(
        ["cargo", "install", "--locked", "--root", str(install_root), "--git=https://github.com/pamburus/termframe"],
        check=False,
    ).returncode
    if status != 0:
        sys.exit(status)
    return str(executable)


def screenshot(mode: str, sample: str, theme: str, termframe_theme: str) -> None:
    """Make the screenshot of a sample in a mode with a theme, or exit with the status of termframe if it fails."""
    if termframe_theme == "auto":
        termframe_theme = TERMFRAME_THEMES.get(theme, DEFAULT_TERMFRAME_THEME)

    out = HL_SRC / "extra" / "screenshot" / theme
    out.mkdir(parents=True, exist_ok=True)

    message = f"generating screenshot for {bold(sample)} sample and {bold(mode)} mode with {bold(theme)} theme"
    if termframe_theme != DEFAULT_TERMFRAME_THEME:
        message += f" and {bold(termframe_theme)} termframe theme"
    print(message, flush=True)

    status = subprocess.run(
        [
            termframe(),
            f"--title=hl sample/{sample}",
            f"--mode={mode}",
            *("-W", "122"),
            *("-H", "23"),
            f"--theme={termframe_theme}",
            f"--font-family={FONT_FAMILY}",
            "--faint-font-weight=200",
            "--faint-opacity=0.6",
            "--font-size=12",
            "--embed-fonts=true",
            *("-o", str(out / f"{mode}.svg")),
            "--",
            str(HL),
            *("--config", "-"),
            f"--theme={theme}",
            "--time-format=%T",
            "-P",
            str(HL_SRC / "sample" / sample),
        ],
        check=False,
    ).returncode
    if status != 0:
        sys.exit(status)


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

    if args.theme == "all":
        themes = subprocess.run(
            [str(HL), f"--list-themes={args.mode}"],
            check=True,
            stdout=subprocess.PIPE,
            encoding="utf-8",
            errors="surrogateescape",
        ).stdout.split()
    else:
        themes = [args.theme]
    for theme in themes:
        screenshot(args.mode, args.sample, theme, args.termframe_theme)


if __name__ == "__main__":
    main()
