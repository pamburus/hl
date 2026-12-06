//! FIFOs on Unix, also used by the integration tests of hl.

use std::{ffi::CString, io, os::unix::ffi::OsStrExt, path::Path};

/// Makes a FIFO at `path`.
pub fn make(path: &Path) {
    let c = CString::new(path.as_os_str().as_bytes()).unwrap();
    // SAFETY: `c` is a NUL-terminated string that outlives the call.
    assert_eq!(
        unsafe { libc::mkfifo(c.as_ptr(), 0o600) },
        0,
        "mkfifo failed: {}",
        io::Error::last_os_error()
    );
}
