use std::fs::{File, OpenOptions};
use std::io::{self, Read, Seek, Write};
use std::os::windows::fs::OpenOptionsExt;
use std::path::Path;
use std::thread;
use std::time::{Duration, Instant};

use crate::{Outcome, create};

/// `ERROR_SHARING_VIOLATION`.
const IN_USE: i32 = 32;
/// Replacements take milliseconds, so a longer wait means that something else has the file open.
const TIMEOUT: Duration = Duration::from_secs(5);

pub fn read(path: &Path, _kept: &Path) -> io::Result<Vec<u8>> {
    let mut content = Vec::new();
    open(path, OpenOptions::new().read(true))?.read_to_end(&mut content)?;
    Ok(content)
}

pub fn replace(path: &Path, expected: &[u8], new: &[u8], kept: &Path) -> io::Result<Outcome> {
    // Without sharing, nobody else can read, write, rename or delete the file until it is closed.
    let mut file = open(path, OpenOptions::new().read(true).write(true).share_mode(0))?;
    let mut current = Vec::new();
    file.read_to_end(&mut current)?;
    if current == new {
        return Ok(Outcome::AlreadyNew);
    }
    if current != expected {
        return Ok(Outcome::Changed);
    }

    let (mut copy, copy_path) = create(kept, path)?;
    copy.write_all(&current)?;
    file.rewind()
        .and_then(|()| file.write_all(&padded(new, current.len())))
        .and_then(|()| file.set_len(new.len() as u64))
        .map_err(|error| after_copy(&error, &copy_path, path))?;
    Ok(Outcome::Replaced)
}

/// Returns the error for a failure that can have left the file with a part of the new content.
fn after_copy(error: &io::Error, copy: &Path, path: &Path) -> io::Error {
    let message = format!("{error}, {} has the content of {}", copy.display(), path.display());
    io::Error::new(error.kind(), message)
}

/// Returns the content with line feeds at its end up to the length of the content that it is written over.
///
/// Otherwise, the end of the old content would follow the new one if the process was killed before it cuts the file.
fn padded(content: &[u8], len: usize) -> Vec<u8> {
    let mut padded = content.to_vec();
    padded.resize(len.max(content.len()), b'\n');
    padded
}

/// Opens a file, and waits while another program has it open in a way that excludes this.
fn open(path: &Path, options: &OpenOptions) -> io::Result<File> {
    let start = Instant::now();
    loop {
        match options.open(path) {
            Err(error) if error.raw_os_error() == Some(IN_USE) && start.elapsed() < TIMEOUT => {
                thread::sleep(Duration::from_millis(1));
            }
            file => return file,
        }
    }
}

#[cfg(test)]
mod tests;
