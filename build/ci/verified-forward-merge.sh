#!/usr/bin/env bash
# Success means the publishing app attested the exact head of the reserved branch of a forward-merge pair against the
# exact base.
set -euo pipefail

# The workflow of an older line may extract only the policy scripts from stable, so read the pairs from the same
# snapshot then. A pairs file that does not parse fails the check.
pairs_file="$(dirname "$0")/forward-merge-pairs.json"
if [[ -f "$pairs_file" ]]; then
    pairs=$(<"$pairs_file")
else
    pairs=$(git show refs/remotes/origin/stable:build/ci/forward-merge-pairs.json)
fi
jq -e 'type == "array"' <<< "$pairs" >/dev/null

if ! jq -e --arg repo "$GITHUB_REPOSITORY" --argjson pairs "$pairs" '
    .pull_request as $pr |
    $pr.head.repo.full_name == $repo and $pr.user.id == 234988995 and
    any($pairs[]; .target == $pr.base.ref and .reserved == $pr.head.ref)
' "$GITHUB_EVENT_PATH" >/dev/null; then
    exit 1
fi

head=$(jq -r '.pull_request.head.sha' "$GITHUB_EVENT_PATH")
target=$(jq -r '.pull_request.base.ref' "$GITHUB_EVENT_PATH")
base=$(jq -r '.pull_request.base.sha' "$GITHUB_EVENT_PATH")
gh api --paginate --slurp "repos/$GITHUB_REPOSITORY/commits/$head/statuses" |
    jq -e --arg description "$target:$base" '
        any(.[][]; .context == "forward-merge/automatic" and .state == "success" and
            .creator.id == 234988995 and .description == $description)
    ' >/dev/null
