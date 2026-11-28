#!/usr/bin/env bash
#
# Renders the release notes of a range with git-cliff, as Markdown on stdout, for `just changes`.
#
# Usage: cliff-changes.sh [since [until]]
#
# The range ends at `until`, HEAD by default, and starts at `since`, by default `auto`: the latest release before the
# end. The heading is the release tag at the end; with none, the version at the end, taken from the working tree when
# the end is HEAD.
#
# git-cliff reads the authors from the GitHub commit list that starts at the end of the range. For a range ending at
# HEAD it reads the list of the default branch instead, and master holds only releases. So the range ends at the commit
# hash, which GitHub must have. For a HEAD that GitHub does not have, the range ends at HEAD with a warning, and the
# changes since the last release on master show 'by @' with no author; for another commit that GitHub does not have,
# it stops with an error.
#
# Requires git, git-cliff, gh with a login, cargo and jq.

set -euo pipefail

repo=pamburus/hl
since=${1:-auto}
until=${2:-HEAD}

end=$(git rev-parse --verify "${until}^{commit}")
head=$(git rev-parse HEAD)

if [[ ${since} == auto ]]; then
	since=$(git -c versionsort.suffix=- tag -l "v*.*.*" --merged "${end}" --no-contains "${end}" --sort=-version:refname | head -1)
fi
if [[ -z ${since} ]]; then
	echo "error: no release precedes ${until}, pass the start of the range" >&2
	exit 1
fi

tag=$(git -c versionsort.suffix=- tag -l "v*.*.*" --points-at "${end}" --sort=-version:refname | head -1)
if [[ -z ${tag} && ${end} == "${head}" ]]; then
	version=$(cargo metadata --no-deps --format-version 1 | jq -r '.packages[] | select(.name == "hl") | .version')
	tag=v${version:?}
elif [[ -z ${tag} ]]; then
	version=$(git show "${end}:Cargo.toml" | sed -n '/^\[workspace\.package\]/,/^\[/s/^version = "\(.*\)"$/\1/p')
	tag=v${version:?}
fi

# Asking for the hash only keeps GitHub from building the diff.
if ! error=$(gh api -H 'Accept: application/vnd.github.sha' "repos/${repo}/commits/${end}" --silent 2>&1); then
	if [[ ${error} != *"No commit found for SHA"* ]]; then
		echo "error: cannot check whether GitHub has ${until}: ${error}" >&2
		exit 1
	fi
	if [[ ${end} != "${head}" ]]; then
		echo "error: GitHub does not have ${until}, push it first" >&2
		exit 1
	fi
	echo "warning: GitHub does not have HEAD, so the changes since the last release on master show 'by @' with no author; push HEAD to list the authors" >&2
	end=HEAD
fi

GITHUB_REPO=${repo} \
GITHUB_TOKEN=$(gh auth token) \
CLIFF_TIP=${end} \
	git-cliff --tag "${tag:?}" "${since:?}..${end}"
