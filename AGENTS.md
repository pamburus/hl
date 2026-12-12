# hl Agent Guidelines

## Contributing Rules

Before every change, read [`CONTRIBUTING.md`](CONTRIBUTING.md) and every document it lists under [Rules to Follow](CONTRIBUTING.md#rules-to-follow), and follow them. They apply to agents exactly as to human contributors. Read them again for each new change, even within the same session, because they may have changed since you last read them.

## Agent-Specific Rules

Follow the contributor rules on [responsibility for automated contributions](CONTRIBUTING.md#responsibility-for-automated-contributions) and [first-time contributors](CONTRIBUTING.md#first-time-contributors).

- When you file an unrelated issue as described in [Unrelated Issues](CONTRIBUTING.md#unrelated-issues), search with `gh issue list --search "<keywords>" --state all`, create it with `gh issue create`, and mention it in your report to the user.
- When a review, a CI check or a bot finds a problem in Python code that the change adds or edits, look for a lint rule that would have caught it, before you go on:
  - Look first in ruff and mypy, which [`scripts/lint-python.py`](scripts/lint-python.py) already runs, including the preview rules of ruff, which [`pyproject.toml`](pyproject.toml) enables one by one.
  - If a rule exists, enable it in `pyproject.toml`, and fix everything else it reports too.
  - If only another linter has such a rule, add that linter in a separate pull request, or file a follow-up issue for it, as described in [Unrelated Issues](CONTRIBUTING.md#unrelated-issues), instead of adding it in the current change.
  - If no rule can catch the problem, continue without one, and say so in your report to the user.

### Pull Request Follow-up

As soon as you open a pull request, monitor its CI results and feedback from CodeRabbit and other review bots.

- Before making any changes to a regular pull request branch, fetch the latest remote target branch and rebase the pull request branch onto it. Follow the [merge workflow](docs/guidelines/commits.md#how-pull-requests-land) for pull requests that must land as merge commits. Preserve their merge history, including merge commits that resolve forward-merge conflicts.
- Fix valid findings introduced by the pull request in that same pull request. Reply in the original review thread with what changed. If a finding does not apply, explain why in the thread. For a valid pre-existing finding, find or file an issue and link it in the thread.
- A minor CodeRabbit finding that does no harm to the product may be deferred if fixing it would require significant changes and risk additional review rounds on an already complicated pull request. Track the finding in a follow-up issue and reply in the original thread with the issue link and the reason for deferring.
- Before pushing updates, resolve every CodeRabbit thread you have addressed, including findings fixed in the pending update, declined with an explanation, or tracked in a linked issue.
- For each CI failure, check whether it reproduces on the pull request's base branch. Fix failures introduced by the pull request in the same pull request. If a new test exposes a pre-existing bug, first follow [Pre-existing Bugs Found by New Tests](#pre-existing-bugs-found-by-new-tests), including marking the test as expected to fail when that procedure calls for it. If a pre-existing failure still blocks CI, find or file an issue for it and link it from the pull request with the evidence. If the pull request addresses an issue, use GitHub's issue dependency relationship to mark that issue as **blocked by** the pre-existing issue. For standalone pull requests (`Issue: none`), track the blocker through the link in the pull request. In either case, pause work until the blocker is resolved.
- After every push, check CI results and bot feedback for the current head commit. If CodeRabbit has paused automatic reviews on the pull request, resume them by posting `@coderabbitai resume` as a standalone pull request comment. Wait for the required checks to pass and for each bot expected to review the pull request to finish reviewing that commit. Keep handling findings and CI until the pull request merges, unless a documented blocker requires a pause.

#### Follow the forward merge

1. After the pull request merges into `stable` or a feature branch, follow the forward merge from that branch. For a feature branch, first verify that it has a configured forward-merge destination. If it has none, follow-up ends there. Follow each configured hop until the change reaches `develop`, where follow-up ends. Pushes to `develop` can trigger [Merge / Forward](.github/workflows/forward-merge.yml) to refresh the incoming merge from `stable`. The workflow's source remains `stable` and its destination remains `develop`.
2. Identify the run by the workflow, source and target refs, and the commit that landed the original pull request. If a later run supersedes it, verify that the source commit used by that run contains the original merge commit. Check the source recorded in the run or the source-side parent of the merge it produced. Watch the run to completion and follow any resulting pull request. Verify that the intended destination contains the original merge commit, even if it arrived through another merge. If a run or pull request is replaced or closed before the change arrives, locate the active one for the same branch pair and continue following it.
3. If the run reports conflicts, locate the active conflict draft for that run and branch pair using the run summary and draft details. If the workflow replaces the draft, verify the replacement against the run and branch pair before resuming. Fetch the current source, target and draft head, then check out and inspect that head. Resolve the merge locally and push the signed resolution to the same draft head using the [conflict PR landing procedure](docs/guidelines/branches-and-versioning.md#landing-an-app-created-conflict-pr). That procedure specifies how to prepare the two release-line parents from the current target and source, preserve any maintainer work on the draft, verify signing and approval, and keep auto-merge disabled.
4. Watch the conflict pull request through CI, review and merge. Use the CI failure procedure above to check failures against its base. Fix regressions introduced by the conflict pull request in that pull request, push the fix, and watch the checks on the new head. Link the existing or newly filed issue and the evidence for confirmed pre-existing failures. If a pre-existing failure blocks the conflict pull request, stop and ask the requester to handle the blocker.

### Pre-existing Bugs Found by New Tests

This procedure is for maintainers only, who push branches to this repository: `gh repo view --json viewerPermission` shows `ADMIN`, `MAINTAIN` or `WRITE`. When working from a fork, skip it and follow only [Bugs Found by New Tests](CONTRIBUTING.md#bugs-found-by-new-tests).

When the check in [Bugs Found by New Tests](CONTRIBUTING.md#bugs-found-by-new-tests) shows that the bug is on the base of the pull request, run the test on the latest release tag reachable from that base as well, leaving out pre-releases, which version sort puts above their release (`git tag -l "v*.*.*" --merged <base> --sort=-version:refname | grep -v -e - | head -1`). The base can be `develop`, `stable`, a `release/*` branch or a feature branch; the procedure is the same.

- **Released**, the test fails on that tag too: start a sub-agent that reports the bug, and continue the current work without waiting for it. Once the issue exists, mark the test as expected to fail with a link to it, as described in [Bugs Found by New Tests](CONTRIBUTING.md#bugs-found-by-new-tests). The sub-agent searches the existing issues, then files the bug with the test as the steps to reproduce it, noting which of `master`, `stable` and the `release/*` branches have it. It may use a temporary worktree to collect that evidence and removes the worktree at the end. It neither looks for the cause nor fixes the bug.
- **Unreleased**, the test passes on that tag: the bug came with a pull request merged after the release, and is fixed before the current work continues:
  1. Start a sub-agent that reports the bug the same way, then finds the commit that introduced it with `git bisect start --first-parent <base> <tag>`, so that each step is one pull request. If bisect ends at a merge commit, such as a merge of `develop` into a feature branch, it continues inside the merged branch, between the merge base and the second parent.
  2. The sub-agent fixes the bug, with the test, on a new branch from the target branch, and opens a pull request against that branch. The commit closes the reported issue. A `fix` commit must include a `Regressed-by: #N` footer with the pull request that landed the introducing commit. See [Issue references](docs/guidelines/commits.md#issue-references). The pull request description links that pull request too.
  3. The sub-agent handles all reviews, comments and failed checks of its pull request until it is merged.
  4. Meanwhile, run `scripts/wait-pr.py <fix-pr> <target-branch>` in the background, so that you are woken only when it exits, instead of polling yourself. It exits with:
     - 3 on new activity or a merge conflict: resume the sub-agent to handle it, for example with a message to it. Once it has finished, run the script again with `--since` and the time it printed, or, after a conflict, with the `--since` it last had. Running it before then would report the conflict, or activity that is already being handled, again at once.
     - 0 when the pull request is merged: rebase the current branch onto the target branch, drop the copy of the test that the fix already added, and continue the current work.
     - 1 or 2 when the pull request is closed, retargeted or not merged within 24 hours, or another code when the script fails: stop and report to the user.
