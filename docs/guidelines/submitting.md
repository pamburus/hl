# Prepare a pull request

[Back to contributing](../../CONTRIBUTING.md)

## Getting Started

Before starting, [agree on the change](../../CONTRIBUTING.md#contributing-code). Check [file ownership](../../build/ci/workflow-owners.json) before choosing a branch. Maintainers submit changes to files owned by `master` through the [default-branch procedure](master-automation.md). For other contributions, follow these steps.

1. Fork the repository and choose the [target branch](branches-and-versioning.md#branches).
2. [Set up the tools and create a topic branch](development.md#development-setup) from that upstream target.
3. **Make your changes** with clear, focused commits
4. **Validate your changes** (see [Before Committing](#before-committing))
5. **Submit a pull request** against the branch you started from, with a clear description of your changes

## Preparing your pull request

- **Keep changes focused**: One feature or bug fix per pull request
- **Follow existing code style**: Match the style of the existing codebase
- **Follow Conventional Commits**. Use the [commit type table](commits.md#commit-types) for commit subjects, pull request titles, and squash-merge subjects.
- **Track issues in the pull request and commits**: Add a `Closes: #N` line to the description and a matching commit footer for each issue resolved. Use `Issue: #N` and a `Refs: #N` commit footer when resolution requires a separate change, with a checklist that links the follow-up issues. See [Issue references](commits.md#issue-references) for the format.
- **Bump the version in a pull request from a fork** when the change can affect the built program. In a branch of this repository, leave it to the [merge queue](automation-policy.md#the-merge-queue), unless the change needs a higher release. See [Versioning of pull requests](branches-and-versioning.md#versioning-of-pull-requests).
- **Cite the restored requirement** when a fix brings the program back into line with a specification that already describes the correct behavior.
- **Update documentation**: If your changes affect user-facing behavior
- **Add tests**: For new features or bug fixes when applicable, placed and written as the [Test Placement Requirements](../../.specify/memory/constitution.md#v-test-first-development--quality) of the constitution say: which tests are unit tests and which are integration tests, where each goes, and where their helpers go. A test of changed behavior should name the requirement or scenario it checks.
- **Reuse the build caches in tests**: A test MUST NOT force a full rebuild, because that is slow and loads the machine heavily, most of all when several run at once. A test that runs Cargo builds in the target directory of the working tree, and never:
  - builds in a fresh target directory when the working tree already has one with build caches
  - clears build caches, for example with `cargo clean`
  - bypasses them in another way, for example by turning off the compiler cache with `RUSTC_WRAPPER=""`
- **Keep the PR description clear**: Explain the problem and your solution

## Before Committing

Run the standard local CI checks and resolve everything they report:

```bash
just ci
```

For code changes, check coverage against the branch you are targeting. A fork can lack that branch or have an outdated copy. Replace `TARGET` with the upstream branch name, such as `stable` or `develop`. Fetch it into a persistent remote-tracking ref and compare against the commit where your work diverged.

```bash
git fetch https://github.com/pamburus/hl.git "+refs/heads/TARGET:refs/remotes/upstream/TARGET" &&
    base=$(git merge-base HEAD refs/remotes/upstream/TARGET) &&
    just uncovered "$base"
```

See [Validation](commits.md#validation) for what `just ci` runs.

## Code Review Process

- Reviewers, including automated reviewers, must check behavior changes against the relevant specifications and verify that the pull request updates them wherever needed to describe the resulting behavior.
- Maintainers will review your pull request and may suggest changes
- Address review feedback by pushing additional commits to your branch
- When your pull request is ready, a maintainer merges it, in most cases through the [merge queue](#the-merge-queue)

## The Merge Queue

Pull requests to `stable`, `develop` and `release/*` merge through a queue, one at a time for each branch:

1. The basic checks run after each push. In a pull request from a fork, they wait until a maintainer approves them.
2. A maintainer enables auto-merge, and the pull request waits for its turn. One that waits for a person does not hold up those behind it.
3. The queue starts the slower checks and then the review of CodeRabbit. Until then, it is normal that some required checks are missing.
4. When everything has passed, the pull request merges.

When a pull request leaves the queue, a comment says why and what to do. After that, a maintainer has to enable auto-merge again. The same applies after a new commit in a pull request from a fork: GitHub turns auto-merge off then, and no comment says so.

The queue cannot push to a fork. So when the comment asks for it, update your branch or its version yourself, see [Versioning of pull requests](branches-and-versioning.md#versioning-of-pull-requests). In a branch of this repository, the queue does both. Set the version there yourself only when the change needs a higher release.

Maintainers can start the slower checks earlier and find the other details in the [automation policy](automation-policy.md#the-merge-queue).

## Updating dependencies on stable

Cargo dependency updates for `stable` must preserve its minimum supported Rust version and fit within an hl patch release. Automated updates, including security fixes, must fit the existing requirements and pins in the `Cargo.toml` manifests. Maintainer pull requests can deliberately change those requirements or pins under the same patch release and Rust version rules. See [Branches and Versioning](branches-and-versioning.md#branches) for where to target dependency updates.
