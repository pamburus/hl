//! What `hl` can be asked to do on Unix.

use super::Hl;

impl Hl {
    /// Sends `signal` to `hl`.
    pub fn signal(&self, signal: libc::c_int) {
        // SAFETY: the process is a child that has not been waited for, so its id is not reused.
        unsafe { libc::kill(self.child.id() as libc::pid_t, signal) };
    }
}
