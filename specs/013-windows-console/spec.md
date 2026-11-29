# Feature Specification: Windows Console Code Pages

**Feature Branch**: `013-windows-console`
**Created**: 2026-11-29
**Status**: Draft
**Input**: Issue #1799: "These paths end by returning an `ExitCode` from `main`: another thread asks the main thread to stop, and the main thread returns the code." The console code pages that hl sets while it runs are restored the same way on every one of these paths.

## Clarifications

### Session 2026-11-29

- Q: Which ways of ending hl restore the console code pages? → A: All of them: the end of the input, an error, an interrupt, the pager exiting, the output being closed, and the end of argument parsing, such as `--help`, `--version` or a usage error. Before issue #1799, ending through argument parsing, the pager or a closed output left the console in UTF-8.
- Q: Does an interrupt restore the code pages whenever it comes? → A: Yes. hl handles Ctrl-C and Ctrl-Break from when it starts until it ends, also while it parses its arguments, while a pager shows the help and while it waits for the pager. Before, Ctrl-C was handled only while hl processed its input, and Ctrl-Break not at all, so at other times the process was ended by the default handler and the console was left in UTF-8. Ctrl-Break is a request to terminate, as SIGTERM is on Unix, so `--interrupt-ignore-count` does not apply to it.
- Q: Is this covered by an existing spec? → A: No. It applies to every mode, so it is not part of [Multiple Log File Concatenation](../001-concatenation/spec.md) or [Pager Integration](../010-pager/spec.md), and gets a spec of its own, which covers only the code pages for now.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - The console is left as it was (Priority: P1)

A user runs hl in a Windows console, such as Command Prompt or PowerShell, whose code pages are not UTF-8, for example 437. hl shows its output in UTF-8 while it runs. After it ends, the console is back to the code pages it had, so other programs run in it afterwards show their output as before.

**Why this priority**: A console left in UTF-8 changes how every later program in it shows non-ASCII output, until the user resets it or opens a new console.

**Independent Test**: Run hl in a new console whose input and output code pages are 437, end it in each of the ways listed in FR-002, and read the code pages of the console after it has ended.

**Acceptance Scenarios**:

1. **Given** a console with code pages 437, **When** hl shows a file and reaches its end, **Then** the console has code pages 437 after hl ends.
2. **Given** a console with code pages 437, **When** hl is started with `--version`, `--help`, or an option it does not know, **Then** the console has code pages 437 after hl ends.
3. **Given** a console with code pages 437, **When** the output of hl is closed while it writes, **Then** the console has code pages 437 after hl ends.
4. **Given** a console with code pages 437, **When** hl is ended by Ctrl-C or Ctrl-Break, at any point while it runs, **Then** the console has code pages 437 after hl ends.

### Edge Cases

- The process has no console, as when its output is redirected and it was started detached: there are no code pages to set or restore.
- The code pages cannot be set: hl runs with the code pages it has, and restores nothing.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: On Windows, hl MUST set the input and output code pages of its console to UTF-8 while it runs, so that its output is shown as UTF-8.
- **FR-002**: On Windows, hl MUST restore the code pages the console had before it started, however it ends: at the end of its input, on an error, on an interrupt or Ctrl-Break whenever it comes, when the pager exits, when its output is closed, and when argument parsing ends it, as `--help`, `--version` and usage errors do.
- **FR-003**: The exit code MUST NOT depend on whether the code pages were set or restored. The exit codes themselves are defined by the specs of each feature.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: After hl ends in any of the ways listed in FR-002, the console has the code pages it had before hl started.

## Assumptions

- Only Windows has console code pages. On other platforms, the terminal's encoding is left to the terminal, and this spec asks nothing.
- A pager started by hl sets up its own output; this spec covers only the console of hl itself.
