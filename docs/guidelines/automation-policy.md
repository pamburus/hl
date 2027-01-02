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

The queue updates the branch of a pull request and sets its version. Then it starts the extended checks, which run on the pull request itself. Each push starts their workflow [`ci-extended.yml`](../../.github/workflows/ci-extended.yml), but its first attempt leaves them out, so they are missing and the pull request cannot merge. The queue starts the next attempt when the pull request has its turn. To start them earlier, use **Re-run all jobs** on the page of that run.

The queue counts a result of GitHub Actions only when it comes from a run of the pull request itself. GitHub shows the runs of all pull requests with the same commit, so the title of a run names its pull request and the target, such as `Extended checks for #N into stable`. A run without such a title does not count, so each workflow with a required check MUST have one.

GitHub repeats the original event in each attempt. So when a pull request has moved to another target branch since, its checks compare it with the old one, and it leaves the queue. A new commit starts them for the new target, or closing the pull request and opening it again.

A pull request from a fork must bring the next version itself when its change can affect the built program, because the queue cannot push to a fork. Without the right version, it leaves the queue. A pull request from a branch of this repository does not have to bring one: the queue adds it, and corrects a wrong number after `alpha`.

The version can be the next pre-release of the target branch, such as `0.36.9-alpha.9` after `0.36.9-alpha.8` or `0.36.9-alpha.1` after `0.36.8`. In a pull request to `develop`, it can also be the first pre-release of the next minor or major version, such as `0.38.0-alpha.1` or `1.0.0-alpha.1`. With any other higher version, the pull request leaves the queue.

An update of Renovate that changes `rust-version` in `Cargo.toml` leaves the queue, because a maintainer decides whether it is worth a newer Rust. To accept it, enable auto-merge. That counts for the commits made before it: after a later one that is no merge, enable it again. The date of the commit decides, not that of the push, so check what you accept when somebody else raises the version by hand at the same time.

### Labels

- `queue: review` starts the review of CodeRabbit. Only the queue adds it, except in a pull request to `master`, which has no queue. There, when `.coderabbit.yaml` turns off the automatic reviews, add it once all other checks have passed. After another commit, remove it and add it again, unless CodeRabbit has already reviewed that commit. Do not merge before the last commit is reviewed: GitHub counts the check of CodeRabbit as passed when there was no review.
- `queue: skip review` lets a pull request go on without a review. Only a label from somebody with write access counts.
- `external: sensitive changes` marks a pull request from a fork that changes sensitive files. Only the queue adds and removes it.
- `perf-regression-accepted` accepts a performance regression.
- `msrv` marks a pull request into `develop` that changes `rust-version`. Automation adds and removes it, and it has no effect on the queue.

### Pull Requests from Forks

The workflows of a fork wait for the approval of a maintainer after each push, and so do the checks after a change of the description. The queue relies on this, so keep the setting "Require approval for all external contributors" in the Actions settings of the repository.

For a pull request from a fork, do these things in any order. When auto-merge is enabled and the pull request has its turn, one comment of the queue lists what else is missing. The pull request waits in the queue for it, as long as it is up to date with its target branch:

- Look at the changes, above all at scripts, build scripts and dependencies, and resolve the conversations of the queue. This confirms the commit for this target branch, and the queue approves the workflows that wait for this branch and commit of the fork then. GitHub does not tell which pull request they are for, so those of another one from the same branch with the same commit can be among them. A separate approval of the workflows or of the pull request is not needed.
- Enable auto-merge. GitHub disables it when somebody without write access pushes a commit.

An approval starts the extended checks at once, because GitHub makes another attempt of the run for it. They have only a read token and no secrets.

The queue does not take a pull request from a fork that changes anything under `.github/`: it leaves with a comment. Review such changes, then bring them over into a branch of this repository.

For each new commit of a fork, the queue starts a conversation that names the commit and links to its changes. Resolve it only if you have reviewed exactly these changes and agree. When the page offers to refresh, do so and look at the new changes first. A review that requests changes holds the pull request until its author gives another one or somebody dismisses it.

When it changes sensitive files, such as workflows, build scripts, dependencies or instructions for AI agents, or any file that is not surely an ordinary one of the program, such as a new `.md` or `.toml` file, the queue adds a conversation on each of these files, or on each kind of them when there are many. The next version of hl in `Cargo.toml` and `Cargo.lock` does not count when nothing else changes there. Check the change, then resolve the conversation. The queue opens its conversations again when somebody without write access has resolved them. It starts them in pull requests to `master` too. Look at the other files as well.

GitHub also holds back the signal that tells the queue about auto-merge, and sends none when a conversation is resolved. While a pull request is in any queue, it goes on by itself within about 15 minutes. A pull request has its turn when each one before it has merged, has left or waits for a person. While all queues are empty, the queue looks for such a pull request once an hour, when the workflow **Hourly** ends. GitHub disables that workflow when the repository has had no activity for 60 days, and then a maintainer has to enable it again. To wake it at once, write the comment `/queue` on any pull request. It counts only from the owner and the collaborators of the repository, and does nothing but start the queue.

The queue cannot push to a fork. When such a pull request is behind its target branch or needs a version, a person has to update it.
