# Specifications

The specifications under [`specs/`](../../specs) are the reference for what hl is meant to do. To check a bug report, compare the observed behavior with the specifications for the affected version.

## Behavior changes

A change of behavior is anything a user can observe: output, accepted input, command-line options, configuration, environment variables, exit codes and error messages. New features, changes to existing features and bug fixes are all changes of behavior.

A pull request that changes behavior MUST leave the specifications describing the behavior after it, including the cases it fixes:

* If a spec covers the behavior, update its requirements, scenarios and edge cases to match the change. Do not leave a requirement that the change contradicts.
* If no spec covers the behavior, add it to the spec of the feature it belongs to. If there is no such spec, create one. A new spec MAY cover only the part of the feature that the change touches; it grows with later changes.
* If a spec already describes the fixed behavior correctly, and the code did not follow it, the spec needs no change.

Contributors MUST use the repository’s Spec Kit workflow to write or amend specifications. Start with [`speckit-specify`](../../.agents/skills/speckit-specify/SKILL.md) and follow the [project constitution](../../.specify/memory/constitution.md#vi-specification--cross-reference-integrity).

* **New spec.** Start the repository’s Spec Kit workflow with [`speckit-specify`](../../.agents/skills/speckit-specify/SKILL.md), which initializes a spec from the template.
* **Existing spec.** Invoke `speckit-specify` with the path to the existing `spec.md`, explicitly pass its containing directory as `SPECIFY_FEATURE_DIRECTORY`, and request an in-place amendment. Describe the intended behavior change. For amendments, skip the skill’s branch and directory creation and template-writing steps. Save the selected directory as `feature_directory` in `.specify/feature.json` during the amendment. Before running follow-up skills, unset `SPECIFY_FEATURE_DIRECTORY` if it points to a different feature, or set it to the amended directory. When the variable is unset, the skills use the saved directory. Read the existing spec before editing and validate the amended spec using the skill’s quality criteria. Review the diff to confirm that it preserves unaffected requirements, scenarios and edge cases. Keep existing identifiers whenever possible and follow the constitution’s cross-reference rules if any identifier must change.

Use `speckit-clarify` to resolve open questions in the existing spec.

If the amendment requires implementation, update the plan with `speckit-plan`. Use `speckit-tasks` to create `tasks.md` if it is missing. If it already exists, revise it in place, preserving existing task IDs and completed-task `[X]` marks. Once `spec.md`, `plan.md` and the complete `tasks.md` are in place, run `speckit-analyze` to check them for inconsistencies. Use `speckit-implement` to deliver the change and `speckit-converge` to check for missing work.

See Spec Kit’s [guide to evolving specifications](https://github.github.io/spec-kit/how-to/evolving-specs.html) for more details.

Changes that do not change behavior, such as refactoring, performance improvements, dependency updates, tests, CI and documentation outside the program, such as the README, need no spec changes, unless a spec states a requirement that they affect. Built-in help is output of the program, so a change of it is a change of behavior.
