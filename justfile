# Justfile for hl project - convenient command runner
# Run `just --list` to see all available commands

set lazy
set lists
set unstable

# NixOS helpers

nix-files := ["flake.nix", "nix/*.nix"]
nix-result := ".build/nix"

# Previous version tag
previous-tag := shell("git -c versionsort.suffix=- for-each-ref --count=1 --merged=HEAD --sort=-version:refname '--format=%(refname:short)' 'refs/tags/v*.*.*'")

# Repository state, needed for build metadata in the resulting version
repository-state := shell('git rev-parse HEAD') / if shell('git status --porcelain') == '' { 'clean' } else { 'dirty' }

# Export repository state for the cargo build script
export HL_BUILD_SRC_STATE := repository-state

# The pinned tools that setup links into .tools/<os>/<arch>/bin come first for every recipe, before any other version
# on PATH. The system and the machine have the names that just gives them, which setup gets from here too.
export HL_TOOLS_PLATFORM := os() / arch()
export PATH := justfile_directory() / ".tools" / HL_TOOLS_PLATFORM / "bin" + PATH_VAR_SEP + env("PATH")
export HL_BINSTALL_CACHE := env("HL_BINSTALL_CACHE", justfile_directory() / ".tools" / HL_TOOLS_PLATFORM / "bootstrap")

# The command that runs recipes of this file from another recipe
this-just := quote(just_executable()) + " --justfile " + quote(justfile())

# The pins of the tools, read by just itself, because uv, which runs the scripts that read them, can be missing
pins := read(".github/tool-versions.json")
pin-regex(tool, field) := '(?s)^.*"' + tool + '": \{[^}]*"' + field + '": "([^"]*)".*$'
pin(tool, field) := if pins =~ pin-regex(tool, field) { replace_regex(pins, pin-regex(tool, field), '$1') } else { error("no " + field + " of " + tool + " in .github/tool-versions.json") }

# The pinned cargo-binstall, which installs uv when it is missing, and the toolchain that builds it
binstall-version := pin("cargo-binstall", "version")
binstall-toolchain := pin("cargo-binstall", "rust-toolchain")
binstall-root := HL_BINSTALL_CACHE / binstall-version
binstall := binstall-root / "bin" / "cargo-binstall"

# The sample log that the screenshots show, `cafe.log` unless `SCREENSHOT_SAMPLE` names another
screenshot-sample := env("SCREENSHOT_SAMPLE", "cafe.log")

# The tracked files that are meant to be changed locally, which skip-ignored makes git skip
ignored-tracked-files := ".vscode/settings.json"

# Modules

[doc('Tests and checks of code that runs only in hosted workflows, see `just --list tooling`')]
mod tooling 'build/ci/tooling.just'

# Recipes

# Default recipe, executed on `just` without arguments
[private]
default:
    @just --list

[doc('Build the project in debug mode')]
build: (setup "build")
    cargo build --benches

[doc('Build the project in release mode')]
build-release: (setup "build")
    cargo build --release --locked

[doc('Run the application, example: `just run --help`')]
run *args: build
    cargo run -- {{ args }}

[doc('Run tests for all packages in the workspace, example: `just test test-name -- --nocapture`')]
[positional-arguments]
test *args: (setup "build")
    cargo test --workspace "$@"

[doc('Check the code for errors without building an executable')]
check: (setup "build")
    cargo check --workspace --locked

[doc('Lint all code')]
lint: lint-rust lint-markdown lint-yaml lint-python lint-shell lint-spelling

[doc('• Lint Rust')]
lint-rust: clippy

[doc('• Lint Markdown files')]
lint-markdown: (run-tool "markdownlint-cli2")

[doc('• Lint YAML files')]
lint-yaml: check-uv
    @scripts/lint-yaml.py

[doc('• Lint, type check and check the formatting of Python scripts')]
lint-python: check-uv
    @scripts/lint-python.py

[doc('• Lint GitHub Actions workflows and shell scripts')]
lint-shell: check-uv
    @scripts/lint-shell.py

[doc('• Check the spelling of code, docs and configuration')]
lint-spelling: check-uv
    @scripts/lint-spelling.py

# Run the Rust linter (clippy)
[private]
clippy: (setup "clippy")
    cargo clippy --workspace --all-targets --all-features -- -D warnings

[doc('Automatically fix linting issues where possible')]
fix: fix-markdown fix-clippy fix-python

[private]
fix-clippy: (setup "clippy")
    cargo clippy --workspace --all-targets --all-features --fix --allow-dirty --allow-staged

[private]
fix-markdown: (run-tool "markdownlint-cli2" "--fix")

[private]
fix-python: check-uv
    @scripts/lint-python.py fix

[doc('Check for security vulnerabilities in dependencies')]
audit: (setup "audit")
    cargo audit

[doc('Check for outdated dependencies')]
outdated: (setup "outdated")
    cargo outdated --workspace

[doc('Format all Rust, Nix, TOML and Python files')]
fmt: fmt-rust fmt-nix fmt-toml fmt-python
    @echo "✓ All files formatted successfully"

[doc('Format Rust code')]
fmt-rust: (setup "build-nightly")
    cargo +nightly fmt --all

[doc('Format Nix files')]
fmt-nix: (run-nix "nixfmt" nix-files)

[doc('Format TOML files')]
fmt-toml: (run-tool "tombi" ["format"])

[doc('Format Python scripts')]
fmt-python: check-uv
    @scripts/lint-python.py format

[doc('Check formatting without applying changes (for CI)')]
fmt-check: fmt-check-rust fmt-check-nix
    @echo "✓ Formatting is correct"

[doc('Check Rust formatting')]
fmt-check-rust: (setup "build-nightly")
    @cargo +nightly fmt --all --check

[doc('Check Nix formatting')]
fmt-check-nix:
    @{{ if which("nix") { "nix fmt --check" } }}

[doc('Clean build artifacts')]
clean:
    cargo clean
    @rm -f result*

[doc('Make git skip the local changes of the tracked files that are meant to be changed locally')]
skip-ignored:
    @git update-index --skip-worktree {{ ignored-tracked-files }}

[doc('Undo skip-ignored')]
no-skip-ignored:
    @git update-index --no-skip-worktree {{ ignored-tracked-files }}

[doc('Print the system and the machine whose pinned tools the recipes run, such as macos/aarch64')]
platform:
    @echo {{ HL_TOOLS_PLATFORM }}

# The tools are installed first and one after another, so that the recipes that run at the same time find them. Then
# `check` runs alone, because the build script updates the TOML files that other recipes read. The recipes after it must
# not change the checkout. Those that build with cargo wait for each other by the lock of the target directory. The ones
# that take longest come first, so that none of them is left for the end on a machine with few processors.
[doc('Run the standard local CI checks, most of them at the same time')]
ci: (setup ["audit", "build-nightly", "clippy", "git-cliff", "markdownlint-cli2", "schema"]) check (run-recipes [
    "test-release-notes",
    "lint",
    "test",
    "test-check-toml",
    "test-setup-run",
    "audit",
    "test-lint-files",
    "test-coverage",
    "fmt-check",
    "check-schema",
    "check-tool-versions",
    "test-bench-compare",
    "test-wait-pr",
])
    @echo "✅ All local CI checks passed"

[doc('Dry-run Renovate against GitHub using the local config')]
[env("RENOVATE_TOKEN", if env("RENOVATE_TOKEN", "") == "" { shell("gh auth token") } else { env("RENOVATE_TOKEN") })]
[env("RENOVATE_CONFIG_FILE", justfile_directory() / ".github/renovate.json")]
[env("RENOVATE_X_IGNORE_RE2", "true")]
renovate-dry-run: (need "renovate" "https://docs.renovatebot.com/getting-started/running/#cli")
    renovate --platform=github --onboarding=false --require-config=ignored --dry-run=full pamburus/hl

[doc('Check the release notes that git-cliff makes for each way a change can land')]
test-release-notes: (setup "git-cliff")
    @scripts/test-release-notes.py

[doc('Rehearse a committed patch through the upstream forward-merge destinations')]
[positional-arguments]
check-forward-merge pr-base remote="origin": (setup "cargo-edit")
    @uv run --script scripts/check-forward-merge.py --remote "$2" "$1"

# The hosted checks use the destination's versions of the selected recipes. A build only checks the default TOML files
# there, so that it reports a merge that leaves them outdated instead of updating them.
[env("HL_DEFAULTS", "check")]
[private]
[positional-arguments]
check-forward-merge-step destination-justfile:
    @just --justfile "$1" --working-directory . check lint fmt-check-rust check-schema

[doc('Remove the forward-merge rehearsal worktree for this checkout')]
cleanup-forward-merge-check: check-uv
    @uv run --script scripts/check-forward-merge.py --cleanup

[doc('Check the forward merges of release lines that scripts/forward-merge.py makes')]
test-forward-merge: (setup "cargo-edit")
    @scripts/test-forward-merge-ci.py
    @uv run --script scripts/test-forward-merge-check.py

[doc('Test the classification and reports of the benchmark comparison')]
test-bench-compare: check-uv
    @scripts/test-bench-compare.py

[doc('Check that the linters check only the files of the repository, also from a git hook')]
test-lint-files: check-uv
    @scripts/test-lint-files.py

[doc('Check how setup runs tools without installing them, and its exit status when it cannot')]
test-setup-run: check-uv
    @scripts/test-setup-run.py

[doc('Check that setup in a linked worktree shares the tools of the main worktree, in a new git repository')]
test-setup-worktree: check-uv
    @scripts/test-setup-run.py --worktree

[doc('Check the coverage build environment')]
test-coverage: check-uv
    @uv run build/ci/test-coverage.py

[doc('Generate code coverage')]
coverage: (setup "coverage")
    @build/ci/coverage.py

[doc('Show uncovered changed lines comparing to {{base}}')]
uncovered base="origin/develop": (setup "coverage")
    @scripts/coverage-diff-analysis.py -q --ide-links {{ base }}

[doc('Run benchmarks')]
bench *args: (setup "build")
    cargo bench --workspace --locked {{ args }}

[doc('Compare benchmarks of the working tree with where it forked from {{base}}, in alternating pairs, without reference benchmarks, the pipeline benchmarks unless a criterion filter or `--all` selects others, taking options as `cargo bench` does, example: `just bench-compare origin/develop timestamp`')]
[positional-arguments]
bench-compare base="origin/develop" *args: (setup "build")
    @scripts/bench-compare.py --base "$@"

[doc('Run stress tests on a release build, `profile` is `quick` or `full`, example: `just stress-test full --case long-line`')]
stress-test profile="quick" *args: build-release
    @scripts/stress-test.py --hl "${CARGO_TARGET_DIR:-target}/release/hl" --profile {{ profile }} {{ args }}

[doc('Compare instruction counts of the working tree with where it forked from {{base}}, in Docker on macOS, example: `just perf-gate origin/develop --mode sort`')]
perf-gate base="origin/develop" *args:
    @scripts/perf-gate.py --base {{ base }} {{ args }}

[doc('Check that the actions that bundle a tool bundle the version of it that the recipes use')]
check-tool-versions: check-uv
    @scripts/check-tool-versions.py

[doc('Validate files against their schemas')]
check-schema: (run-tool "tombi" ["lint", "--offline"]) (setup "schema")
    @scripts/check-toml.py

[doc('Test which TOML files Taplo validates')]
test-check-toml: (setup "schema")
    @scripts/test-check-toml.py

# Regenerates the checked-in Cap'n Proto bindings with the compiler pinned in `flake.lock`.
#
# The compiler stamps its own version into the generated sources, so taking it from the flake keeps
# the result identical everywhere rather than depending on what happens to be installed locally. The
# Rust toolchain comes from the same place because the fallback container has none; a machine with
# `nix` installed uses it directly, one without falls back to Docker.
[doc("Regenerate the Cap'n Proto bindings with the pinned compiler")]
regenerate-capnp: (run-nix "nix" ["shell", "--inputs-from", "path:.", "nixpkgs#capnproto", "nixpkgs#cargo", "nixpkgs#rustc", "nixpkgs#gcc", "--command", "contrib/bin/regenerate-capnp.sh"])

[doc('Regenerate the golden file of the sort index, from which the build script derives the index version')]
[env("HL_GENERATE_GOLDEN_FILE", "1")]
generate: (setup "build")
    cargo test --locked --test integration index::generate_golden_file -- --exact --ignored

[doc("Check what a build changes in the checkout, and the regeneration using the installed Cap'n Proto compiler")]
test-build-checkout: check-uv
    @scripts/test-build-checkout.py

[doc('Install binary and man pages')]
install: (setup "build") install-man-pages
    cargo install --path . --locked

[doc('Install binary and man pages and copy with versioned name')]
install-versioned: install
    @scripts/install-versioned.py

[doc('Install man pages')]
install-man-pages: (setup "build")
    @scripts/install-man-pages.py

[doc('Build and publish new release')]
release type="patch": (setup "cargo-edit")
    gh workflow run -R pamburus/hl release.yml --ref {{ quote(shell('git symbolic-ref --short HEAD')) }} --field release-type={{ type }}

[doc('Show current version')]
version: check-uv
    @scripts/version.py

[doc('Bump version')]
bump type="alpha": (setup "cargo-edit")
    cargo set-version --package hl --bump {{ type }}

[doc('List changes since the previous release, or in a range, example: `just changes v0.36.3 v0.36.4`')]
[positional-arguments]
changes since="auto" until="HEAD": (setup ["git-cliff", "bat"])
    @scripts/cliff-changes.py --bat "$@"

[doc('Show previous release tag')]
previous-tag:
    @echo {{ previous-tag }}

[doc('Create the screenshots of the theme gallery in extra/, a clone of hl-extra that is made if missing')]
screenshots: build
    @contrib/bin/screenshot.py light {{ quote(screenshot-sample) }}
    @contrib/bin/screenshot.py dark {{ quote(screenshot-sample) }}

[doc('Nix-specific commands (require Nix to be installed)')]
nix-dev: (need "nix" "https://nixos.org/download")
    nix develop

[doc('Run all Nix flake checks')]
nix-check: (run-nix "nix" ["flake", "check", "--all-systems", "--print-build-logs"])

[doc('Update all Nix flake inputs')]
nix-update: (run-nix "nix" ["flake", "update"])

[doc('Build all defined Nix package variants')]
nix-build: (run-nix "nix" ["build", ".#default", "--out-link", (nix-result / "default")]) (run-nix "nix" ["build", ".#bin", "--out-link", (nix-result / "bin")])

[doc('Show the dependency tree of the Nix derivation, in the shell of `nix develop`, which has nix-tree')]
nix-deps: (need "nix-tree" "https://github.com/utdemir/nix-tree, or run `nix develop`")
    nix-tree ./result

[doc('Show `hl --help`')]
usage *args: build
    @./target/debug/hl --config - --help {{ args }}

[doc('Show `hl --help=long`')]
usage-long *args: build
    @./target/debug/hl --config - --help=long {{ args }}

[doc('Generate the README help previews, plain-text help and log screenshots')]
readme-help: (setup "build")
    uv run --script scripts/readme-help.py

[doc('Check that the README help and log screenshots match the current CLI, without changing the checkout')]
[env("HL_DEFAULTS", "check")]
check-readme-help: (setup "build")
    uv run --script scripts/readme-help.py --check

[doc('Convert all Mermaid (.mmd) files to SVG')]
mmd2svg: (need "docker" "https://www.docker.com/get-started") check-uv
    @scripts/mmd2svg.py

# Helper recipe to run a command of Nix, in Docker if it is not installed
[positional-arguments]
[private]
run-nix command *args: check-uv
    @scripts/nix-run.py "$@"

# Helper recipe to ensure required tools are available for a given task
[private]
setup *tools: check-uv
    @contrib/bin/setup.py {{ tools }}

# Helper recipe to run a tool with the first of its runners that works, which may run it without installing it
[positional-arguments]
[private]
run-tool tool *args: check-uv
    @contrib/bin/setup.py run "$@"

# Helper recipe to stop with status 69 and a link to install a tool that the recipes cannot install, if it is missing
[private]
need tool url:
    @{{ if !which(tool) { "echo 'Error: " + tool + " is not installed. Please install it from " + url + "' && exit 69" } }}

# Helper recipe to run recipes at the same time, and show the output of those that fail
[positional-arguments]
[private]
run-recipes *recipes: check-uv
    @scripts/run-recipes.py {{ quote(just_executable()) }} "$@"

# Helper recipe to install uv, which runs the scripts of the repository, if it is missing
[private]
check-uv:
    @{{ if which("uv") { "" } else { this-just + " build-binstall install-uv" } }}

# Helper recipe to install uv with the pinned cargo-binstall. That keeps a record of what it installed, so without
# `--force` it would not bring back a uv that was deleted.
[private]
install-uv:
    {{ quote(binstall) }} uv --no-confirm --force

# Helper recipe to build the pinned cargo-binstall if it is missing. It looks for the program, because cargo goes by its
# own record, and refuses to install over a program that is not in it, such as after an interrupted run.
[private]
build-binstall:
    @{{ if which(binstall) { "" } else { "rustup toolchain install " + binstall-toolchain + " --profile minimal" } }}
    @{{ if which(binstall) { "" } else { "rustup run " + binstall-toolchain + " cargo install cargo-binstall --version " + binstall-version + " --locked --root " + quote(binstall-root) } }}

# Helper to evaluate repository state hash needed for version build metadata
[private]
repository-state:
    @echo {{ repository-state }}

# Test pull request watcher decisions.
test-wait-pr: check-uv
    @scripts/test-wait-pr.py
