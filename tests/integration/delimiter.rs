//! Input message delimiter, set with `--delimiter` and `HL_DELIMITER`, see spec 006.

use std::{fs, path::PathBuf, time::Duration};

use rstest::rstest;
use tempfile::TempDir;

use crate::support::hl::Hl;

const TIMEOUT: Duration = Duration::from_secs(10);

const SUPPORTED_VALUES: &str = "[possible values: auto, cr, lf, crlf, newline, nul]";

/// Writes `content` to a file in `dir` and returns its path.
fn input(dir: &TempDir, content: &str) -> PathBuf {
    let path = dir.path().join("input.log");
    fs::write(&path, content).unwrap();
    path
}

/// Runs `hl` on a file holding `content`, with `args` and the environment variables `vars`,
/// and returns the lines it prints, its exit code and what it writes to its standard error.
fn run(content: &str, args: &[&str], vars: &[(&str, &str)]) -> (Vec<String>, Option<i32>, String) {
    // Created before the process, so it is removed after the process has stopped.
    let dir = TempDir::new().unwrap();
    let path = input(&dir, content);
    let mut hl = Hl::spawn_with_env(
        args.iter().copied().map(Into::into).chain([path.into_os_string()]),
        vars,
    );
    let (lines, status) = hl.wait_output(TIMEOUT);
    (lines, status.code(), hl.errors())
}

// Spec 006, US-3 to US-6 and Supported Values: each named delimiter splits the input.
#[rstest]
#[case::auto("auto", "a\nb")]
#[case::nul("nul", "a\0b")]
#[case::cr("cr", "a\rb")]
#[case::lf("lf", "a\nb")]
#[case::crlf("crlf", "a\r\nb")]
#[case::newline("newline", "a\r\nb")]
fn test_named_delimiter_splits_input(#[case] delimiter: &str, #[case] content: &str) {
    let (lines, code, _) = run(content, &["--delimiter", delimiter], &[]);
    assert_eq!(code, Some(0));
    assert_eq!(lines, ["a", "b"]);
}

// Spec 006, Error Handling and Supported Values: any other value, also a custom string or an uppercase name,
// is rejected with an error that lists the supported values, and exit code 2.
#[rstest]
#[case::custom_string("|||")]
#[case::uppercase_name("NUL")]
#[case::empty("")]
fn test_other_delimiter_is_rejected(#[case] delimiter: &str) {
    let (lines, code, errors) = run("a|||b", &["--delimiter", delimiter], &[]);
    assert_eq!(code, Some(2));
    assert!(lines.is_empty(), "{lines:?}");
    assert!(errors.contains(SUPPORTED_VALUES), "{errors}");
}

// Spec 006, US-8: the delimiter is taken from `HL_DELIMITER`.
#[test]
fn test_delimiter_from_environment() {
    let (lines, code, _) = run("a\0b", &[], &[("HL_DELIMITER", "nul")]);
    assert_eq!(code, Some(0));
    assert_eq!(lines, ["a", "b"]);
}

// Spec 006, US-8: `--delimiter` overrides `HL_DELIMITER`.
#[test]
fn test_delimiter_option_overrides_environment() {
    let (lines, code, _) = run("a\0b\nc", &["--delimiter", "lf"], &[("HL_DELIMITER", "nul")]);
    assert_eq!(code, Some(0));
    assert_eq!(lines, ["a\0b", "c"]);
}

// Spec 006, Error Handling: an unsupported value in `HL_DELIMITER` is rejected as well.
#[test]
fn test_other_delimiter_in_environment_is_rejected() {
    let (_, code, errors) = run("a", &[], &[("HL_DELIMITER", "NUL")]);
    assert_eq!(code, Some(2));
    assert!(errors.contains(SUPPORTED_VALUES), "{errors}");
}
