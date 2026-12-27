# Contributing to hl

Thank you for your interest in contributing to hl! This document provides guidelines and instructions for contributing to the project.

## Table of Contents

- [Issues vs Discussions](#issues-vs-discussions)
- [Creating an Issue](#creating-an-issue)
- [Reporting Bugs](#reporting-bugs)
- [Requesting Features](#requesting-features)
- [Contributing Code](#contributing-code)
- [Development Setup](#development-setup)
- [Code Style](#code-style)

## Issues vs Discussions

To keep the issue tracker focused and organized, we use **Issues** for actionable items and **Discussions** for questions and general conversation.

### Quick Reference

| Type                           | Use Issues | Use Discussions |
|--------------------------------|------------|-----------------|
| 🐛 Bug reports                 | ✅ Yes     | ❌ No           |
| ✨ Feature requests            | ✅ Yes     | ❌ No           |
| Performance reports            | ✅ Yes     | ❌ No           |
| Documentation changes          | ✅ Yes     | ❌ No           |
| Project maintenance            | ✅ Yes     | ❌ No           |
| ❓ Questions ("How do I...?")  | ❌ No      | ✅ Yes          |
| 💡 Ideas & brainstorming       | ❌ No      | ✅ Yes          |
| 💬 General discussions         | ❌ No      | ✅ Yes          |
| 🆘 Help & support              | ❌ No      | ✅ Yes          |

### When to Use Discussions

Use **[Discussions](https://github.com/pamburus/hl/discussions)** for:

- **Questions**: How to use hl, configuration help, troubleshooting
- **Ideas**: Brainstorming and discussing potential features before creating a formal request
- **General feedback**: Sharing thoughts, experiences, or use cases
- **Community support**: Getting help from other users

## Creating an Issue

Search the [existing issues](https://github.com/pamburus/hl/issues?q=is%3Aissue) for the same report, including closed issues. Choose the form that fits the work and use its prompts for the description. Write a specific title without a category prefix. Format lists and references as [Lists and references](docs/guidelines/commits.md#lists-and-references) describes.

| Form | What to put in the title | Example |
| --- | --- | --- |
| [Bug report](https://github.com/pamburus/hl/issues/new?template=bug.yml) | Describe the observed failure and, if known, what triggers it. | `hl exits successfully when writing to --output fails` |
| [Feature request](https://github.com/pamburus/hl/issues/new?template=feature.yml) | State the capability you want. | `Support filtering by nested JSON keys` |
| [Performance report](https://github.com/pamburus/hl/issues/new?template=performance.yml) | Name the workload and the cost you observed or want to reduce. | `Follow mode wakes every follower thread when any watched file changes` |
| [Documentation](https://github.com/pamburus/hl/issues/new?template=documentation.yml) | Identify the misleading or missing information. | `Document how to configure custom themes` |
| [Project maintenance](https://github.com/pamburus/hl/issues/new?template=maintenance.yml) | Name the concrete change to the project's tooling or internals. | `Combine lightweight repository checks into one CI job` |

Use the bug form when behavior violates its specification or the specification itself is defective. See [how to check a bug report against the specifications](#checking-the-expected-behavior).

### Filing with the CLI or API

Write the body in Markdown using the field labels and prompts from the matching form. Start with the exact heading below and put a blank line before the field value. Use subsequent form field labels as level-three headings as well.

| Form | First heading |
| --- | --- |
| Bug report | `### Bug Description` |
| Feature request | `### Feature Description` |
| Performance report | `### Performance Issue` |
| Documentation | `### Documentation Issue` |
| Project maintenance | `### Maintenance Area` |

For project maintenance, put exactly one of `CI`, `Testing`, `Refactoring`, `Dependencies`, or `Maintenance` below the first heading. Issues filed under `Maintenance` go to triage. If you verified a bug against a previously working version, put the full version on its own line under `### Last Working Version`, including all three version components (for example, `0.35.0`). GitHub adds matching labels when the issue opens.

## Reporting Bugs

If you've found a bug, please [create a bug report](https://github.com/pamburus/hl/issues/new?template=bug.yml) using our bug report template.

You can report a bug directly without starting a Discussion or asking for assignment. If you also want to fix it, describe your approach in the report or a comment. For a [first contribution](#first-time-contributors), wait for a maintainer to assign the issue to you before starting work.

### Before Reporting a Bug

1. **Search existing issues** to see if the bug has already been reported
2. **Check Discussions** to see if others have encountered the same problem
3. **Update to the latest version** of hl to see if the bug has been fixed
4. **[Check the expected behavior](#checking-the-expected-behavior)** for the version that shows the problem
5. **Try to reproduce** the bug with minimal steps

### Checking the Expected Behavior

Before reporting or treating behavior as a bug, check it against the specifications for the version that shows the problem. The [specs on `master`](https://github.com/pamburus/hl/tree/master/specs) describe the latest release. For another release, select its tag on GitHub. In a checkout, search that tag with `git grep -il '<keyword>' <tag-or-commit> -- 'specs/*/spec.md'`.

- If the behavior contradicts the spec, file a bug and cite the requirement or scenario in the expected behavior field.
- If the spec contradicts itself or another spec, or requires harmful behavior such as data loss, file a bug against the spec. If the documentation is misleading, use the documentation form.
- If the behavior follows a sound spec and you want a different outcome, file a [feature request](#requesting-features).
- If no spec covers the behavior, check the README, built-in help, and related features. Say in the bug report that you found no spec covering the behavior.

## Requesting Features

If you have an idea for a new feature or enhancement, please [create a feature request](https://github.com/pamburus/hl/issues/new?template=feature.yml) using our feature request template.

### Before Requesting a Feature

1. **Search existing issues and discussions** to see if the feature has been requested
2. **Consider starting a discussion first** if you want feedback on your idea
3. **Think about the use case**: How would this feature benefit you and other users?

## Contributing Code

Most issues are part of the maintainers' own backlog, even when nobody is assigned. Look for [issues labeled `help wanted`](https://github.com/pamburus/hl/issues?q=is%3Aissue%20is%3Aopen%20label%3A%22help%20wanted%22) if you would like to contribute. For other work, discuss your proposal on the issue and wait for a maintainer to invite a pull request before you start. If there is no issue yet, [open one](#creating-an-issue). Maintainers may close unsolicited pull requests without review.

For your first contribution, [ask for assignment](#first-time-contributors) before starting work.

We welcome code contributions! The rules in this section apply to every change, whether it is made by a person or by an AI agent.

### Rules to Follow

The project [constitution](.specify/memory/constitution.md) is mandatory and takes precedence over this document. Among other things, it defines where tests go, how test data is stored, and when JSON schemas must be updated. These guidelines describe the process in detail:

- [Branches and Versioning](docs/guidelines/branches-and-versioning.md): which branch to target and how to bump the version
- [Commits](docs/guidelines/commits.md):
  - validation before committing
  - commit types and breaking changes
  - how pull requests land
  - lists and references in messages, descriptions, issues and comments
  - what pull request descriptions contain
  - issue references
- [Development Tools](docs/guidelines/tooling.md): scripts as uv scripts, no parsing of output written for people, workflows that fail only when something went wrong, the same tool versions locally and in CI, and vendored files left out of the linters
- Maintain product specifications through the Spec Kit workflow. Every change that affects the specifications MUST update them in the same pull request. See [Maintaining specifications](docs/guidelines/specifications.md).

### Getting Started

1. **Fork the repository**, choose the target branch using [Branches](docs/guidelines/branches-and-versioning.md#branches), and create a new branch from it
2. **Set up your development environment** (see [Development Setup](#development-setup))
3. **Make your changes** with clear, focused commits
4. **Validate your changes** (see [Before Committing](#before-committing))
5. **Submit a pull request** against the branch you started from, with a clear description of your changes

Product changes reach `master` through releases. See the
[default-branch automation policy](docs/guidelines/master-automation.md) for the proposed exception and its activation requirements.

### Pull Request Guidelines

Cargo dependency updates for `stable` must preserve its minimum supported Rust version and fit within an hl patch release. Automated updates, including security fixes, must fit the existing requirements and pins in the `Cargo.toml` manifests. Maintainer pull requests can deliberately change those requirements or pins under the same patch release and Rust version rules. See [Branches and Versioning](docs/guidelines/branches-and-versioning.md#branches) for where to target dependency updates.

#### Responsibility for automated contributions

You may use automation to prepare and submit issues, pull requests, comments, and reviews. Review each submission yourself before it is posted. You are responsible for its accuracy and for answering questions or making revisions during review.

Describe the problem your pull request addresses and how you verified the change, as [Pull request descriptions](docs/guidelines/commits.md#pull-request-descriptions) says. Maintainers may close a submission if its description is too vague to support review, refers to code that does not exist, or reports results from checks the contributor did not run.

#### First-time contributors

Describe your approach in the issue or a comment and wait for a maintainer to assign it to you. This applies even if you opened the issue yourself or it carries the `help wanted` label. Assignment confirms approval and helps avoid duplicate work.

In your pull request description, put `Closes: #N` or `Issue: #N` on its own line for each issue, as described in [Pull request descriptions](docs/guidelines/commits.md#pull-request-descriptions). We automatically close new first-time pull requests without a declared issue or with a declared issue that is closed or not assigned to the author. If we missed an approval, reply on the closed pull request so a maintainer can reopen it.

For example, suppose you report a bug as issue #123 and want to submit your first fix.

1. In the report, explain how you would fix the bug and ask to take it on. You do not need a separate Discussion.
2. Once a maintainer assigns you #123, prepare the fix and open a pull request with `Closes: #123` on its own line in the description.
3. If you opened the pull request before assignment and it was closed, ask for assignment on #123. Once assigned, check the description and ask a maintainer to reopen the same pull request.

Until hl has merged your first pull request, keep only one pull request open at a time. Submit revisions on the same branch so reviewers can follow the changes.

Maintainers close a pull request when a reviewer's question or requested change has gone unanswered for seven calendar days. A response can be an answer, a revision that addresses the feedback, or a request for clarification. If a revision needs more time, explain the work involved and when you expect to follow up.

Maintainers also close a pull request when the replies indicate unattended automation and leave the reviewer's concerns unresolved. Examples include posting the same acknowledgment in response to distinct questions or repeatedly reporting fixes that are absent from the proposed changes.

#### Preparing your pull request

- **Keep changes focused**: One feature or bug fix per pull request
- **Follow existing code style**: Match the style of the existing codebase
- **Follow Conventional Commits**. Use the [commit type table](docs/guidelines/commits.md#commit-types) for commit subjects, pull request titles, and squash-merge subjects.
- **Track issues in the pull request and commits**: Add a `Closes: #N` line to the description and a matching commit footer for each issue resolved. Use `Issue: #N` and a `Refs: #N` commit footer when resolution requires a separate change, with a checklist that links the follow-up issues. See [Issue references](docs/guidelines/commits.md#issue-references) for the format.
- **Bump the version** when the change can affect the built program, see [Versioning of pull requests](docs/guidelines/branches-and-versioning.md#versioning-of-pull-requests)
- **Cite the restored requirement** when a fix brings the program back into line with a specification that already describes the correct behavior.
- **Update documentation**: If your changes affect user-facing behavior
- **Add tests**: For new features or bug fixes when applicable, placed and written as the [Test Placement Requirements](.specify/memory/constitution.md#v-test-first-development--quality) of the constitution say: which tests are unit tests and which are integration tests, where each goes, and where their helpers go. A test of changed behavior should name the requirement or scenario it checks.
- **Reuse the build caches in tests**: A test MUST NOT force a full rebuild, because that is slow and loads the machine heavily, most of all when several run at once. A test that runs Cargo builds in the target directory of the working tree, and never:
  - builds in a fresh target directory when the working tree already has one with build caches
  - clears build caches, for example with `cargo clean`
  - bypasses them in another way, for example by turning off the compiler cache with `RUSTC_WRAPPER=""`
- **Keep the PR description clear**: Explain the problem and your solution

### Unrelated Issues

If you find an issue that is unrelated to the current change (a bug, a flaky test, outdated documentation, a missing check), file it as a GitHub issue instead of fixing it in the current change:

1. For a possible bug, [check the expected behavior](#checking-the-expected-behavior) before filing.
2. Search the existing issues and comment on a matching issue instead of opening a duplicate.
3. Otherwise, open a new issue. Describe what you observed, how to reproduce it, and where in the code it happens (file and line), so it can be picked up without the context of the current change.

The unrelated issue gets its own branch and pull request.

### Bugs Found by New Tests

When a test your change adds fails, first check its expectation against the [product specifications](specs/) as your change leaves them. If your change adds or updates the requirement the test checks, the test checks the new behavior, so the failure is in your change: fix it in the same pull request. If the check shows that the behavior follows a sound spec, or is otherwise not a bug, fix the test. Otherwise, when the bug the test shows may be older than your change, check whether the bug is already on the branch your pull request targets: apply only the test on top of the commit your branch is based on, and run it there. If the test uses code that your change adds, rewrite it without that code for the check; if that is not possible, treat the bug as introduced by your change.

- If the test passes there, your change introduces the bug, so fix it in the same pull request.
- If the test fails there as well, the bug is pre-existing. Search the existing issues for it and, if it is not reported yet, [report it](#reporting-bugs) with the test as the steps to reproduce it. Mention the issue in your pull request, and mark the test as expected to fail, with a comment that links the issue, so that it does not block your pull request (see below).

A test marked as expected to fail passes while it panics, and fails once it stops panicking, so the change that fixes the bug has to remove the mark, whether or not it refers to the issue:

```rust
#[test]
// Fails because of https://github.com/pamburus/hl/issues/N.
#[should_panic(expected = "the message of the failing assertion")]
fn test_name() {
    // ...
}
```

- Narrow `expected` down to the message of the failing assertion, so that an unrelated panic does not count as the expected failure. If another assertion of the test could fail with the same message, give the failing one a message of its own.
- A test that returns `Result` cannot have `#[should_panic]`; make it panic on the error instead, for example with `unwrap`.
- For a bug on some platforms only, apply the mark on those platforms, for example `#[cfg_attr(windows, should_panic(expected = "..."))]`.
- A bug that shows only at times, depending on timing, would make such a test flaky, and a bug that aborts the test process instead of panicking cannot be caught at all. Mark such a test with `#[ignore = "https://github.com/pamburus/hl/issues/N"]` instead, and remove the mark with the fix.

### The Sort Index

`--sort` caches an index of each file and reuses it while the index version stays the same. An index test compares what the index stores for many inputs with the golden file [`src/testing/assets/index/golden.txt`](src/testing/assets/index/golden.txt), and the build script derives the index version from the contents of that file. Updating the file therefore invalidates the indexes that earlier builds cached, and there is no version to bump by hand.

- If the test fails, run `just generate` and make sure that every changed line of the golden file is intended. Never edit the file by hand.
- If a pull request changes how hl parses any entry, add that entry to the inputs of the index test and run `just generate`, in addition to any other tests of the change. Refactoring and performance changes that parse every entry as before need no new input. The rule applies when the entry:
  - was not parsed before
  - was parsed only partially
  - was parsed differently, including which field supplies the timestamp or level
  - was split differently from the entries around it
- Choose the place for the input by its form:
  - A single line goes into [`src/testing/assets/index/records.log`](src/testing/assets/index/records.log).
  - Anything else, such as multi-line JSON, goes into a new `.log` file in [`src/testing/assets/index/inputs`](src/testing/assets/index/inputs). The regression test of the parser should read the same file.
  - For an entry that needs other settings, add a setup to [`tests/integration/index.rs`](tests/integration/index.rs) as well.
- Check that the new lines of the golden file show the result you expect. A pull request that changes parsing but not the golden file is incomplete, even if all tests pass: users would keep indexes made by the old parser.
- A change of the golden file changes the index version in the built program, so the pull request must bump the version even if it only adds inputs, see [Versioning of pull requests](docs/guidelines/branches-and-versioning.md#versioning-of-pull-requests).
- In a manual forward merge, run `just generate` instead of taking either side of a conflict in the golden file, see [Fixes for released lines](docs/guidelines/branches-and-versioning.md#fixes-for-released-lines).

### Performance

The `Performance / Gate` CI job compares the instruction counts of the pull request with those of its base, and fails when they grow by more than 1%. For local comparisons, fetch the target branch directly from `pamburus/hl` so the baseline reflects upstream. Use `develop` in place of `stable` when the pull request targets `develop`.

```bash
git fetch https://github.com/pamburus/hl.git stable && base=$(git merge-base HEAD FETCH_HEAD)
```

Run `just perf-gate "$base"`. For a change that adds cost on purpose, a maintainer adds the `perf-regression-accepted` label. See [perf-gate.py](scripts/README.md#perf-gatepy) for details.

Measure wall-clock time with benchmarks to see effects of caches, memory access and threads. Run the comparison on an otherwise idle machine because timings on shared CI runners vary too much. Use the same merge base for the benchmark comparison.

- Where the [benchmark comparison recipe](scripts/README.md#bench-comparepy) is available, run `just bench-compare "$base"`, which compares the pipeline benchmarks, or add a filter, for example `just bench-compare "$base" timestamp`, or `--all` for every benchmark. The recipe measures the base and the candidate in alternating pairs, one benchmark at a time, and reports only the changes beyond its noise threshold. It skips the reference benchmarks, which measure third-party code and language or library primitives.
- Otherwise, run `just bench` at the merge base and on the candidate with the same toolchain, options, and benchmark filters. Record the time estimates from each run and compare matching benchmarks manually. Criterion's default change percentages may refer to an earlier run in the same worktree.

For a performance-sensitive change, run the benchmark comparison once the review has settled and the pull request is ready to merge, and post its report in the pull request.

### Code Review Process

- Reviewers, including automated reviewers, must check behavior changes against the relevant specifications and verify that the pull request updates them wherever needed to describe the resulting behavior.
- Maintainers will review your pull request and may suggest changes
- Address review feedback by pushing additional commits to your branch
- Once approved, a maintainer will merge your pull request

## Development Setup

hl is written in Rust. The common tasks are [just](https://just.systems) recipes, which install the tools they need on first use, or run them without installing them where they can, such as the linters of Markdown and YAML files. When they find no way to get a tool other than the prerequisites below, they tell how to install it and exit with status 69. Run `just` to list them.

### Prerequisites

- [Rust](https://rustup.rs/) via rustup, which picks the toolchain from `rust-toolchain.toml`; formatting additionally uses the nightly toolchain
- [just](https://just.systems/man/en/packages.html) 1.53.0 or newer
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which runs the Python scripts of the repository, including the one with which the just recipes install or run their tools, see [`scripts/README.md`](scripts/README.md#python-scripts); the just recipes install it with cargo-binstall if it is missing
- [GitHub CLI](https://cli.github.com) (`gh`), authenticated with `gh auth login`
- [jq](https://jqlang.org/download/), which the recipes that still use it need, see [#2067](https://github.com/pamburus/hl/issues/2067)
- bash, which the recipes that still run shell scripts need; on Windows, it comes with [Git for Windows](https://gitforwindows.org), see [#2067](https://github.com/pamburus/hl/issues/2067)
- A Rust-compatible IDE or editor (VS Code with rust-analyzer, IntelliJ IDEA, etc.)

### Building from Source

```bash
# Clone your fork
git clone https://github.com/YOUR_USERNAME/hl.git
cd hl

# Build the project
just build

# Run hl
just run --help
```

### Running Tests

```bash
# Run all tests
just test

# Run the tests whose names contain the given text, with output
just test test-name -- --nocapture
```

### Updating the README help and log screenshots

After changing CLI help or how hl shows logs by default, such as its default theme, run `just readme-help` and commit the updated files in `docs/assets/`: the help previews, the plain-text help and the log screenshots.
Run `just check-readme-help` to verify the assets the same way CI does.

### Updating the theme gallery

The README links to a gallery with a screenshot of each built-in theme, which is kept in [hl-extra](https://github.com/pamburus/hl-extra). The link names a commit of that repository, so that each version of hl shows the gallery that matches it. To update the gallery, for example after adding or changing a theme:

1. Run `just screenshots`. It clones `hl-extra` to `extra/`, which git ignores, if it is not there yet. An existing clone is used as it is, so update it to the latest `main` first. Removing the worktree of hl removes the clone in it too, so push your work in it before that.
2. Open a pull request with the changes in `extra/` in `hl-extra`.
3. Once it is merged, change the commit in the link in `README.md` to the one that landed on `main`.

### Running Benchmarks

```bash
just bench
```

## Code Style

- Format the code with `just fmt`. Rust code is formatted with nightly `rustfmt`, because `rustfmt.toml` uses unstable options; stable `cargo fmt` ignores them, including the exclusion of generated code
- Resolve everything that `just lint` reports
- Configure Rust lints in `[workspace.lints]` of the root `Cargo.toml`, not in a single crate. Every crate inherits them with `lints.workspace = true`, so a new crate needs that too
- Write clear, descriptive variable and function names
- Add comments for complex logic or non-obvious behavior
- Keep platform-specific code in platform modules, see [Platform-Specific Code](#platform-specific-code)

### Platform-Specific Code

Code that differs between platforms goes into a submodule per platform, next to the module that uses it, such as `path/unix.rs` and `path/windows.rs` for `path.rs`. The module imports the one for the platform it is built for under a common name, and calls it through that name:

```rust
use std::path::Path;

#[cfg(unix)]
mod unix;
#[cfg(unix)]
use unix as imp;
#[cfg(windows)]
mod windows;
#[cfg(windows)]
use windows as imp;

/// Whether `path` names a named pipe.
pub fn is_pipe_path(path: &Path) -> bool {
    imp::is_pipe_path(path)
}
```

- Each platform module defines the same items with the same signatures, so the code that uses them is the same on every platform, and a platform that lacks something gets a definition that says so, such as a function that returns `false` or `None`
- `unix` and `windows` together cover every target that hl is built for. When the modules cover less, such as `linux.rs`, `macos.rs` and `windows.rs`, a fallback module, selected with `#[cfg(not(any(...)))]`, covers the rest
- Apart from the conditions that select a platform module, a module that is not platform-specific has no `#[cfg(...)]`, `#[cfg_attr(...)]` or `cfg!` for a platform: not on its items, statements, fields, variants or match arms. Tests have their own rule below
- Platform modules may hold code that differs between the platforms they cover, such as Linux and macOS within `unix.rs`
- In tests, a platform condition may apply to a whole test function, test case or test module, but not to code inside a test or a test helper. A test helper that differs between platforms uses platform modules, as above. When a test splits into one test per platform, the part they share goes into a helper, so that it is not repeated

Some existing code still has platform conditions inline. It may stay as it is. Code that a change adds, changes, moves or rewrites follows these rules: an item the change touches is brought in line with them, but a change does not have to restructure the rest of the module.

### Before Committing

Run the standard local CI checks and resolve everything they report:

```bash
just ci
```

After a change to the code, also check that the changed lines are covered by tests:

```bash
just uncovered
```

See [Validation](docs/guidelines/commits.md#validation) for what `just ci` runs.

## Questions?

If you have any questions about contributing, please:

- Check the [Discussions](https://github.com/pamburus/hl/discussions) to see if your question has been answered
- Start a new discussion in the [Q&A category](https://github.com/pamburus/hl/discussions/categories/q-a)

Thank you for contributing to hl! 🎉
