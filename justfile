# Justfile for hl project - convenient command runner
# Run `just --list` to see all available commands

set lazy
set lists
set unstable

# NixOS helpers

nix-files := "flake.nix nix/*.nix"
nix-docker-image := "hl-nixos-helper"
nix-docker-base := """
    docker run --rm \
        -t \
        --platform=linux/$(uname -m) \
        --security-opt seccomp=unconfined \
        -v "$(pwd)":/etc/nixos \
        -w /etc/nixos \
        """
nix-docker := nix-docker-base + nix-docker-image + " "
nix-result := ".build/nix"

# Previous version tag
previous-tag := shell("git -c versionsort.suffix=- tag -l \"v*.*.*\" --merged HEAD --sort=-version:refname | head -1")

# Repository state, needed for build metadata in the resulting version
repository-state := shell('git rev-parse HEAD') / if shell('git status --porcelain') == '' { 'clean' } else { 'dirty' }

# Export repository state for the cargo build script
export HL_BUILD_SRC_STATE := repository-state

# The pinned tools that setup links into .tools/<os>/<arch>/bin come first for every recipe, before any other version
# on PATH. The system and the machine have the names that just gives them, which setup gets from here too.
export HL_TOOLS_PLATFORM := os() / arch()
export PATH := justfile_directory() / ".tools" / HL_TOOLS_PLATFORM / "bin" + PATH_VAR_SEP + env("PATH")
export HL_BINSTALL_CACHE := env("HL_BINSTALL_CACHE", justfile_directory() / ".tools" / HL_TOOLS_PLATFORM / "bootstrap")

# The sample log that the screenshots show, `cafe.log` unless `SCREENSHOT_SAMPLE` names another
screenshot-sample := env("SCREENSHOT_SAMPLE", "cafe.log")

# The URI of the theme schema of the checkout, which taplo takes only as a URI, with each character of the path that a
# URI or the shell reads escaped, so that a checkout path such as `hl #2` names the file
theme-schema-uri := "file://" + (if os_family() == "windows" { "/" + replace(replace(replace(encode_uri_component(justfile_directory()), "%2F", "/"), "%5C", "/"), "%3A", ":") } else { replace(encode_uri_component(justfile_directory()), "%2F", "/") }) + "/schema/json/theme.schema.json"

# The tracked files that are meant to be changed locally, which skip-ignored makes git skip
ignored-tracked-files := ".vscode/settings.json"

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
fmt-nix: (run-nixfmt nix-files)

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
    @if command -v nix > /dev/null; then \
        nix fmt --check; \
    fi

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

[doc('Run the standard local CI checks')]
ci: check test test-coverage lint audit fmt-check check-schema test-check-toml check-tool-versions check-automation-environment test-release-notes test-label-resolved-issues test-check-pr-issues test-cargo-audit-fix test-ci-inputs test-bench-compare test-lint-files test-retarget-prs test-setup-nightly test-setup-run test-wait-pr test-install-cross test-release-assets
    @echo "✅ All local CI checks passed"

[doc('Dry-run Renovate against GitHub using the local config')]
[env("RENOVATE_TOKEN", if env("RENOVATE_TOKEN", "") == "" { shell("gh auth token") } else { env("RENOVATE_TOKEN") })]
[env("RENOVATE_CONFIG_FILE", justfile_directory() / ".github/renovate.json")]
[env("RENOVATE_X_IGNORE_RE2", "true")]
renovate-dry-run: (need "renovate" "https://docs.renovatebot.com/getting-started/running/#cli")
    renovate --platform=github --onboarding=false --require-config=ignored --dry-run=full pamburus/hl

[doc('Check the stable Cargo security updater and the checks of the lockfile')]
test-cargo-audit-fix:
    @scripts/test-cargo-audit-fix.py
    @scripts/test-check-new-vulnerabilities.py
    @scripts/test-check-lockfile-update.py

[doc('Check the release notes that git-cliff makes for each way a change can land')]
test-release-notes: (setup "git-cliff")
    @scripts/test-release-notes.py

[doc('Rehearse a committed patch through the upstream forward-merge destinations')]
[positional-arguments]
check-forward-merge pr-base remote="origin": (setup "cargo-edit")
    @uv run --script scripts/check-forward-merge.py --remote "$2" "$1"

# The hosted checks use the destination's versions of the selected recipes.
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

[doc('Check which issues scripts/label-resolved-issues.py takes the resolved label from')]
test-label-resolved-issues: check-uv
    @scripts/test-label-resolved-issues.py
    @scripts/test-sync-issue-statuses.py

[doc('Check which declarations and follow-up items count toward issue references')]
test-check-pr-issues: check-uv
    @uv run --with-requirements scripts/check-pr-issues.py --script scripts/test-check-pr-issues.py

[doc('Test pull request CI input selection')]
test-ci-inputs: check-uv
    @scripts/test-ci-inputs.py

[doc('Test the classification and reports of the benchmark comparison')]
test-bench-compare: check-uv
    @scripts/test-bench-compare.py

[doc('Test verified Cross installation and source fallback')]
test-install-cross: check-uv
    @scripts/test-install-cross.py

[doc('Test draft release asset verification and Nix hash generation')]
test-release-assets: check-uv
    @scripts/test-release-assets.py

[doc('Check that the linters check only the files of the repository, also from a git hook')]
test-lint-files: check-uv
    @scripts/test-lint-files.py

[doc('Check which pull requests the retargeting job closes or moves')]
test-retarget-prs:
    @bash build/ci/test-retarget-prs.sh

[doc('Check that formatting setup requires the plain nightly toolchain')]
test-setup-nightly: check-uv
    @bash build/ci/test-setup-nightly.sh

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
    @base="$1"; shift; scripts/bench-compare.py --base "$base" "$@"

[doc('Run stress tests on a release build, `profile` is `quick` or `full`, example: `just stress-test full --case long-line`')]
stress-test profile="quick" *args: build-release
    @scripts/stress-test.py --hl "${CARGO_TARGET_DIR:-target}/release/hl" --profile {{ profile }} {{ args }}

[doc('Compare instruction counts of the working tree with where it forked from {{base}}, in Docker on macOS, example: `just perf-gate origin/develop --mode sort`')]
perf-gate base="origin/develop" *args:
    @scripts/perf-gate.py --base {{ base }} {{ args }}

[doc('Check that the actions that bundle a tool bundle the version of it that the recipes use')]
check-tool-versions: check-uv
    @scripts/check-tool-versions.py

[doc('Check that only the listed jobs use the automation environment, and test that check')]
check-automation-environment: check-uv
    @build/ci/check-automation-environment.py .github/workflows
    @build/ci/test-check-automation-environment.py

[doc('Validate files against their schemas')]
check-schema: (run-tool "tombi" ["lint"]) (setup "schema")
    @scripts/check-toml.py
    taplo check --no-auto-config --schema "{{ theme-schema-uri }}" src/testing/assets/themes/test.toml

[doc('Test which TOML files Taplo validates')]
test-check-toml: (setup "schema")
    @scripts/test-check-toml.py

# Regenerates the checked-in Cap'n Proto bindings with the compiler pinned in `flake.lock`.
#
# The compiler stamps its own version into the generated sources, so taking it from the flake keeps
# the result identical everywhere rather than depending on what happens to be installed locally. The
# Rust toolchain comes from the same place because the fallback container has none; a machine with
# `nix` installed uses it directly, one without falls back to Docker.
# Keep Docker's Cargo artifacts off the bind mount, where rustc can intermittently fail to read them.
capnp-nix-docker := nix-docker-base + "-e CARGO_TARGET_DIR=/tmp/cargo-capnp " + nix-docker-image + " "

[doc("Regenerate the Cap'n Proto bindings with the pinned compiler")]
regenerate-capnp: (nix-run-local-or-docker capnp-nix-docker "nix" ["shell", "--inputs-from", "path:.", "nixpkgs#capnproto", "nixpkgs#cargo", "nixpkgs#rustc", "nixpkgs#gcc", "--command", "contrib/bin/regenerate-capnp.sh"])

[doc('Refresh the schema directives and theme versions in the default TOML files')]
refresh-defaults: (setup "build")
    HL_REFRESH_DEFAULTS=1 cargo check --locked

[doc('Regenerate the golden file of the sort index, from which the build script derives the index version')]
generate: (setup "build")
    cargo test --locked --test integration index::generate_golden_file -- --exact --ignored

[doc("Check checkout integrity and regeneration using the installed Cap'n Proto compiler")]
test-build-checkout: check-uv
    @scripts/test-build-checkout.py

[doc('Install binary and man pages')]
install: (setup "build") install-man-pages
    cargo install --path . --locked

[doc('Install binary and man pages and copy with versioned name')]
install-versioned: install
    @cp ~/.cargo/bin/hl ~/.cargo/bin/$(~/.cargo/bin/hl --version | tr ' ' '-')

[doc('Install man pages')]
[script]
install-man-pages:
    mkdir -p ~/share/man/man1
    cargo run --release --locked -- --config - --man-page >~/share/man/man1/hl.1.tmp
    mv -f ~/share/man/man1/hl.1.tmp ~/share/man/man1/hl.1
    echo $(tput setaf 3)NOTE:$(tput sgr0) ensure $(tput setaf 2)~/share/man$(tput sgr0) is added to $(tput setaf 2)MANPATH$(tput sgr0) environment variable

[doc('Build and publish new release')]
release type="patch": (setup "cargo-edit")
    gh workflow run -R pamburus/hl release.yml --ref $(git branch --show-current) --field release-type={{ type }}

[doc('Show current version')]
version:
    @cargo read-manifest | jq -r .version

[doc('Bump version')]
bump type="alpha": (setup "cargo-edit")
    cargo set-version --package hl --bump {{ type }}

[doc('List changes since the previous release, or in a range, example: `just changes v0.36.3 v0.36.4`')]
[script]
changes since="auto" until="HEAD": (setup ["git-cliff", "bat"])
    set -euo pipefail
    scripts/cliff-changes.py "{{ since }}" "{{ until }}" | bat -l md --paging=never

[doc('Show previous release tag')]
previous-tag:
    @echo {{ previous-tag }}

[doc('Create screenshots')]
screenshots: build
    @contrib/bin/screenshot.py light {{ quote(screenshot-sample) }}
    @contrib/bin/screenshot.py dark {{ quote(screenshot-sample) }}

[doc('Nix-specific commands (require Nix to be installed)')]
nix-dev: (need "nix" "https://nixos.org/download")
    nix develop

[doc('Run all Nix flake checks')]
nix-check: (run-nix ["flake", "check", "--all-systems", "--print-build-logs"])

[doc('Update all Nix flake inputs')]
nix-update: (run-nix ["flake", "update"])

[doc('Build all defined Nix package variants')]
nix-build: (run-nix ["build", ".#default", "--out-link", (nix-result / "default")]) (run-nix ["build", ".#bin", "--out-link", (nix-result / "bin")])

[doc('Show the dependency tree of the Nix derivation')]
nix-deps:
    #!/usr/bin/env bash
    set -euo pipefail
    if command -v nix-tree > /dev/null; then
        nix-tree ./result
    else
        echo "Error: nix-tree is not installed. Run 'nix develop' to enter a shell where it is available"
        exit 69
    fi

[doc('Show `hl --help`')]
usage *args: build
    @./target/debug/hl --config - --help {{ args }}

[doc('Show `hl --help=long`')]
usage-long *args: build
    @./target/debug/hl --config - --help=long {{ args }}

[doc('Generate the README help previews and plain-text help')]
readme-help: (setup "build")
    uv run --script scripts/readme-help.py

[doc('Check that the README help assets match the current CLI')]
check-readme-help: (setup "build")
    uv run --script scripts/readme-help.py --check

[doc('Convert all Mermaid (.mmd) files to SVG')]
mmd2svg:
    #!/usr/bin/env bash
    set -euo pipefail

    # Check if Docker is available
    if ! command -v docker > /dev/null; then
        echo "Error: Docker is not installed"
        echo "Please install Docker from: https://www.docker.com/get-started"
        exit 69
    fi

    # Check if Docker daemon is running
    if ! docker info > /dev/null 2>&1; then
        echo "Error: Docker is not running"
        echo "Please start Docker Desktop or your Docker daemon"
        exit 69
    fi

    # Find and convert all .mmd files
    find . -name "*.mmd" -type f | while read -r mmd_file; do
        svg_file="${mmd_file%.mmd}.svg"

        # Get absolute paths
        abs_mmd_file=$(pwd)/"$mmd_file"
        abs_svg_file=$(pwd)/"$svg_file"
        mmd_dir=$(dirname "$abs_mmd_file")
        mmd_name=$(basename "$mmd_file")
        svg_name=$(basename "$svg_file")

        echo "Converting: $mmd_file → $svg_file"

        # Run mermaid-cli in Docker
        docker run --rm -u $(id -u):$(id -g) \
            -v "$mmd_dir":/data \
            minlag/mermaid-cli:latest \
            -i "/data/$mmd_name" \
            -o "/data/$svg_name" \
            -b transparent
    done

    echo "✓ All Mermaid files converted to SVG"

# Helper function to run a command locally or in Docker if not installed
[private]
nix-run-local-or-docker docker cmd *args:
    #!/usr/bin/env bash
    set -euo pipefail
    if command -v {{ cmd }} >/dev/null 2>&1; then
        {{ cmd }} {{ args }}
    elif ! command -v docker >/dev/null 2>&1; then
        echo "Error: neither {{ cmd }} nor Docker is installed"
        echo "Please install Nix from https://nixos.org/download or Docker from https://www.docker.com/get-started"
        exit 69
    else
        just build-nix-docker-image
        {{ docker }} {{ cmd }} {{ args }}
    fi

# Helper function to run nix commands locally or in Docker
[private]
run-nix *args: (nix-run-local-or-docker nix-docker "nix" args)

# Helper function to run nixfmt commands locally or in Docker
[private]
run-nixfmt *args: (nix-run-local-or-docker nix-docker "nixfmt" args)

# Helper function to build NixOS docker image
[private]
build-nix-docker-image:
    docker build -t {{ nix-docker-image }} build/docker/nix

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

# Helper recipe to install uv, which runs the scripts of the repository, with cargo-binstall if it is missing
[private]
[script]
check-uv:
    set -eu
    if command -v uv >/dev/null; then
        exit 0
    fi
    version=$(jq -erj '."cargo-binstall".version' .github/tool-versions.json)
    installer_version() {
        reported=$("$1" -V 2>/dev/null) || return 0
        printf '%s' "$reported" | tr -d '\r'
    }
    installer=cargo-binstall
    if [ "$(installer_version "$installer")" != "$version" ]; then
        root="$HL_BINSTALL_CACHE/$version"
        installer="$root/bin/cargo-binstall"
        if [ "$(installer_version "$installer")" != "$version" ]; then
            toolchain=$(jq -erj '."cargo-binstall"."rust-toolchain"' .github/tool-versions.json)
            if ! rustup run "$toolchain" cargo --version >/dev/null 2>&1; then
                rustup toolchain install "$toolchain" --profile minimal
            fi
            rustup run "$toolchain" cargo install cargo-binstall --version "$version" --locked --root "$root"
        fi
    fi
    test "$(installer_version "$installer")" = "$version"
    "$installer" uv --no-confirm

# Helper to evaluate repository state hash needed for version build metadata
[private]
repository-state:
    @echo {{ repository-state }}

# Test pull request watcher decisions.
test-wait-pr: check-uv
    @scripts/test-wait-pr.py
