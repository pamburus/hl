#!/usr/bin/env bash

set -euo pipefail

source=${1:?master commit required}
policy="$(dirname "$0")/check-master-paths.sh"
target=$(git rev-parse HEAD)

# Only reviewed automation may differ from the release that master exposes.
git fetch --no-tags origin '+refs/tags/latest:refs/tags/latest'
latest=$(git rev-parse --verify 'refs/tags/latest^{commit}')
git merge-base --is-ancestor "$latest" "$target"
bash "$policy" "$latest" "$source" --history || exit 1
if ! git merge --no-ff -m 'ci: merge master automation into stable' "$source"; then
    if git rev-parse --verify -q MERGE_HEAD >/dev/null; then
        # The same report as scripts/forward-merge.py gives, for the conflict draft.
        {
            echo 'error: resolve and add these files:'
            git diff --name-only --diff-filter=U | sed 's/^/  /'
        } >&2
        git merge --abort
        exit 3
    fi
    exit 1
fi

# Check the resulting stable tree too, including Git's automatic conflict resolution.
# A person resolves a merge that the policy refuses, like a conflict: both have the status 3.
status=0
bash "$policy" "$target" HEAD --sync || status=$?
if ((status)); then
    git reset --hard "$target"
    exit "$status"
fi
