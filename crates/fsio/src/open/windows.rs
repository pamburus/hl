use std::{fs::OpenOptions, os::windows::fs::OpenOptionsExt};

use windows_sys::Win32::Storage::FileSystem::FILE_FLAG_BACKUP_SEMANTICS;

/// Returns the options to open a file for reading with, which never waits here, so `nonblocking` changes nothing.
///
/// A directory is opened too, to tell it apart, as it cannot be opened as a file otherwise. The flag that allows it
/// skips access checks only with the backup privilege enabled, which the process never enables.
pub fn options(_nonblocking: bool) -> OpenOptions {
    let mut options = OpenOptions::new();
    options.read(true).custom_flags(FILE_FLAG_BACKUP_SEMANTICS);
    options
}
