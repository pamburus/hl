// std imports
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle, spawn};
use std::time::{Duration, Instant};

// third-party imports
use signal_hook::{
    consts::signal::{SIGINT, SIGTERM},
    iterator::{Handle, Signals},
};

// local imports
use crate::error::*;
use crate::stop::Stop;

pub use crate::signal_common::SignalExitStatus;
use crate::signal_common::{State, lock, shutdown};

// ---

/// Ends the process through a [`Stop`] on a termination signal, from when it is created until it is dropped.
pub struct SignalHandler {
    state: Arc<Mutex<State>>,
    signals: Handle,
    thread: Option<JoinHandle<()>>,
}

impl SignalHandler {
    /// Installs the handler, which ignores up to `max_count` interrupts that come within `timeout` of each other.
    pub fn new(max_count: usize, timeout: Duration, status: SignalExitStatus, stop: Stop) -> Result<Self> {
        let state = Arc::new(Mutex::new(State::new(max_count, timeout, status, stop)));
        let mut signals = Signals::new([SIGINT, SIGTERM])?;
        let handle = signals.handle();
        let thread = spawn({
            let state = state.clone();
            move || {
                for signal in &mut signals {
                    let end = match signal {
                        SIGINT => {
                            log::info!("received SIGINT");
                            lock(&state).interrupt(Instant::now())
                        }
                        // SIGTERM is a request to terminate, so it is never ignored.
                        SIGTERM => {
                            log::info!("received SIGTERM");
                            Some(lock(&state).terminate())
                        }
                        _ => unreachable!(),
                    };
                    if let Some((status, stop)) = end {
                        shutdown(signal, status, &stop);
                    }
                }
            }
        });

        Ok(Self {
            state,
            signals: handle,
            thread: Some(thread),
        })
    }

    /// Sets the number of interrupts to ignore and how the process reports its exit after a signal.
    pub fn configure(&self, max_count: usize, status: SignalExitStatus) {
        lock(&self.state).configure(max_count, status);
    }
}

impl Drop for SignalHandler {
    fn drop(&mut self) {
        self.signals.close();
        if let Some(thread) = self.thread.take() {
            resume_worker_panic(thread.join());
        }
    }
}

fn resume_worker_panic(result: thread::Result<()>) {
    // A second panic escaping Drop would abort the process.
    if let Err(panic) = result
        && !thread::panicking()
    {
        std::panic::resume_unwind(panic);
    }
}

#[cfg(test)]
#[path = "signal_unix/tests.rs"]
mod tests;
