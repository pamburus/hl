use std::io;

// ---

#[cfg(unix)]
mod unix;
#[cfg(unix)]
use unix as imp;
#[cfg(windows)]
mod windows;
#[cfg(windows)]
use windows as imp;

// ---

/// Returns the `result` of a read from a pipe, with its server disconnecting it taken as its end.
///
/// A read from a named pipe on Windows fails with `ERROR_BROKEN_PIPE` once its server has closed it, which is taken as
/// its end, but with `ERROR_PIPE_NOT_CONNECTED` once its server has disconnected it, as a server does to serve its
/// next client. Any other result is returned as it is.
pub fn end_of_pipe(result: io::Result<usize>) -> io::Result<usize> {
    imp::end_of_pipe(result)
}
