use super::ConsoleError;

/// Does nothing, as a terminal needs no setup to show colors.
pub fn enable_ansi_support() -> Result<(), ConsoleError> {
    Ok(())
}

/// Does nothing, as the terminal's encoding is left to the terminal.
#[must_use = "the console is restored when the value is dropped"]
pub fn hold_console_utf8() -> impl Sized {}
