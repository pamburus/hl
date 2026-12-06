use std::{
    fs::{File, Metadata},
    io,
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

/// Whether `file`, of metadata `meta`, is a regular file, rather than a pipe, a device or a console, which are read as
/// they come.
pub fn is_regular(file: &File, meta: &Metadata) -> bool {
    imp::is_regular(file, meta)
}

/// Whether `file` is a regular file, as [`is_regular`] tells.
pub fn is_regular_file(file: &File) -> io::Result<bool> {
    Ok(is_regular(file, &file.metadata()?))
}
