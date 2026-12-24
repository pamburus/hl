//! Timestamp rendering through the CLI.

use crate::support::hl::Hl;

#[derive(Clone, Copy)]
enum FormatSource {
    Argument,
    Config,
    Environment,
}

#[rstest::rstest]
#[case::reset("%s\x1b[0m", "%s")]
#[case::hyperlink("\x1b]8;;https://example.org/%Y\x1b\\界 %s\x1b]8;;\x1b\\", "界 %s")]
#[case::unicode_control_string("\x1b_Ü%Y\x1b\\%s", "%s")]
#[case::tab_in_csi("\x1b[31\tm%s", "\t%s")]
#[case::c1_csi("\u{9b}31m%s", "%s")]
#[case::c1_osc_and_st("\u{9d}8;;https://example.org/%Y\u{9c}%s", "%s")]
#[case::esc_osc_with_c1_st("\x1b]8;;https://example.org/%Y\u{9c}%s", "%s")]
fn test_timestamp_format_ignores_ansi_escapes(
    #[case] escaped: &str,
    #[case] plain: &str,
    #[values(FormatSource::Argument, FormatSource::Config, FormatSource::Environment)] source: FormatSource,
) {
    let dir = tempfile::tempdir().unwrap();
    let input = dir.path().join("app.log");
    std::fs::write(
        &input,
        "{\"ts\":\"2024-02-29T00:15:06Z\",\"level\":\"info\",\"data\":{\"n\":1}}\n",
    )
    .unwrap();

    let config = dir.path().join("config.toml");
    let render = |source, format: &str, color: &str| {
        let mut command = Hl::command();
        command.args(["--time-zone", "UTC", "--expansion", "always", "--color", color]);
        match source {
            FormatSource::Argument => command.args(["--time-format", format]),
            FormatSource::Config => {
                let quoted = json::to_string(format).unwrap();
                std::fs::write(&config, format!("time-format = {quoted}\n")).unwrap();
                command.arg("--config").arg(&config)
            }
            FormatSource::Environment => command.env("HL_TIME_FORMAT", format),
        };
        let output = command.arg(&input).output().unwrap();
        assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
        output.stdout
    };

    for color in ["never", "always"] {
        let expected = render(FormatSource::Argument, plain, color);
        assert_eq!(
            String::from_utf8(render(source, escaped, color)).unwrap(),
            String::from_utf8(expected).unwrap(),
        );
    }

    let output = render(source, escaped, "never");
    let output = std::str::from_utf8(&output).unwrap();
    let (first, continuation) = output.split_once('\n').unwrap();
    let prefix = first.split_once("[INF]").unwrap().0;
    let marker_column = unicode_width::UnicodeWidthStr::width(prefix);
    assert!(
        continuation.starts_with(&format!("{}[", " ".repeat(marker_column))),
        "{output:?}"
    );
}

#[test]
fn test_time_filters_use_the_sanitized_timestamp_format() {
    let dir = tempfile::tempdir().unwrap();
    let input = dir.path().join("app.log");
    let records = [
        ("2024-02-28", "before"),
        ("2024-02-29", "inside"),
        ("2024-03-01", "after"),
    ]
    .map(|(date, message)| {
        json::json!({"ts": format!("{date}T00:00:01Z"), "level": "info", "msg": message}).to_string()
    });
    std::fs::write(&input, records.join("\n")).unwrap();

    let output = Hl::command()
        .args([
            "--time-zone",
            "UTC",
            "--time-format",
            "\x1b[31m%Y|%m|%d %T\x1b[0m",
            "--since",
            "2024|02|29 00:00:00",
            "--until",
            "2024|02|29 23:59:59",
        ])
        .arg(&input)
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    let rendered = String::from_utf8(output.stdout).unwrap();
    assert_eq!(
        rendered.lines().collect::<Vec<_>>(),
        ["2024|02|29 00:00:01 [INF] inside"]
    );
}

// Structured Logs spec, US-3: an empty timestamp field is skipped in favor of the next one for sorting and filtering.
#[rstest::rstest]
#[case::sort(&[], &["2024-01-01 [INF] a", "2024-01-02 [INF] b", "2024-01-03 [INF] c"])]
#[case::sort_since(&["--since", "2024-01-02T12:00:00Z"], &["2024-01-03 [INF] c"])]
#[case::sort_until(&["--until", "2024-01-02T12:00:00Z"], &["2024-01-01 [INF] a", "2024-01-02 [INF] b"])]
fn test_sort_skips_empty_timestamp_fields(#[case] args: &[&str], #[case] expected: &[&str]) {
    let dir = tempfile::tempdir().unwrap();
    let input = dir.path().join("app.log");
    std::fs::write(
        &input,
        concat!(
            "ts=2024-01-01T00:00:00Z level=info msg=a\n",
            "ts= timestamp=2024-01-03T00:00:00Z level=info msg=c\n",
            "ts=2024-01-02T00:00:00Z level=info msg=b\n",
        ),
    )
    .unwrap();

    let output = Hl::command()
        .env("XDG_CACHE_HOME", dir.path().join("cache"))
        .args(["--sort", "--hide-empty-fields"])
        .args(["--time-zone", "UTC", "--time-format", "%Y-%m-%d"])
        .args(args)
        .arg(&input)
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    let rendered = String::from_utf8(output.stdout).unwrap();
    assert_eq!(rendered.lines().collect::<Vec<_>>(), expected);
}

#[rstest::rstest]
#[case::since_with_comma(&["--since", "2024-01-15 12:00:00,456"], &["2024-01-15 12:00:00,456 [ERR] two"])]
#[case::until_with_comma(&["--until", "2024-01-15 12:00:00,455"], &["2024-01-15 10:00:00,123 [INF] one"])]
#[case::since_without_fraction(&["--since", "2024-01-15 12:00:00"], &["2024-01-15 12:00:00,456 [ERR] two"])]
fn test_time_filters_accept_comma_before_fraction(#[case] args: &[&str], #[case] expected: &[&str]) {
    let dir = tempfile::tempdir().unwrap();
    let input = dir.path().join("app.log");
    std::fs::write(
        &input,
        concat!(
            "{\"ts\":\"2024-01-15T10:00:00.123Z\",\"level\":\"info\",\"msg\":\"one\"}\n",
            "{\"ts\":\"2024-01-15T12:00:00.456Z\",\"level\":\"error\",\"msg\":\"two\"}\n",
        ),
    )
    .unwrap();

    let output = Hl::command()
        .args(["--config", "-", "-P", "--time-zone", "UTC"])
        .args(["-t", "%Y-%m-%d %H:%M:%S,%3N"])
        .args(args)
        .arg(&input)
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    let rendered = String::from_utf8(output.stdout).unwrap();
    assert_eq!(rendered.lines().collect::<Vec<_>>(), expected);
}
