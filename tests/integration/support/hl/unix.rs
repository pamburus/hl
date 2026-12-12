//! What `hl` can be asked to do on Unix.

use std::{
    ffi::OsStr,
    fs::File,
    path::Path,
    process::{ChildStdin, Stdio},
};

use super::Hl;

impl Hl {
    /// Starts `hl` with piped stdin and writes its debug log to `log` so it can be read while `hl` runs.
    pub fn spawn_with_stdin_and_debug_log<I, S>(args: I, log: &Path) -> (Self, ChildStdin)
    where
        I: IntoIterator<Item = S>,
        S: AsRef<OsStr>,
    {
        let (mut hl, stdout) = Self::spawn_unread_with(args, |command| {
            command
                .stdin(Stdio::piped())
                .stderr(File::create(log).unwrap())
                .env("HL_DEBUG_LOG", "debug")
                .env("HL_DEBUG_LOG_STYLE", "never");
        });
        let stdin = hl.child.stdin.take().unwrap();
        (hl.read(stdout, b'\n'), stdin)
    }

    /// Sends `signal` to `hl`.
    pub fn signal(&self, signal: libc::c_int) {
        // SAFETY: the process is a child that has not been waited for, so its id is not reused.
        unsafe { libc::kill(self.child.id() as libc::pid_t, signal) };
    }
}
