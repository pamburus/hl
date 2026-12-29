# Repository automation policy

[Back to contributing](../../CONTRIBUTING.md)

This policy governs credentials and pull request routing across all branches. Change it on [`master`](master-automation.md#ownership). The [development tools guide](tooling.md) describes the checks in a particular checkout. Use this policy and the [ownership list](../../build/ci/workflow-owners.json) for permission changes even when an older checkout still directs them to `stable`. The workflow on the default branch determines which permitted actions are active.

## Grant access to the automation environment

Use the [automation environment](tooling.md#the-automation-environment) only for a job that must publish with credentials unavailable to the workflow token. Run builds, tests and installation in a separate job without those credentials. Verify its output before publishing.

1. Explain why the job needs access and how it verifies its inputs. Have a maintainer review the change.
2. Add the job to [the allowlist](../../build/ci/automation-environment.json) in its own pull request to `master`. Include any caller that also needs access.
3. Wait for the list to reach `stable`, where the policy check reads it, before opening the pull request that uses the permission.
4. Retire the entry only after the job is gone from `master` and all [release lines](branches-and-versioning.md#branches).

## Handle untrusted pull requests

Use `pull_request` for work that needs no repository credentials. Only the following workflows may use `pull_request_target`.

| Workflow | Permitted scope |
| --- | --- |
| [Master path check](../../.github/workflows/ci-master-paths.yml) | Check changed paths on pull requests targeting `master`. |
| [PR routing](../../.github/workflows/retarget-opened-pr.yml) | Route ordinary submissions targeting `master` to `develop`. On opening, check [first-time contributions](../../CONTRIBUTING.md#first-time-contributors) to any branch for issue assignment. Only the routing job may use the automation environment. |

Screening may read issue and pull request metadata, post instructions and close an unapproved submission. It must respect a maintainer reopening the pull request. Use the repository token with only the permissions needed for those operations.

Keep the Actions policies that allow the trigger for these workflows and block it for all others. Treat contributions as data. Check out only the default-branch commit, never execute pull request code or artifacts, and pass event values through the environment. Do not call another workflow or use a local action. Review changes to every script and action involved because the [policy check](../../build/ci/check-automation-environment.py) cannot see what they fetch.

## The Merge Queue

[`merge-queue.py`](../../scripts/merge-queue.py) takes the pull requests to `stable`, `develop` and `release/*` that have auto-merge enabled through their checks and the review, one at a time for each branch. To put a pull request into the queue, enable auto-merge. When it leaves, a comment says why and what to do. The pull requests to `master` have no queue.

The queue updates the branch of a pull request and sets its version, then pushes its head to `queue/<target>`, such as `queue/stable`. Workflows that run on a push to `queue/**` report their checks for the commit, so they count for the pull request. The pull requests to a target share the branch, so that the checks of each can use the caches of the last. Those from forks share `queue/fork/<target>` instead, so that their caches do not reach the others. Do not push to these branches or work on them.

A pull request from a fork must bring the next version itself when its change can affect the built program, because the queue cannot push to a fork. Without the right version, it leaves the queue. A pull request from a branch of this repository does not have to bring one: the queue adds it, and corrects a wrong number after `alpha`.

The version can be the next pre-release of the target branch, such as `0.36.9-alpha.9` after `0.36.9-alpha.8` or `0.36.9-alpha.1` after `0.36.8`. In a pull request to `develop`, it can also be the first pre-release of the next minor or major version, such as `0.38.0-alpha.1` or `1.0.0-alpha.1`. With any other higher version, the pull request leaves the queue.

### Labels

- `queue: review` starts the review of CodeRabbit. Only the queue adds it, except in a pull request to `master`, which has no queue. There, when `.coderabbit.yaml` turns off the automatic reviews, add it once all other checks have passed. After another commit, remove it and add it again, unless CodeRabbit has already reviewed that commit. Do not merge before the last commit is reviewed: GitHub counts the check of CodeRabbit as passed when there was no review.
- `queue: skip review` lets a pull request go on without a review. Only a label from somebody with write access counts.
- `external: sensitive changes` marks a pull request from a fork that changes sensitive files. Only the queue adds and removes it.
- `perf-regression-accepted` accepts a performance regression.

### Pull Requests from Forks

For a fork, the checks that the queue starts wait until a maintainer has approved the workflows of that commit. The queue relies on this approval, so keep the setting "Require approval for all external contributors" in the Actions settings of the repository. Look at the changes before you approve them, above all at scripts, build scripts and dependencies.

The queue does not take a pull request from a fork that changes anything under `.github/`: it leaves with a comment. Review such changes, then bring them over into a branch of this repository.

In a queue, such a pull request also needs an approving review of its last commit from somebody with write access. GitHub stores a review with the newest commit, even if you have an older one on the screen. So for each new commit of a fork, the queue starts a conversation that names the commit and links to its changes. Resolve it only if you have reviewed exactly these changes and agree. When the page offers to refresh, do so and look at the new changes before you approve.

When it changes sensitive files, such as workflows, build scripts, dependencies or instructions for AI agents, or any file that is not surely an ordinary one of the program, such as a new `.md` or `.toml` file, the queue adds a conversation on each of these files, or on each kind of them when there are many. The next version of hl in `Cargo.toml` and `Cargo.lock` does not count when nothing else changes there. Check the change, then resolve the conversation. The queue opens its conversations again when somebody without write access has resolved them. It starts them in pull requests to `master` too. Look at the other files as well.

GitHub also holds back the signal that tells the queue about auto-merge. So when you enable auto-merge after the checks have finished, approve the waiting workflow run once more.

The queue cannot push to a fork. When such a pull request is behind its target branch or needs a version, a person has to update it.
