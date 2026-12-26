use std::fs::{self, File};
use std::io::{self, Write};
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use rustix::fs::{CWD, FlockOperation, RenameFlags, flock, renameat_with};
use rustix::io::{Errno, retry_on_intr};

use crate::{Outcome, create};

/// The errors for a missing exchange or lock. The standard library does not know each of them as unsupported, and some file
/// systems, such as network ones, report an unknown flag as an invalid argument. Some platforms have one number for the last
/// two. Two file systems have no exchange between them, and a network one can lack a working lock service.
const UNSUPPORTED: [Errno; 6] = [
    Errno::INVAL,
    Errno::XDEV,
    Errno::NOLCK,
    Errno::NOSYS,
    Errno::NOTSUP,
    Errno::OPNOTSUPP,
];

/// The name of the lock file, which differs from those of the kept files in that it has no number.
const LOCK: &str = "lock";

pub fn read(path: &Path, kept: &Path) -> io::Result<Vec<u8>> {
    let lock = kept.join(LOCK);
    loop {
        // Without the lock file, or a way to lock it, nobody has replaced a file here.
        let guard = File::open(&lock).and_then(|file| acquire(file, FlockOperation::LockShared));
        let content = fs::read(path);
        // Otherwise, the first replacement can have started meanwhile.
        if guard.is_ok() || !lock.exists() || !is_missing(&guard) {
            return content;
        }
    }
}

fn is_missing<T>(result: &io::Result<T>) -> bool {
    matches!(result, Err(error) if error.kind() == io::ErrorKind::NotFound)
}

pub fn replace(path: &Path, expected: &[u8], new: &[u8], kept: &Path) -> io::Result<Outcome> {
    // Otherwise, two replacements with different contents could take what the other one has put there for a save. The lock
    // comes before any use of the path, because a system can fail to find a file that is being exchanged.
    let _lock = lock(kept)?;
    // An exchange would replace a symlink instead of the file that it names.
    let path = &fs::canonicalize(path)?;
    let current = fs::read(path)?;
    if current == new {
        return Ok(Outcome::AlreadyNew);
    }
    if current != expected {
        return Ok(Outcome::Changed);
    }

    let (mut file, held) = create(kept, path)?;
    let mut files = Files {
        path,
        held: &held,
        exchanged: false,
    };
    let result = file
        .write_all(new)
        .and_then(|()| fs::set_permissions(&held, fs::metadata(path)?.permissions()))
        .and_then(|()| identity(&held))
        .and_then(|id| {
            settle(
                &mut files,
                expected,
                Taken {
                    id,
                    content: new.to_vec(),
                },
            )
        });
    if !files.exchanged {
        // Nobody else knows this file, and the first error is the one to report.
        let _ = fs::remove_file(&held);
        return result;
    }
    result.map_err(|error| after_exchange(&error, &held, path))
}

/// Returns the error for a failure after an exchange, whose kind would say that nothing has changed if it was that of an
/// unsupported exchange.
fn after_exchange(error: &io::Error, held: &Path, path: &Path) -> io::Error {
    let message = format!("{error}, {} has content that was at {}", held.display(), path.display());
    io::Error::other(message)
}

/// Waits for others that replace or read a file with the same directory. The lock ends with the file, also when the process
/// is killed.
fn lock(kept: &Path) -> io::Result<File> {
    let path = kept.join(LOCK);
    let file = File::options()
        .write(true)
        .create(true)
        .truncate(false)
        .open(&path)
        .map_err(|error| io::Error::new(error.kind(), format!("{error}, while opening {}", path.display())))?;
    acquire(file, FlockOperation::LockExclusive)
}

fn acquire(file: File, operation: FlockOperation) -> io::Result<File> {
    retry_on_intr(|| flock(&file, operation)).map_err(convert)?;
    Ok(file)
}

fn convert(error: Errno) -> io::Error {
    if UNSUPPORTED.contains(&error) {
        io::ErrorKind::Unsupported.into()
    } else {
        error.into()
    }
}

/// A file that was taken out of a place, or put there.
#[derive(Clone, Debug, Eq, PartialEq)]
struct Taken {
    /// What tells it from another file with the same content.
    id: u64,
    content: Vec<u8>,
}

/// A place whose file is exchanged with the one that is held.
trait Exchange {
    /// Puts the held file in the place, and holds and returns the file that was there.
    fn exchange(&mut self) -> io::Result<Taken>;
}

/// Exchanges the held new file with the expected one, and restores what turns out to have been saved meanwhile.
fn settle(place: &mut impl Exchange, expected: &[u8], new: Taken) -> io::Result<Outcome> {
    let mut taken = place.exchange()?;
    if taken.content == expected {
        return Ok(Outcome::Replaced);
    }
    if taken.content == new.content {
        return Ok(Outcome::AlreadyNew);
    }
    // The place has `put` as far as known, and `taken` has to go back, unless something newer has been saved since, which
    // is then what has to go back.
    let mut put = new;
    loop {
        let back = place.exchange()?;
        if back == put {
            return Ok(Outcome::Changed);
        }
        put = std::mem::replace(&mut taken, back);
    }
}

/// The file to replace, and the file that holds the other content.
struct Files<'a> {
    path: &'a Path,
    held: &'a Path,
    exchanged: bool,
}

impl Exchange for Files<'_> {
    fn exchange(&mut self) -> io::Result<Taken> {
        renameat_with(CWD, self.held, CWD, self.path, RenameFlags::EXCHANGE).map_err(convert)?;
        self.exchanged = true;
        Ok(Taken {
            id: identity(self.held)?,
            content: fs::read(self.held)?,
        })
    }
}

/// Returns the number of the inode, which no other file has while all of them exist.
fn identity(path: &Path) -> io::Result<u64> {
    Ok(fs::metadata(path)?.ino())
}

#[cfg(test)]
mod tests;
