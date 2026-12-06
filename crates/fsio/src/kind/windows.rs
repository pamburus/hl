use std::{
    fs::{File, Metadata},
    os::windows::io::AsRawHandle,
};

use windows_sys::Win32::Storage::FileSystem::{FILE_TYPE_DISK, GetFileType};

/// The metadata of a pipe or a console tells it is a file too, so the type of the handle tells it apart.
pub fn is_regular(file: &File, meta: &Metadata) -> bool {
    // SAFETY: `GetFileType` takes any handle, and the handle of `file` is open.
    meta.is_file() && unsafe { GetFileType(file.as_raw_handle()) } == FILE_TYPE_DISK
}
