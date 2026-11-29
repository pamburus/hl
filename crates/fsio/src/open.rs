use std::{
    fs::{self, File},
    io,
    path::Path,
};

use crate::path::is_pipe_path;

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

/// Opens the file at `path` for reading with the default [`OpenOptions`].
pub fn open(path: &Path) -> io::Result<File> {
    OpenOptions::new().open(path)
}

/// Options to open a file for reading with, see [`OpenOptions::open`].
#[derive(Clone, Debug, Default)]
pub struct OpenOptions {
    nonblocking: bool,
}

impl OpenOptions {
    /// Returns the default options, which wait for a writer of a FIFO.
    pub fn new() -> Self {
        Self::default()
    }

    /// Sets whether a FIFO is opened without waiting for a writer, which an open waits for otherwise. An open never
    /// waits on Windows, so it changes nothing there.
    pub fn nonblocking(&mut self, nonblocking: bool) -> &mut Self {
        self.nonblocking = nonblocking;
        self
    }

    /// Opens the file at `path` for reading, once: a named pipe server takes each open of its path as a client, and one
    /// with a single instance takes no other.
    ///
    /// A directory fails with an error of kind [`io::ErrorKind::IsADirectory`], also one that cannot be read.
    pub fn open(&self, path: &Path) -> io::Result<File> {
        let file = self.to_std().open(path).map_err(|err| {
            // A directory that cannot be read cannot be opened, so it is looked up after such an error, but a named
            // pipe is not, as that would open it again, and its server may deny the access too.
            if err.kind() == io::ErrorKind::PermissionDenied
                && !is_pipe_path(path)
                && fs::metadata(path).is_ok_and(|meta| meta.is_dir())
            {
                io::ErrorKind::IsADirectory.into()
            } else {
                err
            }
        })?;
        if file.metadata()?.is_dir() {
            return Err(io::ErrorKind::IsADirectory.into());
        }
        Ok(file)
    }

    /// Returns the standard options [`OpenOptions::open`] opens a file with, for a caller that tells a directory apart
    /// itself.
    pub fn to_std(&self) -> fs::OpenOptions {
        imp::options(self.nonblocking)
    }
}
