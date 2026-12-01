# Specifications

The specifications under [`specs/`](../../specs) describe how hl behaves. They are the reference for what hl is meant to do. To keep them that way, every change of behavior updates them, and every bug report is checked against them.

## Behavior changes

A change of behavior is anything a user can observe: output, accepted input, command-line options, configuration, environment variables, exit codes and error messages. New features, changes to existing features and bug fixes are all changes of behavior.

A pull request that changes behavior MUST leave the specifications describing the behavior after it, including the cases it fixes:

* If a spec covers the behavior, update its requirements, scenarios and edge cases to match the change. Do not leave a requirement that the change contradicts.
* If no spec covers the behavior, add it to the spec of the feature it belongs to. If there is no such spec, create one. A new spec MAY cover only the part of the feature that the change touches; it grows with later changes.
* If a spec already describes the fixed behavior correctly, and the code did not follow it, the spec needs no change. Mention the requirement the fix restores in the pull request.

Contributors MUST use the repository’s Spec Kit workflow to write or amend specifications. Start with [`speckit-specify`](../../.agents/skills/speckit-specify/SKILL.md) and follow the [project constitution](../../.specify/memory/constitution.md#vi-specification--cross-reference-integrity).

Changes that do not change behavior, such as refactoring, performance improvements, dependency updates, tests, CI and documentation outside the program, such as the README, need no spec changes, unless a spec states a requirement that they affect. Built-in help is output of the program, so a change of it is a change of behavior. Documentation that contradicts a spec is a bug, either of the documentation or of the spec.

A test of the changed behavior SHOULD name the requirement or scenario it checks, for example in a comment, so that the two can be found from each other.

## Bug reports

A behavior is a bug only when it differs from what it is meant to be. Before reporting a bug, or treating a failing test as a bug, find the spec that covers the behavior, in the specs of the version that shows it. The [specs on `master`](https://github.com/pamburus/hl/tree/master/specs) are those of the latest release; for another release, select its tag in the branch selector on GitHub. In a checkout, search them with `git grep -il '<keyword>' <tag-or-commit> -- 'specs/*/spec.md'`, or, for the specs as your working tree has them, with `git grep --untracked -il '<keyword>' -- 'specs/*/spec.md'`. Then compare:

* **The behavior contradicts the spec**: it is a bug. Name the requirement or scenario it violates in the report, as the expected behavior.
* **The behavior follows the spec**: it is not a bug, even if it looks wrong, unless the spec itself is defective: it contradicts itself or another spec, or requires data loss, a crash or a security problem. Report such a defect as a bug against the spec. If the documentation describes other behavior, report the contradiction as a bug, of the documentation or of the spec. Otherwise, request a change of the specified behavior as a [feature](../../CONTRIBUTING.md#requesting-features) instead, or start a [discussion](https://github.com/pamburus/hl/discussions). If the spec is sound, a test that expects something else is wrong, even if the documentation agrees with the test, unless the change it belongs to updates the spec.
* **No spec covers the behavior**: judge it by the documentation, such as the README and the built-in help, and by the behavior of related features. Say in the report that you found no spec that covers the behavior. The fix adds it to the specifications, as described above.

## Rationale

Behavior that is written down only in the code cannot be checked against anything: a bug and an intended choice look the same. Updating the specifications with every change keeps them an accurate description of hl, and checking reports against them separates bugs, which the code fixes, from requests to change agreed behavior, which the spec decides first.
