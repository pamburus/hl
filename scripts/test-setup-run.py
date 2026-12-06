#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Checks how the setup script runs a tool without installing it, installs a pinned tool, and how the recipes get uv.

The tools, their runners, uv and cargo are fakes in a temporary directory, which is all the PATH they run with, so that
the tools installed on the machine take no part. A fake records how it is called, and a call that ends with `--version`
checks whether it can run the tool. The cases are:

* a tool runs at its pinned version with the arguments, rather than a copy that is installed, and its own status is
  passed on, also one that is not 0;
* a runner that fails its probe, such as `npx` with a Node.js that is too old, is skipped for the next one;
* markdownlint-cli2 is probed with `--help`, since it takes `--version` for a glob of files to lint;
* without a runner that works, setup tells how to install the tool and exits with EX_UNAVAILABLE;
* when another version of a pinned tool still comes first on PATH after setup installs the pinned one, setup tells how
  to put the pinned one first and exits with EX_UNAVAILABLE, so that the recipe does not run the other version;
* without uv but with cargo, the recipes install cargo-binstall with cargo, and then uv with cargo-binstall;
* the bash recipes that need a tool the recipes do not install, such as Docker, tell how to install it and exit with
  EX_UNAVAILABLE without it. They do not run on Windows yet, so this case is skipped there.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from lib.cmd import UTF8
from lib.versions import tool_version

ROOT = Path(__file__).absolute().parent.parent
SETUP = ROOT / "contrib" / "bin" / "setup.py"
WINDOWS = sys.platform == "win32"
EX_UNAVAILABLE = 69
TOMBI = f"tombi=={tool_version('tombi')}"
MARKDOWNLINT = f"markdownlint-cli2@{tool_version('markdownlint-cli2')}"
# The first line of the help of the pinned markdownlint-cli2.
MARKDOWNLINT_HELP = f"markdownlint-cli2 v{tool_version('markdownlint-cli2')} (markdownlint v0.0.0)"
CLIFF_CRATE = f"git-cliff@{tool_version('git-cliff')}"
TAPLO_CRATE = f"taplo-cli@{tool_version('taplo')}"
AUDIT_CRATE = f"cargo-audit@{tool_version('cargo-audit')}"
EDIT_CRATE = f"cargo-edit@{tool_version('cargo-edit')}"
RUSTFILT_CRATE = f"rustfilt@{tool_version('rustfilt')}"

# A fake command, a Python script that the Python running this test runs. It records its name and its arguments in the
# file of $CALLS, and exits with $FAKE_STATUS. A probe, a call that ends with `--version` or `--help`, is not recorded,
# and fails if the name is in $BROKEN. Otherwise `--version` exits with $VERSION_STATUS, and `--help` prints $HELP and
# exits with 2, as markdownlint-cli2 does. Fake cargo installs cargo-binstall and uv as copies of itself.
FAKE = """
import os, shutil, sys
from pathlib import Path

me, args = Path(sys.argv[0]), sys.argv[1:]
if args and args[-1] in ("--version", "--help"):
    if me.name in os.environ.get("BROKEN", "").split():
        sys.exit(1)
    if args[-1] == "--help":
        print(os.environ.get("HELP", ""))
        sys.exit(2)
    sys.exit(int(os.environ.get("VERSION_STATUS", "0")))
with open(os.environ["CALLS"], "a", encoding="utf-8") as calls:
    calls.write(" ".join([me.name, *args]) + "\\n")
installs = {"install cargo-binstall --locked": "cargo-binstall", "binstall uv --no-confirm": "uv"}
if me.name == "cargo" and " ".join(args) in installs:
    for fake in me.parent.glob("cargo*"):
        if fake.stem == "cargo":
            shutil.copy2(fake, fake.with_stem(installs[" ".join(args)]))
sys.exit(int(os.environ.get("FAKE_STATUS", "0")))
"""


class Fakes:
    """A directory of fake commands, which is the PATH of the commands under test."""

    def __init__(self, tmp: Path) -> None:
        """Make the directory in a temporary directory."""
        self.dir = tmp / "fakes"
        self.dir.mkdir()
        self.calls = tmp / "calls"

    def add(self, name: str) -> None:
        """Add a fake command, which the shell of the recipes runs by its shebang.

        On Windows, Python does not, so a batch file by the same name runs it there.
        """
        path = self.dir / name
        python = Path(sys.executable).as_posix()
        path.write_text(f"#!{python}\n{FAKE}", encoding="utf-8")
        path.chmod(0o755)
        if WINDOWS:
            path.with_suffix(".cmd").write_text(f'@"{python}" "%~dpn0" %*\r\n', encoding="utf-8")

    def link(self, name: str) -> None:
        """Make a real command available under the fakes, with the scoop shim file it may need on Windows."""
        real = shutil.which(name)
        if real is None:
            sys.exit(f"{name} is not found")
        path = Path(real)
        if WINDOWS:
            shutil.copy2(path, self.dir / path.name)
            if (shim := path.with_suffix(".shim")).exists():
                shutil.copy2(shim, self.dir / shim.name)
        else:
            (self.dir / name).symlink_to(path)

    def reset(self) -> None:
        """Remove the fakes and the record of their calls."""
        shutil.rmtree(self.dir)
        self.dir.mkdir()
        self.calls.unlink(missing_ok=True)

    def recorded(self) -> list[str]:
        """Return the calls of the fakes, other than `--version`."""
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []

    def run(self, *args: str | Path, **env: str) -> subprocess.CompletedProcess[str]:
        """Run a command with the fakes for PATH and the variables that steer them, capturing its output."""
        variables = os.environ | {"PATH": str(self.dir), "CALLS": str(self.calls)} | env
        return subprocess.run(
            [str(arg) for arg in args],
            check=False,
            cwd=ROOT,
            env=variables,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            **UTF8,
        )


def setup_run(fakes: Fakes, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run a tool with the setup script, in the Python that runs this test."""
    return fakes.run(sys.executable, SETUP, "run", *args, **env)


def setup(fakes: Fakes, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run setups of the setup script, in the Python that runs this test."""
    return fakes.run(sys.executable, SETUP, *args, **env)


def check_shadowed(fakes: Fakes, tool: str, name: str, install: str) -> bool:
    """Check a setup, by its name, that installs a pinned tool, when another version of the tool comes first on PATH.

    It must install the tool without asking, and then stop. The fake tool prints no version, so it is never the pinned
    one.
    """
    fakes.reset()
    for command in ("cargo", "cargo-binstall", tool):
        fakes.add(command)
    proc = setup(fakes, name)
    return check(
        proc,
        fakes,
        f"when another version of {tool} still comes first on PATH, setup exits with EX_UNAVAILABLE",
        ok=proc.returncode == EX_UNAVAILABLE and fakes.recorded() == [install] and "first on PATH" in proc.stdout,
    )


def check_unavailable(fakes: Fakes, just: str) -> bool:
    """Check the bash recipes that need a tool the recipes do not install, with only bash, git and sh on PATH."""
    ok = True
    for recipe in ("mmd2svg", "nix-deps", "nix-check", "nix-dev", "renovate-dry-run"):
        fakes.reset()
        for tool in ("bash", "git", "sh"):
            fakes.link(tool)
        # A dummy token keeps renovate-dry-run from asking gh for one, which these cases do not have.
        proc = fakes.run(just, recipe, RENOVATE_TOKEN="unused")  # noqa: S106
        ok &= check(
            proc,
            fakes,
            f"without the tool it needs, {recipe} tells how to install it and exits with EX_UNAVAILABLE",
            ok=proc.returncode == EX_UNAVAILABLE and "install" in proc.stdout and not fakes.recorded(),
        )
    return ok


def check(proc: subprocess.CompletedProcess[str], fakes: Fakes, message: str, *, ok: bool) -> bool:
    """Report a case, with the status, output and calls of the command if it failed, and return whether it passed."""
    if ok:
        print(f"✅ {message}")
    else:
        print(
            f"❌ {message}: status {proc.returncode}, calls {fakes.recorded()}, output:\n{proc.stdout}", file=sys.stderr
        )
    return ok


def main() -> int:
    """Run the cases, and fail if any of them fails."""
    ok = True
    with tempfile.TemporaryDirectory() as work:
        fakes = Fakes(Path(work))

        fakes.add("tombi")
        fakes.add("uv")
        proc = setup_run(fakes, "tombi", "lint", "a.toml", FAKE_STATUS="1")
        ok &= check(
            proc,
            fakes,
            "a tool runs at its pinned version with the arguments and passes on its status",
            ok=proc.returncode == 1 and fakes.recorded() == [f"uv tool run {TOMBI} lint a.toml"],
        )

        fakes.reset()
        fakes.add("npx")
        fakes.add("uv")
        proc = setup_run(fakes, "markdownlint-cli2", "*.md", BROKEN="npx", HELP=MARKDOWNLINT_HELP)
        ok &= check(
            proc,
            fakes,
            "a runner that fails its probe is skipped for the next one",
            ok=proc.returncode == 0
            and fakes.recorded() == [f"uv tool run --from nodejs-wheel npx --yes {MARKDOWNLINT} *.md"],
        )

        fakes.reset()
        fakes.add("npx")
        proc = setup_run(fakes, "markdownlint-cli2", "*.md", VERSION_STATUS="1", HELP=MARKDOWNLINT_HELP)
        ok &= check(
            proc,
            fakes,
            "markdownlint-cli2 is probed with --help, which lints nothing, unlike --version, which it takes for a glob",
            ok=proc.returncode == 0 and fakes.recorded() == [f"npx --yes {MARKDOWNLINT} *.md"],
        )

        fakes.reset()
        fakes.add("uv")
        proc = setup_run(fakes, "tombi", "lint", BROKEN="uv")
        ok &= check(
            proc,
            fakes,
            "without a runner that works, setup tells how to install the tool and exits with EX_UNAVAILABLE",
            ok=proc.returncode == EX_UNAVAILABLE and not fakes.recorded() and "Please install tombi" in proc.stdout,
        )

        ok &= check_shadowed(fakes, "git-cliff", "git-cliff", f"cargo binstall {CLIFF_CRATE} --locked --no-confirm")
        ok &= check_shadowed(
            fakes, "taplo", "schema", f"cargo binstall {TAPLO_CRATE} --locked --features=lsp --no-confirm"
        )
        # Fake cargo prints no version either, for the tools that the recipes run as its subcommands.
        ok &= check_shadowed(
            fakes, "cargo-set-version", "cargo-edit", f"cargo binstall {EDIT_CRATE} --locked --no-confirm"
        )
        ok &= check_shadowed(fakes, "cargo-audit", "audit", f"cargo binstall {AUDIT_CRATE} --locked --no-confirm")
        ok &= check_shadowed(fakes, "rustfilt", "coverage", f"cargo binstall {RUSTFILT_CRATE} --locked --no-confirm")

        just = shutil.which("just")
        if just is None:
            sys.exit("just is not found")
        fakes.reset()
        for tool in ("sh", "git"):
            fakes.link(tool)
        fakes.add("cargo")
        proc = fakes.run(just, "check-uv")
        ok &= check(
            proc,
            fakes,
            "without uv but with cargo, the recipes install cargo-binstall and then uv with it",
            ok=proc.returncode == 0
            and fakes.recorded() == ["cargo install cargo-binstall --locked", "cargo binstall uv --no-confirm"],
        )

        if not WINDOWS:
            ok &= check_unavailable(fakes, just)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
