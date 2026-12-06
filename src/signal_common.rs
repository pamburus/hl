// std imports
use std::{
    sync::{Mutex, MutexGuard},
    time::{Duration, Instant},
};

// local imports
use crate::stop::Stop;

// ---

/// How the process reports its exit after a handled termination signal.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SignalExitStatus {
    /// Exit with `128 + signal`, the code a shell reports for a process killed by that signal.
    Conventional,
    /// Exit with 0, for modes where a signal is the normal way to stop, such as `--follow`.
    Success,
}

// ---

/// Ends the process in response to `signal`, through `stop`.
///
/// This is the single exit point for all handled signals.
pub(crate) fn shutdown(signal: i32, status: SignalExitStatus, stop: &Stop) -> ! {
    let code = exit_code(signal, status);
    log::info!("shutdown complete on signal {signal}, exiting with code {code}");
    stop.exit(code)
}

fn exit_code(signal: i32, status: SignalExitStatus) -> u8 {
    match status {
        // Only the low 8 bits of an exit status reach the parent, so a larger sum wraps as it would there.
        SignalExitStatus::Conventional => 0x80u8.wrapping_add(signal as u8),
        SignalExitStatus::Success => 0,
    }
}

// ---

/// What a signal handler keeps between signals: how it counts interrupts and how it ends the process.
pub(crate) struct State {
    interrupts: InterruptCounter,
    status: SignalExitStatus,
    stop: Stop,
}

impl State {
    pub(crate) fn new(max_count: usize, timeout: Duration, status: SignalExitStatus, stop: Stop) -> Self {
        Self {
            interrupts: InterruptCounter::new(max_count, timeout, Instant::now()),
            status,
            stop,
        }
    }

    /// Sets the number of interrupts to ignore and how the process reports its exit.
    pub(crate) fn configure(&mut self, max_count: usize, status: SignalExitStatus) {
        self.interrupts.set_max_count(max_count);
        self.status = status;
        log::debug!("signal handler configured to ignore up to {max_count} interrupts, exit status {status:?}");
    }

    /// Registers an interrupt received at `now`.
    ///
    /// Returns how to end the process if the interrupt should end it.
    pub(crate) fn interrupt(&mut self, now: Instant) -> Option<(SignalExitStatus, Stop)> {
        self.interrupts.hit(now).then(|| self.terminate())
    }

    /// Returns how to end the process on a signal that is never ignored.
    pub(crate) fn terminate(&self) -> (SignalExitStatus, Stop) {
        (self.status, self.stop.clone())
    }
}

/// Locks `mutex`, also after a panic of a thread that held it, as the state stays consistent between its updates.
pub(crate) fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|e| e.into_inner())
}

// ---

/// Counts interrupts and decides when they should no longer be ignored.
pub(crate) struct InterruptCounter {
    max_count: usize,
    timeout: Duration,
    count: usize,
    ts: Instant,
}

impl InterruptCounter {
    pub(crate) fn new(max_count: usize, timeout: Duration, now: Instant) -> Self {
        Self {
            max_count,
            timeout,
            count: 0,
            ts: now,
        }
    }

    /// Sets the number of interrupts to ignore, counting those already ignored.
    pub(crate) fn set_max_count(&mut self, max_count: usize) {
        self.max_count = max_count;
    }

    /// Registers an interrupt received at `now`.
    ///
    /// Returns `true` if the process should exit.
    pub(crate) fn hit(&mut self, now: Instant) -> bool {
        if now.duration_since(self.ts) > self.timeout && self.count != 0 {
            log::info!("interrupt counter reset after {:?} timeout", self.timeout);
            self.count = 0;
        }
        self.ts = now;
        if self.count >= self.max_count {
            return true;
        }
        self.count += 1;
        log::info!("interrupt ignored ({}/{})", self.count, self.max_count);
        false
    }
}

#[cfg(test)]
mod tests;
