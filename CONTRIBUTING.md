# Contributing to hl

## What would you like to do?

| I want to… | Start here |
| --- | --- |
| Report a bug | [Check the reporting steps](docs/guidelines/reports.md#before-reporting-a-bug) and [file a bug](https://github.com/pamburus/hl/issues/new?template=bug.yml). No assignment or Discussion needed. |
| Fix a bug I reported | Describe your approach in the report and [ask for assignment](#first-time-contributors) for your first contribution. |
| Ask a question or explore an idea | Start a [Discussion](https://github.com/pamburus/hl/discussions). |
| Request a feature or report a documentation, performance or maintenance problem | [Choose an issue form](docs/guidelines/reports.md#creating-an-issue). |
| Find work | Check [help wanted](https://github.com/pamburus/hl/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22help%20wanted%22). |
| Build or test hl | Follow the [development guide](docs/guidelines/development.md). |
| Submit a change | Check the [rules](#rules-to-follow) and [prepare a pull request](docs/guidelines/submitting.md). |

## Reporting Bugs

[File a bug report](https://github.com/pamburus/hl/issues/new?template=bug.yml) directly. If you want to fix it, include your approach in the report and follow the [first contribution steps](#first-time-contributors).

### Checking the Expected Behavior

[Compare the behavior with the specification for the affected version](docs/guidelines/reports.md#checking-the-expected-behavior) before reporting a bug.

## Contributing Code

Most issues track work the maintainers plan to do themselves. An unassigned issue can still be reserved. For work outside `help wanted`, describe your proposal on the issue and wait for a maintainer to invite a pull request. If no issue exists, [open one](docs/guidelines/reports.md#creating-an-issue). Maintainers may close unsolicited pull requests without review.

### First-time contributors

Describe your approach in the issue or a comment and wait for a maintainer to assign it to you. This applies even if you opened the issue yourself or it carries the `help wanted` label. Assignment confirms approval and helps avoid duplicate work.

In your pull request description, put `Closes: #N` or `Issue: #N` on its own line for each issue, as described in [Pull request descriptions](docs/guidelines/commits.md#pull-request-descriptions). We close new first-time pull requests if they lack a declared issue or if any declared issue is closed, has moved to a different repository or is not assigned to the author.

If an assigned issue closes while you work, ask on the issue whether the fix is still needed. Wait for a maintainer to reopen it or point you to a replacement and confirm your assignment. Update the issue reference before submitting your fix or asking a maintainer to reopen the same pull request.

If we missed an approval, reply on the closed pull request so a maintainer can reopen it.

For example, suppose you report a bug as issue #123 and want to submit your first fix.

1. In the report, explain how you would fix the bug and ask to take it on. You do not need a separate Discussion.
2. Once a maintainer assigns you #123, prepare the fix and open a pull request with `Closes: #123` on its own line in the description.
3. If you opened the pull request before assignment and it was closed, ask for assignment on #123. Once assigned, check the description and ask a maintainer to reopen the same pull request.

Until hl has merged your first pull request, keep only one pull request open at a time. Submit revisions on the same branch so reviewers can follow the changes.

Maintainers close a pull request when a reviewer's question or requested change has gone unanswered for seven calendar days. A response can be an answer, a revision that addresses the feedback, or a request for clarification. If a revision needs more time, explain the work involved and when you expect to follow up.

Maintainers also close a pull request when the replies indicate unattended automation and leave the reviewer's concerns unresolved. Examples include posting the same acknowledgment in response to distinct questions or repeatedly reporting fixes that are absent from the proposed changes.

### Responsibility for automated contributions

You may use automation to prepare and submit issues, pull requests, comments, and reviews. Review each submission yourself before it is posted. You are responsible for its accuracy and for answering questions or making revisions during review.

Describe the problem your pull request addresses and how you verified the change, as [Pull request descriptions](docs/guidelines/commits.md#pull-request-descriptions) says. Maintainers may close a submission if its description is too vague to support review, refers to code that does not exist, or reports results from checks the contributor did not run.

## Rules to Follow

Maintainers change repository-wide policy on `master` following the [default-branch procedure](docs/guidelines/master-automation.md). This includes this guide, [agent instructions](AGENTS.md), [reports](docs/guidelines/reports.md), [commits](docs/guidelines/commits.md), [submissions](docs/guidelines/submitting.md) and [automation policy](docs/guidelines/automation-policy.md). For a change to one of those files, propose it in an issue so a maintainer can submit it. Change checkout-specific instructions on the branch where the behavior changes. Check [file ownership](build/ci/workflow-owners.json) first.

The [constitution](.specify/memory/constitution.md) takes precedence. Before every change, read it and the sections on [target branches](docs/guidelines/branches-and-versioning.md#branches), [versioning](docs/guidelines/branches-and-versioning.md#versioning-of-pull-requests) and [validation](docs/guidelines/commits.md#validation). Run `just ci` before committing. For code changes, also [check changed lines against the upstream target](docs/guidelines/submitting.md#before-committing).

Use the table below throughout the change. Read every applicable guide or section before doing that work. The same rules apply to people and agents.

| When you… | Read |
| --- | --- |
| File an issue, including through the CLI | [Reports and issue forms](docs/guidelines/reports.md) |
| Write a commit, PR, issue or review comment | [Commit and message conventions](docs/guidelines/commits.md) |
| Prepare or review a change | [PR checklist and review](docs/guidelines/submitting.md) |
| Change Rust code or write tests | [Code style and platform modules](docs/guidelines/development.md#code-style) and [test requirements](.specify/memory/constitution.md#v-test-first-development--quality) |
| Change behavior or specifications | [Maintain specifications with Spec Kit](docs/guidelines/specifications.md). Update affected specifications in the same PR. |
| Change parsing, sort indexes or performance-sensitive code | [Sort index and performance checks](docs/guidelines/index-and-performance.md) |
| Find an unrelated issue or a failing new test | [Investigate and report it](docs/guidelines/test-failures.md) |
| Change help, default output or themes | [Set up the gallery on a fork](#theme-gallery-on-a-fork) and [refresh the screenshots](docs/guidelines/screenshots.md) |
| Change scripts, workflows, tools or vendored files | [Development tools](docs/guidelines/tooling.md) |
| Update dependencies | [Dependency updates](docs/guidelines/dependency-updates.md) |
| Release, backport or merge release lines | [Branches and versioning](docs/guidelines/branches-and-versioning.md) |
| Change a workflow or grant access to automation credentials | [Automation policy](docs/guidelines/automation-policy.md) |
| Change default-branch automation | [Ownership and release-line sync](docs/guidelines/master-automation.md) |

## Development Setup

### Prerequisites

See [tools and setup](docs/guidelines/development.md#prerequisites) for this checkout.

### Theme gallery on a fork

If your checkout tracks `extra` as a submodule, its relative URL resolves against your fork. Before following the [gallery instructions](docs/guidelines/screenshots.md#updating-the-theme-gallery), set the URL in your local clone and initialize the submodule from upstream.

```bash
git config --local submodule.extra.url https://github.com/pamburus/hl-extra.git
git submodule update --init extra
```

Push your gallery branch to your own fork of `hl-extra` if you lack upstream write access. In checkouts where `extra` is an ignored directory, skip the submodule commands. The screenshot recipe there clones the gallery on first use.

### The Sort Index

Follow the [index test procedure](docs/guidelines/index-and-performance.md#the-sort-index) whenever parsing changes.

### Performance

Use the [upstream comparison procedure](docs/guidelines/index-and-performance.md#performance) for benchmarks and the performance gate.
