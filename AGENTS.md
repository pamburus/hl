# hl Agent Guidelines

## Contributing Rules

Before each change, reread [the contribution guide](CONTRIBUTING.md) and the sections required for every change under [Rules to Follow](CONTRIBUTING.md#rules-to-follow). Use its task table to load each applicable guide or section before doing that work. Recheck the table if the scope changes. The same rules apply to agents and human contributors.

## Agent-Specific Rules

Follow the contributor rules on [responsibility for automated contributions](CONTRIBUTING.md#responsibility-for-automated-contributions) and [first-time contributors](CONTRIBUTING.md#first-time-contributors).

- When you file an unrelated issue as described in [Unrelated Issues](docs/guidelines/test-failures.md#unrelated-issues), search with `gh issue list --search "<keywords>" --state all`, create it with `gh issue create`, and mention it in your report to the user.
- When a review, a CI check or a bot finds a problem in Python code that the change adds or edits, look for a lint rule that would have caught it, before you go on:
  - Look first in ruff and mypy, which [`scripts/lint-python.py`](scripts/lint-python.py) already runs, including the preview rules of ruff, which [`pyproject.toml`](pyproject.toml) enables one by one.
  - If a rule exists, enable it in `pyproject.toml`, and fix everything else it reports too.
  - If only another linter has such a rule, add that linter in a separate pull request, or file a follow-up issue for it, as described in [Unrelated Issues](docs/guidelines/test-failures.md#unrelated-issues), instead of adding it in the current change.
  - If no rule can catch the problem, continue without one, and say so in your report to the user.

### Pull Request Follow-up

As soon as you open a pull request, monitor its CI results and feedback from CodeRabbit and other review bots.

- Before making any changes to a regular pull request branch, fetch the latest remote target branch and rebase the pull request branch onto it. Follow the [merge workflow](docs/guidelines/commits.md#how-pull-requests-land) for pull requests that must land as merge commits. Preserve their merge history, including merge commits that resolve forward-merge conflicts.
- Fix valid findings introduced by the pull request in that same pull request. Reply in the original review thread with what changed. If a finding does not apply, explain why in the thread. For a valid pre-existing finding, find or file an issue and link it in the thread.
- A minor CodeRabbit finding that does no harm to the product may be deferred if fixing it would require significant changes and risk additional review rounds on an already complicated pull request. Track the finding in a follow-up issue and reply in the original thread with the issue link and the reason for deferring.
- Before pushing updates, resolve every CodeRabbit thread you have addressed, including findings fixed in the pending update, declined with an explanation, or tracked in a linked issue.
- For each CI failure, check whether it reproduces on the pull request's base branch. Fix failures introduced by the pull request in the same pull request. If a new test exposes a pre-existing bug, first follow [Pre-existing Bugs Found by New Tests](#pre-existing-bugs-found-by-new-tests), including marking the test as expected to fail when that procedure calls for it. If a pre-existing failure still blocks CI, find or file an issue for it and link it from the pull request with the evidence. If the pull request addresses an issue, use GitHub's issue dependency relationship to mark that issue as **blocked by** the pre-existing issue. For standalone pull requests (`Issue: none`), track the blocker through the link in the pull request. In either case, pause work until the blocker is resolved.
- After every push, check CI results and bot feedback for the current head commit. Wait for the required checks to pass, except those that only the merge queue starts or sets, such as `PR / Queue`, and for each bot expected to review the pull request to finish reviewing that commit. Do not wait for CodeRabbit where it does not review by itself, see [When CodeRabbit reviews](#when-coderabbit-reviews). Then keep watching the pull request as [Waiting for the pull request](#waiting-for-the-pull-request) describes.

#### When CodeRabbit reviews

CodeRabbit reviews pull requests to `master`, `stable`, `develop` and `release/*`. Whether it does so by itself depends on `reviews.auto_review.enabled` in the `.coderabbit.yaml` of your branch.

- Unless it is `false`, CodeRabbit reviews each push. If it has paused its reviews, resume them by posting `@coderabbitai resume` as a standalone pull request comment.
- If it is `false`, only adding the label `queue: review` starts a review:
  - In a pull request to `stable`, `develop` or `release/*`, the merge queue adds the label after auto-merge has been enabled and all other required checks have passed. Do not add it yourself. When the checks that run without the queue have passed, tell the requester that the pull request is ready for auto-merge, and wait as described below. Findings of CodeRabbit come only then, and take the pull request out of the queue. When they are settled, auto-merge has to be enabled again. A pull request from a fork waits in the queue instead until they are settled.
  - A pull request to `master` has no queue. Add the label yourself as [Labels](docs/guidelines/automation-policy.md#labels) describes, and wait for the review before you report that the pull request is ready.

#### Waiting for the pull request

Passing checks, finished bot reviews and an approval are milestones, not the end of follow-up. A pull request that waits for a maintainer to review or merge it is not blocked: that wait is part of follow-up. Once the checks and bot reviews of a push are done, wait for the pull request with `scripts/wait-pr.py <pr> <target-branch>` in the background, as its usage (`scripts/wait-pr.py --help`) describes, instead of polling yourself or ending follow-up. When it exits, act on what it reports:

- Activity: handle every review, comment and unsuccessful check since the resume point of that run, by the rules above. The printed cursor carries separate positions for discussion and checks. What you have already handled, such as your own replies and the feedback they answer, needs nothing more. Then start the script again with `--since` and the full cursor it printed.
- A merge conflict: resolve it by the rules above, then start the script again with the `--since` of the run that reported it.
- A timeout while the pull request is open: start the script again with the `--since` of that run.
- Merged: continue with [Follow the forward merge](#follow-the-forward-merge).
- Closed: stop and report that outcome to the requester.
- Anything else, such as a move to another target branch or a failure of the script: report it to the requester and pause as [When follow-up ends](#when-follow-up-ends) describes.

A fix pull request that a sub-agent opens in [Pre-existing Bugs Found by New Tests](#pre-existing-bugs-found-by-new-tests) is watched as that procedure describes instead, by the agent that started the sub-agent.

#### When follow-up ends

Follow-up ends only when one of these holds:

- The pull request is merged, and you have followed every forward merge that [Follow the forward merge](#follow-the-forward-merge) requires, verifying that each destination contains the original merge commit.
- The pull request is closed without being merged, and you have reported that to the requester.
- The requester tells you to stop.

Follow-up pauses only for a documented blocker, such as a pre-existing failure tracked in a linked issue as described above, or a step that needs the requester. When you pause, report what blocks the work and what must change before it can resume. Waiting for a maintainer, for CI or for a bot is not a blocker.

#### Follow the forward merge

1. Follow the forward merges from the branch where the pull request landed until the change reaches `develop`.
   - From a `release/*` branch, follow the [release route](docs/guidelines/branches-and-versioning.md#rehearsing-forward-merges) and merge each release hop manually. At `stable`, follow the automatic hop below. Before each hop, fetch the destination and check whether it already contains the original merge commit. If it does, continue to the next hop. Otherwise, create a branch from the current destination, merge the preceding release line into it, and open a pull request targeting that destination. Follow the [rules for released lines](docs/guidelines/branches-and-versioning.md#fixes-for-released-lines), including landing each pull request as a merge commit. Watch each pull request through CI, review and merge, and verify that the destination contains the original merge commit before proceeding to the next hop.
   - From `master`, follow [the automation sync](docs/guidelines/master-automation.md#release-line-sync) into `stable`, then continue to `develop`. A push to `master` triggers the dedicated workflow that calls **Merge / Forward** on `stable`; a push to `stable` refreshes the sync.
   - From `stable`, follow the `stable` to `develop` job of [Merge / Forward](.github/workflows/forward-merge.yml) using the steps below. Pushes to either branch can trigger that job.
   - From a feature branch, verify that it has a configured forward-merge destination and follow each configured hop. If it has no destination, follow-up ends there.
2. For an automated hop, identify the run by the workflow, source and target refs, and the commit that landed the original pull request. Watch the run to completion and follow any resulting pull request. Verify that the intended destination contains the original merge commit before ending the hop. The commit may have arrived through another merge, including when a superseding run finds nothing to merge. While the commit is absent from the destination, follow the active run or pull request for the same branch pair if the one you were tracking is replaced or closed. If none remains, dispatch the configured forward-merge workflow for that branch pair and follow the new run. If the workflow requires manual intervention on the reserved forward-merge branch, use the [manual forward-merge procedure](docs/guidelines/branches-and-versioning.md#other-manual-forward-merges). If you cannot start a replacement or its result leaves no way to continue, report the blocker to the requester. For a superseding run, verify that its actual source commit contains the original merge commit. Check the source recorded in the run or the source-side parent of the merge it produced. If a conflict run does not expose its source commit, verify the source-side parent of the resolution as described below.
3. For conflicts on a forward-merge hop, including the `master` to `stable` sync, locate the active conflict draft for that run and branch pair using the run summary and draft details. If the workflow replaces the draft, verify the replacement against the run and branch pair before resuming. Fetch the current source, target and draft head, then check out and inspect that head. Resolve the merge locally and push the resolution to the same draft head using the [conflict PR landing procedure](docs/guidelines/branches-and-versioning.md#landing-an-app-created-conflict-pr). That procedure specifies how to prepare the two parents from the current target and source, and preserve any maintainer work on the draft. Before preparing the resolution, verify that the fetched source contains the original merge commit. If it is absent, recheck the branch pair and source history before proceeding. Reuse a resolution already on the draft only if its source-side parent contains the original merge commit. If that parent predates the tracked change, prepare a new resolution from the current source and target and preserve the earlier maintainer work as the landing procedure describes. Verify that the new resolution's source-side parent contains the original merge commit before pushing.
4. Watch the conflict pull request through CI, review and merge. Use the CI failure procedure above to check failures against its base. Fix regressions introduced by the conflict pull request in that pull request, push the fix, and watch the checks on the new head. Link the existing or newly filed issue and the evidence for confirmed pre-existing failures. If a pre-existing failure blocks the conflict pull request, stop and ask the requester to handle the blocker.

### Pre-existing Bugs Found by New Tests

This procedure is for maintainers only, who push branches to this repository: `gh repo view --json viewerPermission` shows `ADMIN`, `MAINTAIN` or `WRITE`. When working from a fork, skip it and follow only [Bugs Found by New Tests](docs/guidelines/test-failures.md#bugs-found-by-new-tests).

When the check in [Bugs Found by New Tests](docs/guidelines/test-failures.md#bugs-found-by-new-tests) shows that the bug is on the base of the pull request, run the test on the latest release tag reachable from that base as well, leaving out pre-releases, which version sort puts above their release (`git tag -l "v*.*.*" --merged <base> --sort=-version:refname | grep -v -e - | head -1`). The base can be `develop`, `stable`, a `release/*` branch or a feature branch; the procedure is the same.

- **Released**, the test fails on that tag too: start a sub-agent that reports the bug, and continue the current work without waiting for it. Once the issue exists, mark the test as expected to fail with a link to it, as described in [Bugs Found by New Tests](docs/guidelines/test-failures.md#bugs-found-by-new-tests). The sub-agent searches the existing issues, then files the bug with the test as the steps to reproduce it, noting which of `master`, `stable` and the `release/*` branches have it. It may use a temporary worktree to collect that evidence and removes the worktree at the end. It neither looks for the cause nor fixes the bug.
- **Unreleased**, the test passes on that tag: the bug came with a pull request merged after the release, and is fixed before the current work continues:
  1. Start a sub-agent that reports the bug the same way, then finds the commit that introduced it with `git bisect start --first-parent <base> <tag>`, so that each step is one pull request. If bisect ends at a merge commit, such as a merge of `develop` into a feature branch, it continues inside the merged branch, between the merge base and the second parent.
  2. The sub-agent fixes the bug, with the test, on a new branch from the target branch, and opens a pull request against that branch. The commit closes the reported issue. A `fix` commit must include a `Regressed-by: #N` footer with the pull request that landed the introducing commit. See [Issue references](docs/guidelines/commits.md#issue-references). The pull request description links that pull request too.
  3. The sub-agent handles all reviews, comments and failed checks of its pull request until it is merged.
  4. Meanwhile, run `scripts/wait-pr.py <fix-pr> <target-branch>` in the background, so that you are woken only when it exits, instead of polling yourself. It exits with:
     - 3 on new activity or a merge conflict: resume the sub-agent to handle it, for example with a message to it. Once it has finished, run the script again with `--since` and the full cursor it printed, or, after a conflict, with the `--since` it last had. Running it before then would report the conflict, or activity that is already being handled, again at once.
     - 0 when the pull request is merged: rebase the current branch onto the target branch, drop the copy of the test that the fix already added, and continue the current work.
     - 1 or 2 when the pull request is closed, retargeted or not merged within 24 hours, or another code when the script fails: stop and report to the user.
