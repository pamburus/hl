#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Check the environment of both Cargo invocations in the coverage runner."""

import os
import runpy
import subprocess
from collections.abc import Mapping, Sequence
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

RUNNER = Path(__file__).resolve().with_name("coverage.py")


def main() -> None:
    """Run through the build and test steps with fake commands in an empty checkout."""
    steps: list[str] = []

    def run(
        args: Sequence[str], *, env: Mapping[str, str] | None = None, **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if args[0] == "rustc":
            return subprocess.CompletedProcess(args, 0, "host: test" if "-vV" in args else "sysroot")
        if args[0] != "cargo":
            return subprocess.CompletedProcess(args, 0, "")
        actual = os.environ if env is None else env
        for name, value in expected.items():
            if actual.get(name) != value:
                msg = f"{args} expected {name}={value}, got {actual.get(name)!r}"
                raise AssertionError(msg)
        steps.append("build" if "--no-run" in args else "test")
        Path("target/coverage").mkdir(parents=True, exist_ok=True)
        Path("target/coverage/test-fake.profraw").touch()
        return subprocess.CompletedProcess(args, 0, "")

    inherited = {"KACHE_SEED_INCREMENTAL": "1", "CARGO_PROFILE_DEV_DEBUG": "1", "RUSTC_WRAPPER": "kache"}
    expected = {"KACHE_SEED_INCREMENTAL": "0", "CARGO_PROFILE_DEV_DEBUG": "0", "RUSTC_WRAPPER": "kache"}
    with TemporaryDirectory() as tmp, chdir(tmp), patch.dict(os.environ, inherited), patch("subprocess.run", run):
        runpy.run_path(str(RUNNER), run_name="__main__")
    if steps != ["build", "test"]:
        msg = f"Expected Cargo to build and run tests, got {steps}"
        raise AssertionError(msg)


if __name__ == "__main__":
    main()
