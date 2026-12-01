# Specifications

The specifications under [`specs/`](../../specs) are the reference for what hl is meant to do. To check a bug report, compare the observed behavior with the specifications for the affected version.

## Behavior changes

A change of behavior is anything a user can observe: output, accepted input, command-line options, configuration, environment variables, exit codes and error messages. New features, changes to existing features and bug fixes are all changes of behavior.

A pull request that changes behavior MUST leave the specifications describing the behavior after it, including the cases it fixes:

* If a spec covers the behavior, update its requirements, scenarios and edge cases to match the change. Do not leave a requirement that the change contradicts.
* If no spec covers the behavior, add it to the spec of the feature it belongs to. If there is no such spec, create one. A new spec MAY cover only the part of the feature that the change touches; it grows with later changes.
* If a spec already describes the fixed behavior correctly, and the code did not follow it, the spec needs no change.

Contributors MUST use the repository’s Spec Kit workflow to write or amend specifications. Start with [`speckit-specify`](../../.agents/skills/speckit-specify/SKILL.md) and follow the [project constitution](../../.specify/memory/constitution.md#vi-specification--cross-reference-integrity).

Changes that do not change behavior, such as refactoring, performance improvements, dependency updates, tests, CI and documentation outside the program, such as the README, need no spec changes, unless a spec states a requirement that they affect. Built-in help is output of the program, so a change of it is a change of behavior.
