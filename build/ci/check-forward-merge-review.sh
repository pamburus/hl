#!/usr/bin/env bash
# Check a PR into the target of a forward-merge pair: the reserved branch of a pair needs the attestation of the
# publishing app, a conflict or manual branch of a pair needs a resolution merge, and a PR that brings in the history
# of a pair's source may change only the paths the pair allows.
set -euo pipefail

# A resolution parent must come from one line and bring history absent from the other.
from_line() {
    local parent=$1 line=$2 other=$3 unique
    git merge-base --is-ancestor "$parent" "$line" || return 1
    unique=$(git rev-list -1 "$parent" "^$other") || return 1
    [[ -n "$unique" ]]
}

# Whether the head brings in history of the source line that the base lacks.
brings_source() {
    local commits status
    # A source line that no longer exists brings nothing.
    if ! git rev-parse --verify -q "refs/remotes/origin/$1^{commit}" >/dev/null; then
        return 1
    fi
    # An incoming source commit can be an ancestor of both tips even when the source has advanced.
    commits=$(git merge-base --all "refs/remotes/origin/$1" "$head") || {
        status=$?
        if [[ "$status" == 1 ]]; then
            return 1
        fi
        exit "$status"
    }
    [[ -n "$(git rev-list -1 "^$base" --stdin <<< "$commits")" ]]
}

# Merge the head into the base, and print the commit. It differs from the base in what the PR changes there, however many
# common ancestors the two have.
merge_result() {
    local tree
    # A PR with conflicts cannot merge, so it fails here.
    tree=$(git merge-tree --write-tree "$base" "$head") || return
    git -c user.name=policy -c user.email=policy@localhost commit-tree "$tree" -p "$base" -p "$head" -m "Merge result"
}

policy=$(dirname "$0")
# The workflow of an older line may extract only the policy scripts from stable, so read the pairs from the same
# snapshot then. A pairs file that does not parse fails the check.
pairs_file="$policy/forward-merge-pairs.json"
if [[ -f "$pairs_file" ]]; then
    pairs=$(<"$pairs_file")
else
    pairs=$(git show refs/remotes/origin/stable:build/ci/forward-merge-pairs.json) || exit 1
fi
jq -e 'type == "array"' <<< "$pairs" >/dev/null || exit 1

if jq -e --argjson pairs "$pairs" --arg repo "$GITHUB_REPOSITORY" '
    .pull_request as $pr | $pr.head.repo.full_name == $repo and
    any($pairs[]; .target == $pr.base.ref and .reserved == $pr.head.ref)
' "$GITHUB_EVENT_PATH" >/dev/null; then
    if ! bash "$policy/verified-forward-merge.sh"; then
        echo '::error::The automatic forward-merge branch needs an attestation. Move manual changes to a maintainer-authored PR.'
        exit 1
    fi
    exit 0
fi

target=$(jq -r '.pull_request.base.ref' "$GITHUB_EVENT_PATH")
head=$(jq -r '.pull_request.head.sha' "$GITHUB_EVENT_PATH")
# Only the target of a pair has anything more to check.
paired=$(jq -r --arg target "$target" 'any(.[]; .target == $target)' <<< "$pairs")
[[ "$paired" == true ]] || exit 0
# GitHub does not keep the base commit of the event up to date when the target moves, so take the target as fetched.
base=$(git rev-parse --verify "refs/remotes/origin/$target^{commit}")
# In a rerun after the PR has merged, the target contains the head, which then has nothing more to bring in.
if git merge-base --is-ancestor "$head" "$base"; then
    exit 0
fi
# The forward-merge workflow pushes only the source head to a conflict branch, so a merge there is a person's resolution.
resolved=$(jq -r --arg repo "$GITHUB_REPOSITORY" --arg target "$target" --slurpfile event "$GITHUB_EVENT_PATH" '
    $event[0].pull_request as $pr | $pr.head.ref as $branch |
    .[] | select(.target == $target and $pr.head.repo.full_name == $repo) | . as $pair |
    select(($branch | startswith($pair.manual)) or
        ($branch | startswith($pair.conflict) and (ltrimstr($pair.conflict) | test("^(-[0-9]+-[0-9]+)?$")))) |
    .source
' <<< "$pairs")
while IFS= read -r source; do
    [[ -n "$source" ]] || continue
    line=refs/remotes/origin/$source
    read -r first second extra <<< "$(git show -s --format=%P "$head")"
    if [[ -z "${second:-}" || -n "${extra:-}" ]] ||
        ! { { from_line "$first" "$base" "$line" && from_line "$second" "$line" "$base"; } ||
            { from_line "$second" "$base" "$line" && from_line "$first" "$line" "$base"; }; }; then
        echo "::error::Push a resolution merge that joins $source and $target to the forward-merge PR."
        exit 1
    fi
done <<< "$resolved"
while IFS=$'\t' read -r source paths; do
    if [[ -z "$source" ]] || ! brings_source "$source"; then
        continue
    fi
    result=$(merge_result) || {
        echo "::error::Resolve the conflicts with $target."
        exit 1
    }
    if ! bash "$policy/$paths" "$base" "$result" --sync; then
        echo "::error::A merge of $source into $target may change only the paths that $paths allows."
        exit 1
    fi
done < <(jq -r --arg target "$target" '.[] | select(.target == $target and .paths != null) | [.source, .paths] | @tsv' \
    <<< "$pairs")
