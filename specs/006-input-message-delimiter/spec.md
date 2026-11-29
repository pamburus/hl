# Feature Specification: Input Message Delimiter

**Feature Name:** Input Message Delimiter  
**Feature ID:** 006-input-message-delimiter  
**Status:** Existing Implementation (Documented)  
**Last Updated:** 2025-11-02, 2026-11-28 (issue #1775: raw content in following mode and with `--input-format`), 2026-11-28 (issue #1816: whitespace-only lines are not continuation lines), 2026-11-29 (issue #1842: CR-only line endings are not split in auto mode), 2026-11-29 (issue #1862: JSON objects larger than the buffer), 2026-11-29 (issue #1865: JSON objects larger than the buffer, at the start of a part), 2026-11-29 (issue #1843: only the named delimiters are accepted), 2026-11-29 (issue #1870: continuation lines after a read that ends at a line break)  

**Amendment input** (issue #1775): "Several input specs say that in following mode, lines that are not records, empty lines and records with unrecognized timestamps are discarded, the same as in sorting mode. Follow mode on `develop` shows all of them, so the specs and the code disagree. [...] So in follow mode the rule depends on filters and on the input format, as in concatenation mode, and not on the mode the way it does when sorting. [...] Following mode: the follow mode spec. That spec is not on `develop` yet, so until it lands, the fix can state the follow mode rule above in the input specs, and the follow mode work then moves it into its spec."

**Amendment input** (issue #1775, maintainer): "With `--input-format json`, concatenation mode also drops lines that are not records and empty lines, and so does follow mode. No spec describes that yet. [...] Can we fix this?"

**Amendment input** (issue #1816): "A line holding only whitespace is joined to the logfmt record before it, so that record is not parsed. [...] Record `a` is formatted, and the whitespace-only line is raw content of its own."

**Amendment input** (issue #1842): "Spec 006 contradicts itself on CR-only line endings in the default (auto) mode. [...] The code follows the clarification: in auto mode a lone `\r` is never a delimiter, so CR-only input is one message. [...] The spec says which behaviour is meant, and the code follows it."

**Amendment input** (issue #1842, maintainer): "Doc-only, specs and other places where it is misdocumented."

**Amendment input** (issue #1862): "With `--input-format json`, a pretty-printed JSON entry that is larger than the buffer is dropped, or cut in two, when a read part of it ends right after an inner `}` and a newline. [...] The entry is shown as one record, as v0.36.5 does."

**Amendment input** (issue #1865): "With `--input-format json`, a pretty-printed JSON entry that is larger than the buffer is cut in two when a read part of it ends right after an inner `[` and the next part starts with a line break and a `{`. [...] The entry is shown as one record, as v0.36.5 does."

**Amendment input** (issue #1843): "Spec 006 user story 7 and the custom delimiter rules require `--delimiter` to accept a custom multi-byte string, and line 187 lists it among the values. The option accepts only the named values."

**Amendment input** (issue #1843, maintainer): "We don't need custom delimiters at this point." The spec is narrowed to the named delimiters.

**Amendment input** (issue #1870): "In auto mode, an indented line that continues a message becomes a message of its own when a read ends right after the line break before it. [...] Read at once, the input below is one message up to `z`."

**Amendment input** (issue #1870, maintainer): "I don't want to delay, introduce any additional latency into scanning procedure. For example, if a line ends with a regular \n character, we should not wait for the next line to appear before we decide if it is a complete message or not. So we should focus only on properly formatted JSON messages, like JSON-L or pretty formatted JSON." The fix is narrowed to pretty-printed JSON objects, recognized by their layout.

## Clarifications

### Session 2025-11-02

- Q: When auto-detecting with mixed line endings (LF, CR, CRLF), which should be the delimiter? → A: LF is the canonical delimiter in auto-detection mode. When scanning input, LF is treated as the primary line ending. If CRLF is encountered, it is processed as LF (the CR is treated as part of the previous message/content and ignored as a delimiter). This ensures deterministic behavior and handles most real-world mixed line-ending cases.
- Q: How should empty messages (consecutive delimiters) be handled? → A: Empty messages are passed through to the downstream parsing layer as valid (but empty) records. The parsing layer then decides the fate: in concatenation and following modes, empty records pass through unaltered (see Session 2026-11-28); with filters, with `--input-format` set to a format other than `auto`, or in sorting mode, empty records are discarded during parsing/filtering.
- Q: When CRLF is the delimiter, how should orphaned CR or LF characters be handled? → A: Orphaned CR or LF characters are treated as regular message content, not delimiters. Only the complete CRLF sequence (`\r\n`) triggers a message split. This ensures strict CRLF matching and deterministic behavior when input contains mixed or partial line endings.
- Q: When a specified delimiter is not found in the input, should this be an error or silent operation? → A: Silent operation. If the specified delimiter is not found, the entire input is treated as a single message. This is normal behavior, not an error condition. No warning is issued. This provides flexibility and aligns with Unix philosophy where absence of a delimiter is a valid input state.

### Session 2026-11-28

- Q: What happens to raw content (lines that are not records, empty lines) and to records with no usable timestamp in following mode, and when `--input-format` is set? → A: In following mode, the same as in concatenation mode: raw content passes through unless filters are applied or `--input-format` is set to a format other than `auto`, and records with no usable timestamp are kept and filtered as any other record. Where following mode shows them is defined in [Robust File Following](../011-file-following/spec.md) (FR-027, FR-029). Sorting mode discards both. What a forced input format discards is defined by the raw content fallback strategy of [JSON Input Format Support](../004-json-input-format/spec.md#error-handling). The earlier answers, which grouped following mode with sorting mode, did not describe the implemented behavior (issue #1775).

### Session 2026-11-29

- Q: Does the default (auto) delimiter split CR-only line endings? → A: No. In auto mode, messages are split on LF and CRLF only. A CR that is not followed by LF is message content, so input with CR-only line endings is one message; `--delimiter cr` splits it. Splitting on a lone CR would cut apart messages that contain one, such as captured progress output. The user story, the default behavior and the testing requirements that said auto mode also splits CR-only line endings contradicted the answer of Session 2025-11-02 and did not describe the implemented behavior (issue #1842).
- Q: Does `--delimiter` accept a custom string? → A: No. It accepts only the named delimiters `auto`, `cr`, `lf`, `crlf`, `newline` and `nul`, spelled in lowercase, and rejects any other value with an error. Custom string delimiters are not needed for now and are listed under Future Enhancements. The user story and the rules that required custom strings, and the uppercase spellings of the names, did not describe the implemented behavior (issue #1843).
- Q: In auto mode, when a read ends right after a line break, is the message waited for until the next line shows whether it continues the message? → A: Only for a pretty-printed JSON object that goes on, which the line before the line break shows by its layout: it starts and ends with `{`, or it is indented and the first line of its message starts and ends with `{` and no line of the message starts with `}`. Any other message, including JSON-L, also when indented lines continue it, a pretty-printed object closed by a `}` at the start of a line, and plain text with indented lines, ends at the line break at once, so that no entry waits for data that may come much later. A continuation line of such a message that comes in a later read is a message of its own. Telling the end of a pretty-printed object by its braces would need to track JSON strings, which is too slow for the scanner (issue #1870).

## Overview

The input message delimiter feature enables users to customize how input streams are split into individual log messages. By default, messages are delimited by line endings (LF or CRLF), but users can select another delimiter (NUL, CR, LF, CRLF, or newline without continuation lines) to handle different log formats and data sources.

This feature operates at the input layer before any parsing, allowing flexibility in how different log sources are segmented into individual records.

## User Stories & Acceptance Criteria

### US-1: Default Newline Delimiter
**As a** a standard user  
**I want to** have log messages split by newlines automatically  
**So that** I don't need to configure anything for typical line-delimited logs

**Acceptance Criteria:**
- Given a log input with lines separated by LF or CRLF line endings
- When I run `hl logfile.log` without specifying a delimiter
- Then messages are automatically detected and split on newline boundaries
- And the detection handles LF and CRLF line endings transparently, also mixed in one input
- And no configuration is needed
- And a CR that is not followed by LF is message content, not a line ending; input with CR-only line endings needs `--delimiter cr` (see US-4)

### US-2: Delimiter Selection
**As a** a system engineer  
**I want to** select the delimiter of log messages  
**So that** I can process logs that are not delimited by newlines

**Acceptance Criteria:**
- Given logs delimited by NUL, CR, LF or CRLF, or by line endings without continuation lines
- When I run `hl --delimiter <delimiter> logfile.log` with the name of that delimiter
- Then messages are split using the specified delimiter
- And the specified delimiter is used consistently throughout processing
- And configuration can be changed without modifying code

### US-3: NUL Delimiter
**As a** a user with NUL-delimited input  
**I want to** process messages delimited by NUL bytes  
**So that** I can handle logs from tools that output NUL-separated records

**Acceptance Criteria:**
- Given input where messages are separated by NUL bytes
- When I run `hl --delimiter nul logfile.log`
- Then messages are split on NUL bytes
- And the input is processed correctly

### US-4: Carriage Return Delimiter
**As a** a user with CR-delimited input  
**I want to** process messages delimited by carriage return  
**So that** I can handle logs using CR-only line endings

**Acceptance Criteria:**
- Given input where messages are separated by CR (carriage return) characters
- When I run `hl --delimiter cr logfile.log`
- Then messages are split on CR boundaries
- And the input is processed correctly

### US-5: LF Delimiter
**As a** a user  
**I want to** explicitly specify LF as the delimiter  
**So that** I have control over which newline format is used

**Acceptance Criteria:**
- Given input where messages are separated by LF characters
- When I run `hl --delimiter lf logfile.log`
- Then messages are split on LF boundaries
- And only LF is used as the delimiter (not CR or CRLF combinations)

### US-6: CRLF Delimiter
**As a** a user with Windows-style line endings  
**I want to** explicitly specify CRLF as the delimiter  
**So that** messages are split on Windows line endings (CR+LF pairs)

**Acceptance Criteria:**
- Given input where messages are separated by CRLF (CR+LF) sequences
- When I run `hl --delimiter crlf logfile.log`
- Then messages are split on CRLF boundaries
- And both CR and LF must be present together for a split to occur

### US-7: Custom String Delimiter (removed)
Removed in issue #1843: `--delimiter` accepts only the named delimiters, and custom string delimiters are listed under [Future Enhancements](#future-enhancements-out-of-scope). The identifier is not reused.

### US-8: Environment Variable Configuration
**As a** a system administrator  
**I want to** set the delimiter via environment variable  
**So that** I can configure it systemwide or for specific commands

**Acceptance Criteria:**
- Given an environment variable `HL_DELIMITER` set to a delimiter value
- When I run `hl logfile.log`
- Then the delimiter from the environment variable is used
- And CLI flag overrides the environment variable if specified

## Technical Specifications

### Delimiter Types

**Predefined Delimiters:**
- **NUL** (`nul`) — NUL byte (`\0`), useful for data from tools that output NUL-separated records
- **CR** (`cr`) — Carriage return (`\r`), single CR character
- **LF** (`lf`) — Line feed (`\n`), single LF character (Unix/Linux standard)
- **CRLF** (`crlf`) — Carriage return + line feed (`\r\n`), Windows standard. Only the complete CRLF sequence triggers a message split; orphaned CR or LF characters are treated as regular message content.
- **Newline** (`newline`) — every LF, together with a CR directly before it, so LF and CRLF line endings, also mixed in one input; unlike auto-detection with the default input format and without `--allow-prefix`, no line continues the message before it

**Auto-Detection (Default):**
- If no delimiter is specified, the input is scanned for newline patterns
- With `--allow-prefix` or `--input-format logfmt`, the default delimiter is the newline delimiter, so no line continues the message before it; continuation lines, described below, apply only to the default input format without `--allow-prefix`, and `--input-format json` follows the JSON Objects rules
- In auto-detection mode, LF is the canonical line ending delimiter
- CRLF sequences are handled by treating LF as the delimiter and ignoring the preceding CR
- This ensures deterministic, predictable behavior when input contains mixed line endings
- The handling is transparent to the user for LF and CRLF line endings
- A CR that is not followed by LF is message content, not a delimiter, so input with CR-only line endings is one message; `--delimiter cr` splits it
- A line that starts with `}`, a space or a tab continues the message before it, so that pretty-printed JSON objects are read as one message
- A line holding only spaces and tabs is an empty message, as a completely blank line is, and does not continue the message before it; this also ends a pretty-printed JSON object that contains such a line
- When a read ends right after a line break, the message ends there at once, unless the line before the line break shows that a pretty-printed JSON object goes on: the line starts and ends with `{`, or it starts with a space or a tab and the first line of its message starts and ends with `{` and no line of the message starts with `}`. A line that starts with `}` ends the object, as the content of a pretty-printed object is indented, also when indented lines follow it. So a pretty-printed object that fits in the buffer is one message however it is read, while a JSON-L record, which ends with `}` on its first line, ends at once also when indented lines continue it, and no other message waits for the next line; a continuation line of another message that comes in a later read is a message of its own (issue #1870). The part of an object larger than the buffer that such a read ends is not held, as its first line is in an earlier part (issue #1883)

**JSON Objects:**
- With `--input-format json` and without `--allow-prefix`, the default delimiter splits messages between JSON objects instead of at each line break, so that pretty-printed JSON objects are read as one message
- A message ends at whitespace that holds a line break and comes after a `}` or before a `{`, unless the JSON around it shows that the object goes on: a `,`, `[`, `]` or `}` after the whitespace, or a `,`, `[` or `:` before it
- Outside follow mode, when a message larger than the buffer (`--buffer-size`) is read in parts, a `}` at the end of a part followed by a line break ends the message only when what follows the line break does, as it would if the message were read at once
- When a message larger than the buffer is read in parts, whitespace with a line break at the start of a part before a `{` ends the message unless the last character other than whitespace before it, in the part before or earlier, is a `,`, `[` or `:`, as it would if the message were read at once

### Processing Pipeline

**Data Path:**
```
Input Stream → Delimiter-Based Message Splitting → Individual Messages → Parsing → Downstream Features
```

**Key Properties:**
- Delimiter splitting happens at the lowest level, before any parsing
- Messages are identified by the boundaries defined by the delimiter
- All subsequent processing (format detection, parsing, field extraction) operates on the delimited messages

### Error Handling

**Delimiter Specification:**
- If a value other than one of the supported values is specified, an error that lists the supported values is reported and hl exits with code 2

**Delimiter Not Found:**
- If a specified delimiter is not found in the input, the entire input is treated as a single message
- This is normal operation, not an error condition
- No warning or error message is issued
- This provides flexibility for inputs that may or may not contain the specified delimiter

**Empty Messages:**
- When consecutive delimiters occur (producing empty message content), the empty message is passed through to the downstream parsing layer
- The parsing layer decides the outcome:
  - In concatenation mode: empty records pass through unaltered as blank lines
  - In following mode: empty records pass through as blank lines, shown as defined in [Robust File Following](../011-file-following/spec.md) (FR-028, FR-029)
  - When filters are applied, when `--input-format` is set to a format other than `auto`, or in sorting mode: empty records are discarded during parsing or filtering
- This behavior is consistent with the raw content fallback strategy used by input format features

**Parsing of Delimited Messages:**
- Once messages are delimited, each message is passed to the downstream parsing layer
- Parsing errors may result if a message is malformed or too large for the input format parser

## Configuration & CLI

**CLI Flags:**
- `--delimiter <DELIM>` — Specify message delimiter, one of the supported values below

**Environment Variables:**
- `HL_DELIMITER=<delim>` — Set message delimiter

**Configuration File** (`config.toml`):
Currently, delimiter configuration is not supported in config files; only CLI and environment variables are available.

**Supported Values:**
- `auto` — Auto-detection (default)
- `nul` — NUL byte delimiter
- `cr` — Carriage return delimiter
- `lf` — Line feed delimiter
- `crlf` — Carriage return + line feed delimiter
- `newline` — LF or CRLF delimiter

The values are case-sensitive: only the lowercase spelling is accepted.

## Testing Requirements

### Unit Tests
- Default newline detection: LF-delimited input split correctly
- Default newline detection: a CR not followed by LF is preserved as message content, so CR-delimited input is one message
- Default newline detection: CRLF-delimited input split correctly
- NUL delimiter: input split on NUL bytes
- CR delimiter: input split on CR characters
- LF delimiter: input split on LF characters
- CRLF delimiter: input split on CRLF sequences only; orphaned CR or LF characters preserved as message content
- No delimiter in input: entire input treated as single message
- Empty messages between delimiters: handled gracefully
- Very long message between delimiters: no truncation

### Integration Tests
- CLI: `hl --delimiter nul file.log` splits on NUL bytes
- CLI: `hl --delimiter '|||' file.log` is rejected with an error that lists the supported values
- Environment variable: `HL_DELIMITER=cr hl file.log` uses CR delimiter
- Environment variable: `HL_DELIMITER=NUL hl file.log` is rejected with an error that lists the supported values
- CLI override: `--delimiter` flag overrides environment variable
- Mixed delimiters in input: delimiter consistency

### Edge Cases
- Empty input
- Input with only delimiters (no messages)
- Delimiter at start or end of input
- CRLF delimiter with orphaned CR or LF: orphaned characters treated as content, not delimiters
- Delimiter contained within message data (test message integrity)
- Auto-detection, a read that ends right after a line break: a pretty-printed JSON object that goes on and fits in the buffer is one message; JSON-L, a closed pretty-printed object and plain text, also with indented lines, end at once

## Interactions with Other Features

This feature provides the message segmentation layer consumed by:

- **All Input Formats** (JSON, logfmt, others) — Receive delimited messages and parse them
- **Concatenation** — Messages are split by delimiter before concatenation
- **Compressed Input** — Delimiter-based splitting happens after decompression
- **All Downstream Features** — All features operate on messages delimited by this feature

For details on how each feature uses delimited messages, see their respective specifications.

## Performance Characteristics

**Delimiter Scanning:**
- Delimiter matching is performed once per input stream during segmentation
- Performance depends on delimiter complexity and input size
- Simple delimiters (single byte) are faster than the two-byte CRLF delimiter

**Typical Performance (on modern hardware):**
- Single-byte delimiter (LF, CR, NUL): ~GiB/s scanning speed

**Actual performance varies based on:**
- Input stream characteristics
- Message size distribution

## Future Enhancements (Out of Scope)

- Custom string delimiters, applied literally; a delimiter that can overlap itself, such as `aa` in `xaaay`, then needs a rule for which match splits the input
- Escape sequences for delimiters containing special characters
- Delimiters based on regular expressions
- Variable-length delimiters
- Hierarchical delimiters (different delimiters at different nesting levels)

## Notes

- Delimiter specification happens at the input layer, before any format parsing
- Default behavior (auto-detect newlines) works transparently for standard line-delimited logs
- Only the named delimiters are supported; no custom strings, pattern matching or regex support
- The delimiter must match the input; choosing the wrong named delimiter may result in malformed message boundaries
- All input formats share the same delimiter configuration
- Environment variable `HL_DELIMITER` provides a way to set delimiter globally across invocations
