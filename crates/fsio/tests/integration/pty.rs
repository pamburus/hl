//! Pseudo-terminals on Unix, also used by the integration tests of fsmon, which builds on this crate.

use std::{ffi::CStr, fs::File, os::fd::FromRawFd, path::PathBuf};

/// Opens a pseudo-terminal, returning its master, which keeps it open, and the path of its slave, which is left closed.
pub fn open() -> (File, PathBuf) {
    // SAFETY: the flags are valid.
    let fd = unsafe { libc::posix_openpt(libc::O_RDWR | libc::O_NOCTTY) };
    assert!(fd >= 0, "posix_openpt failed");
    // SAFETY: `fd` is an open descriptor that nothing else owns.
    let master = unsafe { File::from_raw_fd(fd) };
    // SAFETY: `fd` is the master of a pseudo-terminal.
    assert_eq!(unsafe { libc::grantpt(fd) }, 0, "grantpt failed");
    // SAFETY: as above.
    assert_eq!(unsafe { libc::unlockpt(fd) }, 0, "unlockpt failed");
    // SAFETY: as above. The name it returns is copied at once, and no other test calls it.
    let name = unsafe { libc::ptsname(fd) };
    assert!(!name.is_null(), "ptsname failed");
    // SAFETY: `name` is a NUL-terminated string.
    let path = PathBuf::from(unsafe { CStr::from_ptr(name) }.to_str().unwrap());
    (master, path)
}
