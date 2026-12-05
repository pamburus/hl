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

for number in {1..7}; do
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
