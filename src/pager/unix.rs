// std imports
use std::{os::unix::process::ExitStatusExt, process::ExitStatus};

// ---

/// Whether a signal ended the pager unexpectedly.
///
/// SIGPIPE does not count: the pager gets it when whatever reads its output closes early.
pub fn is_killed(status: ExitStatus) -> bool {
    status.signal().is_some_and(|signal| signal != libc::SIGPIPE)
}

// ---

#[cfg(test)]
mod tests;
