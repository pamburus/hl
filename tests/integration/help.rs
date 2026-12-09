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
