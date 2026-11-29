use std::{fs::OpenOptions, os::unix::fs::OpenOptionsExt};

/// Returns the options to open a file for reading with, which do not wait for a writer of a FIFO if `nonblocking`.
///
/// The reads of a regular file are not changed by it, as they never wait for data. A terminal opened with them does
/// not become the controlling terminal of the process.
pub fn options(nonblocking: bool) -> OpenOptions {
    let mut flags = libc::O_NOCTTY;
    if nonblocking {
        flags |= libc::O_NONBLOCK;
    }
    let mut options = OpenOptions::new();
    options.read(true).custom_flags(flags);
    options
}
