#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["ruff==0.17.6", "mypy==1.19.1"]
# ///
"""Lints, type checks or formats the Python files of the repository, as configured in pyproject.toml.

Each file outside a package must be a uv script, with its dependencies in its PEP 723 block. mypy checks each group
of scripts with the same dependencies in an environment that has them, together with the modules they import.
"""

import argparse
import re
import subprocess
import sys
import tomllib
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).absolute().parent.parent
CONFIG = ROOT / "pyproject.toml"
SHEBANG = "#!/usr/bin/env -S uv run --script"
# The PEP 723 block, as its reference implementation matches it.
BLOCK = re.compile(r"(?m)^# /// (?P<type>[a-zA-Z0-9-]+)$\s(?P<content>(^#(| .*)$\s)+)^# ///$")


def files() -> list[Path]:
    """Return the Python files of the repository, including the new ones, relative to the root."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.py", ":!:.specify/"],
        check=True,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        encoding="utf-8",
        errors="surrogateescape",
    ).stdout
    return sorted(Path(name) for name in out.split("\0") if name and (ROOT / name).exists())


def dependencies(path: Path) -> tuple[str, ...] | None:
    """Return the dependencies of a uv script, or None if it is not one."""
    text = (ROOT / path).read_text(encoding="utf-8")
    if not text.startswith(SHEBANG + "\n"):
        return None
    blocks = [m for m in BLOCK.finditer(text) if m["type"] == "script"]
    if len(blocks) != 1:
        return None
    content = "".join(line[2:] for line in blocks[0]["content"].splitlines(keepends=True))
    return tuple(sorted(tomllib.loads(content).get("dependencies", [])))


def run(*args: str | Path) -> bool:
    """Run a command in the root and return whether it succeeds."""
    sys.stdout.flush()
    return subprocess.run([str(arg) for arg in args], check=False, cwd=ROOT).returncode == 0


def ruff(*args: str | Path) -> bool:
    """Run ruff and return whether it succeeds."""
    return run(sys.executable, "-m", "ruff", *args)


def mypy(groups: dict[tuple[str, ...], list[Path]]) -> bool:
    """Type check each group of scripts in an environment with their dependencies.

    The groups whose dependencies this script has too, such as the modules and the scripts without dependencies, are
    checked together in the environment of this script.
    """
    own = set(dependencies(Path(__file__).absolute().relative_to(ROOT)) or ())
    local = [path for deps, paths in sorted(groups.items()) if set(deps) <= own for path in paths]
    ok = not local or run(sys.executable, "-m", "mypy", f"--config-file={CONFIG}", *local)
    for deps, paths in sorted(groups.items()):
        if not set(deps) <= own:
            # The environment of these scripts, with mypy added.
            python: list[str | Path] = [
                *("uv", "run", "-q", "--no-project"),
                f"--with-requirements={Path(__file__).absolute()}",
                f"--with-requirements={paths[0]}",
                *("python", "-I"),
            ]
            ok = run(*python, "-m", "mypy", f"--config-file={CONFIG}", *paths) and ok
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
        print(f"{path}: not a uv script, with the `{SHEBANG}` shebang and a PEP 723 block", file=sys.stderr)

    match args.action:
        case "check":
            ok = ruff("check", *paths)
            ok = ruff("format", "--check", *paths) and ok
            ok = mypy(groups) and ok
        case "fix":
            ok = ruff("check", "--fix", *paths)
            ok = ruff("format", *paths) and ok
        case _:
            ok = ruff("format", *paths)
    sys.exit(0 if ok and not bad else 1)


if __name__ == "__main__":
    main()
