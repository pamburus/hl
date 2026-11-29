//! Setting up the console that hl writes to.

use thiserror::Error;

#[cfg(unix)]
mod unix;
#[cfg(unix)]
use unix as imp;
#[cfg(windows)]
mod windows;
#[cfg(windows)]
use windows as imp;

pub use imp::{enable_ansi_support, hold_console_utf8};

/// ConsoleError is an error which may occur in initialization of windows console.
#[derive(Error, Debug)]
pub enum ConsoleError {
    #[error("failed to get standard output handle: {0}")]
    FailedToGetStandardOutputHandle(std::io::Error),
    #[error("failed to set console mode: {0}")]
    FailedToSetConsoleMode(std::io::Error),
}

#[cfg(test)]
mod tests;
