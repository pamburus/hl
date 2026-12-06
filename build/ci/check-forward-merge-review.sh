#!/usr/bin/env bash
set -euo pipefail

branch=$(jq -r '.pull_request.head.ref' "$GITHUB_EVENT_PATH")
head=$(jq -r '.pull_request.head.sha' "$GITHUB_EVENT_PATH")
head_repo=$(jq -r '.pull_request.head.repo.full_name' "$GITHUB_EVENT_PATH")
case "$head_repo:$branch" in
    "$GITHUB_REPOSITORY:merge/stable-into-develop")
        if ! bash "$(dirname "$0")/verified-forward-merge.sh"; then
            echo '::error::The automatic forward-merge branch needs an attestation. Move manual changes to a maintainer-authored PR.'
            exit 1
        fi
        exit 0
        ;;
    "$GITHUB_REPOSITORY:merge/manual-stable-into-develop/"*) ;;
    *)
        base=$(jq -r '.pull_request.base.sha' "$GITHUB_EVENT_PATH")
        # An incoming stable commit can be an ancestor of both tips even when stable has advanced.
        stable_commits=$(git merge-base --all refs/remotes/origin/stable "$head") || {
            status=$?
            if [[ "$status" == 1 ]]; then
                exit 0
            fi
            exit "$status"
        }
        incoming=$(git rev-list -1 "^$base" --stdin <<< "$stable_commits")
        if [[ -z "$incoming" ]]; then
            exit 0
        fi
        ;;
esac

number=$(jq -r '.pull_request.number' "$GITHUB_EVENT_PATH")
author=$(jq -r '.pull_request.user.id' "$GITHUB_EVENT_PATH")
if ! jq -e --arg repo "$GITHUB_REPOSITORY" '
    .pull_request | .head.repo.full_name == $repo and .user.type == "User" and
        (.author_association == "OWNER" or .author_association == "MEMBER" or .author_association == "COLLABORATOR")
' "$GITHUB_EVENT_PATH" >/dev/null; then
    echo '::error::A maintainer must open the manual forward-merge PR.'
    exit 1
fi
reviewers=$(gh api --paginate --slurp "repos/$GITHUB_REPOSITORY/pulls/$number/reviews" |
    jq -r --argjson author "$author" --arg head "$head" '
        flatten | map(select(.state != "COMMENTED" and .state != "PENDING")) |
        group_by(.user.id) | map(max_by(.id)) | .[] |
        select(.state == "APPROVED" and .commit_id == $head and .user.type == "User" and
            .user.id != $author) | .user.login
    ')
while IFS= read -r reviewer; do
    if [[ -n "$reviewer" ]] &&
        [[ "$(gh api "repos/$GITHUB_REPOSITORY/collaborators/$reviewer/permission" --jq '.permission == "write" or .permission == "admin"')" == true ]]; then
        exit 0
    fi
done <<< "$reviewers"
echo '::error::A second person with write access must approve the current manual forward-merge head.'
exit 1
