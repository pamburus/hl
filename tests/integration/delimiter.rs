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

// Spec 006, US-3 to US-6, Delimiter Types and Supported Values: each named delimiter splits the input.
//
// Lines that are not records are printed as they are, one by one, without trailing whitespace, so the output
// shows where the input is split only when a record is split: the `lf` and `newline` cases split a pretty-printed
// JSON object, which auto-detection reads as one record.
#[rstest]
#[case::auto("auto", "a\nb", &["a", "b"])]
#[case::nul("nul", "a\0b", &["a", "b"])]
#[case::cr("cr", "a\rb", &["a", "b"])]
#[case::lf("lf", "{\"x\":1,\n \"y\":2}", &["{\"x\":1,", " \"y\":2}"])]
#[case::crlf("crlf", "a\r\nb", &["a", "b"])]
#[case::newline("newline", "{\"x\":1,\r\n \"y\":2}\n", &["{\"x\":1,", " \"y\":2}"])]
fn test_named_delimiter_splits_input(#[case] delimiter: &str, #[case] content: &str, #[case] expected: &[&str]) {
    let (lines, code, _) = run(content, &["--delimiter", delimiter], &[]);
    assert_eq!(code, Some(0));
    assert_eq!(lines, expected);
}

// Spec 006, Auto-Detection: with `--allow-prefix`, the default delimiter is the newline delimiter, so no line
// continues the message before it.
#[test]
fn test_auto_delimiter_with_allow_prefix() {
    let (lines, code, _) = run("{\"x\":1,\n \"y\":2}", &["--allow-prefix"], &[]);
    assert_eq!(code, Some(0));
    assert_eq!(lines, ["{\"x\":1,", " \"y\":2}"]);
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
    let (lines, code, _) = run("a\rb", &[], &[("HL_DELIMITER", "cr")]);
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
