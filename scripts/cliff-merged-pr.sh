#!/usr/bin/env bash
#
# A git-cliff commit preprocessor (`replace_command`) that gives the commits of a pull request landed as a merge
# commit the number of that pull request, as a squashed commit has it.
#
# It reads the commit message from stdin and the commit from COMMIT_SHA, which git-cliff sets. When the subject does
# not end with a pull request number, such as `(#N)`, and the commit came into the first-parent history of the tip
# through the merge of pull request N, it appends ` (#N)` to the subject. GitHub writes the subject of that merge as
# `Merge pull request #N ...` or, when the repository takes it from the pull request title, as `<title> (#N)`. Of
# nested pull requests, such as one merged into a feature branch that is then merged into develop, the innermost one
# gives the number.
#
# The commits of a pull request landed with rebase and merge leave nothing in the history that names the pull request,
# so they keep no number.
#
# The tip is the end of the range that git-cliff renders. git-cliff does not pass it to the command, so the caller
# sets it in CLIFF_TIP; it is HEAD by default. With a range that ends elsewhere and no CLIFF_TIP, commits that came in
# through another line, such as a release branch, get the wrong number or none.
#
# The message is written to stdout, changed or not. On an error, it is written unchanged, with a warning on stderr,
# because git-cliff drops a commit whose preprocessor fails without reporting it.

set -euo pipefail

IFS= read -r -d '' message || true

unchanged() {
	echo "cliff-merged-pr: ${COMMIT_SHA:-<no COMMIT_SHA>}: left unchanged: $1" >&2
	printf '%s' "${message}"
	exit 0
}
trap 'unchanged "a command failed"' ERR

subject=${message%%$'\n'*}
rest=${message:${#subject}}

if [[ ${subject} =~ \ \(#[0-9]+\)$ ]]; then
	printf '%s' "${message}"
	exit 0
fi

[[ -n ${COMMIT_SHA:-} ]] || unchanged "COMMIT_SHA is not set"
tip=${CLIFF_TIP:-HEAD}
pr=

# The oldest commit of the first-parent history of the tip that descends from the commit is the one that brought it in:
# a merge, or its child when the commit is in the first-parent history itself. The two lists are intersected, because
# `--first-parent` combined with `--ancestry-path` misses commits of a branch that has merges of its own. A merge that
# brought the commit in is searched again from its second parent, for a pull request merged inside the branch. The git
# commands run outside of the loop condition, where a failure would not reach the ERR trap.
while :; do
	first_parent=$(git rev-list --first-parent "${COMMIT_SHA}..${tip}")
	ancestry=$(git rev-list --ancestry-path "${COMMIT_SHA}..${tip}")
	landed=$(grep -Fx -f <(printf '%s\n' "${ancestry}") <<< "${first_parent}" | tail -n 1) || landed=
	[[ -n ${landed} ]] || break
	parent=$(git rev-parse "${landed}^1")
	[[ ${parent} != "${COMMIT_SHA}" ]] || break
	merge_subject=$(git log -1 --no-show-signature --format=%s "${landed}")
	if [[ ${merge_subject} =~ ^Merge\ pull\ request\ #([0-9]+) || ${merge_subject} =~ \ \(#([0-9]+)\)$ ]]; then
		pr=${BASH_REMATCH[1]}
	fi
	tip=${landed}^2
done

printf '%s%s%s' "${subject}" "${pr:+ (#${pr})}" "${rest}"
