use std::{
    fs::File,
    io::{BufRead, BufReader, Write},
    os::fd::{AsRawFd, FromRawFd, OwnedFd},
    ptr,
};

/// A pseudo-terminal for commands that behave differently on a terminal.
pub struct Pty {
    master: File,
    slave: File,
}

impl Pty {
    pub fn open() -> Self {
        let (mut master, mut slave) = (-1, -1);
        // SAFETY: both descriptors are valid for writing, and null is allowed for the remaining arguments.
        let res = unsafe {
            libc::openpty(
                &mut master,
                &mut slave,
                ptr::null_mut(),
                ptr::null_mut(),
                ptr::null_mut(),
            )
        };
        assert_eq!(res, 0, "{}", std::io::Error::last_os_error());
        for fd in [master, slave] {
            // Commands started by other tests must not keep the terminal open.
            // SAFETY: `openpty` succeeded, so the descriptor is open.
            let res = unsafe { libc::fcntl(fd, libc::F_SETFD, libc::FD_CLOEXEC) };
            assert_eq!(res, 0, "{}", std::io::Error::last_os_error());
        }
        // SAFETY: `openpty` succeeded, so both descriptors are open, and nothing else owns them.
        unsafe {
            Self {
                master: OwnedFd::from_raw_fd(master).into(),
                slave: OwnedFd::from_raw_fd(slave).into(),
            }
        }
    }

    /// Returns another handle of the terminal, to be used as a standard stream of a command.
    pub fn terminal(&self) -> File {
        self.slave.try_clone().unwrap()
    }

    /// Returns whether the terminal echoes its input.
    pub fn echo(&self) -> bool {
        // SAFETY: all-zero bytes are a valid `termios`, which is plain data.
        let mut termios = unsafe { std::mem::zeroed() };
        // SAFETY: the descriptor is open, and `termios` is valid for writing.
        let res = unsafe { libc::tcgetattr(self.slave.as_raw_fd(), &mut termios) };
        assert_eq!(res, 0, "{}", std::io::Error::last_os_error());
        termios.c_lflag & libc::ECHO != 0
    }

    /// Returns what has been written to the terminal so far.
    pub fn output(mut self) -> String {
        // Closing the terminal can discard unread output on macOS, so read up to a marker instead.
        self.slave.write_all(b"\0").unwrap();
        let mut output = Vec::new();
        BufReader::new(self.master).read_until(0, &mut output).unwrap();
        assert_eq!(output.pop(), Some(0));
        String::from_utf8_lossy(&output).into_owned()
    }
}
