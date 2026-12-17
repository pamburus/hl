#!/usr/bin/env bash
# Success means the publishing app attested the exact head against the exact base.
set -euo pipefail

if ! jq -e --arg repo "$GITHUB_REPOSITORY" '
    .pull_request |
    .head.repo.full_name == $repo and .user.id == 234988995 and
    ((.base.ref == "develop" and .head.ref == "merge/stable-into-develop") or
     (.base.ref == "stable" and .head.ref == "merge/master-into-stable"))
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
