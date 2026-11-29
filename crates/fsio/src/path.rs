use std::{
    io,
    path::{Path, PathBuf},
};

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

/// Whether `path` names a named pipe on Windows, such as `\\.\pipe\name`, `\\?\pipe\name` or `\\host\pipe\name`, which
/// is told by the path alone, as any query of the path opens the pipe, and a pipe server takes each open as a client.
///
/// There are no such paths on Unix, where a FIFO is a file at any path.
pub fn is_pipe_path(path: &Path) -> bool {
    imp::is_pipe_path(path)
}

/// Returns the canonical form of `path`, as [`std::fs::canonicalize`] does, but some inputs are only made absolute:
/// a named pipe on Windows, since it names no file on a volume to resolve, and canonicalizing it opens it (see
/// [`is_pipe_path`]), and a FIFO, socket or device on Linux, since it may be given by a link to a name that is no path,
/// such as `/dev/stdin`.
pub fn canonicalize(path: &Path) -> io::Result<PathBuf> {
    imp::canonicalize(path)
}
