#!/usr/bin/env bash

set -euo pipefail

script=$(dirname "$0")/retarget-prs.sh
test_dir=$(mktemp -d)
trap 'rm -rf "$test_dir"' EXIT
export test_dir

gh() {
    case "$1 $2" in
        'api repos/owner/hl/pulls/'*)
            [[ "$3" == --jq ]] || return 1
            jq -r "$4" "$test_dir/${2##*/}.json"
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
        'api --paginate')
            [[ "$3" == --slurp && "$4" == repos/owner/hl/commits/sync-head/statuses ]] || return 1
            cat "$test_dir/statuses.json"
            ;;
        'api --silent')
            [[ "$3" == --method && "$6" == -f ]] || return 1
            case "$4 $5 $7" in
                'PATCH repos/owner/hl/pulls/'*' state=closed')
                    printf 'close %s\n' "${5##*/}"
                    [[ "${5##*/}" != "${FAIL_CLOSE:-}" ]]
                    ;;
                'PATCH repos/owner/hl/pulls/'*' base=develop')
                    printf 'edit %s\n' "${5##*/}"
                    [[ "${5##*/}" != "${FAIL_EDIT:-}" ]]
                    ;;
                'POST repos/owner/hl/issues/'*'/comments body='*)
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

write_pull_request() {
    local number=$1 head=$2 head_repo=$3 base=$4 state=$5
    jq -n --argjson number "$number" --arg head "$head" --arg head_repo "$head_repo" \
        --arg base "$base" --arg state "$state" '
        {number: $number, state: $state,
         head: {ref: $head, repo: {full_name: $head_repo}},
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
edit 4
comment 4
edit 5
comment 5
edit 9
comment 9
edit 11
comment 11
edit 12
comment 12
EOF

status=0
FAIL_EDIT=4 bash "$script" owner/hl 4 > "$test_dir/actual" || status=$?
[[ "$status" == 1 ]]
diff -u - "$test_dir/actual" <<'EOF'
edit 4
EOF

status=0
FAIL_CLOSE=2 bash "$script" owner/hl 2 > "$test_dir/actual" || status=$?
[[ "$status" == 1 ]]
diff -u - "$test_dir/actual" <<'EOF'
close 2
EOF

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
