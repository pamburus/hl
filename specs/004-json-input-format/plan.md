# Implementation Plan for Unpaired JSON Surrogates

This amendment implements the rendering behavior in [US-1](spec.md#us-1-parse-line-delimited-json-logs).

## Design

Keep the strict JSON string decoder and object parser on the successful rendering path. Use an opt-in encoded-string wrapper to recover unpaired surrogate escapes as U+FFFD. The wrapper delegates valid tokens to the strict decoder and preserves valid pairs, surrounding text, and other escapes. Use the existing formatter to render the recovered text with the selected quoting and flattening options.

For nested objects, decode the raw keys during the retry so the field values still reference the original input. The retry remains local to rendering and keeps the original record boundary, the error diagnostic, and downstream processing of later records.

## Constitution Check

- The streaming path keeps the existing record boundaries and allocates for surrogate replacement only during recovery.
- Unit tests cover escape preservation without process or environment dependencies.
- CLI integration tests check the diagnostic, recovered output, and the following record.
- The amendment adds no settings or schema changes.
