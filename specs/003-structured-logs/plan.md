# Implementation plan for dotted level field visibility

The [structured logs specification](spec.md#level-normalization) defines the output for a recognized dotted level, an unmapped value, and a competing alias. [US-1](spec.md#us-1-extract-log-level-field) and [US-8](spec.md#us-8-preserve-unmapped-fields) apply to both JSON and logfmt.

- Record which dotted field supplies the level during predefined field traversal. Preserve configured priority and retain the original fields for field queries.
- Suppress that source during custom-field rendering. Use the formatter's layout rollback when suppression empties an object or an expanded continuation. Leave raw object values intact.
- Exercise exact JSON and logfmt output, raw fields, field queries, duplicate aliases, and expansion in the existing app regression test.
- Compare instruction counts on the full performance matrix against the target branch, and verify changed lines with the repository coverage check.

The existing configuration and output options define the interface. This change requires no configuration schema update or dependency.
