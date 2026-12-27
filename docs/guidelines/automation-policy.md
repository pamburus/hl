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
