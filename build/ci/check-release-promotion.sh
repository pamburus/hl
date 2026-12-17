#!/usr/bin/env bash

set -euo pipefail

candidate=${1:?release commit required}
prerelease=${2:?prerelease flag required}
[[ "$prerelease" == false ]] || exit 0

# Read both refs in one snapshot. The caller uses these values as push leases.
refs=$(git ls-remote --refs origin refs/tags/latest refs/heads/master)
latest=$(awk '$2 == "refs/tags/latest" { print $1 }' <<< "$refs")
master=$(awk '$2 == "refs/heads/master" { print $1 }' <<< "$refs")
[[ -n "$latest" ]] || exit 0

if ! git cat-file -e "${latest}^{commit}" 2>/dev/null; then
    git fetch --no-tags origin "$latest"
fi
latest_commit=$(git rev-parse --verify "${latest}^{commit}")
git rev-parse --verify "${candidate}^{commit}" >/dev/null
git merge-base --is-ancestor "$latest_commit" "$candidate" || {
    status=$?
    # An older release stays on its own line.
    if [[ "$status" == 1 ]]; then
        exit 0
    fi
    exit "$status"
}

: "${master:?missing master branch}"
if ! git cat-file -e "${master}^{commit}" 2>/dev/null; then
    git fetch --no-tags origin "$master"
fi
if [[ "$latest" == "$candidate" ]]; then
    git merge-base --is-ancestor "$candidate" "$master"
    printf 'current %s %s\n' "$latest" "$master"
elif git merge-base --is-ancestor "$master" "$candidate"; then
    printf 'advance %s %s\n' "$latest" "$master"
else
    echo 'Merge master automation into the release line before publishing.' >&2
    exit 1
fi
