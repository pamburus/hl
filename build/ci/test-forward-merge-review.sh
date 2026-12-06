#!/usr/bin/env bash
set -euo pipefail
scripts="$(cd "$(dirname "$0")" && pwd)"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
export GITHUB_REPOSITORY=owner/test GITHUB_EVENT_PATH="$scratch/event.json" RESPONSES="$scratch"
base=1111111111111111111111111111111111111111
head=2222222222222222222222222222222222222222
edited=3333333333333333333333333333333333333333

gh() {
    case "$*" in
        "api repos/$GITHUB_REPOSITORY/commits/2222222222222222222222222222222222222222/statuses") cat "$RESPONSES/statuses.json" ;;
        "api repos/$GITHUB_REPOSITORY/commits/3333333333333333333333333333333333333333/statuses") echo '[]' ;;
        "api --paginate --slurp repos/$GITHUB_REPOSITORY/pulls/1/reviews") cat "$RESPONSES/reviews.json" ;;
        "api repos/$GITHUB_REPOSITORY/collaborators/reviewer/permission --jq "*) cat "$RESPONSES/push-permission" ;;
        *) return 1 ;;
    esac
}
export -f gh

event() {
    jq -n --arg head "$1" --arg base "$2" --arg branch "$3" --arg login "$4" --arg type "$5" --argjson id "$6" '
        {pull_request: {number: 1, author_association: "OWNER",
            head: {sha: $head, ref: $branch, repo: {full_name: "owner/test"}},
            base: {sha: $base, ref: "develop"}, user: {id: $id, login: $login, type: $type}}}
    ' > "$GITHUB_EVENT_PATH"
}

status() {
    jq -n --argjson creator "$1" --arg base "$base" '
        [{context: "forward-merge/automatic", state: "success", description: ("develop:" + $base), creator: {id: $creator}}]
    ' > "$scratch/statuses.json"
}

verified() { bash "$scripts/verified-forward-merge.sh"; }
review() { bash "$scripts/check-forward-merge-review.sh"; }
expect_failure() {
    if "$@"; then
        echo "Expected failure from $*" >&2
        exit 1
    fi
}

bot_branch=merge/stable-into-develop
event "$head" "$base" "$bot_branch" 'missionis[bot]' Bot 234988995
status 234988995
verified
review

event "$head" "$edited" "$bot_branch" 'missionis[bot]' Bot 234988995
expect_failure verified

# An edited bot PR still needs CodeQL and cannot pass repository checks.
event "$edited" "$base" "$bot_branch" 'missionis[bot]' Bot 234988995
expect_failure verified
expect_failure review

event "$head" "$base" "$bot_branch" 'missionis[bot]' Bot 234988995
status 123
expect_failure verified
expect_failure review

# A maintainer-authored manual resolution needs scanning and current-head approval.
event "$edited" "$base" merge/manual-stable-into-develop/conflict maintainer User 123
expect_failure verified
echo '[[]]' > "$scratch/reviews.json"
expect_failure review
approve() {
    jq -n --arg commit "$1" --arg state "$2" '
        [[{id: 1, state: $state, commit_id: $commit, author_association: "COLLABORATOR",
            user: {id: 456, login: "reviewer", type: "User"}}]]
    ' > "$scratch/reviews.json"
}
approve "$head" APPROVED
expect_failure review
approve "$edited" DISMISSED
expect_failure review
approve "$edited" APPROVED
echo false > "$scratch/push-permission"
expect_failure review
echo true > "$scratch/push-permission"
review
jq '.[0][0].user.type = "Bot"' "$scratch/reviews.json" > "$scratch/bot-review.json"
mv "$scratch/bot-review.json" "$scratch/reviews.json"
expect_failure review

# Run the two workflow steps with a checkout that tries to supply a permissive verifier.
workflows="$scripts/../../.github/workflows"
uv run --no-project --with pyyaml==6.0.3 python - "$workflows" "$scratch" <<'PYTHON'
import sys
from pathlib import Path

import yaml

workflows, scratch = map(Path, sys.argv[1:])
for filename, job, step_name in [
    ("codeql", "analyze", "Check for a verified automatic forward merge"),
    ("repository-checks", "repository-checks", "Check forward-merge review requirements"),
]:
    workflow = yaml.safe_load((workflows / f"{filename}.yml").read_text())
    step = next(step for step in workflow["jobs"][job]["steps"] if step.get("name") == step_name)
    (scratch / f"{filename}.sh").write_text(step["run"])
PYTHON
git init -q --bare "$scratch/remote.git"
git init -q "$scratch/checkout"
cd "$scratch/checkout"
git config user.name Test
git config user.email test@example.org
git config commit.gpgSign false
git remote add origin "$scratch/remote.git"
mkdir -p build/ci
cp "$scripts"/{verified-forward-merge,check-forward-merge-review}.sh build/ci/
git add build
git commit -qm 'protected policy'
git push -q origin HEAD:stable
echo 'exit 0' > build/ci/verified-forward-merge.sh
echo 'exit 0' > build/ci/check-forward-merge-review.sh
export GITHUB_OUTPUT="$scratch/output"
: > "$GITHUB_OUTPUT"

event "$edited" "$base" "$bot_branch" 'missionis[bot]' Bot 234988995
bash -euo pipefail "$scratch/codeql.sh"
[[ ! -s "$GITHUB_OUTPUT" ]]
expect_failure bash -euo pipefail "$scratch/repository-checks.sh"

event "$head" "$base" "$bot_branch" 'missionis[bot]' Bot 234988995
status 234988995
bash -euo pipefail "$scratch/codeql.sh"
grep -Fx 'verified=true' "$GITHUB_OUTPUT"
bash -euo pipefail "$scratch/repository-checks.sh"

echo 'All forward-merge review tests passed'
