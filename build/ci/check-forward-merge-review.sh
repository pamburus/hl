#!/usr/bin/env bash
set -euo pipefail

branch=$(jq -r '.pull_request.head.ref' "$GITHUB_EVENT_PATH")
case "$branch" in
    merge/stable-into-develop)
        if ! bash "$(dirname "$0")/verified-forward-merge.sh"; then
            echo '::error::The automatic forward-merge branch needs an attestation. Move manual changes to a maintainer-authored PR.'
            exit 1
        fi
        ;;
    merge/manual-stable-into-develop/*)
        number=$(jq -r '.pull_request.number' "$GITHUB_EVENT_PATH")
        author=$(jq -r '.pull_request.user.id' "$GITHUB_EVENT_PATH")
        head=$(jq -r '.pull_request.head.sha' "$GITHUB_EVENT_PATH")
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
                [[ "$(gh api "repos/$GITHUB_REPOSITORY/collaborators/$reviewer/permission" --jq '.user.permissions.push')" == true ]]; then
                exit 0
            fi
        done <<< "$reviewers"
        echo '::error::A second person with write access must approve the current manual forward-merge head.'
        exit 1
        ;;
esac
