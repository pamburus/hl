#!/usr/bin/env bash
# A person pushes after the workflow inspected a bot commit on a PR with auto-merge enabled.
set -euo pipefail
workflow="$(dirname "$0")/../../.github/workflows/forward-merge.yml"
repo="$(mktemp -d)"
trap 'rm -rf "$repo"' EXIT
# Run the workflow steps with the same shell options as the runner.
uv run --no-project --with pyyaml==6.0.3 python -c '
import sys, yaml
with open(sys.argv[1]) as workflow:
    steps = yaml.safe_load(workflow)["jobs"]["forward-merge"]["steps"]
for step in steps:
    if step.get("id") in ("check", "cleanup", "publish"):
        with open(sys.argv[2] + "/" + step["id"] + ".sh", "w") as script:
            print(step["run"], file=script)
' "$workflow" "$repo"
cd "$repo"
git init -q
git config user.name Bot
export BOT_EMAIL='bot@example.org' REPO='owner/test' BRANCH='merge/stable-into-develop' SOURCE=stable TARGET=develop
git config user.email "$BOT_EMAIL"
git config commit.gpgSign false
git commit -qm base --allow-empty
git init -q --bare remote.git
git remote add origin "$repo/remote.git"
git push -q origin "HEAD:$TARGET"
git commit -qm merge --allow-empty
git push -q origin "HEAD:$BRANCH"
git config user.email 'person@example.org'
git commit -qm fix --allow-empty

gh() {
  case "$2" in
    list) echo 1 ;;
    --paginate)
      [[ "$3" == --slurp && "$4" == repos/*/commits/*/statuses ]] || return 1
      if grep -Fxq -- "$(cut -d / -f 5 <<< "$4")" approved; then
        echo '[[],[{"context":"forward-merge/automatic","state":"success","creator":{"id":234988995}}]]'
      else
        echo '[[]]'
      fi
      ;;
    --method)
      [[ "$3" == POST && "$*" == *" context=forward-merge/automatic "* &&
        "$*" == *" description=develop:$expected_base "* ]] || return 1
      head="${4##*/}"
      # The object is uploaded, but its branch still has the previous head.
      git --git-dir=remote.git cat-file -e "$head^{commit}" || return 1
      [[ "$(git --git-dir=remote.git rev-parse "refs/heads/$BRANCH")" == "$previous" ]] || return 1
      touch attested
      ;;
    view)
      if [[ "$*" == *'--json state '* ]]; then
        if [[ -f recreate ]]; then
          # Recreate the branch while the PR is still open after deletion.
          if git --git-dir=remote.git show-ref --verify --quiet "refs/heads/$BRANCH"; then
            return 1
          fi
          git push -q ./remote.git "HEAD:$BRANCH"
        fi
        echo OPEN
      else
        echo true
      fi
      ;;
    merge) [[ "$*" == *' --disable-auto' ]] && touch disarmed ;;
    # Push directly to the remote, without refreshing the workflow's tracking ref.
    comment)
      if [[ ! -f recreate && ! -f no-race ]]; then
        [[ -f disarmed ]] || return 1
        git push -q ./remote.git "HEAD:$BRANCH"
      fi
      ;;
    close) touch closed ;;
    *) return 1 ;;
  esac
}
export -f gh
if number=1 head="$(git rev-parse "origin/$BRANCH")" bash -euo pipefail cleanup.sh; then
  echo 'Expected the deletion lease to reject the stale head' >&2
  exit 1
fi
[[ -f disarmed && ! -e closed ]]
[[ "$(git --git-dir=remote.git rev-parse "refs/heads/$BRANCH")" == "$(git rev-parse HEAD)" ]]

# Now cleanup can delete the inspected bot head, but must leave the PR alone if its branch reappears.
git push -q ./remote.git "+HEAD^:refs/heads/$BRANCH"
touch recreate
number=1 head="$(git rev-parse "origin/$BRANCH")" bash -euo pipefail cleanup.sh > cleanup.log
grep -F "::warning::Pull request #1 is still open" cleanup.log
[[ ! -e closed ]]
[[ "$(git --git-dir=remote.git rev-parse "refs/heads/$BRANCH")" == "$(git rev-parse HEAD)" ]]

# A human source commit belongs to the normal bot merge. Only work unique to the merge branch needs protection.
git switch -qc source "origin/$TARGET"
git config user.email 'person@example.org'
git commit -qm source --allow-empty
git push -q origin "HEAD:$SOURCE"
touch approved
git switch -qc candidate "origin/$TARGET"
git config user.email "$BOT_EMAIL"
git merge -q --no-ff -m merge source
git push -qf origin "HEAD:$BRANCH"
git rev-parse HEAD > approved
export BOT_NAME='test[bot]' GITHUB_OUTPUT="$repo/output"
bash -euo pipefail check.sh
grep -Fx 'merge=true' "$GITHUB_OUTPUT"

expect_manual_merge() {
  : > "$GITHUB_OUTPUT"
  bash -euo pipefail check.sh
  grep -Fx 'manual=true' "$GITHUB_OUTPUT"
  if grep -Eq '^(merge|cleanup)=true$' "$GITHUB_OUTPUT"; then
    echo 'Manual work was also routed to automatic publication or deletion' >&2
    exit 1
  fi
}
git config user.email 'person@example.org'
git commit -qm fix --allow-empty
git push -q origin "HEAD:$BRANCH"
expect_manual_merge

git switch -qc target "origin/$TARGET"
git commit -qm advance --allow-empty
git push -q origin "HEAD:$TARGET"
git switch -q candidate
expect_manual_merge
git config user.email "$BOT_EMAIL"
git commit -qm follow-up --allow-empty
git push -q origin "HEAD:$BRANCH"
expect_manual_merge

# Rebuilding the original bot merge is safe even after the target advances.
git push -qf origin "HEAD~2:refs/heads/$BRANCH"
: > "$GITHUB_OUTPUT"
bash -euo pipefail check.sh
grep -Fx 'merge=true' "$GITHUB_OUTPUT"

# Git accepts an empty committer email on a manually amended merge.
git switch -q --detach "origin/$BRANCH"
git -c user.email='' commit -q --amend --no-edit
git push -qf origin "HEAD:$BRANCH"
expect_manual_merge

# A push from a person with bot committer metadata is manual even while stable is ahead.
git -c user.email="$BOT_EMAIL" commit -qm 'manual edit with bot email' --allow-empty
git push -q origin "HEAD:$BRANCH"
# A matching human push is manual even if this exact commit had an earlier attestation.
git rev-parse HEAD >> approved
EVENT_REF="refs/heads/$BRANCH" EVENT_HEAD="$(git rev-parse HEAD)" expect_manual_merge
sed -n '1p' approved > original-proof
mv original-proof approved
expect_manual_merge

# A subsequent develop run must preserve the unattested head even if stable already landed.
git switch -q target
git merge -q --no-ff -m 'land source' source
git push -q origin "HEAD:$TARGET"
expect_manual_merge

# A verified obsolete branch can still be cleaned up.
git push -qf origin "$(cat approved):refs/heads/$BRANCH"
: > "$GITHUB_OUTPUT"
bash -euo pipefail check.sh
grep -Fx 'cleanup=true' "$GITHUB_OUTPUT"
grep -Fx "head=$(cat approved)" "$GITHUB_OUTPUT"

# Publish the proof before the branch can start its PR checks.
git switch -qC candidate "origin/$TARGET"
git commit -qm 'advance target again' --allow-empty
expected_base="$(git rev-parse HEAD)"
git merge -q --no-ff -m 'rebuild forward merge' "origin/$BRANCH"
export previous expected_base GITHUB_RUN_ID=10 GITHUB_RUN_ATTEMPT=1 GITHUB_SERVER_URL=https://example.org
previous="$(git rev-parse "origin/$BRANCH")"
: > "$GITHUB_OUTPUT"
bash -euo pipefail publish.sh
[[ -f attested ]]
grep -Fx "head=$(git rev-parse HEAD)" "$GITHUB_OUTPUT"
[[ "$(git --git-dir=remote.git rev-parse "refs/heads/$BRANCH")" == "$(git rev-parse HEAD)" ]]
if git --git-dir=remote.git show-ref --verify --quiet refs/heads/attest/forward-merge-10-1; then
  echo 'The attestation staging ref was left behind' >&2
  exit 1
fi
