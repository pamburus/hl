#!/usr/bin/env bash

set -euo pipefail

base=${1:?base commit required}
head=${2:?head commit required}
if [[ "${3:-}" == --sync ]]; then
    git merge-base --is-ancestor "$base" "$head"
elif [[ "$(git rev-list --parents -n 1 "$head")" != "$head $base" ]]; then
    echo 'Expected a single commit directly on master.' >&2
    exit 1
fi

# Compare the complete trees. Disable rename detection so both ends are checked.
# Retain modes so symlinks, executable files and gitlinks are rejected.
changes=$(mktemp)
trap 'rm -f "$changes"' EXIT
git diff --raw --no-abbrev --no-ext-diff --no-renames -z "$base" "$head" -- > "$changes"
if [[ ! -s "$changes" && "${3:-}" != --sync ]]; then
    echo 'Expected an automation change.' >&2
    exit 1
fi

# GitHub or hosted automation reads these files from master. Product and
# release machinery, and helper files read on another branch, stay excluded.
allowed_paths=(
    .github/FUNDING.yml
    .github/ISSUE_TEMPLATE/bug.yml
    .github/ISSUE_TEMPLATE/config.yml
    .github/ISSUE_TEMPLATE/documentation.yml
    .github/ISSUE_TEMPLATE/feature.yml
    .github/ISSUE_TEMPLATE/maintenance.yml
    .github/ISSUE_TEMPLATE/performance.yml
    .github/agents/speckit.analyze.agent.md
    .github/agents/speckit.checklist.agent.md
    .github/agents/speckit.clarify.agent.md
    .github/agents/speckit.constitution.agent.md
    .github/agents/speckit.converge.agent.md
    .github/agents/speckit.implement.agent.md
    .github/agents/speckit.plan.agent.md
    .github/agents/speckit.specify.agent.md
    .github/agents/speckit.tasks.agent.md
    .github/agents/speckit.taskstoissues.agent.md
    .github/copilot-instructions.md
    .github/dependabot.yml
    .github/issue-labeler.yml
    .github/renovate.json
    .github/workflows/ci-master-paths.yml
    .github/workflows/ci-pr-approval-retarget.yml
    .github/workflows/code-scanning.yml
    .github/workflows/label-new-issues.yml
    .github/workflows/label-resolved-issues.yml
    .github/workflows/nix-update.yml
    .github/workflows/perf-gate-report.yml
    .github/workflows/retarget-opened-pr.yml
    .github/workflows/security-update.yml
    .github/workflows/sync-master-automation.yml
    .github/workflows/update.yml
    build/ci/check-master-paths.sh
    build/ci/retarget-prs.sh
    scripts/label-resolved-issues.py
    scripts/lib/__init__.py
    scripts/lib/cmd.py
    scripts/lib/git.py
    scripts/lib/issues/__init__.py
    scripts/lib/issues/edits.py
    scripts/lib/issues/keywords.py
    scripts/lib/jsonl.py
    scripts/sync-issue-statuses.py
)

while IFS= read -r -d '' metadata; do
    IFS= read -r -d '' path
    if [[ "$metadata" == ':100644 100644 '*$' M' || "$metadata" == ':100755 100755 '*$' M' ]]; then
        for allowed_path in "${allowed_paths[@]}"; do
            if [[ "$path" == "$allowed_path" ]]; then
                continue 2
            fi
        done
    fi
    printf 'Ineligible change: %q (%s)\n' "$path" "$metadata" >&2
    exit 1
done < "$changes"
