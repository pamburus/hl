#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Renders the release notes of a range with git-cliff, as Markdown on stdout, for `just changes`.

The range ends at `until`, HEAD by default, and starts at `since`, by default `auto`: the latest release before the
end. The heading is the release tag at the end; with none, the version at the end, taken from the working tree when the
end is HEAD.

git-cliff reads the authors from the GitHub commit list that starts at the end of the range. For a range ending at HEAD
it reads the list of the default branch instead, and master holds only releases. So the range ends at the commit hash,
which GitHub must have to look up authors from that point. For an unpushed HEAD, the script warns and renders without
GitHub author metadata, using the resolved hash for the range and pull request numbering. For another commit that
GitHub does not have, the script stops with an error.

Requires git, git-cliff, gh with a login, and cargo, and with `--bat` also bat, which shows the notes with colors.
"""

import argparse
import os
import subprocess
import sys
import tomllib

from lib.cmd import UTF8, output, warn
from lib.package import hl_version

REPO = "pamburus/hl"


def latest_tag(*args: str) -> str:
    """Return the latest release tag that git lists with the arguments, or an empty string if there is none."""
    tags = output("git", "-c", "versionsort.suffix=-", "tag", "-l", "v*.*.*", *args, "--sort=-version:refname")
    return next(iter(tags.splitlines()), "")


def version_at(end: str, head: str) -> str:
    """Return the version of hl at a commit, taken from the working tree when the commit is HEAD."""
    if end == head:
        version = hl_version()
    else:
        manifest = tomllib.loads(output("git", "show", f"{end}:Cargo.toml"))
        version = manifest.get("package", {}).get("version")
        if version == {"workspace": True}:
            version = manifest.get("workspace", {}).get("package", {}).get("version")
    if not version:
        warn(f"error: cannot find the version of hl at {end}")
        sys.exit(1)
    return str(version)


def render(args: list[str], env: dict[str, str], *, bat: bool) -> int:
    """Run git-cliff, showing its output with bat if asked, and return the status of the first of them that fails."""
    if not bat:
        return subprocess.run(args, env=env, check=False).returncode
    notes = subprocess.run(args, env=env, check=False, stdout=subprocess.PIPE)
    shown = subprocess.run(["bat", "--language=md", "--paging=never"], check=False, input=notes.stdout)
    return notes.returncode or shown.returncode


def main() -> int:
    """Render the release notes, and return the exit status of git-cliff."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("since", nargs="?", default="auto", help="the start of the range (default: auto)")
    parser.add_argument("until", nargs="?", default="HEAD", help="the end of the range (default: HEAD)")
    parser.add_argument("--bat", action="store_true", help="show the notes with bat")
    opts = parser.parse_args()

    end = output("git", "rev-parse", "--verify", f"{opts.until}^{{commit}}").strip()
    head = output("git", "rev-parse", "HEAD").strip()

    since = latest_tag(f"--merged={end}", f"--no-contains={end}") if opts.since == "auto" else opts.since
    if not since:
        warn(f"error: no release precedes {opts.until}, pass the start of the range")
        return 1

    tag = latest_tag(f"--points-at={end}") or f"v{version_at(end, head)}"

    # Asking for the hash only keeps GitHub from building the diff.
    check = subprocess.run(
        ["gh", "api", "-H", "Accept: application/vnd.github.sha", f"repos/{REPO}/commits/{end}", "--silent"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        **UTF8,
    )
    cliff_args = ["git-cliff", f"--tag={tag}", f"{since}..{end}"]
    if check.returncode != 0:
        error = check.stdout.rstrip("\n")
        if "No commit found for SHA" not in error:
            warn(f"error: cannot check whether GitHub has {opts.until}: {error}")
            return 1
        if end != head:
            warn(f"error: GitHub does not have {opts.until}, push it first")
            return 1
        warn("warning: GitHub does not have HEAD; push HEAD to list the authors")
        # git-cliff also uses the range end for the GitHub commit list, which rejects an unpushed hash.
        cliff_args.append("--offline")

    env = os.environ | {"GITHUB_REPO": REPO, "GITHUB_TOKEN": output("gh", "auth", "token").strip(), "CLIFF_TIP": end}
    return render(cliff_args, env, bat=opts.bat)


if __name__ == "__main__":
    sys.exit(main())
