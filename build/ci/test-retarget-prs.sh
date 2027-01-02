#!/usr/bin/env bash

set -euo pipefail

script=$(dirname "$0")/retarget-prs.sh
test_dir=$(mktemp -d)
trap 'rm -rf "$test_dir"' EXIT
export test_dir

gh() {
    case "$1 $2" in
        'api --paginate')
            if [[ "$3" == repos/owner/hl/issues/13/events ]]; then
                if [[ "${EDIT_AT_EVENTS:-}" == correct && -f "$test_dir/notice" ]] &&
                    jq -e 'length > 0' "$test_dir/notice" >/dev/null; then
                    jq '.body = "Issue: #21"' "$test_dir/13.json" > "$test_dir/edited"
                    mv "$test_dir/edited" "$test_dir/13.json"
                fi
                if [[ "${ASSIGN_AT_EVENTS:-}" == true && -f "$test_dir/notice" ]] &&
                    jq -e 'length > 0' "$test_dir/notice" >/dev/null; then
                    cp "$test_dir/issue-21.json" "$test_dir/issue-22.json"
                fi
                local event=${EVENT:-closed}
                if [[ -f "$test_dir/reopened" ]]; then event=reopened; fi
                jq -n -r --arg event "$event" '[{event:$event}]' | jq -r "$5"
                return 0
            fi
            if [[ "$3" == repos/owner/hl/issues/13/comments ]]; then
                if [[ ! -f "$test_dir/notice" ]]; then echo '[]' > "$test_dir/notice"; fi
                if [[ "${REOPEN_AT:-}" == comments ]]; then touch "$test_dir/reopened"; fi
                jq -r "$5" "$test_dir/notice"
                return 0
            fi
            if [[ "$3" == repos/owner/hl/issues/14/comments ]]; then
                jq -r "$5" "$test_dir/routed"
                return 0
            fi
            [[ "$3" == --slurp && "$4" == repos/owner/hl/commits/sync-head/statuses ]] || return 1
            cat "$test_dir/statuses.json"
            ;;
        'api repos/owner/hl/pulls/'*)
            [[ "$3" == --jq ]] || return 1
            jq -r "$4" "$test_dir/${2##*/}.json"
            ;;
        'api repos/owner/hl/issues/14')
            jq -n --arg type "${CLOSED_BY:-Bot}" '{closed_by: {type: $type}}' | jq -r "$4"
            ;;
        'api repos/owner/hl/git/commits/'*)
            local sha=${2##*/} commit reported
            commit=$(git rev-list --parents -n 1 "$sha")
            reported=$sha
            if [[ "${MISMATCH_SHA_FOR:-}" == "$sha" ]]; then
                reported=0000000000000000000000000000000000000000
            fi
            jq -n --arg sha "$reported" --arg tree "$(git rev-parse "$sha^{tree}")" --arg commit "$commit" '
                {sha: $sha, tree: {sha: $tree}, parents: ($commit | split(" ")[1:] | map({sha: .}))}'
            ;;
        'api repos/owner/hl/git/trees/'*)
            local tree=${2##*/} reported
            tree=${tree%%\?*}
            reported=$tree
            if [[ "${MISMATCH_SHA_FOR:-}" == "$tree" ]]; then
                reported=0000000000000000000000000000000000000000
            fi
            git ls-tree -rt -z "$tree" | jq -Rs \
                --arg sha "$reported" --argjson truncated "${TRUNCATED_TREE:-false}" \
                --argjson duplicate "${DUPLICATE_TREE_PATH:-false}" '
                {sha: $sha, truncated: $truncated, tree: (
                    split("\u0000") | map(select(length > 0) | split("\t") |
                    (.[0] | split(" ")) as $entry |
                    {mode: $entry[0], type: $entry[1], sha: $entry[2], path: .[1]})
                )} | if $duplicate then .tree += [.tree[0]] else . end'
            ;;
        'api graphql')
            [[ "$4" == 'search=repo:owner/hl is:pr is:merged author:newcomer' && -z "${FAIL_SEARCH:-}" ]] || return 1
            jq -n --argjson count "${MERGED:-0}" '{data: {search: {issueCount: $count}}}' | jq -r "$8"
            ;;
        'api --method')
            [[ "$3 $4 $6 $8 ${10}" == "GET repos/owner/hl/pulls state=open base=develop head=${DUPLICATE_HEAD:-}" ]] || return 0
            jq -n --argjson number 40 '[{number: $number}]' | jq -r "${12}"
            ;;
        'api repos/owner/hl/compare/develop...'*)
            jq -n --argjson behind "${BEHIND:-2}" '{behind_by: $behind}' | jq -r "$4"
            ;;
        'api --silent')
            [[ "$3" == --method && "$6" == -f ]] || return 1
            if [[ "$5" == */14 || "$5" == */14/comments ]]; then
                route_step "$5" "$7"
                return
            fi
            case "$4 $5 $7" in
                'PATCH repos/owner/hl/pulls/'*' state=closed')
                    printf 'close %s\n' "${5##*/}"
                    [[ "${5##*/}" != "${FAIL_CLOSE:-}" ]]
                    ;;
                'PATCH repos/owner/hl/pulls/'*' state=open')
                    printf 'open %s\n' "${5##*/}"
                    [[ "$(grep -c open "$test_dir/actual")" -gt "${FAIL_OPEN:-0}" ]]
                    ;;
                'PATCH repos/owner/hl/pulls/'*' base=develop')
                    printf 'edit %s\n' "${5##*/}"
                    [[ "${5##*/}" != "${FAIL_EDIT:-}" ]]
                    ;;
                'POST repos/owner/hl/issues/'*'/comments body='*)
                    if [[ "$5" == */13/comments ]]; then
                        [[ "$7" == 'body=<!-- hl-assignment -->'* ]] || return 1
                        [[ "$7" == *'https://github.com/owner/hl/blob/master/CONTRIBUTING.md#first-time-contributors'* ]] || return 1
                        jq -n --arg body "${7#body=}" '[{id:123,user:{login:"github-actions[bot]"},body:$body}]' > "$test_dir/notice"
                        if [[ "${REOPEN_AT:-}" == post ]]; then touch "$test_dir/reopened"; fi
                        if [[ -n "${ASSIGN_ON_POST:-}" ]]; then
                            cp "$test_dir/issue-21.json" "$test_dir/issue-22.json"
                        fi
                    fi
                    local issue_path=${5%/comments}
                    printf 'comment %s\n' "${issue_path##*/}"
                    ;;
                *) return 1 ;;
            esac
            ;;
        *) return 1 ;;
    esac
}
export -f gh

# Pull request 14 keeps what the script changes, and fails at the step of FAIL_STEP, by its position.
# shellcheck disable=SC2329
route_step() {
    local field=${2%%=*} value=${2#*=}
    echo step >> "$test_dir/steps"
    [[ "$(grep -c step "$test_dir/steps")" != "${FAIL_STEP:-}" ]] || return 1
    if [[ "$field" == body ]]; then
        jq --arg body "$value" '. + [{id: 1, user: {type: "Bot"}, body: $body}]' "$test_dir/routed" > "$test_dir/changed"
        mv "$test_dir/changed" "$test_dir/routed"
        return 0
    fi
    [[ "$field $value" != 'state open' ]] || echo opened >> "$test_dir/opened"
    jq --arg field "$field" --arg value "$value" '
        if $field == "base" then .base.ref = $value else .state = $value end' "$test_dir/14.json" > "$test_dir/changed"
    mv "$test_dir/changed" "$test_dir/14.json"
}
export -f route_step

write_pull_request() {
    local number=$1 head=$2 head_repo=$3 base=$4 state=$5
    jq -n --argjson number "$number" --arg head "$head" --arg head_repo "$head_repo" \
        --arg base "$base" --arg state "$state" '
        {number: $number, state: $state,
         head: {ref: $head, repo: {full_name: $head_repo}, label: (($head_repo | split("/")[0]) + ":" + $head), sha: "abc"},
         base: {ref: $base, repo: {full_name: "owner/hl"}}}' > "$test_dir/$number.json"
}

write_pull_request 1 develop owner/hl master open
write_pull_request 2 stable owner/hl master open
write_pull_request 3 release/0.36 owner/hl master open
write_pull_request 4 stable fork/hl master open
write_pull_request 5 fix/topic owner/hl master open
# The PR may have moved or closed after GitHub queued the opening event.
write_pull_request 6 stable owner/hl release/0.36 open
write_pull_request 7 fix/closed fork/hl master closed

write_pull_request 8 automation/master/renovate owner/hl master open
write_pull_request 9 automation/master/renovate fork/hl master open
write_pull_request 10 renovate/master-actions owner/hl master open
write_pull_request 11 renovate/master-actions fork/hl master open
write_pull_request 12 renovate/stable-actions owner/hl master open

for number in {1..12}; do
    bash "$script" owner/hl "$number"
done > "$test_dir/actual"
diff -u - "$test_dir/actual" <<'EOF'
close 1
comment 1
close 2
comment 2
close 3
comment 3
comment 4
edit 4
comment 5
edit 5
comment 9
edit 9
comment 11
edit 11
comment 12
edit 12
EOF

status=0
FAIL_EDIT=4 bash "$script" owner/hl 4 > "$test_dir/actual" || status=$?
[[ "$status" == 1 ]]
diff -u - "$test_dir/actual" <<'EOF'
comment 4
edit 4
EOF

# A branch that is up to date gets no other new checks for its target.
# shellcheck disable=SC2329
sleep() { :; }
export -f sleep
BEHIND=0 FAIL_OPEN=2 bash "$script" owner/hl 4 > "$test_dir/actual"
diff -u - "$test_dir/actual" <<'EOF'
comment 4
edit 4
close 4
open 4
open 4
open 4
EOF
status=0
BEHIND=0 FAIL_OPEN=9 bash "$script" owner/hl 4 > "$test_dir/actual" || status=$?
[[ "$status" == 1 && "$(grep -c open "$test_dir/actual")" == 4 && "$(tail -n 1 "$test_dir/actual")" == 'comment 4' ]]

# Another attempt of the job goes on wherever the first one has stopped: at the comment, the move or the closing.
start_routing() {
    write_pull_request 14 topic fork/hl master open
    echo '[]' > "$test_dir/routed"
    rm -f "$test_dir/steps" "$test_dir/opened"
}
export BEHIND=0
for step in 1 2 3; do
    start_routing
    ! FAIL_STEP=$step bash "$script" owner/hl 14 || exit 1
    GITHUB_RUN_ATTEMPT=2 bash "$script" owner/hl 14
    [[ "$(jq -r '[.state, .base.ref] | join(" ")' "$test_dir/14.json")" == 'open develop' ]]
    [[ "$(jq length "$test_dir/routed") $(grep -c opened "$test_dir/opened")" == '1 1' ]]
done
# The same when it was left closed, even if develop has moved on since, unless a person has closed it.
for closer in Bot User; do
    start_routing
    bash "$script" owner/hl 14
    jq '.state = "closed"' "$test_dir/14.json" > "$test_dir/changed"
    mv "$test_dir/changed" "$test_dir/14.json"
    BEHIND=1 CLOSED_BY=$closer GITHUB_RUN_ATTEMPT=2 bash "$script" owner/hl 14
    [[ "$(jq -r .state "$test_dir/14.json")" == "$([[ "$closer" == Bot ]] && echo open || echo closed)" ]]
done
unset BEHIND
unset -f sleep

# The same branch is open for develop already.
DUPLICATE_HEAD=fork:stable bash "$script" owner/hl 4 > "$test_dir/actual"
diff -u - "$test_dir/actual" <<'EOF'
comment 4
close 4
EOF

status=0
FAIL_CLOSE=2 bash "$script" owner/hl 2 > "$test_dir/actual" || status=$?
[[ "$status" == 1 ]]
diff -u - "$test_dir/actual" <<'EOF'
close 2
EOF

# First contributions need an open issue assigned to the author, on every base.
# The child routing script calls this exported test double.
# shellcheck disable=SC2329
curl() {
    local issue=${!#}
    [[ "$issue" =~ ^https://example[.]invalid/repos/owner/hl/issues/[1-9][0-9]*$ ]] || return 1
    if [[ "$issue" == */22 && -f "$test_dir/notice" ]]; then
        case "${REOPEN_AT:-}" in
            before-comment) touch "$test_dir/reopened" ;;
            before-close)
                if jq -e 'length > 0' "$test_dir/notice" >/dev/null; then touch "$test_dir/reopened"; fi
                ;;
        esac
    fi
    if [[ "${EDIT_DURING_LOOKUP:-}" == revoke && "$issue" == */21 ]]; then
        jq '.body = "Issue: #22"' "$test_dir/13.json" > "$test_dir/edited"
        mv "$test_dir/edited" "$test_dir/13.json"
    elif [[ "${EDIT_DURING_LOOKUP:-}" =~ ^(correct|replace|summary|churn)$ && "$issue" == */22 && -s "$test_dir/notice" ]] &&
        jq -e 'length > 0' "$test_dir/notice" >/dev/null; then
        jq --arg mode "$EDIT_DURING_LOOKUP" '
            if $mode == "correct" then .body = "Issue: #21"
            elif $mode == "replace" then .body = "Issue: #23"
            elif $mode == "summary" then .body = "Summary\nIssue: #22"
            else .body += "\nEdit" end
        ' "$test_dir/13.json" > "$test_dir/edited"
        mv "$test_dir/edited" "$test_dir/13.json"
    fi
    case "${issue##*/}" in
        999) printf '503' ;;
        998) printf '404' ;;
        997)
            local option
            for option in "$@"; do
                if [[ "$option" == --location || "$option" == --location-trusted || "$option" =~ ^-[^-]*L ]]; then
                    cat "$test_dir/issue-21.json"
                    printf '200'
                    return
                fi
            done
            printf '301'
            ;;
        996) printf '410' ;;
        *) cat "$test_dir/issue-${issue##*/}.json"; printf '200' ;;
    esac
}
export -f curl
export GH_TOKEN=fake GITHUB_API_URL=https://example.invalid

screen() {
    jq --arg body "$1" --arg association "${2:-FIRST_TIME_CONTRIBUTOR}" '
        .body = $body | .author_association = $association | .user = {id: 42, type: "User", login: "newcomer"}
    ' "$test_dir/6.json" > "$test_dir/13.json"
    bash "$script" owner/hl 13 screen
}

jq -n '{state:"open",assignees:[{id:42}]}' > "$test_dir/issue-21.json"
jq -n '{state:"open",assignees:[{id:7}]}' > "$test_dir/issue-22.json"
jq '.state = "closed"' "$test_dir/issue-21.json" > "$test_dir/issue-23.json"
jq '.pull_request = {}' "$test_dir/issue-21.json" > "$test_dir/issue-24.json"
{
    screen $'Summary\r\nCloses: #21\r\n'
    screen 'Issue: #21' FIRST_TIMER
    screen 'Issue: none' CONTRIBUTOR
    screen 'Issue: #21' NONE
    jq '.state = "closed" | .author_association = "FIRST_TIMER"' "$test_dir/13.json" > "$test_dir/withdrawn"
    mv "$test_dir/withdrawn" "$test_dir/13.json"
    bash "$script" owner/hl 13 screen
} > "$test_dir/actual"
[[ ! -s "$test_dir/actual" ]]
for body in 'Issue: #996' 'Issue: #997' 'Issue: #998' 'Issue: none' 'Fixes #21' 'Issue: #22' 'Issue: #23' 'Issue: #24' $'Issue: #21\nCloses: #22'; do
    rm -f "$test_dir/notice"
    screen "$body" > "$test_dir/actual"
    diff -u - "$test_dir/actual" <<'EOF'
comment 13
close 13
EOF
done
# An API failure must leave the submission alone.
status=0
screen 'Issue: #999' > "$test_dir/actual" || status=$?
[[ "$status" != 0 && ! -s "$test_dir/actual" ]]

rm -f "$test_dir/notice"
status=0
status=0
FAIL_SEARCH=true screen 'Issue: #21' > "$test_dir/actual" || status=$?
[[ "$status" == 1 ]]
MERGED=1 screen 'Issue: none' > "$test_dir/actual"
[[ "$(cat "$test_dir/actual")" == 'The repository has merged a pull request of this author before.' ]]

status=0
FAIL_CLOSE=13 screen 'Issue: none' NONE > "$test_dir/actual" || status=$?
[[ "$status" == 1 ]]
screen 'Issue: none' FIRST_TIMER >> "$test_dir/actual"
diff -u - "$test_dir/actual" <<'EOF'
comment 13
close 13
close 13
EOF
EVENT=reopened screen 'Issue: none' FIRST_TIMER > "$test_dir/actual"
[[ ! -s "$test_dir/actual" ]] || exit 1
rm -f "$test_dir/notice"
REOPEN_AT=comments screen 'Issue: none' > "$test_dir/actual"
[[ ! -s "$test_dir/actual" ]] || exit 1
rm -f "$test_dir/reopened" "$test_dir/notice"
REOPEN_AT=post screen 'Issue: none' > "$test_dir/actual"
[[ "$(cat "$test_dir/actual")" == "comment 13" ]] || exit 1
rm -f "$test_dir/reopened" "$test_dir/notice"
REOPEN_AT=before-comment screen 'Issue: #22' > "$test_dir/actual"
[[ ! -s "$test_dir/actual" ]] || exit 1
rm -f "$test_dir/reopened" "$test_dir/notice"
REOPEN_AT=before-close screen 'Issue: #22' > "$test_dir/actual"
[[ "$(cat "$test_dir/actual")" == "comment 13" ]] || exit 1
rm -f "$test_dir/reopened" "$test_dir/notice"
EDIT_AT_EVENTS=correct screen 'Issue: #22' > "$test_dir/actual"
[[ "$(cat "$test_dir/actual")" == "comment 13" ]] || exit 1
rm -f "$test_dir/notice"
EDIT_DURING_LOOKUP=revoke screen 'Issue: #21' > "$test_dir/actual"
diff -u - "$test_dir/actual" <<'EOF'
comment 13
close 13
EOF
rm -f "$test_dir/notice"
EDIT_DURING_LOOKUP=correct screen $'Issue: #21\nIssue: #22' > "$test_dir/actual"
[[ "$(cat "$test_dir/actual")" == "comment 13" ]]
rm -f "$test_dir/notice"
EDIT_DURING_LOOKUP=replace screen 'Issue: #22' > "$test_dir/actual"
diff -u - "$test_dir/actual" <<'EOF'
comment 13
close 13
EOF
rm -f "$test_dir/notice"
EDIT_DURING_LOOKUP=summary screen 'Issue: #22' > "$test_dir/actual"
diff -u - "$test_dir/actual" <<'EOF'
comment 13
close 13
EOF
status=0
EDIT_DURING_LOOKUP=churn screen 'Issue: #22' > "$test_dir/actual" || status=$?
[[ "$status" == 1 && ! -s "$test_dir/actual" ]]
rm -f "$test_dir/notice"
cp "$test_dir/issue-22.json" "$test_dir/unassigned"
ASSIGN_AT_EVENTS=true screen 'Issue: #22' > "$test_dir/actual"
[[ "$(cat "$test_dir/actual")" == "comment 13" ]]
cp "$test_dir/unassigned" "$test_dir/issue-22.json"
rm -f "$test_dir/notice"
ASSIGN_AT_EVENTS=true screen $'Issue: #22\nIssue: #23' > "$test_dir/actual"
diff -u - "$test_dir/actual" <<'EOF'
comment 13
close 13
EOF
mv "$test_dir/unassigned" "$test_dir/issue-22.json"
rm -f "$test_dir/notice"
ASSIGN_ON_POST=true screen 'Issue: #22' > "$test_dir/actual"
[[ "$(cat "$test_dir/actual")" == "comment 13" ]]
unset -f curl
unset GH_TOKEN GITHUB_API_URL

export GITHUB_REPOSITORY=owner/hl
export GITHUB_EVENT_PATH="$test_dir/sync-event.json"
jq -n '{
    pull_request: {
        base: {ref: "stable", sha: "sync-base"},
        head: {ref: "merge/master-into-stable", sha: "sync-head", repo: {full_name: "owner/hl"}},
        user: {id: 234988995}
    }
}' > "$GITHUB_EVENT_PATH"
attestation="$(dirname "$0")/verified-forward-merge.sh"
for description in stable:sync-base stable:old-base develop:sync-base; do
    jq -n --arg description "$description" '[[{
        context: "forward-merge/automatic", state: "success", creator: {id: 234988995}, description: $description
    }]]' > "$test_dir/statuses.json"
    if [[ "$description" == stable:sync-base ]]; then
        bash "$attestation"
    elif bash "$attestation"; then
        printf 'Accepted a sync attestation for %s\n' "$description" >&2
        exit 1
    fi
done

# Exercise the policy with real trees, including a rename across the allowlist.
script_dir=$(cd "$(dirname "$0")" && pwd)
policy="$script_dir/check-master-paths.sh"
promotion="$script_dir/check-release-promotion.sh"
sync="$script_dir/merge-master-automation.sh"
mkdir "$test_dir/repo"
cd "$test_dir/repo"
git init -q
git config user.name 'Policy test'
git config user.email 'policy-test@example.com'
git config commit.gpgsign false
mkdir -p .github/workflows build/ci scripts
for path in .github/workflows/{retarget-opened-pr,ci-master-paths}.yml build/ci/{retarget-prs,check-master-paths}.sh; do
    printf 'old\n' > "$path"
done
printf 'old\n' > .github/renovate.json
printf 'old\n' > Cargo.toml
printf 'old\n' > README.md
printf 'old\n' > .github/workflows/release.yml
printf 'old\n' > scripts/sync-issue-statuses.py
chmod +x scripts/sync-issue-statuses.py
git add .
git commit -qm base
git commit --allow-empty -qm latest
base=$(git rev-parse HEAD)

expect_rejection() {
    if bash "$policy" "$base" "$(git rev-parse HEAD)" > "$test_dir/actual" 2>&1; then
        printf 'Unexpected approval for %s\n' "$1" >&2
        exit 1
    fi
    if bash "$policy" "$base" "$(git rev-parse HEAD)" --github > "$test_dir/actual" 2>&1; then
        printf 'Unexpected GitHub-path approval for %s\n' "$1" >&2
        exit 1
    fi
    git reset --hard -q "$base"
}

expect_rejection empty
printf 'new\n' > .github/renovate.json
git commit -qam automation
bash "$policy" "$base" "$(git rev-parse HEAD)"
bash "$policy" "$base" "$(git rev-parse HEAD)" --github
if TRUNCATED_TREE=true bash "$policy" "$base" "$(git rev-parse HEAD)" --github; then
    echo 'Expected an incomplete GitHub tree to be rejected.' >&2
    exit 1
fi
if DUPLICATE_TREE_PATH=true bash "$policy" "$base" "$(git rev-parse HEAD)" --github; then
    echo 'Expected duplicate GitHub tree paths to be rejected.' >&2
    exit 1
fi
head=$(git rev-parse HEAD)
for object in "$base" "$head" "$(git rev-parse "$head^{tree}")"; do
    if MISMATCH_SHA_FOR="$object" bash "$policy" "$base" "$head" --github; then
        printf 'Expected mismatched GitHub identity for %s to be rejected.\n' "$object" >&2
        exit 1
    fi
done
printf 'product\n' > Cargo.toml
git commit -qam second
expect_rejection multi-commit
# The output is that of the check on GitHub.
grep -q '^::error::.*single commit directly on the latest commit of master' "$test_dir/actual"

# The button "Update branch" merges master into a pull request that is behind.
git checkout -q --detach "$base^"
printf 'new\n' > .github/renovate.json
git commit -qam automation
git merge -q --no-ff -m "Merge branch 'master'" "$base"
expect_rejection 'merge of master'
grep -q '^::error::.*Update with rebase' "$test_dir/actual"

printf 'product\n' > Cargo.toml
git commit -qam product
expect_rejection product

printf 'new\n' > .github/renovate.json
printf 'product\n' > Cargo.toml
git commit -qam mixed
expect_rejection mixed

# Master takes the files of stable that have an exception.
printf 'new\n' > README.md
git commit -qam 'Change a file of stable'
bash "$policy" "$base" "$(git rev-parse HEAD)"
git reset --hard -q "$base"

printf 'new\n' > .github/workflows/new.yml
git add .github/workflows/new.yml
git commit -qm 'Add a workflow without an owner'
expect_rejection 'added workflow without an owner'

# Master adds and deletes the files that it owns, but only as regular files.
printf 'new\n' > .github/workflows/write-back-capnp.yml
# The directory of this file is new too.
mkdir scripts/lib
printf 'new\n' > scripts/lib/cmd.py
chmod +x scripts/lib/cmd.py
git add .github scripts
git rm -q .github/workflows/ci-master-paths.yml scripts/sync-issue-statuses.py
git commit -qm 'Add and delete owned files'
bash "$policy" "$base" "$(git rev-parse HEAD)"
bash "$policy" "$base" "$(git rev-parse HEAD)" --github
owned=$(git rev-parse HEAD)
git reset --hard -q "$base"

ln -s update.yml .github/workflows/write-back-capnp.yml
git add .github/workflows/write-back-capnp.yml
git commit -qm symlink
expect_rejection 'owned path as a symlink'

# A path that contains listed ones on lines of their own is another path.
printf 'new\n' > $'.github/workflows/write-back-capnp.yml\nREADME.md'
git add .github
git commit -qm 'Add a path with a line break'
expect_rejection 'path with a line break'

git mv .github/renovate.json .github/renovate-old.json
git commit -qm rename
expect_rejection rename

chmod +x .github/renovate.json
git update-index --chmod=+x .github/renovate.json
git commit -qm mode
expect_rejection mode

for path in .github/workflows/{retarget-opened-pr,ci-master-paths}.yml build/ci/{retarget-prs,check-master-paths}.sh; do
    printf 'new\n' > "$path"
done
git commit -qam 'Maintain router and gate'
bash "$policy" "$base" "$(git rev-parse HEAD)"
git reset --hard -q "$base"

printf 'new\n' > build/ci/check-master-paths.sh
printf 'product\n' > Cargo.toml
git commit -qam 'Try changing the policy alongside product files'
expect_rejection 'policy and product'

printf 'new\n' > scripts/sync-issue-statuses.py
git commit -qam 'Maintain a default-branch executable helper'
bash "$policy" "$base" "$(git rev-parse HEAD)"
git reset --hard -q "$base"

printf 'new\n' > .github/workflows/release.yml
git commit -qam 'Modify release publishing'
expect_rejection release

# Run the same preflight as release.yml against a remote with master-only automation.
printf 'new\n' > .github/renovate.json
git commit -qam automation
master=$(git rev-parse HEAD)
git init -q --bare "$test_dir/remote"
git remote add origin "$test_dir/remote"
git push -q origin "$master:refs/heads/master" "$base:refs/tags/latest"
git checkout -q --detach "$base"
printf 'released product\n' > Cargo.toml
git commit -qam release-line
candidate=$(git rev-parse HEAD)

attempt_publication() {
    bash "$promotion" "$1" false >/dev/null &&
        git push -q origin "$1:refs/tags/rehearsal" "$1:refs/heads/stable"
}

if attempt_publication "$candidate" 2> "$test_dir/actual"; then
    echo 'An unsynchronized release would lose master history.' >&2
    exit 1
fi
grep -q 'Merge master automation' "$test_dir/actual"
[[ -z "$(git ls-remote --refs origin refs/tags/rehearsal refs/heads/stable)" ]]
[[ -z "$(bash "$promotion" "$(git rev-parse "$base^")" false)" ]]
[[ -z "$(bash "$promotion" "$candidate" true)" ]]

if bash "$sync" "$candidate" > "$test_dir/actual" 2>&1; then
    echo 'Expected master sync to reject a product change.' >&2
    exit 1
fi
[[ "$(git rev-parse HEAD)" == "$candidate" ]]

# The sync carries files that master added and deleted, also when the release line has added the same one.
printf 'new\n' > .github/workflows/write-back-capnp.yml
git add .github
git commit -qm 'The same workflow on the release line'
bash "$sync" "$owned" > "$test_dir/actual"
[[ "$(git show HEAD:scripts/lib/cmd.py)" == new ]]
[[ ! -e .github/workflows/ci-master-paths.yml ]]
git checkout -q --detach "$candidate"

# A copy of a file of stable reaches stable as no change. When stable has reverted it since, the sync must not restore it.
git checkout -q --detach "$base"
printf 'new\n' > README.md
git commit -qam 'Copy a file of stable'
copied=$(git rev-parse HEAD)
git checkout -q --detach "$candidate"
printf 'new\n' > README.md
git commit -qam 'The same file on the release line'
bash "$sync" "$copied" > "$test_dir/actual"
git checkout -q --detach "$candidate"
status=0
bash "$sync" "$copied" > "$test_dir/actual" 2>&1 || status=$?
[[ "$status" == 3 && "$(git rev-parse HEAD)" == "$candidate" ]]
grep -q 'Ineligible change: README.md' "$test_dir/actual"
# A check that breaks after the merge is a failure, and not a refusal that a person resolves.
mkdir "$test_dir/broken"
cp "$script_dir"/{check-master-paths,merge-master-automation}.sh "$script_dir/workflow-owners.json" "$test_dir/broken"
cat > "$test_dir/broken/jq" <<'EOF'
#!/usr/bin/env bash
[[ "$*" != *'.master | any'* ]] || exit 5
exec "$REAL_JQ" "$@"
EOF
chmod +x "$test_dir/broken/jq"
status=0
REAL_JQ=$(command -v jq) PATH="$test_dir/broken:$PATH" bash "$test_dir/broken/merge-master-automation.sh" "$owned" \
    > "$test_dir/actual" 2>&1 || status=$?
[[ "$status" == 1 && "$(git rev-parse HEAD)" == "$candidate" ]]

printf 'stable automation\n' > .github/renovate.json
git commit -qam 'Conflicting stable automation'
conflict_target=$(git rev-parse HEAD)
status=0
bash "$sync" "$master" > "$test_dir/actual" 2>&1 || status=$?
[[ "$status" == 3 ]]
[[ "$(git rev-parse HEAD)" == "$conflict_target" ]]
[[ -z "$(git status --porcelain)" ]]
if git rev-parse --verify -q MERGE_HEAD >/dev/null; then
    echo 'A conflicting sync must leave the worktree ready for cleanup.' >&2
    exit 1
fi
git checkout -q --detach "$candidate"
bash "$sync" "$master"
git merge-base --is-ancestor "$master" HEAD
candidate=$(git rev-parse HEAD)
[[ "$(bash "$promotion" "$candidate" false)" == "advance $base $master" ]]
attempt_publication "$candidate"
[[ "$(git ls-remote --refs origin refs/tags/rehearsal | cut -f1)" == "$candidate" ]]
[[ "$(git ls-remote --refs origin refs/heads/stable | cut -f1)" == "$candidate" ]]
git push -q --atomic "--force-with-lease=refs/tags/latest:$base" \
    "--force-with-lease=refs/heads/master:$master" origin "$candidate:refs/tags/latest" "$candidate:refs/heads/master"
[[ "$(bash "$promotion" "$candidate" false)" == "current $candidate $candidate" ]]
[[ "$(git show HEAD:.github/renovate.json)" == new ]]
[[ "$(git show HEAD:Cargo.toml)" == 'released product' ]]

# A stale local latest tag must not allow a sync after the remote lookup fails.
git push -q origin :refs/tags/latest
git rev-parse --verify refs/tags/latest >/dev/null
if bash "$sync" "$master" > "$test_dir/actual" 2>&1; then
    echo 'Expected master sync to stop when latest could not be fetched.' >&2
    exit 1
fi
[[ "$(git rev-parse HEAD)" == "$candidate" ]]
