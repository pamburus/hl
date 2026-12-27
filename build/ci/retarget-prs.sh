#!/usr/bin/env bash

set -euo pipefail

repo=${1:?repository required}
number=${2:?pull request number required}
if [[ ! "$number" =~ ^[1-9][0-9]*$ ]]; then
    echo 'Expected a positive pull request number.' >&2
    exit 1
fi

# Screen only new submissions. Read the live PR so a closed submission is left alone.
submission() {
    gh api "repos/$repo/pulls/$number" --jq '
        select(.state == "open" and .user.type == "User" and
            (.author_association == "FIRST_TIMER" or .author_association == "FIRST_TIME_CONTRIBUTOR"))
        | {author: .user.id, updated_at, body: (.body // "")}'
}

assignment_status() {
    local pr=$1 author issues issue response code assigned
    author=$(jq -er '.author | numbers' <<< "$pr") || exit 1
    if [[ -n "${2:-}" ]]; then
        issues=$2
    else
        issues=$(jq -r '.body | split("\n") | map(
            capture("^(?:Issue|Closes): #(?<id>[1-9][0-9]*)[ \\t\\r]*$").id
        ) | unique[]' <<< "$pr") || exit 1
    fi

    if [[ -z "$issues" ]]; then
        echo missing
        return
    fi
    while read -r issue; do
        [[ "$issue" =~ ^[1-9][0-9]*$ ]] || exit 1
        response=$(curl -sS -H "Authorization: Bearer $GH_TOKEN" -w '%{http_code}' \
            "$GITHUB_API_URL/repos/$repo/issues/$issue") || exit 1
        code=${response: -3}
        case "$code" in
            # Transferred, missing and deleted issues cannot authorize work here.
            301|404|410) assigned=false; break ;;
            200) ;;
            *) echo "Issue #$issue lookup failed (HTTP $code)." >&2; exit 1 ;;
        esac
        assigned=$(jq -r --argjson author "$author" '
            .state == "open" and .pull_request == null and any(.assignees[]; .id == $author)
        ' <<< "${response%???}") || exit 1
        [[ "$assigned" == true ]] || break
    done <<< "$issues"
    if [[ "$assigned" == true ]]; then
        echo true
    else
        echo "$issue"
    fi
}

# Act only on a stable snapshot. Edits do not trigger a new run.
check_assignment() {
    local pr current assigned attempt reopened
    pr=$(submission)
    for ((attempt = 0; attempt < 3; attempt++)); do
        [[ -n "$pr" ]] || exit 0
        assigned=$(assignment_status "$pr")
        # Keep pagination inside the snapshot check. GitHub has no atomic
        # assignment-and-close operation, so minimize the remaining write window.
        if [[ "$assigned" != true && ${1:-} == before-write ]]; then
            reopened=$(gh api --paginate "repos/$repo/issues/$number/events" --jq '
                .[] | select(.event == "reopened") | .event')
            [[ -z "$reopened" ]] || exit 0
            # Assignment can change independently of the PR during pagination.
            # Recheck only the failing issue. If fixed, reconsider the entire list.
            if [[ "$assigned" =~ ^[1-9][0-9]*$ ]]; then
                local status
                status=$(assignment_status "$pr" "$assigned")
                if [[ "$status" == true ]]; then
                    pr=$(submission)
                    continue
                fi
            fi
        fi
        current=$(submission)
        [[ -n "$current" ]] || exit 0
        if [[ "$current" == "$pr" ]]; then
            case "$assigned" in
                true) exit 0 ;;
                missing|[1-9]*) return 0 ;;
                *) echo "Invalid assignment response." >&2; exit 1 ;;
            esac
        fi
        pr=$current
    done
    echo "The submission kept changing during screening. Retry the workflow." >&2
    exit 1
}

if [[ ${3:-} == screen ]]; then
    check_assignment
    # A retry after a failed close can reuse the neutral instructions.
    notice=$(gh api --paginate "repos/$repo/issues/$number/comments" --jq '
        .[] | select(.user.login == "github-actions[bot]" and (.body | startswith("<!-- hl-assignment -->"))) | .id')
    if [[ -z "$notice" ]]; then
        check_assignment before-write
        gh api --silent --method POST "repos/$repo/issues/$number/comments" -f body="<!-- hl-assignment -->
Thanks for your interest in hl! We reserve most issues for maintainer work. For a first contribution, please ask on an issue and wait for a maintainer to assign it to you. Include a separate \`Closes: #N\` or \`Issue: #N\` line for each assigned issue in the description.

We couldn't confirm that every listed issue is open and assigned to you. If an issue closed while you worked, ask there whether the fix is still needed. Once your assignment is confirmed, update the description and reply here so a maintainer can reopen this pull request. If we missed an approval, please let us know here.

See [First-time contributors](https://github.com/$repo/blob/master/CONTRIBUTING.md#first-time-contributors)."
    fi
    check_assignment before-write
    gh api --silent --method PATCH "repos/$repo/pulls/$number" -f state=closed
    exit 0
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
