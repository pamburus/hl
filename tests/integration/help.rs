//! Help formatting and output.

use std::{
    env,
    io::{Read, Seek, pipe},
    process::Command,
};

use hl::help::Formatter;
use rstest::rstest;

#[cfg(unix)]
mod unix;

fn assert_help_exits_quietly_with_closed_stdout(mut command: Command) {
    let (reader, writer) = pipe().unwrap();
    drop(reader);

    let environment =
        env::vars_os().filter(|(name, _)| !name.to_string_lossy().to_ascii_uppercase().starts_with("HL_"));
    let output = command
        .env_clear()
        .envs(environment)
        .args(["--config", "-", "--paging", "never"])
        .stdout(writer)
        .output()
        .unwrap();

    let stderr = String::from_utf8_lossy(&output.stderr);
    assert_eq!(output.status.code(), Some(0), "{stderr}");
    assert!(stderr.is_empty(), "{stderr}");
}

#[test]
fn test_non_terminal_output_lists_items_without_groups() {
    // A file is never a terminal.
    let mut file = tempfile::tempfile().unwrap();

    Formatter::new(file.try_clone().unwrap())
        .format_grouped_list([("Group 1", ["Item 1", "Item 2"]), ("Group 2", ["Item 3", "Item 4"])])
        .unwrap();

    let mut output = String::new();
    file.rewind().unwrap();
    file.read_to_string(&mut output).unwrap();
    assert_eq!(output, "Item 1\nItem 2\nItem 3\nItem 4\n");
}

// FR-044 of `specs/010-pager/spec.md`.
#[rstest]
#[case::short("--help")]
#[case::long("--help=long")]
fn test_help_exits_quietly_when_stdout_is_closed(#[case] help: &str) {
    let mut command = Command::new(env!("CARGO_BIN_EXE_hl"));
    command.arg(help);
    assert_help_exits_quietly_with_closed_stdout(command);
}
