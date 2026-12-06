//! Integration tests that open inputs with the crate through its public API, against the file system, devices and
//! terminals of the OS.
//!
//! All of them are in one test binary, so the crate is linked once.

#![cfg(test)]

mod open;
mod paths;
#[cfg(unix)]
mod pty;
