#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["mypy==1.20.2", "pylint==4.2.0"]
# ///
"""Lints, type checks or formats the Python files of the repository, as configured in pyproject.toml.

Each file outside a package must be a uv script, with its dependencies in its PEP 723 block. mypy checks each group
of scripts with the same dependencies in an environment that has them, together with the modules they import.
"""

import argparse
import re
import shutil
import sys
import tomllib
from collections import defaultdict
from pathlib import Path

from lib.cmd import passes, try_output
from lib.git import own_files
from lib.versions import tool_version

ROOT = Path(__file__).absolute().parent.parent
CONFIG = ROOT / "pyproject.toml"
SHEBANG = "#!/usr/bin/env -S uv run --script"
# The dependencies of a script as the setup steps of CI read them.
ONE_LINE = re.compile(r"(?m)^# dependencies = \[.*\]$")
# The PEP 723 block, as its reference implementation matches it.
BLOCK = re.compile(r"(?m)^# /// (?P<type>[a-zA-Z0-9-]+)$\s(?P<content>(^#(| .*)$\s)+)^# ///$")


def files() -> list[Path]:
    """Return the Python files of the repository, including the new ones, relative to the root."""
    return own_files(ROOT, "*.py")


def dependencies(path: Path) -> tuple[str, ...] | None:
    """Return the dependencies of a uv script, or None if it is not one or has them in a form that CI does not read."""
    text = (ROOT / path).read_text(encoding="utf-8")
    if not text.startswith(SHEBANG + "\n"):
        return None
    blocks = [m for m in BLOCK.finditer(text) if m["type"] == "script"]
    if len(blocks) != 1:
        return None
    content = "".join(line[2:] for line in blocks[0]["content"].splitlines(keepends=True))
    found = tuple(sorted(tomllib.loads(content).get("dependencies", [])))
    return None if found and not ONE_LINE.search(blocks[0]["content"]) else found


def ruff_command() -> tuple[str, ...]:
    """Return the command that runs ruff at the version in the versions file.

    That is the ruff found on PATH if it has that version, as in CI, where the action of ruff sets it up, and otherwise
    `uv tool run`, which gets that version.
    """
    version = tool_version("ruff")
    found = try_output("ruff", "--version", quiet=True) if shutil.which("ruff") else None
    if found is not None and found.split() == ["ruff", version]:
        return ("ruff",)
    return ("uv", "tool", "run", f"ruff=={version}")


def ruff(command: tuple[str, ...], *args: str | Path) -> bool:
    """Run ruff with a command from `ruff_command`, and return whether it succeeds.

    It gets the files of the repository by name, so that the ignore files of the developer, which ruff would follow
    when it finds the files itself, leave none out. `--force-exclude` applies the excludes of the configuration to them.
    """
    return passes(*command, *args, "--force-exclude", cwd=ROOT)


def mypy(groups: dict[tuple[str, ...], list[Path]]) -> bool:
    """Type check each group of scripts in an environment with their dependencies.

    The groups whose dependencies this script has too, such as the modules and the scripts without dependencies, are
    checked together in the environment of this script.
    """
    own = set(dependencies(Path(__file__).absolute().relative_to(ROOT)) or ())
    local = [path for deps, paths in sorted(groups.items()) if set(deps) <= own for path in paths]
    ok = not local or passes(sys.executable, "-m", "mypy", f"--config-file={CONFIG}", *local, cwd=ROOT)
    for deps, paths in sorted(groups.items()):
        if not set(deps) <= own:
            # The environment of these scripts, with mypy added.
            python: list[str | Path] = [
                *("uv", "run", "-q", "--no-project"),
                f"--with-requirements={Path(__file__).absolute()}",
                f"--with-requirements={paths[0]}",
                *("python", "-I"),
            ]
            ok = passes(*python, "-m", "mypy", f"--config-file={CONFIG}", *paths, cwd=ROOT) and ok
    return ok


def main() -> None:
    """Run the action of the arguments."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument(
        "action",
        nargs="?",
        choices=["check", "fix", "format"],
        default="check",
        help="check: lint, check the formatting and type check (default); "
        "fix: fix what the linter can and format; format: format only",
    )
    args = parser.parse_args()

    paths = files()
    groups: dict[tuple[str, ...], list[Path]] = defaultdict(list)
    bad: list[Path] = []
    for path in paths:
        if (ROOT / path.parent / "__init__.py").exists():
            groups[()].append(path)
        elif (deps := dependencies(path)) is None:
            bad.append(path)
        else:
            groups[deps].append(path)
    for path in bad:
        need = f"the `{SHEBANG}` shebang and a PEP 723 block, with the dependencies on one line"
        print(f"{path}: not a uv script, with {need}", file=sys.stderr)

    command = ruff_command()
    match args.action:
        case "check":
            ok = ruff(command, "check", *paths)
            ok = ruff(command, "format", "--check", *paths) and ok
            ok = passes(sys.executable, "-m", "pylint", f"--rcfile={CONFIG}", *paths, cwd=ROOT) and ok
            ok = mypy(groups) and ok
        case "fix":
            ok = ruff(command, "check", "--fix", *paths)
            ok = ruff(command, "format", *paths) and ok
        case _:
            ok = ruff(command, "format", *paths)
    sys.exit(0 if ok and not bad else 1)


if __name__ == "__main__":
    main()
