#!/usr/bin/env bash
set -euo pipefail

# A resolution parent must come from one release line and bring history absent from the other.
from_line() {
    local parent=$1 line=$2 other=$3 unique
    git merge-base --is-ancestor "$parent" "$line" || return 1
    unique=$(git rev-list -1 "$parent" "^$other") || return 1
    [[ -n "$unique" ]]
}

branch=$(jq -r '.pull_request.head.ref' "$GITHUB_EVENT_PATH")
head=$(jq -r '.pull_request.head.sha' "$GITHUB_EVENT_PATH")
head_repo=$(jq -r '.pull_request.head.repo.full_name' "$GITHUB_EVENT_PATH")
app_conflict=false
if jq -e --arg repo "$GITHUB_REPOSITORY" '
    .pull_request | .head.repo.full_name == $repo and .user.id == 234988995 and
        (.head.ref | test("^merge/conflict-stable-into-develop(-[0-9]+-[0-9]+)?$"))
' "$GITHUB_EVENT_PATH" >/dev/null; then
    app_conflict=true
fi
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
            if [[ "$status" == 1 && "$app_conflict" == false ]]; then
                exit 0
            fi
            exit "$status"
        }
        incoming=$(git rev-list -1 "^$base" --stdin <<< "$stable_commits")
        if [[ -z "$incoming" ]]; then
            if [[ "$app_conflict" == true ]]; then
                echo '::error::The conflict PR must bring in changes from stable.'
                exit 1
            fi
            exit 0
        fi
        ;;
esac

number=$(jq -r '.pull_request.number' "$GITHUB_EVENT_PATH")
author=$(jq -r '.pull_request.user.id' "$GITHUB_EVENT_PATH")
resolution_author=$author
resolution_committer=$author
if [[ "$app_conflict" == true ]]; then
    # The publishing app opens the PR. The signed resolution identifies the people who cannot approve it.
    # Retries and review events can carry an older snapshot of this setting.
    auto_merge_off=$(gh api "repos/$GITHUB_REPOSITORY/pulls/$number" --jq '.auto_merge == null')
    if [[ "$auto_merge_off" != true ]]; then
        echo '::error::Disable auto-merge on the manual conflict PR.'
        exit 1
    fi
    stable=refs/remotes/origin/stable
    parents=$(git show -s --format=%P "$head")
    read -r first second extra <<< "$parents"
    if [[ -z "$second" || -n "$extra" ]] ||
        ! { { from_line "$first" "$base" "$stable" && from_line "$second" "$stable" "$base"; } ||
            { from_line "$second" "$base" "$stable" && from_line "$first" "$stable" "$base"; }; }; then
        echo '::error::Push a resolution merge that joins stable and develop to the conflict PR.'
        exit 1
    fi

    resolution=$(gh api "repos/$GITHUB_REPOSITORY/commits/$head")
    if ! jq -e '
        .commit.verification.verified == true and
        .committer.type == "User" and (.committer.id | type) == "number"
    ' <<< "$resolution" >/dev/null; then
        echo '::error::Push a GitHub-verified signed resolution merge to the conflict PR.'
        exit 1
    fi
    resolution_author=$(jq -r '.author.id // 0' <<< "$resolution")
    resolution_committer=$(jq -r '.committer.id' <<< "$resolution")
elif ! jq -e --arg repo "$GITHUB_REPOSITORY" '
    .pull_request | .head.repo.full_name == $repo and .user.type == "User" and
        (.author_association == "OWNER" or .author_association == "MEMBER" or .author_association == "COLLABORATOR")
' "$GITHUB_EVENT_PATH" >/dev/null; then
    echo '::error::A maintainer must open the manual forward-merge PR.'
    exit 1
fi
reviewers=$(gh api --paginate --slurp "repos/$GITHUB_REPOSITORY/pulls/$number/reviews" |
    jq -r --argjson author "$author" --argjson resolution_author "$resolution_author" \
        --argjson resolution_committer "$resolution_committer" --arg head "$head" '
        flatten | map(select(.state != "COMMENTED" and .state != "PENDING")) |
        group_by(.user.id) | map(max_by(.id)) | .[] |
        select(.state == "APPROVED" and .commit_id == $head and .user.type == "User" and
            .user.id != $author and .user.id != $resolution_author and .user.id != $resolution_committer) | .user.login
    ')
while IFS= read -r reviewer; do
    if [[ -n "$reviewer" ]] &&
        [[ "$(gh api "repos/$GITHUB_REPOSITORY/collaborators/$reviewer/permission" --jq '.permission == "write" or .permission == "admin"')" == true ]]; then
        exit 0
    fi
done <<< "$reviewers"
echo '::error::A second person with write access must approve the current manual forward-merge head.'
exit 1
