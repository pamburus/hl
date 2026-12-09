//! Exit status of the CLI.

use rstest::rstest;

use crate::support::hl::Hl;

#[rstest]
#[case::version(&["--version"], 0)]
#[case::usage_error(&["--no-such-option"], 2)]
fn test_exit_code_of_argument_parsing(#[case] args: &[&str], #[case] expected: i32) {
    let output = Hl::command().args(args).output().unwrap();
    assert_eq!(output.status.code(), Some(expected), "{:?}", output.stderr);
}
