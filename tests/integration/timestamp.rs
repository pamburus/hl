//! Timestamp rendering through the CLI.

use crate::support::hl::Hl;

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
    #[values(false, true)] from_config: bool,
) {
    let dir = tempfile::tempdir().unwrap();
    let input = dir.path().join("app.log");
    std::fs::write(
        &input,
        "{\"ts\":\"2024-02-29T00:15:06Z\",\"level\":\"info\",\"data\":{\"n\":1}}\n",
    )
    .unwrap();

    let config = dir.path().join("config.toml");
    let render = |format: &str, color: &str| {
        let mut command = Hl::command();
        command.args(["--time-zone", "UTC", "--expansion", "always", "--color", color]);
        if from_config {
            let quoted = json::to_string(format).unwrap();
            std::fs::write(&config, format!("time-format = {quoted}\n")).unwrap();
            command.arg("--config").arg(&config);
        } else {
            command.args(["--time-format", format]);
        }
        let output = command.arg(&input).output().unwrap();
        assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
        output.stdout
    };

    for color in ["never", "always"] {
        let expected = render(plain, color);
        assert_eq!(
            String::from_utf8(render(escaped, color)).unwrap(),
            String::from_utf8(expected).unwrap(),
        );
    }

    let output = render(escaped, "never");
    let output = std::str::from_utf8(&output).unwrap();
    let (first, continuation) = output.split_once('\n').unwrap();
    let prefix = first.split_once("[INF]").unwrap().0;
    let marker_column = unicode_width::UnicodeWidthStr::width(prefix);
    assert!(
        continuation.starts_with(&format!("{}[", " ".repeat(marker_column))),
        "{output:?}"
    );
}
