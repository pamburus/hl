# Tasks for Unpaired JSON Surrogates

## US-1 Parse Line-Delimited JSON Logs

- [X] T001 [US1] Specify replacement and record isolation for rendered JSON strings and nested keys in `specs/004-json-input-format/spec.md`.
- [X] T002 [US1] Add CLI regression cases that check the diagnostic and both output records in `tests/integration/input.rs`.
- [X] T003 [US1] Implement and unit-test the opt-in surrogate replacement wrapper in `crates/encstr/src/json.rs` and `crates/encstr/src/json/tests.rs`.
- [X] T004 [US1] Retry nested keys and value formatting on error in `src/model.rs` and `src/formatting.rs`.
