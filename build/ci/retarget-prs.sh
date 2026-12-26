#!/usr/bin/env bash

set -euo pipefail

repo=${1:?repository required}
number=${2:?pull request number required}
if [[ ! "$number" =~ ^[1-9][0-9]*$ ]]; then
    echo 'Expected a positive pull request number.' >&2
    exit 1
fi

# A maintainer may already have moved or closed the PR since the opening event.
current=$(gh api "repos/$repo/pulls/$number" --jq '
    select(.state == "open" and .base.ref == "master")
    | [.head.ref, .head.repo.full_name == .base.repo.full_name] | @tsv')
[[ -n "$current" ]] || exit 0
IFS=$'\t' read -r head_ref same_repo <<< "$current"

# Reserved branches, and those of Renovate for master, request the master path. Its required check decides eligibility.
if [[ "$same_repo" == true && ( "$head_ref" == automation/master/* || "$head_ref" == renovate/master-* ) ]]; then
    exit 0
fi

# Use REST endpoints covered by the App token's pull-requests permission.
if [[ "$same_repo" == true && ( "$head_ref" == develop || "$head_ref" == stable || "$head_ref" == release/* ) ]]; then
    gh api --silent --method PATCH "repos/$repo/pulls/$number" -f state=closed
    gh api --silent --method POST "repos/$repo/issues/$number/comments" \
        -f body="The \`master\` branch receives product changes through releases. Changes from \`$head_ref\` reach it with the next release, so this pull request is closed."
else
    gh api --silent --method PATCH "repos/$repo/pulls/$number" -f base=develop
    gh api --silent --method POST "repos/$repo/issues/$number/comments" \
        -f body="The base branch has been changed to \`develop\`. The \`master\` branch receives product changes through releases and reserves direct pull requests for default-branch automation."
fi
