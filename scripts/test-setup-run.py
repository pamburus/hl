#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Checks how the setup script runs a tool without installing it, installs a pinned tool, and how the recipes get uv.

The tools, their runners, uv and cargo are fakes in a temporary directory, which comes first on PATH.
A fake records how it is called, and a call that ends with `--version`
checks whether it can run the tool. The cases are:

* a tool runs at its pinned version with the arguments, rather than a copy that is installed, and its own status is
  passed on, also one that is not 0;
* a runner that fails its probe, such as `npx` with a Node.js that is too old, is skipped for the next one;
* markdownlint-cli2 is probed with `--help`, since it takes `--version` for a glob of files to lint;
* setup of markdownlint-cli2 downloads it for later runs, which its probe does;
* without a runner that works, setup tells how to install the tool and exits with EX_UNAVAILABLE;
* setup installs a pinned tool that the recipes run by name into the store once, and links it into the tools directory,
  which the justfile puts first on PATH, so that another version on PATH does not matter;
* the justfile puts the tools directory of its system and machine first on PATH;
* setup keeps the tools of the system and machine that a recipe gives it, or, when it runs on its own, of those that
  `just platform` prints, installing just first when it is not found;
* when the command first on PATH already has the pinned version, such as one that CI installs, setup installs nothing;
* when the tool that it installs does not print the pinned version, setup exits with EX_UNAVAILABLE and leaves nothing
  in the store;
* setup installs bat with cargo-binstall, not with a package manager, and without asking;
* when cargo still runs another version of a pinned subcommand after setup installs the pinned one, setup exits with
  EX_UNAVAILABLE, so that the recipe does not run the other version;
* setup installs the plain nightly toolchain when it is missing, and passes on a failure of that;
* without uv, the recipes install the pinned cargo-binstall with cargo, and then uv with it;
* each recipe of the module `tooling` installs uv first too;
* the fakes start with any path of Python. This case is skipped on Windows, where it needs another installation;
* the recipes that need a tool the recipes do not install, such as Docker, tell how to install it and exit with
  EX_UNAVAILABLE without it. This case is skipped on Windows, where not all of them run yet;
* a command of Nix runs with its patterns of files expanded, or in Docker if it is not installed;
* the Mermaid files of the repository are converted in Docker, up to the first that fails;
* after Ctrl-C, a script waits for the command that it runs and stops. This case is skipped on Windows;
* the recipe release starts the workflow on the current branch, and nothing on a detached HEAD;
* the man page is installed only when it was made, and the installed hl is copied to a name with its version.

With `--worktree`, it checks instead that setup in a linked worktree keeps the store in the main worktree, and that a
checkout without git inside a repository keeps its own, which needs a new git repository. CI runs it for every pull
request, and `just ci` leaves it out.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from unittest import mock

from lib.cmd import UTF8
from lib.fakes import add_command
from lib.git import isolated_env, run_git
from lib.versions import tool_version, tool_versions

ROOT = Path(__file__).absolute().parent.parent
SETUP = ROOT / "contrib" / "bin" / "setup.py"
WINDOWS = sys.platform == "win32"
# A system and machine that a recipe may give setup, and another one that a fake just prints.
GIVEN, ASKED = "given/machine", "asked/machine"
EX_UNAVAILABLE = 69
# The status of a fake that fails, which the scripts pass on, and the one after Ctrl-C.
FAILURE, INTERRUPTED = 3, 130
TOMBI = f"tombi=={tool_version('tombi')}"
MARKDOWNLINT = f"markdownlint-cli2@{tool_version('markdownlint-cli2')}"
# The first line of the help of the pinned markdownlint-cli2.
MARKDOWNLINT_HELP = f"markdownlint-cli2 v{tool_version('markdownlint-cli2')} (markdownlint v0.0.0)"
CLIFF_CRATE = f"git-cliff@{tool_version('git-cliff')}"
AUDIT_CRATE = f"cargo-audit@{tool_version('cargo-audit')}"
EDIT_CRATE = f"cargo-edit@{tool_version('cargo-edit')}"
JUST_CRATE = f"just@{tool_version('just')}"
BINSTALL_VERSION = tool_version("cargo-binstall")
BINSTALL_TOOLCHAIN = tool_versions()["cargo-binstall"]["rust-toolchain"]

# A fake command, a Python script that the Python running this test runs. It records its name and its arguments in the
# file of $CALLS, prints $OUTPUT_<name>, if it is set, and exits with $FAKE_STATUS, or with 0 when $FAILING names
# another subcommand. With $INTERRUPTS, it sends SIGINT to the script that runs it, as Ctrl-C does, and records after
# a while that it has ended, and whether that script had ended before it. A probe, a call that ends with
# `--version` or `--help`, is not recorded, and fails if the name is in $BROKEN. Otherwise `--version` prints the name
# and $PRINTED, if it is set, or $PRINTED_<directory> for a fake in that directory, and exits with $VERSION_STATUS, and
# `--help` prints $HELP and exits with 2, as markdownlint-cli2 does. Fake cargo installs cargo-binstall, uv and just as
# copies of itself, and, for `binstall --root <dir>`, $FAKE_BIN into the bin directory of <dir>. Fake cargo runs
# `cargo <name> --version` with cargo-<name> on PATH, if there is one, as cargo does. Fake rustup runs only the
# toolchains in $TOOLCHAINS, if it is set. Fake `gh repo clone` makes a directory with .git, also when it fails, as git
# does when it is stopped during the checkout.
FAKE = """
import os, shutil, signal, subprocess, sys, time
from pathlib import Path

me, args = Path(sys.argv[0]), sys.argv[1:]
if me.stem == "cargo-binstall" and args == ["-V"]:
    version = os.environ["BINSTALL_VERSION"] if me.parent.name == "bin" else os.environ["PATH_BINSTALL_VERSION"]
    sys.stdout.buffer.write((version + "\\r\\n").encode())
    sys.exit(0)
if me.stem == "cargo" and len(args) == 2 and args[1] == "--version" and (sub := shutil.which(f"cargo-{args[0]}")):
    sys.exit(subprocess.run([sub, *args], check=False).returncode)
if me.stem == "termframe" and args[:2] != ["--config", "-"]:
    sys.exit("termframe would load " + os.environ["TERMFRAME_CONFIG"])
if me.stem == "termframe" and args[-1:] != ["--version"] and me.parent.name != "bin":
    sys.exit("the unpinned termframe was used to render")
if me.stem == "rustup" and args[:1] == ["run"] and args[1] not in os.environ.get("TOOLCHAINS", args[1]).split():
    sys.exit(1)
if args and args[-1] in ("--version", "--help"):
    if me.name in os.environ.get("BROKEN", "").split():
        sys.exit(1)
    if args[-1] == "--help":
        print(os.environ.get("HELP", ""))
        sys.exit(2)
    if "PRINTED" in os.environ:
        print(me.stem, os.environ.get(f"PRINTED_{me.parent.name}", os.environ["PRINTED"]))
    sys.exit(int(os.environ.get("VERSION_STATUS", "0")))
with open(os.environ["CALLS"], "a", encoding="utf-8") as calls:
    calls.write(" ".join([me.name, *args]) + "\\n")
if me.stem == "rustup" and args[:1] == ["run"] and args[2] == "cargo":
    me, args = me.with_name("cargo"), args[3:]
print(os.environ.get(f"OUTPUT_{me.stem}", ""), end="")
destination = None
if me.stem == "cargo" and args[:5] == [
    "install", "cargo-binstall", "--version", os.environ["BINSTALL_VERSION"], "--locked",
]:
    destination = Path(args[6]) / "bin" / "cargo-binstall"
elif me.stem == "cargo-binstall":
    if me.parent.name != "bin" and os.environ["PATH_BINSTALL_VERSION"] != os.environ["BINSTALL_VERSION"]:
        sys.exit(1)
    if args[:1] == ["--root"]:
        destination = Path(args[1]) / "bin" / os.environ["FAKE_BIN"]
    elif args[0].startswith("just@"):
        destination = me.with_name("just")
elif me.stem == "gh" and args[:2] == ["repo", "clone"]:
    (Path(args[3]) / ".git").mkdir(parents=True)
# Each file of the fake, which on Windows has a batch file next to it.
if destination is not None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(me, destination)
    if (launcher := me.with_suffix(".cmd")).is_file():
        shutil.copy2(launcher, destination.with_suffix(".cmd"))
if "INTERRUPTS" in os.environ:
    os.kill(parent := os.getppid(), signal.SIGINT)
    time.sleep(1)
    with open(os.environ["CALLS"], "a", encoding="utf-8") as calls:
        calls.write(f"{me.name} ended{'' if os.getppid() == parent else ' after the script'}\\n")
passes = "FAILING" in os.environ and os.environ["FAILING"] not in args[:1]
sys.exit(0 if passes else int(os.environ.get("FAKE_STATUS", "0")))
"""


class Fakes:
    """A directory of fake commands, which comes first on PATH for the commands under test."""

    def __init__(self, tmp: Path) -> None:
        """Make the directory in a temporary directory."""
        self.dir = tmp / "fakes"
        self.dir.mkdir()
        self.calls = tmp / "calls"
        self.binstall_cache = tmp / "bootstrap"
        self.shell_dir: Path | None = None
        self.cwd = ROOT

    def add(self, name: str) -> None:
        """Add a fake command that runs under the Python running this test."""
        add_command(self.dir, name, FAKE)

    def link(self, name: str) -> None:
        """Make a real command available, keeping sh alongside its runtime on Windows."""
        real = shutil.which(name)
        if real is None:
            sys.exit(f"{name} is not found")
        path = Path(real)
        if WINDOWS:
            shim = path.with_suffix(".shim")
            if name == "sh" and not shim.is_file():
                # Git for Windows needs the runtime DLL alongside sh.exe.
                self.shell_dir = path.parent
            else:
                # Scoop shims can move with their sidecars, keeping unrelated shims off PATH.
                shutil.copy2(path, self.dir / path.name)
                if shim.is_file():
                    shutil.copy2(shim, self.dir / shim.name)
        else:
            (self.dir / name).symlink_to(path)

    def reset(self) -> None:
        """Remove the fakes and the record of their calls."""
        shutil.rmtree(self.dir)
        self.dir.mkdir()
        self.calls.unlink(missing_ok=True)
        shutil.rmtree(self.binstall_cache, ignore_errors=True)
        self.shell_dir = None
        self.cwd = ROOT

    def recorded(self) -> list[str]:
        """Return the calls of the fakes, other than `--version`."""
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []

    def run(self, *args: str | Path, **env: str) -> subprocess.CompletedProcess[str]:
        """Run a command with the fakes for PATH and the variables that steer them, capturing its output."""
        return self.run_in(os.environ, *args, **env)

    def run_in(self, inherited: Mapping[str, str], *args: str | Path, **env: str) -> subprocess.CompletedProcess[str]:
        """Run a command as `run` does, in an environment that it inherits other than the one of this test."""
        # The tools directory and the store of the caller, such as the ones that the justfile gives, and the
        # directory of the gallery are left out.
        variables = {
            name: value for name, value in inherited.items() if not name.startswith(("HL_TOOLS_", "HL_EXTRA_"))
        }
        variables |= {
            "PATH": str(self.dir),
            "CALLS": str(self.calls),
            "HL_BINSTALL_CACHE": str(self.binstall_cache),
            "BINSTALL_VERSION": BINSTALL_VERSION,
            "PATH_BINSTALL_VERSION": BINSTALL_VERSION,
        } | env
        if self.shell_dir is not None:
            variables["PATH"] += os.pathsep + str(self.shell_dir)
        return subprocess.run(
            [str(arg) for arg in args],
            check=False,
            cwd=self.cwd,
            env=variables,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            # A fake that does not start can keep env running it again and again.
            timeout=60,
            **UTF8,
        )


def ignored(directory: Path) -> bool:
    """Return whether a directory holds a .gitignore that makes git ignore all of it."""
    ignore = directory / ".gitignore"
    return ignore.is_file() and ignore.read_text(encoding="utf-8") == "*\n"


def setup_run(fakes: Fakes, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run a tool with the setup script, in the Python that runs this test."""
    return fakes.run(sys.executable, SETUP, "run", *args, **env)


def setup(fakes: Fakes, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    """Run setups of the setup script, in the Python that runs this test."""
    return fakes.run(sys.executable, SETUP, *args, **env)


def check_bat(fakes: Fakes) -> bool:
    """Check that setup installs bat with cargo-binstall without asking, even where a package manager is found."""
    fakes.reset()
    for command in ("cargo", "cargo-binstall", "brew"):
        fakes.add(command)
    proc = setup(fakes, "bat")
    return check(
        proc,
        fakes,
        "setup installs bat with cargo-binstall without asking, not with a package manager",
        ok=proc.returncode == 0 and fakes.recorded() == ["cargo-binstall bat --locked --no-confirm"],
    )


def check_markdownlint(fakes: Fakes) -> bool:
    """Check that the setup of markdownlint-cli2 downloads it, which its probe does, or tells how to install it."""
    fakes.reset()
    fakes.add("npx")
    proc = setup(fakes, "markdownlint-cli2", HELP=MARKDOWNLINT_HELP)
    ok = check(
        proc,
        fakes,
        "setup of markdownlint-cli2 only probes it, which downloads it",
        ok=proc.returncode == 0 and not fakes.recorded(),
    )
    proc = setup(fakes, "markdownlint-cli2", BROKEN="npx")
    return ok & check(
        proc,
        fakes,
        "setup of markdownlint-cli2 exits with EX_UNAVAILABLE without a runner that works",
        ok=proc.returncode == EX_UNAVAILABLE and "Please install markdownlint-cli2" in proc.stdout,
    )


def binstall_build(root: str) -> list[str]:
    """The calls that build the pinned cargo-binstall in a directory."""
    install = f"cargo install cargo-binstall --version {BINSTALL_VERSION} --locked --root {root}"
    return [
        f"rustup toolchain install {BINSTALL_TOOLCHAIN} --profile minimal",
        f"rustup run {BINSTALL_TOOLCHAIN} {install}",
    ]


def check_binstall_bootstrap(fakes: Fakes) -> bool:
    """Check that setup builds a missing cargo-binstall with cargo, even where a package manager is found."""
    fakes.reset()
    for command in ("cargo", "rustup", "scoop"):
        fakes.add(command)
    proc = setup(fakes, "bat", BROKEN="rustup")
    root = fakes.binstall_cache / BINSTALL_VERSION
    ok = check(
        proc,
        fakes,
        "setup builds a missing cargo-binstall with cargo, not with a package manager",
        ok=proc.returncode == 0
        and fakes.recorded() == [*binstall_build(str(root)), "cargo-binstall bat --locked --no-confirm"],
    )
    fakes.add("cargo-binstall")
    fakes.calls.unlink()
    proc = setup(fakes, "bat", PATH_BINSTALL_VERSION="0.0.1")
    return ok & check(
        proc,
        fakes,
        "setup reuses its cached installer when another version is on PATH",
        ok=proc.returncode == 0 and fakes.recorded() == ["cargo-binstall bat --locked --no-confirm"],
    )


def check_prerequisite(fakes: Fakes, name: str) -> bool:
    """Check that setup has no setup for a tool without a cargo package, so it never runs a package manager for it."""
    fakes.reset()
    fakes.add("brew")
    proc = setup(fakes, name)
    return check(
        proc,
        fakes,
        f"setup has no setup for {name}, a prerequisite, and runs no package manager",
        ok=proc.returncode == 1 and f"Unknown setup {name}" in proc.stdout and fakes.recorded() == [],
    )


def check_subcommand(fakes: Fakes, tmp: Path, name: str, subcommand: str, crate: str) -> bool:
    """Check a setup, by its name, that installs a pinned cargo subcommand into the store and links it.

    The tools directory comes first on PATH, as in the recipes, so that cargo runs the linked subcommand rather than
    another version after it. Without the tools directory on PATH, cargo still runs the other version, and setup
    stops.
    """
    fakes.reset()
    for command in ("cargo", "cargo-binstall", f"cargo-{subcommand}"):
        fakes.add(command)
    version = crate.split("@")[1]
    store, tools = tmp / name / "store", tmp / name / "tools"
    env = {
        "HL_TOOLS_STORE": str(store),
        "HL_TOOLS_BIN": str(tools),
        "PATH": os.pathsep.join((str(tools), str(fakes.dir))),
        "FAKE_BIN": f"cargo-{subcommand}",
        "PRINTED": version,
        "PRINTED_fakes": "0.0.1",
    }
    proc = setup(fakes, name, **env)
    calls = fakes.recorded()
    installed = store / f"cargo-{subcommand}" / version / "bin" / f"cargo-{subcommand}"
    ok = check(
        proc,
        fakes,
        f"setup installs cargo {subcommand} into the store and links it, whatever version cargo found before",
        ok=proc.returncode == 0
        and len(calls) == 1
        and calls[0].endswith(f" --no-track {crate} --locked --no-confirm")
        and installed.is_file()
        and (tools / f"cargo-{subcommand}").samefile(installed),
    )
    fakes.calls.unlink(missing_ok=True)
    hidden = setup(fakes, name, **{**env, "PATH": str(fakes.dir)})
    return ok & check(
        hidden,
        fakes,
        f"when cargo still runs another version of {subcommand} after linking, setup exits with EX_UNAVAILABLE",
        ok=hidden.returncode == EX_UNAVAILABLE and not fakes.recorded() and "does not run it" in hidden.stdout,
    )


def check_stored(fakes: Fakes, tmp: Path) -> bool:
    """Check that setup installs git-cliff into the store once, and links it into the tools directory.

    Another git-cliff, which prints another version, comes first on PATH, and must not matter.
    """
    fakes.reset()
    for command in ("cargo", "cargo-binstall", "git-cliff"):
        fakes.add(command)
    store, tools = tmp / "store", tmp / "tools"
    # The tools directory comes first on PATH, as in the recipes, and the fakes after it print another version than the
    # one that setup installs.
    env = {
        "HL_TOOLS_STORE": str(store),
        "HL_TOOLS_BIN": str(tools),
        "PATH": os.pathsep.join((str(tools), str(fakes.dir))),
        "FAKE_BIN": "git-cliff",
        "PRINTED_fakes": "0.0.1",
    }
    version = tool_version("git-cliff")
    first = setup(fakes, "git-cliff", PRINTED=version, **env)
    calls = fakes.recorded()
    installed = store / "git-cliff" / version / "bin" / "git-cliff"
    ok = check(
        first,
        fakes,
        "setup installs a pinned tool into the store and links it into the tools directory, whatever is first on PATH",
        ok=first.returncode == 0
        and len(calls) == 1
        and calls[0].startswith(f"cargo-binstall --root {store / 'git-cliff' / '.tmp-'}")
        and calls[0].endswith(f" --no-track {CLIFF_CRATE} --locked --no-confirm")
        and installed.is_file()
        and (tools / "git-cliff").samefile(installed)
        and ignored(tools)
        and sorted(p.name for p in store.iterdir()) == [".gitignore", "git-cliff"]
        and [p.name for p in (store / "git-cliff").iterdir()] == [version],
    )
    fakes.calls.unlink()
    hidden = setup(fakes, "git-cliff", PRINTED=version, **{**env, "PATH": str(fakes.dir)})
    ok &= check(
        hidden,
        fakes,
        "when another version comes first on PATH after linking, setup exits with EX_UNAVAILABLE",
        ok=hidden.returncode == EX_UNAVAILABLE and not fakes.recorded() and "does not run it" in hidden.stdout,
    )
    again = setup(fakes, "git-cliff", PRINTED=version, **env)
    ok &= check(
        again,
        fakes,
        "setup does not install a pinned tool again that the store has",
        ok=again.returncode == 0 and not fakes.recorded(),
    )
    # Without the store and the link to it, the command that CI installs, later on PATH, is the one with the version.
    shutil.rmtree(store)
    shutil.rmtree(tools)
    pinned = setup(fakes, "git-cliff", PRINTED=version, **{**env, "PRINTED_fakes": version})
    ok &= check(
        pinned,
        fakes,
        "when the command first on PATH has the pinned version, setup installs nothing",
        ok=pinned.returncode == 0 and not fakes.recorded() and not store.exists(),
    )
    wrong = setup(fakes, "git-cliff", PRINTED="0.0.0", **env)
    ok &= check(
        wrong,
        fakes,
        "when the tool it installs prints another version, setup exits with EX_UNAVAILABLE and leaves the store empty",
        ok=wrong.returncode == EX_UNAVAILABLE
        and sorted(p.name for p in store.iterdir()) == [".gitignore", "git-cliff"]
        and not any((store / "git-cliff").iterdir()),
    )
    return ok


def copy_setup(repo: Path) -> Path:
    """Copy the setup script and the versions file that it reads into a directory, and return the copied script."""
    for path in (Path("contrib") / "bin" / "setup.py", Path(".github") / "tool-versions.json"):
        (repo / path).parent.mkdir(parents=True)
        shutil.copy2(ROOT / path, repo / path)
    return repo / "contrib" / "bin" / "setup.py"


def check_screenshot(fakes: Fakes, tmp: Path) -> bool:
    """Check when the screenshot command clones the gallery, and that it renders with termframe as pinned."""
    fakes.reset()
    for command in ("cargo-binstall", "gh", "termframe"):
        fakes.add(command)
    repo = tmp / "screenshot"
    script = copy_setup(repo).with_name("screenshot.py")
    shutil.copy2(ROOT / "contrib" / "bin" / "screenshot.py", script)
    clone = "gh repo clone pamburus/hl-extra "
    version = tool_version("termframe")
    install = f"termframe@{version}"
    extra = repo / "extra"

    def run(**env: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        fakes.calls.unlink(missing_ok=True)
        proc = fakes.run(
            sys.executable,
            script,
            "dark",
            "cafe.log",
            "hl-dark",
            HL_TOOLS_PLATFORM=GIVEN,
            HL_TOOLS_STORE=str(repo / "store"),
            TERMFRAME_CONFIG=str(repo / "missing.toml"),
            FAKE_BIN="termframe",
            PRINTED=version,
            PRINTED_fakes="0.0.0",
            **env,
        )
        return proc, fakes.recorded()

    def render(message: str, expected: list[str], extra: Path, **env: str) -> bool:
        proc, calls = run(**env)
        image = extra / "screenshot" / "hl-dark" / "dark.svg"
        expected = [*expected, f" -o {image} -- "]
        ok = (
            proc.returncode == 0
            and len(calls) == len(expected)
            and all(part in call for part, call in zip(expected, calls, strict=True))
            and calls[-1].startswith("termframe --config - ")
            and (extra / ".git").is_dir()
            and (repo / ".tools" / GIVEN / "bin" / "termframe").is_file()
        )
        return check(proc, fakes, message, ok=ok)

    proc, calls = run(FAKE_STATUS="1")
    left = extra.exists() or any(repo.glob("*.tmp"))
    # A shallow clone could not be pushed to a fork that is behind.
    partial = len(calls) == 1 and calls[0].startswith(clone) and calls[0].endswith(" -- --quiet --filter=blob:none")
    named = "cloning hl-extra into \x1b[1mextra\x1b[m\n" in proc.stdout and ".tmp" not in proc.stdout
    failed = proc.returncode != 0 and partial and named
    ok = check(proc, fakes, "screenshots leave nothing of a clone that fails", ok=failed and not left)
    (extra / "screenshot").mkdir(parents=True)
    proc, calls = run()
    refused = proc.returncode != 0 and str(extra) in proc.stdout and not calls
    ok &= check(proc, fakes, "screenshots refuse files that are not a clone of the gallery", ok=refused)
    (extra / "screenshot").rmdir()
    ok &= render("screenshots clone the gallery and install the pinned termframe", [clone, install], extra)
    ok &= render("screenshots use the clone of the gallery that is there", [], extra)
    other = tmp / "other" / "gallery"
    message = "screenshots clone the gallery to the directory in HL_EXTRA_DIR"
    return ok & render(message, [clone], other, HL_EXTRA_DIR=str(other))


def check_platform(fakes: Fakes, tmp: Path) -> bool:
    """Check which system and machine setup keeps the tools of, in a copy of the setup script without git.

    A recipe gives them in HL_TOOLS_PLATFORM. Setup run on its own asks `just platform`, after it installs a fake just
    with fake cargo, which prints another system and machine. The real just answers too, with a copy of the justfile and
    its module in a directory without git, and without git on PATH, as in a checkout without git.
    """

    def stores(repo: Path, platform: str, message: str, expected: list[str], **env: str) -> bool:
        fakes.reset()
        for command in ("cargo", "cargo-binstall"):
            fakes.add(command)
        script = copy_setup(repo)
        if repo.name == "real":
            fakes.link("sh")
            fakes.link("just")
            for path in (Path("justfile"), Path("build") / "ci" / "tooling.just"):
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / path, repo / path)
        tools = repo / ".tools" / Path(*platform.split("/"))
        version = tool_version("git-cliff")
        search = os.pathsep.join((str(tools / "bin"), str(fakes.dir)))
        proc = fakes.run(sys.executable, script, "git-cliff", PATH=search, PRINTED=version, FAKE_BIN="git-cliff", **env)
        asked = [call for call in fakes.recorded() if call.startswith(("just", "cargo-binstall just"))]
        return check(
            proc,
            fakes,
            message,
            ok=proc.returncode == 0
            and (tools / "bin" / "git-cliff").is_file()
            and (tools / "share" / "git-cliff" / version).is_dir()
            and asked == expected,
        )

    given, asked, real = (tmp / "platform" / case for case in ("given", "asked", "real"))
    just = shutil.which("just")
    if just is None:
        sys.exit("just is not found")
    native = subprocess.run([just, "platform"], check=True, cwd=ROOT, stdout=subprocess.PIPE, **UTF8).stdout.strip()
    return (
        stores(
            given,
            GIVEN,
            "setup keeps the tools of the system and machine that a recipe gives it",
            [],
            HL_TOOLS_PLATFORM=GIVEN,
            OUTPUT_just=ASKED,
        )
        & stores(
            asked,
            ASKED,
            "setup on its own installs just, and keeps the tools of the system and machine that it prints",
            [
                f"cargo-binstall {JUST_CRATE} --locked --no-confirm",
                f"just --justfile {asked / 'justfile'} --set repository-state none platform",
            ],
            OUTPUT_just=ASKED,
        )
        & stores(
            real,
            native,
            "setup on its own in a checkout without git keeps the tools of the system and machine that just prints",
            [],
        )
    )


def check_main_worktree(fakes: Fakes, tmp: Path) -> bool:
    """Check that a linked worktree keeps the store in the main worktree, and a checkout without git inside it its own.

    The store is `share` of the platform's tools.

    A copy of the setup script runs in a linked worktree of a new repository, with the directory of the real git after
    the fakes on PATH, since a copy of git does not run on Windows. The main worktree has a carriage return and
    a newline in its name, which a path may hold everywhere but on Windows. Git runs without the configuration and the
    variables of the caller, but setup gets the GIT_DIR of another repository, as from a hook of that repository, and
    the system and machine that a recipe gives it, which it must use.
    """
    git = shutil.which("git")
    if git is None:
        sys.exit("git is not found")
    fakes.reset()
    # A git-cliff at another version comes before the directory of git, which may hold one at the pinned version, such
    # as one of Homebrew, so that setup installs the pinned one.
    for command in ("cargo", "cargo-binstall", "git-cliff"):
        fakes.add(command)
    origin, linked, other = tmp / ("main" if WINDOWS else "main\r\nworktree"), tmp / "linked", tmp / "other"
    copy_setup(origin)
    run_git(origin, "init", "-q")
    run_git(origin, "add", ".")
    run_git(origin, "commit", "-q", "-m", "init")
    run_git(origin, "worktree", "add", "-q", str(linked))
    other.mkdir()
    run_git(other, "init", "-q")
    version = tool_version("git-cliff")
    given = Path(".tools", *GIVEN.split("/"))
    link = linked / given / "bin" / "git-cliff"
    search = os.pathsep.join((str(link.parent), str(fakes.dir), str(Path(git).parent)))
    script = linked / "contrib" / "bin" / "setup.py"
    proc = fakes.run_in(
        isolated_env(),
        sys.executable,
        script,
        "git-cliff",
        PATH=search,
        PRINTED=version,
        PRINTED_fakes="0.0.1",
        FAKE_BIN="git-cliff",
        GIT_DIR=str(other / ".git"),
        GIT_WORK_TREE=str(other),
        HL_TOOLS_PLATFORM=GIVEN,
    )
    share = origin / given / "share"
    stored = share / "git-cliff" / version / "bin" / "git-cliff"
    ok = check(
        proc,
        fakes,
        "setup in a linked worktree stores the tool in the share of the main worktree's tools directory and links it",
        ok=proc.returncode == 0
        and stored.is_file()
        and link.is_file()
        and link.samefile(stored)
        and ignored(share)
        and ignored(link.parent)
        and [p.name for p in (linked / given).iterdir()] == ["bin"]
        and [p.name for p in other.iterdir()] == [".git"],
    )
    # A copy without git inside the main worktree, such as an unpacked source archive.
    nested = origin / "nested"
    copy_setup(nested)
    proc = fakes.run_in(
        isolated_env(),
        sys.executable,
        nested / "contrib" / "bin" / "setup.py",
        "git-cliff",
        PATH=os.pathsep.join((str(nested / given / "bin"), str(fakes.dir), str(Path(git).parent))),
        PRINTED=version,
        PRINTED_fakes="0.0.1",
        FAKE_BIN="git-cliff",
        HL_TOOLS_PLATFORM=GIVEN,
    )
    own = nested / given / "share" / "git-cliff" / version / "bin" / "git-cliff"
    return ok & check(
        proc,
        fakes,
        "setup in a checkout without git inside a repository keeps the store in its own tools directory",
        ok=proc.returncode == 0 and own.is_file() and [p.name for p in (share / "git-cliff").iterdir()] == [version],
    )


def check_unavailable(fakes: Fakes, just: str) -> bool:
    """Check the recipes that need a tool the recipes do not install, with only git, sh and uv on PATH."""
    ok = True
    for recipe in ("mmd2svg", "nix-deps", "nix-check", "nix-dev", "regenerate-capnp", "renovate-dry-run"):
        fakes.reset()
        for tool in ("git", "sh", "uv"):
            fakes.link(tool)
        # A dummy token keeps renovate-dry-run from asking gh for one, which these cases do not have. The scripts run
        # with the Python of this test, which is not on PATH for uv to find.
        proc = fakes.run(just, recipe, RENOVATE_TOKEN="unused", UV_PYTHON=sys.executable)  # noqa: S106
        ok &= check(
            proc,
            fakes,
            f"without the tool it needs, {recipe} tells how to install it and exits with EX_UNAVAILABLE",
            ok=proc.returncode == EX_UNAVAILABLE and "install" in proc.stdout and not fakes.recorded(),
        )
    return ok


def check_nix_run(fakes: Fakes, tmp: Path) -> bool:
    """Check that a command of Nix runs itself when it is installed, and else in Docker, with patterns expanded."""
    script = ROOT / "scripts" / "nix-run.py"
    repo = (tmp / "nix-run").resolve()
    (repo / "nix").mkdir(parents=True)
    for name in ("flake.nix", "nix/b.nix", "nix/a.nix"):
        (repo / name).touch()
    files = "flake.nix nix/a.nix nix/b.nix"
    args = ("nixfmt", "flake.nix", "nix/*.nix")
    fakes.reset()
    fakes.cwd = repo
    fakes.add("nixfmt")
    fakes.add("docker")
    proc = fakes.run(sys.executable, script, *args, FAKE_STATUS=str(FAILURE))
    ok = check(
        proc,
        fakes,
        "a command of Nix that is installed runs with its patterns expanded and passes on its status",
        ok=proc.returncode == FAILURE and fakes.recorded() == [f"nixfmt {files}"],
    )
    fakes.reset()
    fakes.cwd = repo
    fakes.add("docker")
    proc = fakes.run(sys.executable, script, *args)
    calls = fakes.recorded()
    ok &= check(
        proc,
        fakes,
        "a command of Nix that is not installed runs in Docker, in an image that is built first",
        ok=proc.returncode == 0
        and calls[:1] == ["docker build -t hl-nixos-helper build/docker/nix"]
        and [call.split()[1] for call in calls] == ["build", "run"]
        and calls[1].startswith("docker run --rm -t --platform=linux/")
        and calls[1].endswith(f" -v {repo}:/etc/nixos -w /etc/nixos hl-nixos-helper nixfmt {files}"),
    )
    fakes.calls.unlink()
    proc = fakes.run(sys.executable, script, *args, FAKE_STATUS=str(FAILURE))
    return ok & check(
        proc,
        fakes,
        "a command of Nix does not run in Docker when its image cannot be built",
        ok=proc.returncode == FAILURE and len(fakes.recorded()) == 1,
    )


def check_interrupt(fakes: Fakes) -> bool:
    """Check that after Ctrl-C, a script waits for the command to end and does not go on, even if it has passed."""
    ok = True
    for command, call in (("nixfmt", "nixfmt"), ("docker", "docker build -t hl-nixos-helper build/docker/nix")):
        fakes.reset()
        fakes.add(command)
        proc = fakes.run(sys.executable, ROOT / "scripts" / "nix-run.py", "nixfmt", INTERRUPTS="1")
        ok &= check(
            proc,
            fakes,
            f"after Ctrl-C, a script waits for {command} to end and stops",
            ok=proc.returncode == INTERRUPTED and fakes.recorded() == [call, f"{command} ended"],
        )
    return ok


def check_release(fakes: Fakes, just: str, tmp: Path) -> bool:
    """Check that the recipe release starts the workflow on the current branch, and not at all without one."""
    fakes.reset()
    for tool in ("git", "sh"):
        fakes.link(tool)
    fakes.add("gh")
    repo = tmp / "release"
    repo.mkdir()
    run_git(repo, "init", "--quiet", "--initial-branch=topic")
    command = (just, "--no-deps", "--set", "repository-state", "none", "release")
    proc = fakes.run(*command, GIT_DIR=str(repo / ".git"))
    ok = check(
        proc,
        fakes,
        "the recipe release starts the workflow on the current branch",
        ok=proc.returncode == 0
        and fakes.recorded() == ["gh workflow run -R pamburus/hl release.yml --ref topic --field release-type=patch"],
    )
    fakes.calls.unlink()
    (repo / ".git" / "HEAD").write_text("1" * 40 + "\n", encoding="utf-8")
    proc = fakes.run(*command, GIT_DIR=str(repo / ".git"))
    return ok & check(
        proc,
        fakes,
        "the recipe release starts nothing on a detached HEAD",
        ok=proc.returncode != 0 and not fakes.recorded(),
    )


def check_mmd2svg(fakes: Fakes, tmp: Path) -> bool:
    """Check that each Mermaid file is converted to an SVG file next to it, and that Docker has to run."""
    repo = tmp / "mmd2svg"
    shutil.copytree(ROOT / "scripts" / "lib", repo / "scripts" / "lib")
    script = repo / "scripts" / "mmd2svg.py"
    shutil.copy2(ROOT / "scripts" / "mmd2svg.py", script)
    (repo / "diagram").mkdir()
    for name in ("a", "b"):
        (repo / "diagram" / f"{name}.mmd").touch()
    run_git(repo, "init", "--quiet")
    fakes.reset()
    fakes.link("git")
    fakes.add("docker")
    # Python uses such an encoding for a redirected output on Windows, which has neither arrows nor check marks.
    proc = fakes.run(sys.executable, script, PYTHONIOENCODING="cp1252")
    calls = fakes.recorded()
    ok = check(
        proc,
        fakes,
        "the Mermaid files are converted to SVG files next to them",
        ok=proc.returncode == 0
        and calls[:1] == ["docker info"]
        and [call.rpartition(" -i ")[2] for call in calls[1:]]
        == [f"/data/{name}.mmd -o /data/{name}.svg -b transparent" for name in ("a", "b")]
        and all(f" -v {repo / 'diagram'}:/data " in call for call in calls[1:]),
    )
    fakes.calls.unlink()
    proc = fakes.run(sys.executable, script, FAKE_STATUS=str(FAILURE), FAILING="run")
    ok &= check(
        proc,
        fakes,
        "the first conversion that fails ends the script with its status",
        ok=proc.returncode == FAILURE and [call.split()[1] for call in fakes.recorded()] == ["info", "run"],
    )
    fakes.calls.unlink()
    proc = fakes.run(sys.executable, script, FAKE_STATUS="1")
    return ok & check(
        proc,
        fakes,
        "the Mermaid files are not converted when Docker does not run",
        ok=proc.returncode == EX_UNAVAILABLE
        and "Docker is not running" in proc.stdout
        and fakes.recorded() == ["docker info"],
    )


def check_install(fakes: Fakes, tmp: Path) -> bool:
    """Check the scripts that install the man page and the copy of hl with its version, in a home of their own."""
    home = tmp / "home"
    env = {"HOME": str(home), "USERPROFILE": str(home)}
    man = home / "share" / "man" / "man1"
    script = ROOT / "scripts" / "install-man-pages.py"
    fakes.reset()
    fakes.add("cargo")
    fakes.run(sys.executable, script, OUTPUT_cargo="page", **env)
    proc = fakes.run(sys.executable, script, OUTPUT_cargo="broken", FAKE_STATUS=str(FAILURE), **env)
    ok = check(
        proc,
        fakes,
        "a failure to make the man page is passed on and leaves the installed page as it was",
        ok=proc.returncode == FAILURE
        and [path.name for path in man.iterdir()] == ["hl.1"]
        and (man / "hl.1").read_text(encoding="utf-8") == "page",
    )
    script = ROOT / "scripts" / "install-versioned.py"
    bin_dir = home / ".cargo" / "bin"
    bin_dir.mkdir(parents=True)
    proc = fakes.run(sys.executable, script, **env)
    ok &= check(proc, fakes, "without an installed hl, there is no copy of it", ok=proc.returncode == 1)
    fakes.add("hl")
    for path in fakes.dir.glob("hl*"):
        shutil.copy(path, bin_dir)
    fakes.cwd = fakes.dir
    proc = fakes.run(sys.executable, script, PRINTED="1.2.3", **env)
    return ok & check(
        proc,
        fakes,
        "the installed hl is copied to a name with its version, not one in the current directory",
        ok=proc.returncode == 0 and any(path.name.startswith("hl-1.2.3") for path in bin_dir.iterdir()),
    )


def check(proc: subprocess.CompletedProcess[str], fakes: Fakes, message: str, *, ok: bool) -> bool:
    """Report a case, with the status, output and calls of the command if it failed, and return whether it passed."""
    if ok:
        print(f"✅ {message}")
    else:
        print(
            f"❌ {message}: status {proc.returncode}, calls {fakes.recorded()}, output:\n{proc.stdout}", file=sys.stderr
        )
    return ok


def check_tooling(fakes: Fakes, just: str) -> bool:
    """Check that each recipe of the module `tooling` installs uv first, as even its shell scripts run uv scripts."""
    proc = subprocess.run(
        [just, "--dump", "--dump-format", "json"], check=False, cwd=ROOT, stdout=subprocess.PIPE, **UTF8
    )
    recipes = json.loads(proc.stdout)["modules"]["tooling"]["recipes"] if proc.returncode == 0 else {}
    # The recipe `test` has no commands of its own, and runs the other ones.
    missing = {
        name
        for name, recipe in recipes.items()
        if recipe["body"]
        and name != "check-uv"
        and "check-uv" not in [dep["recipe"].split("::")[-1] for dep in recipe["dependencies"]]
    }
    return check(
        proc,
        fakes,
        f"each recipe of the module tooling installs uv if it is missing: {sorted(missing) or 'all do'}",
        ok="check-uv" in recipes and not missing,
    )


def check_uv_bootstrap(fakes: Fakes, just: str) -> bool:
    """Check that the recipes install uv when it is missing, with the pinned installer, and only then."""
    fakes.reset()
    for tool in ("sh", "git"):
        fakes.link(tool)
    for tool in ("cargo", "rustup"):
        fakes.add(tool)
    proc = fakes.run(just, "check-uv")
    # just joins paths with a slash on Windows too.
    root = f"{fakes.binstall_cache}/{BINSTALL_VERSION}"
    ok = check(
        proc,
        fakes,
        "without uv but with cargo, the recipes install cargo-binstall and then uv with it",
        ok=proc.returncode == 0
        and fakes.recorded() == [*binstall_build(root), "cargo-binstall uv --no-confirm --force"],
    )
    # The fake cargo keeps no record of what it installed, as the real one when it is stopped just before it writes it.
    fakes.calls.unlink()
    proc = fakes.run(just, "check-uv")
    ok &= check(
        proc,
        fakes,
        "the recipes reuse a cargo-binstall that they built before",
        ok=proc.returncode == 0 and fakes.recorded() == ["cargo-binstall uv --no-confirm --force"],
    )
    shutil.rmtree(fakes.binstall_cache)
    fakes.calls.unlink()
    proc = fakes.run(just, "check-uv", FAKE_STATUS=str(FAILURE))
    ok &= check(
        proc,
        fakes,
        "the uv bootstrap stops at the first command that fails",
        ok=proc.returncode == FAILURE and len(fakes.recorded()) == 1,
    )
    fakes.calls.unlink()
    fakes.add("uv")
    proc = fakes.run(just, "check-uv")
    return ok & check(
        proc, fakes, "with uv, the recipes install nothing", ok=proc.returncode == 0 and not fakes.recorded()
    )


def check_interpreter(fakes: Fakes, tmp: Path) -> bool:
    """Check that a fake starts with a Python whose path has characters that a shebang does not take as they are."""
    python = tmp / 'the "$HOME" of #1 \\ a=b' / "python"
    python.parent.mkdir()
    python.symlink_to(sys.executable)
    fakes.reset()
    with mock.patch.object(sys, "executable", str(python)):
        fakes.add("rustup")
    proc = fakes.run(fakes.dir / "rustup", "show")
    return check(
        proc,
        fakes,
        "a fake command starts with a Python whose path has characters that a shebang does not take",
        ok=proc.returncode == 0 and fakes.recorded() == ["rustup show"],
    )


def check_nightly(fakes: Fakes) -> bool:
    """Check that setup installs the plain nightly toolchain only when rustup cannot run it, as with a dated one."""
    fakes.reset()
    for tool in ("cargo", "rustup"):
        fakes.add(tool)
    proc = setup(fakes, "build-nightly", TOOLCHAINS="nightly")
    ok = check(
        proc, fakes, "setup does not install a nightly that is there", ok=proc.returncode == 0 and not fakes.recorded()
    )
    proc = setup(fakes, "build-nightly", TOOLCHAINS="stable nightly-2026-01-01", FAKE_STATUS=str(FAILURE))
    return ok & check(
        proc,
        fakes,
        "setup installs the plain nightly when only a dated one is there, and passes on a failure of that",
        ok=proc.returncode == FAILURE and fakes.recorded() == ["rustup toolchain install nightly"],
    )


def check_scripts(fakes: Fakes, just: str, tmp: Path) -> bool:
    """Check the scripts of the other recipes, and the recipes that do not all run on Windows yet elsewhere."""
    ok = check_nix_run(fakes, tmp)
    ok &= check_mmd2svg(fakes, tmp)
    ok &= check_install(fakes, tmp)
    if not WINDOWS:
        ok &= check_unavailable(fakes, just)
        ok &= check_interrupt(fakes)
        ok &= check_release(fakes, just, tmp)
    return ok


def main() -> int:
    """Run the cases, and fail if any of them fails."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--worktree", action="store_true", help="check only the store of a linked worktree")
    if parser.parse_args().worktree:
        with tempfile.TemporaryDirectory() as work:
            return 0 if check_main_worktree(Fakes(Path(work)), Path(work)) else 1
    ok = True
    # The fakes must start from a directory with a space in its path, which a home directory can bring.
    with tempfile.TemporaryDirectory(prefix="with space ") as work:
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

        ok &= check_stored(fakes, Path(work))
        ok &= check_screenshot(fakes, Path(work))
        ok &= check_platform(fakes, Path(work))
        if not WINDOWS:
            ok &= check_interpreter(fakes, Path(work))
        ok &= check_nightly(fakes)
        ok &= check_bat(fakes)
        ok &= check_markdownlint(fakes)
        ok &= check_binstall_bootstrap(fakes)
        ok &= check_prerequisite(fakes, "jq")
        ok &= check_prerequisite(fakes, "gh")
        ok &= check_subcommand(fakes, Path(work), "cargo-edit", "set-version", EDIT_CRATE)
        ok &= check_subcommand(fakes, Path(work), "audit", "audit", AUDIT_CRATE)

        just = shutil.which("just")
        if just is None:
            sys.exit("just is not found")
        given = subprocess.run([just, "platform"], check=False, cwd=ROOT, stdout=subprocess.PIPE, **UTF8)
        proc = subprocess.run([just, "--evaluate", "PATH"], check=False, cwd=ROOT, stdout=subprocess.PIPE, **UTF8)
        first = proc.stdout.split(os.pathsep)[0]
        ok &= check(
            proc,
            fakes,
            "the justfile gives setup its system and machine, and puts their tools directory first on PATH",
            ok=given.returncode == 0
            and given.stdout.strip().count("/") == 1
            and proc.returncode == 0
            and Path(first) == ROOT / ".tools" / Path(*given.stdout.strip().split("/")) / "bin",
        )
        ok &= check_uv_bootstrap(fakes, just)
        ok &= check_tooling(fakes, just)
        ok &= check_scripts(fakes, just, Path(work))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
