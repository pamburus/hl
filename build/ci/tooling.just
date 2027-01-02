# The just module `tooling`: the tests and checks of code that runs only in hosted workflows.
#
# They are not part of `just ci`. docs/guidelines/tooling.md describes what belongs here and when to run it.

# The recipes run at the root of the repository, like those of the main justfile.
set working-directory := '../..'

[doc('Run all tests and checks of this module except the slow ones')]
[parallel]
test: check-automation-environment test-cargo-audit-fix test-cargo-lock-refresh test-check-automation-environment test-check-lockfile-update test-check-new-vulnerabilities test-check-pr-issues test-ci-inputs test-commit-to-update test-install-cross test-label-resolved-issues test-merge-queue test-release-assets test-retarget-prs test-rust-version test-sync-issue-statuses

[doc('Check that only the listed jobs use the automation environment')]
check-automation-environment: check-uv
    @build/ci/check-automation-environment.py .github/workflows

[doc('Test the stable Cargo security updater')]
test-cargo-audit-fix: check-uv
    @scripts/test-cargo-audit-fix.py

[doc('Test the scheduled refresh of the lockfile')]
test-cargo-lock-refresh: check-uv
    @scripts/test-cargo-lock-refresh.py

[doc('Test the check of the jobs that use the automation environment')]
test-check-automation-environment: check-uv
    @build/ci/test-check-automation-environment.py

[doc('Test the check of lockfile updates')]
test-check-lockfile-update: check-uv
    @scripts/test-check-lockfile-update.py

[doc('Test the check for new vulnerabilities')]
test-check-new-vulnerabilities: check-uv
    @scripts/test-check-new-vulnerabilities.py

[doc('Test which declarations and follow-up items count toward issue references')]
test-check-pr-issues: check-uv
    @uv run --with-requirements scripts/check-pr-issues.py --script scripts/test-check-pr-issues.py

[doc('Test pull request CI input selection')]
test-ci-inputs: check-uv
    @scripts/test-ci-inputs.py

[doc('Test the commits of workflows to the branches of dependency updates')]
test-commit-to-update: check-uv
    @scripts/test-commit-to-update.py

[doc('Test the forward merges and the steps of their workflow with Git and Bash (slow)')]
test-forward-merge-ci: check-uv (setup "cargo-edit")
    @scripts/test-forward-merge-ci.py

[doc('Test verified Cross installation and source fallback')]
test-install-cross: check-uv
    @scripts/test-install-cross.py

[doc('Test which issues lose the resolved label')]
test-label-resolved-issues: check-uv
    @scripts/test-label-resolved-issues.py

[doc('Test which steps the merge queue takes for pull requests')]
test-merge-queue: check-uv
    @scripts/test-merge-queue.py

[doc('Test all ways of pull requests through the merge queue (slow)')]
test-merge-queue-courses: check-uv
    @scripts/test-merge-queue-courses.py

[doc('Test the merge queue with Git and Bash (slow)')]
test-merge-queue-git: check-uv
    @scripts/test-merge-queue-git.py

[doc('Test draft release asset verification and Nix hash generation')]
test-release-assets: check-uv
    @scripts/test-release-assets.py

[doc('Test which pull requests the retargeting job closes or moves')]
test-retarget-prs: check-uv
    @bash build/ci/test-retarget-prs.sh

[doc('Test how updates raise the minimum Rust version')]
test-rust-version: check-uv
    @scripts/test-rust-version.py

[doc('Test the reconciliation of issue statuses')]
test-sync-issue-statuses: check-uv
    @scripts/test-sync-issue-statuses.py

# A module does not see the recipes of the main justfile, so these run the ones that install the tools, and uv if it is
# missing.
[private]
setup *tools: check-uv
    @{{ quote(just_executable()) }} --justfile {{ quote(justfile()) }} setup {{ tools }}

[private]
check-uv:
    @{{ quote(just_executable()) }} --justfile {{ quote(justfile()) }} check-uv
