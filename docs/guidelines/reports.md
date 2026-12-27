# Report a problem or request a change

[Back to contributing](../../CONTRIBUTING.md)

## Issues vs Discussions

To keep the issue tracker focused and organized, we use **Issues** for actionable items and **Discussions** for questions and general conversation.

## Quick Reference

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

## When to Use Discussions

Use **[Discussions](https://github.com/pamburus/hl/discussions)** for:

- **Questions**: How to use hl, configuration help, troubleshooting
- **Ideas**: Brainstorming and discussing potential features before creating a formal request
- **General feedback**: Sharing thoughts, experiences, or use cases
- **Community support**: Getting help from other users

## Creating an Issue

Search the [existing issues](https://github.com/pamburus/hl/issues?q=is%3Aissue) for the same report, including closed issues. Choose the form that fits the work and use its prompts for the description. Write a specific title without a category prefix. Format lists and references as [Lists and references](commits.md#lists-and-references) describes.

| Form | What to put in the title | Example |
| --- | --- | --- |
| [Bug report](https://github.com/pamburus/hl/issues/new?template=bug.yml) | Describe the observed failure and, if known, what triggers it. | `hl exits successfully when writing to --output fails` |
| [Feature request](https://github.com/pamburus/hl/issues/new?template=feature.yml) | State the capability you want. | `Support filtering by nested JSON keys` |
| [Performance report](https://github.com/pamburus/hl/issues/new?template=performance.yml) | Name the workload and the cost you observed or want to reduce. | `Follow mode wakes every follower thread when any watched file changes` |
| [Documentation](https://github.com/pamburus/hl/issues/new?template=documentation.yml) | Identify the misleading or missing information. | `Document how to configure custom themes` |
| [Project maintenance](https://github.com/pamburus/hl/issues/new?template=maintenance.yml) | Name the concrete change to the project's tooling or internals. | `Combine lightweight repository checks into one CI job` |

Use the bug form when behavior violates its specification or the specification itself is defective. See [how to check a bug report against the specifications](#checking-the-expected-behavior).

## Filing with the CLI or API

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

You can report a bug directly without starting a Discussion or asking for assignment. If you also want to fix it, describe your approach in the report or a comment. For a [first contribution](../../CONTRIBUTING.md#first-time-contributors), wait for a maintainer to assign the issue to you before starting work.

## Before Reporting a Bug

1. **Search existing issues** to see if the bug has already been reported
2. **Check Discussions** to see if others have encountered the same problem
3. **Update to the latest version** of hl to see if the bug has been fixed
4. **[Check the expected behavior](#checking-the-expected-behavior)** for the version that shows the problem
5. **Try to reproduce** the bug with minimal steps

## Checking the Expected Behavior

Before reporting or treating behavior as a bug, check it against the specifications for the version that shows the problem. The [specs on `master`](https://github.com/pamburus/hl/tree/master/specs) describe the latest release. For another release, select its tag on GitHub. In a checkout, search that tag with `git grep -il '<keyword>' <tag-or-commit> -- 'specs/*/spec.md'`.

- If the behavior contradicts the spec, file a bug and cite the requirement or scenario in the expected behavior field.
- If the spec contradicts itself or another spec, or requires harmful behavior such as data loss, file a bug against the spec. If the documentation is misleading, use the documentation form.
- If the behavior follows a sound spec and you want a different outcome, file a [feature request](#requesting-features).
- If no spec covers the behavior, check the README, built-in help, and related features. Say in the bug report that you found no spec covering the behavior.

## Requesting Features

If you have an idea for a new feature or enhancement, please [create a feature request](https://github.com/pamburus/hl/issues/new?template=feature.yml) using our feature request template.

## Before Requesting a Feature

1. **Search existing issues and discussions** to see if the feature has been requested
2. **Consider starting a discussion first** if you want feedback on your idea
3. **Think about the use case**: How would this feature benefit you and other users?
