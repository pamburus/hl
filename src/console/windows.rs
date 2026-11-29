use winapi_util::console::Console;

use super::ConsoleError;

/// Turns on the processing of escape sequences in the console, so that it shows colors.
pub fn enable_ansi_support() -> Result<(), ConsoleError> {
    let mut console = Console::stdout().map_err(ConsoleError::FailedToGetStandardOutputHandle)?;
    console
        .set_virtual_terminal_processing(true)
        .map_err(ConsoleError::FailedToSetConsoleMode)?;

    Ok(())
}

/// Switches the input and output code pages of the console to UTF-8 until the returned value is dropped, which
/// restores the code pages the console had. Nothing is switched when the process has no console, or the code pages
/// cannot be set.
#[must_use = "the console is restored when the value is dropped"]
pub fn hold_console_utf8() -> impl Sized {
    utf8_supported::set_console_utf8().ok()
}
