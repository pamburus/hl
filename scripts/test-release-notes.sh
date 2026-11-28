#!/usr/bin/env bash
#
# Checks the release notes that git-cliff makes with cliff.toml, for each way a change can land on a release line:
#
# * a squashed pull request, `<title> (#N)`
# * a commit pushed straight to the line, with no pull request
# * a pull request landed as a merge commit, with the subject `Merge pull request #N from ...`, signed, as GitHub signs
#   them
# * a pull request landed as a merge commit, with the pull request title as the subject, `<title> (#N)`, and with a
#   merge of the line into the pull request branch
# * nested pull requests: a feature branch with pull requests merged into it, with either subject, and one squashed
#   into it
# * a `Regressed-by` fix of a pull request in the release, squashed, and in a merge-commit pull request with another
#   commit
# * a `Regressed-by` fix of a pull request in an earlier release
# * a `Regressed-by` fix of a pull request with no commits of its own, only a nested one
# * a forward merge of a release line, with a squashed pull request, a merge-commit pull request and a commit with no
#   pull request on that line
# * a branch merged without a pull request
#
# A pull request landed with rebase and merge is not covered: its commits keep no number, as cliff-merged-pr.sh says.
#
# It builds a repository with these changes in a temporary directory, renders the notes of the release, and compares
# them with the expected notes below. It renders them a second time with a range that ends at the release tag while
# HEAD is on another branch, with CLIFF_TIP set to that tag. A warning of the preprocessor fails the test. With
# `--print`, it prints the notes of the first rendering instead, to update the expected ones.
#
# Usage: scripts/test-release-notes.sh [--print]

set -euo pipefail

# CDPATH would make cd print the directory, and mktemp returns a relative path for a relative TMPDIR, which breaks
# once the test changes into the repository.
root=$(CDPATH='' cd -- "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "${work}"' EXIT
# A failed command substitution still assigns, so the absolute path goes to work only once it is known.
absolute=$(CDPATH='' cd -- "${work}" && pwd)
work=${absolute}

expected=$(
	cat << 'EOF'


## Added

- Added squashed feature by @ in #10, #16
- Added first merged feature by @ in #11, #17
- Added outer feature by @ in #13, #20
- Added inner merged feature by @ in #14, #19
- Added inner title-merged feature by @ in #21
- Added follow-up feature by @ in #17
- Added feature nested in a pull request with no commits of its own by @ in #26

## Fixed

- Correct second merged change by @ in #11, #17
- Correct inner squashed change by @ in #15
- Crash in pull request with no commits of its own by @ in #27
- Correct release-line squashed change by @ in #23
- Correct release-line merged change by @ in #24
- Correct release-line direct change by @ in #22
- Crash from earlier release by @ in #18
- Correct local branch change

## Performance

- Speed up first title-merged change by @ in #12
- Speed up second title-merged change by @ in #12

## Documentation

- Describe direct change

## Other

- Change develop meanwhile


**Full Changelog**: https://github.com///compare/v0.0.1...v0.0.2
EOF
)

# Keep the environment of the caller out of the test repository: a git hook sets GIT_DIR or GIT_INDEX_FILE, and
# CLIFF_TIP, GITHUB_REPO, GITHUB_TOKEN or GIT_CLIFF__* change what git-cliff renders.
for name in $(compgen -e); do
	if [[ ${name} =~ ^(GIT_|GITHUB_|CLIFF_) ]]; then
		unset "${name}"
	fi
done
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.invalid GIT_COMMITTER_NAME=test GIT_COMMITTER_EMAIL=test@example.invalid

# Each commit is a minute later than the one before, so that the order of the commits does not depend on how git-cliff
# breaks ties.
time=946684800
tick() {
	time=$((time + 60))
	export GIT_AUTHOR_DATE="@${time} +0000" GIT_COMMITTER_DATE="@${time} +0000"
}
commit() {
	tick
	git commit -q --allow-empty "$@"
}
merge() {
	tick
	git merge -q --no-ff "$@"
}

mkdir -p "${work}/scripts"
cp "${root}/cliff.toml" "${work}/"
cp "${root}/scripts/cliff-merged-pr.sh" "${work}/scripts/"
cd "${work}"
git init -q -b develop
# GitHub signs the merges it makes, and with log.showSignature git prints the signature check before the subject.
ssh-keygen -q -t ed25519 -N '' -C test -f .git/signing-key
git config gpg.format ssh
git config user.signingkey "${work}/.git/signing-key"
git config log.showSignature true
git add -A
commit -m "chore: initial commit"
git tag v0.0.1

# A squashed pull request.
commit -m "feat: add squashed feature (#10)"

# A commit with no pull request.
commit -m "docs: describe direct change"

# A merge-commit pull request with the default subject, signed.
git switch -q -c pr11
commit -m "feat: add first merged feature"
commit -m "fix: correct second merged change"
git switch -q develop
merge -S pr11 -m "Merge pull request #11 from user/pr11" -m "Add merged feature"

# A merge-commit pull request with the title as the subject, and a merge of develop into it.
git switch -q -c pr12
commit -m "perf: speed up first title-merged change"
git switch -q develop
commit -m "chore: change develop meanwhile"
git switch -q pr12
merge develop -m "Merge branch 'develop' into pr12"
commit -m "perf: speed up second title-merged change"
git switch -q develop
merge pr12 -m "perf(follow): use less CPU (#12)" -m "Closes: #9"

# Nested pull requests: #14 merged with the default subject, #21 merged with the title as the subject, and #15 squashed
# into the feature branch of #13.
git switch -q -c feature
commit -m "feat: add outer feature"
git switch -q -c pr14
commit -m "feat: add inner merged feature"
git switch -q feature
merge pr14 -m "Merge pull request #14 from user/pr14"
commit -m "fix: correct inner squashed change (#15)"
git switch -q -c pr21
commit -m "feat: add inner title-merged feature"
git switch -q feature
merge pr21 -m "feat: add inner title-merged pull request (#21)"
git switch -q develop
merge feature -m "Merge pull request #13 from user/feature"

# A squashed fix of a regression from #10.
commit -m "fix: crash in squashed feature (#16)" -m "Regressed-by: #10"

# A merge-commit pull request with a fix of a regression from #11 and another change.
git switch -q -c pr17
commit -m "fix: crash in first merged feature" -m "Regressed-by: #11"
commit -m "feat: add follow-up feature"
git switch -q develop
merge pr17 -m "Merge pull request #17 from user/pr17"

# A pull request #25 with no commits of its own, only #26 merged into it, and a squashed fix of a regression from #25.
# No line carries #25, so the fix gets a line of its own.
git switch -q -c feature2
git switch -q -c pr26
commit -m "feat: add feature nested in a pull request with no commits of its own"
git switch -q feature2
merge pr26 -m "Merge pull request #26 from user/pr26"
git switch -q develop
merge feature2 -m "Merge pull request #25 from user/feature2"
commit -m "fix: crash in pull request with no commits of its own (#27)" -m "Regressed-by: #25"

# A forward merge of a release line into develop, made on a branch from develop and landed as pull request #22. The
# release line has a squashed pull request #23, a merge-commit pull request #24 and a commit with no pull request, which
# gets the number of the forward merge.
git switch -q -c release/0.0 v0.0.1
commit -m "fix: correct release-line squashed change (#23)"
git switch -q -c pr24
commit -m "fix: correct release-line merged change"
git switch -q release/0.0
merge pr24 -m "Merge pull request #24 from user/pr24"
commit -m "fix: correct release-line direct change"
git switch -q develop
git switch -q -c merge/release-0.0-into-develop
merge release/0.0 -m "Merge branch 'release/0.0' into merge/release-0.0-into-develop"
git switch -q develop
merge merge/release-0.0-into-develop -m "Merge pull request #22 from user/merge/release-0.0-into-develop"

# Squashed fixes of regressions from the inner and the outer of the nested pull requests.
commit -m "fix: crash in inner merged feature (#19)" -m "Regressed-by: #14"
commit -m "fix: crash in outer feature (#20)" -m "Regressed-by: #13"

# A squashed fix of a regression from a pull request in an earlier release.
commit -m "fix: crash from earlier release (#18)" -m "Regressed-by: #5"

# A branch merged without a pull request.
git switch -q -c topic
commit -m "fix: correct local branch change"
git switch -q develop
merge topic -m "Merge branch 'topic' into develop"

render() {
	local notes
	notes=$(git-cliff --tag v0.0.2 "$@" 2> "${work}/cliff.log") || {
		cat "${work}/cliff.log" >&2
		exit 1
	}
	if grep -F "cliff-merged-pr:" "${work}/cliff.log" >&2; then
		exit 1
	fi
	printf '%s' "${notes}"
}

check() {
	if [[ $2 != "${expected}" ]]; then
		echo "$1: the release notes differ from the expected ones (- expected, + actual):" >&2
		diff -u <(printf '%s\n' "${expected}") <(printf '%s\n' "${2}") >&2 || true
		failed=1
	fi
}

actual=$(render v0.0.1..HEAD)

if [[ ${1:-} == --print ]]; then
	printf '%s\n' "${actual}"
	exit 0
fi

failed=0
check "range ending at HEAD" "${actual}"

# The same release, rendered with HEAD on another branch, which git-cliff does not see, and with a variable of the
# preprocessor set in the environment, which it must not take over.
git tag v0.0.2
git switch -q -c elsewhere v0.0.1
commit -m "chore: change another branch"
actual=$(CLIFF_TIP=v0.0.2 pr=42 render v0.0.1..v0.0.2)
check "range ending at a tag, with CLIFF_TIP" "${actual}"

if [[ ${failed} != 0 ]]; then
	# The notes are compared exactly, and another version of git-cliff may render them differently.
	pinned=$(cat "${root}/.github/actions/setup-git-cliff/version" 2> /dev/null) || pinned=
	used=$(git-cliff --version | awk '{print $2}')
	if [[ -z ${pinned} ]]; then
		echo "Note: the git-cliff version could not be read from .github/actions/setup-git-cliff/version" >&2
	elif [[ ${used} != "${pinned}" ]]; then
		echo "Note: rendered with git-cliff ${used}, while CI and the release workflow use ${pinned}" >&2
	fi
	exit 1
fi
echo "✅ release notes are as expected"
