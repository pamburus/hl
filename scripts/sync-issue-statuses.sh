#!/usr/bin/env bash
#
# Keeps the issue statuses of open issues in line with the label of resolved issues and with open pull requests:
#
# - In review: the issue has the label, or a pull request that is ready for review closes it.
# - In progress: only draft pull requests close it.
# - Todo: none of the above applies, and the label has just been removed from it, or a pull request has just stopped
#   closing it, by being closed without merging or by an edit of its description. Only an issue that is In review or In
#   progress is moved back. An open issue with a status of closed issues, such as Done after it is reopened, is moved
#   back as well.
#
# The first two rules replace any status. Otherwise the status is left alone, so an issue keeps In review after its pull
# request is merged into a feature branch.
#
# A pull request closes an issue when its description or one of its commit messages has a closing keyword for it, or
# when the issue is linked to it by hand. Issues are never set to Done, because that would close them before the
# release; GitHub sets Done when the release closes them.
#
# Usage: sync-issue-statuses.sh <owner/repo>
#
# Environment:
#   LABEL          label of resolved issues (default: resolved)
#   UNLABELED      numbers of the issues the label has just been removed from, separated by whitespace
#   CLOSED_PR      number of a pull request that has just been closed
#   EDITED_PR      number of a pull request whose description has just been edited
#   PREVIOUS_BODY  description of EDITED_PR before the edit
#   BODY           description of EDITED_PR after the edit
#   DRY_RUN        print the changes instead of making them when set to 1
#
# Issue statuses are in public preview and may change, so a failure here should not block the labeling.

set -euo pipefail
shopt -s nocasematch

repo=${1:?usage: $0 <owner/repo>}
export LABEL=${LABEL:-resolved}
closed_pr=${CLOSED_PR:-}
edited_pr=${EDITED_PR:-}
dry_run=${DRY_RUN:-0}
export REPO=${repo}

# shellcheck source=lib/common.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/common.sh"
# shellcheck source=lib/closing-keywords.sh
source "$(dirname "${BASH_SOURCE[0]}")/lib/closing-keywords.sh"

# An edit that keeps the issues that the description closes, such as a summary written by a bot, changes no status.
if [[ -n ${edited_pr} ]]; then
	declare -A before=() after=()
	collect_closed before "${PREVIOUS_BODY:-}"
	collect_closed after "${BODY:-}"
	if [[ $(printf '%s\n' "${!before[@]}" | sort) == "$(printf '%s\n' "${!after[@]}" | sort)" ]]; then
		echo "The description of pull request #${edited_pr} closes the same issues as before"
		exit 0
	fi
fi

# Runs a GraphQL query on the repository, with the owner and name as variables.
query() {
	gh api graphql -f owner="${repo%%/*}" -f name="${repo#*/}" "$@"
}

# The fields of a pull request that tell which issues it closes. A pull request with more commits or linked issues
# than these limits has the rest ignored, the oldest commits first.
pr_fields='isDraft state body
	closingIssuesReferences(first: 50) { nodes { number repository { nameWithOwner } } }
	commits(last: 100) { nodes { commit { message } } }'
# Prints one line per pull request, with fields separated by `|`: whether it is a draft, the issues of this repository
# linked to it by hand, separated by commas, and the texts that can hold closing keywords, base64-encoded so that they
# fit on the line.
pr_jq='"\(.isDraft)|\([.closingIssuesReferences.nodes[] | select(.repository.nameWithOwner == env.REPO) | .number] | join(","))|\([.body, (.commits.nodes[] | .commit.message)] | join("\n") | @base64)"'

# Adds the issues that a line printed by pr_jq closes to the named associative array.
collect_pr_closed() {
	local -n pr_closed=$1
	local linked text number
	IFS='|' read -r _ linked text <<< "$2"
	collect_closed pr_closed "$(base64 --decode <<< "${text}")"
	for number in ${linked//,/ }; do
		pr_closed[${number}]=1
	done
}

# Statuses mapped to their node ID, and the statuses of closed issues.
declare -A status_id=() closed_status=()
while IFS=$'\t' read -r name id state; do
	status_id[${name}]=${id}
	[[ ${state} != CLOSED ]] || closed_status[${name}]=1
done < <(query -f query='
	query($owner: String!, $name: String!) {
		repository(owner: $owner, name: $name) { planningStatuses(first: 100) { nodes { id name category { state } } } }
	}' --jq '.data.repository.planningStatuses.nodes[]? | "\(.name)\t\(.id)\t\(.category.state)"')
wait $!
for name in 'In review' 'In progress' 'Todo'; do
	if [[ -z ${status_id[${name}]:-} ]]; then
		echo "$0: the repository has no issue status ${name}" >&2
		exit 1
	fi
done

# Open issues, mapped to their node ID, their status and whether they have the label. The fields are separated by `|`,
# because `read` would merge consecutive tabs around an empty status.
declare -A issue_id=() current=() labeled=()
while IFS='|' read -r number id status has_label; do
	issue_id[${number}]=${id}
	current[${number}]=${status}
	labeled[${number}]=${has_label}
done < <(query --paginate -f query='
	query($owner: String!, $name: String!, $endCursor: String) {
		repository(owner: $owner, name: $name) {
			issues(states: OPEN, first: 100, after: $endCursor) {
				nodes { number id status { name } labels(first: 100) { nodes { name } } }
				pageInfo { hasNextPage endCursor }
			}
		}
	}' --jq '.data.repository.issues.nodes[]
		| "\(.number)|\(.id)|\(.status.name // "")|\(any(.labels.nodes[]; .name == env.LABEL))"')
wait $!

declare -A ready=() draft=() dropped=() unlabeled=()
while IFS= read -r line; do
	if [[ ${line} == 'true|'* ]]; then
		collect_pr_closed draft "${line}"
	else
		collect_pr_closed ready "${line}"
	fi
done < <(query --paginate -f query="
	query(\$owner: String!, \$name: String!, \$endCursor: String) {
		repository(owner: \$owner, name: \$name) {
			pullRequests(states: OPEN, first: 20, after: \$endCursor) {
				nodes { ${pr_fields} }
				pageInfo { hasNextPage endCursor }
			}
		}
	}" --jq ".data.repository.pullRequests.nodes[] | ${pr_jq}")
wait $!

if [[ -n ${closed_pr} ]]; then
	line=$(query -F number="${closed_pr}" -f query="
		query(\$owner: String!, \$name: String!, \$number: Int!) {
			repository(owner: \$owner, name: \$name) { pullRequest(number: \$number) { ${pr_fields} } }
		}" --jq ".data.repository.pullRequest | select(.state == \"CLOSED\") | ${pr_jq}")
	[[ -z ${line} ]] || collect_pr_closed dropped "${line}"
fi

# The issues that the description of the edited pull request no longer closes. The rules check first whether a commit of
# it or another pull request still closes them.
if [[ -n ${edited_pr} ]]; then
	for number in "${!before[@]}"; do
		[[ -n ${after[${number}]:-} ]] || dropped[${number}]=1
	done
fi

for number in ${UNLABELED:-}; do
	unlabeled[${number}]=1
done

set_status_mutation='mutation($issue: ID!, $status: ID!) { setIssueStatus(input: {issueId: $issue, statusId: $status}) { clientMutationId } }'
state_query='query($issue: ID!) { node(id: $issue) { ... on Issue { state } } }'

# Sets the status of an open issue unless it already has it. Setting a status of open issues reopens a closed issue, so
# an issue closed since it was listed, for example by a release, is skipped. This narrows the window without closing it,
# because the mutation cannot be made conditional on the state.
set_status() {
	local number=$1 name=$2 reason=$3 state
	[[ ${current[${number}]} != "${name}" ]] || return 0
	if ! state=$(gh api graphql -f issue="${issue_id[${number}]}" -f query="${state_query}" --jq '.data.node.state'); then
		failed=1
		return
	fi
	if [[ ${state} != OPEN ]]; then
		echo "Skipping #${number}: it has been closed"
		return
	fi
	echo "Setting the status of #${number} to ${name}: ${reason}"
	apply gh api graphql --silent -f issue="${issue_id[${number}]}" -f status="${status_id[${name}]}" -f query="${set_status_mutation}"
}

for number in $(printf '%s\n' "${!issue_id[@]}" | sort -n); do
	if [[ ${labeled[${number}]} == true ]]; then
		set_status "${number}" 'In review' "it has the ${LABEL} label"
	elif [[ -n ${ready[${number}]:-} ]]; then
		set_status "${number}" 'In review' 'a pull request ready for review closes it'
	elif [[ -n ${draft[${number}]:-} ]]; then
		set_status "${number}" 'In progress' 'a draft pull request closes it'
	elif [[ -n ${current[${number}]} && -n ${closed_status[${current[${number}]}]:-} ]]; then
		set_status "${number}" 'Todo' "it is open, but has the status of closed issues"
	elif [[ ${current[${number}]} == 'In review' || ${current[${number}]} == 'In progress' ]]; then
		if [[ -n ${unlabeled[${number}]:-} ]]; then
			set_status "${number}" 'Todo' "the ${LABEL} label has been removed"
		elif [[ -n ${dropped[${number}]:-} ]]; then
			set_status "${number}" 'Todo' "pull request #${closed_pr:-${edited_pr}} no longer closes it"
		fi
	fi
done

exit "${failed}"
