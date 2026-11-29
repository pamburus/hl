/// A terminal shows colors and keeps its encoding without any setup, so setting up the console always succeeds.
#[test]
#[cfg(unix)]
fn console_needs_no_setup_on_unix() {
    assert!(super::enable_ansi_support().is_ok());
    let _guard = super::hold_console_utf8();
}
