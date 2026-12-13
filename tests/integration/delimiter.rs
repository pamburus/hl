//! Input message delimiter, set with `--delimiter` and `HL_DELIMITER`, see spec 006.

use std::{fs, path::PathBuf, time::Duration};

use rstest::rstest;
use tempfile::TempDir;

use crate::support::{assets, hl::Hl};

const TIMEOUT: Duration = Duration::from_secs(10);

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
#[case::custom_string(&["--delimiter", "|||"], &[])]
#[case::uppercase_name(&["--delimiter", "NUL"], &[])]
#[case::empty(&["--delimiter", ""], &[])]
#[case::environment(&[], &[("HL_DELIMITER", "NUL")])]
fn test_other_delimiter_is_rejected(#[case] args: &[&str], #[case] vars: &[(&str, &str)]) {
    let (lines, code, stderr) = run("a|||b", args, vars);
    assert_eq!(code, Some(2), "{stderr}");
    assert!(lines.is_empty(), "{lines:?}");
    assert!(
        stderr
            .lines()
            .any(|line| line.starts_with("error: ") && line.contains(" for '--delimiter <DELIMITER>'")),
        "{stderr}"
    );
    let values = stderr
        .lines()
        .find_map(|line| {
            let line = line.trim();
            let diagnostic = line
                .strip_prefix('[')
                .and_then(|line| line.strip_suffix(']'))
                .unwrap_or(line);
            diagnostic.strip_prefix("possible values:")
        })
        .unwrap_or_else(|| panic!("missing possible-values diagnostic: {stderr}"));
    let mut values: Vec<_> = values.split(',').map(str::trim).collect();
    values.sort_unstable();
    assert_eq!(values, ["auto", "cr", "crlf", "lf", "newline", "nul"], "{stderr}");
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

// Spec 006: delimiter selection and input format also interact on mixed records.
#[rstest]
#[case::default(&[], Some("auto"))]
#[case::auto(&["--delimiter=auto"], Some("auto"))]
#[case::crlf(&["--delimiter=crlf"], Some("whole-input"))]
#[case::newline(&["--delimiter=newline"], Some("newline"))]
#[case::json(&["--input-format=json"], Some("json"))]
#[case::json_auto(&["--input-format=json", "--delimiter=auto"], Some("json"))]
#[case::json_crlf(&["--input-format=json", "--delimiter=crlf"], Some("json-first"))]
#[case::json_newline(&["--input-format=json", "--delimiter=newline"], Some("json-first"))]
#[case::json_allow_prefix(&["--input-format=json", "--allow-prefix"], Some("json-prefixed"))]
#[case::logfmt(&["--input-format=logfmt"], Some("logfmt"))]
#[case::logfmt_auto(&["--input-format=logfmt", "--delimiter=auto"], Some("logfmt"))]
#[case::logfmt_crlf(&["--input-format=logfmt", "--delimiter=crlf"], None)]
#[case::logfmt_newline(&["--input-format=logfmt", "--delimiter=newline"], Some("logfmt"))]
#[case::logfmt_allow_prefix(&["--input-format=logfmt", "--allow-prefix"], Some("logfmt"))]
#[case::allow_prefix(&["--allow-prefix"], Some("prefixed"))]
#[case::allow_prefix_auto(&["--allow-prefix", "--delimiter=auto"], Some("prefixed"))]
#[case::allow_prefix_crlf(&["--allow-prefix", "--delimiter=crlf"], Some("whole-input"))]
#[case::allow_prefix_newline(&["--allow-prefix", "--delimiter=newline"], Some("prefixed"))]
#[case::lf(&["--delimiter=lf"], Some("newline"))]
#[case::cr(&["--delimiter=cr"], Some("whole-input"))]
#[case::nul(&["--delimiter=nul"], Some("whole-input"))]
fn test_mixed_records(#[case] args: &[&str], #[case] expected: Option<&str>) {
    let expected = expected
        .map(|name| fs::read(assets::file(&format!("fixtures/delimiter/expected/{name}.log"))).unwrap())
        .unwrap_or_default();
    let output = Hl::command()
        .args(args)
        .arg(assets::file("fixtures/delimiter/combined.log"))
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    assert_eq!(
        String::from_utf8(output.stdout).unwrap(),
        String::from_utf8(expected).unwrap()
    );
}
