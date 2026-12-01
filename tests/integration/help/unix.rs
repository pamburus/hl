use std::{
    io,
    os::fd::{FromRawFd, OwnedFd},
    process::Command,
    ptr,
};

use super::assert_help_exits_quietly_with_closed_stdout;

// FR-044 of `specs/010-pager/spec.md`.
#[test]
fn test_implicit_help_exits_quietly_when_stdout_is_closed() {
    let mut master = -1;
    let mut slave = -1;
    // SAFETY: Both output pointers are writable. Null pointers request the default terminal settings.
    let result = unsafe {
        libc::openpty(
            &mut master,
            &mut slave,
            ptr::null_mut(),
            ptr::null_mut(),
            ptr::null_mut(),
        )
    };
    assert_eq!(result, 0, "{}", io::Error::last_os_error());
    // SAFETY: On success, openpty returns two distinct, owned file descriptors.
    let (_master, slave) = unsafe { (OwnedFd::from_raw_fd(master), OwnedFd::from_raw_fd(slave)) };

    let mut command = Command::new(env!("CARGO_BIN_EXE_hl"));
    command.stdin(slave);
    assert_help_exits_quietly_with_closed_stdout(command);
}
