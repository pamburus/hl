#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Exercise the build and Cap'n Proto regeneration in a disposable checkout."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from lib.git import isolated_env, own_files

ROOT = Path(__file__).resolve().parent.parent
BINDINGS = Path("src/index_capnp.rs")
RECORD = Path(".build/capnp/index.capnp.json")
HINT = b"Run `just regenerate-capnp`"


class BuildCheckoutTest(unittest.TestCase):
    """Verify checkout writes are restricted to explicit regeneration."""

    def _check_rejected(self, checkout: Path, env: dict[str, str]) -> None:
        result = subprocess.run(["cargo", "check", "--locked"], cwd=checkout, env=env, check=False, capture_output=True)
        if result.returncode == 0 or HINT not in result.stderr:
            self.fail(f"Expected a regeneration hint and a failed build:\n{result.stderr.decode(errors='replace')}")

    def test_capnp_regeneration_requires_opt_in(self) -> None:
        """Repair a stale record and verify an ordinary build accepts the repaired pair."""
        files = own_files(ROOT)
        with tempfile.TemporaryDirectory(prefix="hl-build-checkout-") as directory:
            checkout = Path(directory)
            for path in files:
                dest = checkout / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / path, dest)

            env = isolated_env()
            env["CARGO_TARGET_DIR"] = str(checkout / "target")
            env.pop("HL_REGENERATE_CAPNP", None)
            env.pop("HL_REFRESH_DEFAULTS", None)
            subprocess.run(["capnp", "--version"], cwd=checkout, env=env, check=True)
            check = ["cargo", "check", "--locked"]
            subprocess.run(check, cwd=checkout, env=env, check=True)

            record = checkout / RECORD
            record.write_text("{}\n", encoding="utf-8")
            before = {path: (checkout / path).read_bytes() for path in files}
            self._check_rejected(checkout, env)
            for path, content in before.items():
                if (checkout / path).read_bytes() != content:
                    self.fail(f"Cargo changed {path}")

            regenerate = ["bash", "contrib/bin/regenerate-capnp.sh"]
            subprocess.run(regenerate, cwd=checkout, env=env, check=True)
            if record.read_bytes() == before[RECORD]:
                self.fail("Regeneration left the stale record unchanged")
            subprocess.run(check, cwd=checkout, env=env, check=True)

            bindings = checkout / BINDINGS
            bindings.write_bytes(b"\xff\n")
            self._check_rejected(checkout, env)
            if bindings.read_bytes() != b"\xff\n":
                self.fail("Cargo changed the malformed bindings")

            subprocess.run(regenerate, cwd=checkout, env=env, check=True)
            subprocess.run(check, cwd=checkout, env=env, check=True)

            theme = checkout / "etc/defaults/themes/hl-dark.toml"
            current = theme.read_text(encoding="utf-8")
            stale = current.replace(
                next(line for line in current.splitlines() if line.startswith("version = ")), 'version = "0.0"'
            )
            theme.write_text(stale, encoding="utf-8")
            subprocess.run(check, cwd=checkout, env=env, check=True)
            if theme.read_text(encoding="utf-8") != stale:
                self.fail("Cargo changed the stale theme version")
            schema_url = current.splitlines()[0].removeprefix("#:schema ")
            env["HL_PENDING_SCHEMA_BASE"] = schema_url.rsplit("/", 1)[0] + "/"
            refresh = ["just", "--set", "repository-state", "fixture", "--no-deps", "refresh-defaults"]
            subprocess.run(refresh, cwd=checkout, env=env, check=True)
            if theme.read_text(encoding="utf-8") != current:
                self.fail("The defaults refresh did not restore the theme version")


if __name__ == "__main__":
    os.chdir(ROOT)
    unittest.main()
