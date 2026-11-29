# shellcheck shell=bash
#
# Recognizes the issues of a repository that a commit message or a pull request closes, for the scripts that source it.
#
# The caller sets `repo` to <owner/repo> and enables `shopt -s nocasematch` before sourcing it.

repo_re=${repo//./\\.}
# GitHub closing keywords, optionally followed by a colon, referring to an issue of this repository.
closing_re="(^|[^[:alnum:]_])(close[sd]?|fix(e[sd])?|resolve[sd]?):?[[:space:]]+(#|${repo_re}#|https://github\\.com/${repo_re}/issues/)([0-9]+)([^[:alnum:]_]|$)"
# The start of a line, also of one listed in the message of a squashed pull request.
line_start="(^|"$'\n'")[[:space:]*-]*"
# A full or abbreviated commit hash.
hash_re='[0-9a-f]{7,40}'
# Lines written by `git revert`, which quote the reverted subject, closing keywords included: the subject, also when
# listed in the message of a squashed pull request, and the references to the reverted commit and, for a merge, to its
# parent made with `--reference`.
revert_subject_re="${line_start}((Revert|Reapply) \"|This reverts commit |changes made to ${hash_re} \\()"

# Calls a function for each match of a pattern in a text, with the groups of the match in BASH_REMATCH.
for_each_match() {
	local pattern=$1 rest=$2 callback=$3 match
	while [[ ${rest} =~ ${pattern} ]]; do
		match=${BASH_REMATCH[0]}
		"${callback}"
		rest=${rest#*"${match}"}
	done
}

# Adds the issues that a commit message closes to the named associative array.
collect_closed() {
	# shellcheck disable=SC2034 # Used by add_closed, which it calls.
	local -n closed=$1
	local line
	while IFS= read -r line; do
		[[ ${line} =~ ${revert_subject_re} ]] || for_each_match "${closing_re}" "${line}" add_closed
	done <<< "$2"
}

# shellcheck disable=SC2329 # Called by for_each_match.
add_closed() {
	# shellcheck disable=SC2004,SC2034 # A nameref to an associative array, which shellcheck does not follow.
	closed[${BASH_REMATCH[5]}]=1
}
