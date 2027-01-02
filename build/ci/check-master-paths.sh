#!/usr/bin/env bash

set -euo pipefail

# Exits with 3 when it refuses a path, and with another status when it fails.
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
    jq -e --arg sha "$head" '.sha == $sha' "$scratch/head-commit.json" >/dev/null
    if ! jq -e --arg base "$base" '[.parents[].sha] == [$base]' "$scratch/head-commit.json" >/dev/null; then
        echo '::error::A pull request to master must be a single commit directly on the latest commit of master. Squash its commits and rebase it. "Update branch" adds a merge commit, so choose "Update with rebase" there.'
        exit 1
    fi

    for side in base head; do
        tree=$(jq -er '.tree.sha | select(test("^[0-9a-f]{40}$"))' "$scratch/$side-commit.json")
        gh api "$endpoint/trees/$tree?recursive=1" > "$scratch/$side-tree.json"
        jq -e --arg sha "$tree" \
            '.sha == $sha and .truncated == false and
             (.tree | type == "array" and length == (map(.path) | unique | length))' \
            "$scratch/$side-tree.json" >/dev/null
    done

    # The trees are complete, so the entries of the files in a directory cover it.
    jq -jn --slurpfile base "$scratch/base-tree.json" --slurpfile head "$scratch/head-tree.json" '
        def entries:
            .tree | map(select(.type != "tree") | {key: .path, value: {mode, type, sha}}) | from_entries;
        ($base[0] | entries) as $old |
        ($head[0] | entries) as $new |
        (($old + $new) | keys_unsorted[]) as $path |
        $old[$path] as $before | $new[$path] as $after |
        select($before != $after) |
        (if $before == null then "A" elif $after == null then "D" else "M" end) as $status |
        ":\($before.mode // "000000") \($after.mode // "000000") - - \($status)\u0000\($path)\u0000"
    ' > "$changes"
else
    if [[ "$mode" == --sync || "$mode" == --history ]]; then
        git merge-base --is-ancestor "$base" "$head"
    elif [[ "$(git rev-list --parents -n 1 "$head")" != "$head $base" ]]; then
        echo 'Expected a single commit directly on master.' >&2
        exit 1
    fi

    # Disable rename detection to check both ends of every rename.
    git diff --raw --no-abbrev --no-ext-diff --no-renames -z "$base" "$head" -- > "$changes"
fi
if [[ ! -s "$changes" && "$mode" != --sync && "$mode" != --history ]]; then
    echo 'Expected an automation change.' >&2
    exit 1
fi

# Until the next release, master may also take the files that it needs from stable. A sync into stable leaves them alone.
allowed='.master + ."until-next-release"'
if [[ "$mode" == --sync ]]; then
    allowed=.master
fi
owners=$(dirname "$0")/workflow-owners.json
while IFS= read -r -d '' metadata; do
    IFS= read -r -d '' path
    case "$metadata" in
        ':100644 100644 '*' M' | ':100755 100755 '*' M' | \
            ':000000 100644 '*' A' | ':000000 100755 '*' A' | ':100644 000000 '*' D' | ':100755 000000 '*' D')
            status=0
            jq -e --arg path "$path" "$allowed | any(. == \$path)" "$owners" >/dev/null || status=$?
            case "$status" in
                0) continue ;;
                1) ;;
                *) exit 1 ;;
            esac
            ;;
    esac
    printf 'Ineligible change: %q (%s)\n' "$path" "$metadata" >&2
    exit 3
done < "$changes"
