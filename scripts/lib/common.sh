# shellcheck shell=bash
#
# Shared setup of the issue scripts, for the scripts that source it first.
#
# The caller sets `dry_run` to 1 for a dry run.

if ((BASH_VERSINFO[0] < 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] < 4))); then
	echo "$0: bash 4.4 or newer is required" >&2
	exit 1
fi

failed=0

# Runs a command, or prints it in a dry run, and records a failure instead of stopping.
apply() {
	if [[ ${dry_run} == 1 ]]; then
		echo "  (dry run) $*"
	elif ! "$@"; then
		failed=1
	fi
}
