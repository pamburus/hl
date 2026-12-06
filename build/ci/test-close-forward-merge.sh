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
    if step.get("id") in ("check", "cleanup"):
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
if number=1 bash -euo pipefail cleanup.sh; then
  echo 'Expected the deletion lease to reject the stale head' >&2
  exit 1
fi
[[ -f disarmed && ! -e closed ]]
[[ "$(git --git-dir=remote.git rev-parse "refs/heads/$BRANCH")" == "$(git rev-parse HEAD)" ]]

# Now cleanup can delete the inspected bot head, but must leave the PR alone if its branch reappears.
git push -q ./remote.git "+HEAD^:refs/heads/$BRANCH"
touch recreate
number=1 bash -euo pipefail cleanup.sh > cleanup.log
grep -F "::warning::Pull request #1 is still open" cleanup.log
[[ ! -e closed ]]
[[ "$(git --git-dir=remote.git rev-parse "refs/heads/$BRANCH")" == "$(git rev-parse HEAD)" ]]

# The next checkout sees the person's commit under a new bot tip.
git config user.email "$BOT_EMAIL"
git commit -qm merge --allow-empty
git push -q origin "HEAD:$BRANCH"
rm disarmed recreate
number=1 bash -euo pipefail cleanup.sh
[[ -f disarmed && ! -e closed ]]
[[ "$(git --git-dir=remote.git rev-parse "refs/heads/$BRANCH")" == "$(git rev-parse HEAD)" ]]

# A human source commit belongs to the normal bot merge. Only work unique to the merge branch needs protection.
git switch -qc source "origin/$TARGET"
git config user.email 'person@example.org'
git commit -qm source --allow-empty
git push -q origin "HEAD:$SOURCE"
git switch -qc candidate "origin/$TARGET"
git config user.email "$BOT_EMAIL"
git merge -q --no-ff -m merge source
git push -qf origin "HEAD:$BRANCH"
export BOT_NAME='test[bot]' GITHUB_OUTPUT="$repo/output"
bash -euo pipefail check.sh
grep -Fx 'merge=true' "$GITHUB_OUTPUT"

git config user.email 'person@example.org'
git commit -qm fix --allow-empty
git push -q origin "HEAD:$BRANCH"
: > "$GITHUB_OUTPUT"
bash -euo pipefail check.sh
grep -Fx 'pr=true' "$GITHUB_OUTPUT"

git switch -qc target "origin/$TARGET"
git commit -qm advance --allow-empty
git push -q origin "HEAD:$TARGET"
git switch -q candidate
expect_manual_merge() {
  : > "$GITHUB_OUTPUT"
  if bash -euo pipefail check.sh > check.log; then
    echo 'Expected the workflow to stop for a maintainer' >&2
    exit 1
  fi
  grep -F "::error::" check.log
  ! grep -Eq '^(pr|merge|cleanup)=true$' "$GITHUB_OUTPUT"
}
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

# Cleanup must also keep the manual merge once the source lands independently.
git switch -q target
git merge -q --no-ff -m 'land source' source
git push -q origin "HEAD:$TARGET"
: > "$GITHUB_OUTPUT"
bash -euo pipefail check.sh
grep -Fx 'cleanup=true' "$GITHUB_OUTPUT"
head="$(git rev-parse "origin/$BRANCH")"
touch no-race
number=1 bash -euo pipefail cleanup.sh
[[ "$(git --git-dir=remote.git rev-parse "refs/heads/$BRANCH")" == "$head" ]]
