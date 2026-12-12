//! Formatting of help lists for outputs of the OS.

use std::io::{Read, Seek};

use hl::help::Formatter;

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

#[rstest::rstest]
#[case::default(&["--help"], &["Usage: hl", "Configuration file path [env: HL_CONFIG=]"])]
#[case::short(&["--help=short"], &["Usage: hl", "Configuration file path [env: HL_CONFIG=]"])]
#[case::long(&["--help=long", "-c"], &["Usage:", "Configuration file path", "HL_CONFIG=", "\x1b["])]
#[case::bash(&["--shell-completions=bash"], &["_hl()", "complete"])]
#[case::man(&["--man-page"], &[".TH hl 1", ".SH SYNOPSIS"])]
fn test_cli_help_and_reference_output(#[case] args: &[&str], #[case] expected: &[&str]) {
    let output = crate::support::hl::Hl::command().args(args).output().unwrap();
    let stdout = String::from_utf8(output.stdout).unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    for text in expected {
        assert!(stdout.contains(text), "missing {text:?} in {stdout}");
    }
}
