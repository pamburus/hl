//! Replacement of files that other programs, such as editors, may save at any moment.
//!
//! A program that reads a file, computes its new content and writes it back loses what was saved in between. Reading the
//! file again right before the write narrows that window and does not close it. [`replace`] closes it, in the way that the
//! platform offers:
//!
//! * Linux, Android and the systems of Apple exchange two files in one step. What was taken out is compared afterwards, and
//!   goes back if it is not the content that the replacement was made from.
//! * On Windows, nobody else can open the file while it is compared and written.

use std::ffi::OsString;
use std::fs::File;
use std::io;
use std::path::{Path, PathBuf};

#[cfg(not(any(target_vendor = "apple", target_os = "android", target_os = "linux", windows)))]
mod other;
#[cfg(not(any(target_vendor = "apple", target_os = "android", target_os = "linux", windows)))]
use other as imp;
#[cfg(any(target_vendor = "apple", target_os = "android", target_os = "linux"))]
mod unix;
#[cfg(any(target_vendor = "apple", target_os = "android", target_os = "linux"))]
use unix as imp;
#[cfg(windows)]
mod windows;
#[cfg(windows)]
use windows as imp;

/// What [`replace`] has done.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Outcome {
    /// The file has the new content, and the replaced one is kept.
    Replaced,
    /// The file already had the new content, for example because another process made the same replacement.
    AlreadyNew,
    /// The file has other content than expected, which is left in place.
    Changed,
}

/// Reads a file that [`replace`] may be replacing at the same time with the same directory `kept`, for which this waits.
///
/// The directory does not have to exist.
///
/// # Errors
///
/// Fails if the file cannot be read.
pub fn read(path: &Path, kept: &Path) -> io::Result<Vec<u8>> {
    imp::read(path, kept)
}

/// Replaces the content of the file at `path`, unless it has other content than `expected`.
///
/// Nothing that another program saves is lost, whenever it does so:
///
/// * Before the replacement, the file keeps the saved content, and the outcome is [`Outcome::Changed`].
/// * After it, the saved content replaces the new one as usual.
/// * On Windows, a program that saves during the replacement gets an error, and this function gets one while another program
///   has the file open for writing.
/// * Elsewhere, a program that has opened the file before the replacement and writes to it after that writes to the replaced
///   file, which is kept.
/// * If this process is killed right after it has taken out such a save and before it has put it back, the save is kept as
///   well, and the file has the new content.
///
/// The replaced content goes to the directory `kept`, which has to exist, on the same file system as `path`. The files in it
/// are named after the one at `path`, with numbers, and are never overwritten or removed, so it is up to the caller to clear
/// it at times. Replacements with the same directory take turns. The permissions of the file at `path` stay the same.
///
/// The file at `path` always has one of the contents as a whole, except on Windows, which is why the files have to be text:
/// if this process is killed while it writes there, the new content can have empty lines at its end.
///
/// # Errors
///
/// Fails with [`io::ErrorKind::Unsupported`], without changing the file, on a platform or a file system that has no way to do
/// this, or if `kept` is on another file system. If it fails after the replacement, the error names the file that has the other content.
pub fn replace(path: &Path, expected: &[u8], new: &[u8], kept: &Path) -> io::Result<Outcome> {
    imp::replace(path, expected, new, kept)
}

/// Creates a file in a directory that is named after another one and did not exist before.
#[allow(dead_code, reason = "a platform that cannot replace files keeps none")]
fn create(dir: &Path, path: &Path) -> io::Result<(File, PathBuf)> {
    let base = dir.join(path.file_name().unwrap_or_default());
    let mut number = 0_u64;
    loop {
        let mut name = OsString::from(&base);
        name.push(format!(".{number}"));
        match File::create_new(&name) {
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => number += 1,
            file => return Ok((file?, name.into())),
        }
    }
}
