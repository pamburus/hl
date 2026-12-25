#!/usr/bin/env bash

set -euo pipefail

base=${1:?base commit required}
head=${2:?head commit required}
mode=${3:-}
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
changes="$scratch/changes"

if [[ "$mode" == --github ]]; then
    [[ "$base" =~ ^[0-9a-f]{40}$ && "$head" =~ ^[0-9a-f]{40}$ ]]
    endpoint="repos/${GITHUB_REPOSITORY:?}/git"
    gh api "$endpoint/commits/$base" > "$scratch/base-commit.json"
    gh api "$endpoint/commits/$head" > "$scratch/head-commit.json"
    jq -e --arg sha "$base" '.sha == $sha' "$scratch/base-commit.json" >/dev/null
    jq -e --arg sha "$head" --arg base "$base" \
        '.sha == $sha and [.parents[].sha] == [$base]' "$scratch/head-commit.json" >/dev/null

    for side in base head; do
        tree=$(jq -er '.tree.sha | select(test("^[0-9a-f]{40}$"))' "$scratch/$side-commit.json")
        gh api "$endpoint/trees/$tree?recursive=1" > "$scratch/$side-tree.json"
        jq -e --arg sha "$tree" \
            '.sha == $sha and .truncated == false and
             (.tree | type == "array" and length == (map(.path) | unique | length))' \
            "$scratch/$side-tree.json" >/dev/null
    done

    # Include directory entries to detect added and removed trees, but ignore
    # their hashes because any approved file edit changes its parent trees.
    jq -jn --slurpfile base "$scratch/base-tree.json" --slurpfile head "$scratch/head-tree.json" '
        def entries:
            .tree | map({key: .path, value: {
                mode, type, sha: (if .type == "tree" then null else .sha end)
            }}) | from_entries;
        ($base[0] | entries) as $old |
        ($head[0] | entries) as $new |
        (($old + $new) | keys_unsorted[]) as $path |
        $old[$path] as $before | $new[$path] as $after |
        select($before != $after) |
        (if $before == null then "A" elif $after == null then "D" else "M" end) as $status |
        ":\($before.mode // "000000") \($after.mode // "000000") - - \($status)\u0000\($path)\u0000"
    ' > "$changes"
else
    if [[ "$mode" == --sync ]]; then
        git merge-base --is-ancestor "$base" "$head"
    elif [[ "$(git rev-list --parents -n 1 "$head")" != "$head $base" ]]; then
        echo 'Expected a single commit directly on master.' >&2
        exit 1
    fi

    # Disable rename detection to check both ends of every rename.
    git diff --raw --no-abbrev --no-ext-diff --no-renames -z "$base" "$head" -- > "$changes"
fi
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
    .github/workflows/ci-basic.yml
    .github/workflows/ci-coverage.yml
    .github/workflows/ci-master-paths.yml
    .github/workflows/code-scanning.yml
    .github/workflows/label-new-issues.yml
    .github/workflows/label-resolved-issues.yml
    .github/workflows/nix-update.yml
    .github/workflows/perf-gate-report.yml
    .github/workflows/retarget-opened-pr.yml
    .github/workflows/security-update.yml
    .github/workflows/sync-master-automation.yml
    .github/workflows/update.yml
    .github/workflows/write-back-capnp.yml
    README.md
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
