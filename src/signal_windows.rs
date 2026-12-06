// std imports
use std::io;
use std::sync::Mutex;
use std::time::{Duration, Instant};

// third-party imports
use windows_sys::{
    Win32::{
        Foundation::{FALSE, TRUE},
        System::Console::{CTRL_BREAK_EVENT, CTRL_C_EVENT, SetConsoleCtrlHandler},
    },
    core::BOOL,
};

// local imports
use crate::error::*;
use crate::stop::Stop;

pub use crate::signal_common::SignalExitStatus;
use crate::signal_common::{State, lock, shutdown};

// ---

/// Signal number reported for Ctrl-C, matching `SIGINT` on Unix.
const SIGINT: i32 = 2;

/// Signal number reported for Ctrl-Break, matching `SIGBREAK` of the C runtime.
const SIGBREAK: i32 = 21;

static STATE: Mutex<Option<State>> = Mutex::new(None);

/// Ends the process through a [`Stop`] on Ctrl-C or Ctrl-Break, from when it is created until it is dropped.
///
/// After it is dropped, Ctrl-C and Ctrl-Break are ignored for the rest of the process, which is then ending.
pub struct SignalHandler {}

impl SignalHandler {
    /// Installs the handler, which ignores up to `max_count` presses of Ctrl-C that come within `timeout` of each
    /// other.
    pub fn new(max_count: usize, timeout: Duration, status: SignalExitStatus, stop: Stop) -> Result<Self> {
        *lock(&STATE) = Some(State::new(max_count, timeout, status, stop));

        if unsafe { SetConsoleCtrlHandler(Some(handler), TRUE) } == FALSE {
            *lock(&STATE) = None;
            return Err(io::Error::last_os_error().into());
        }

        Ok(Self {})
    }

    /// Sets the number of presses of Ctrl-C to ignore and how the process reports its exit after a signal.
    pub fn configure(&self, max_count: usize, status: SignalExitStatus) {
        if let Some(state) = lock(&STATE).as_mut() {
            state.configure(max_count, status);
        }
    }
}

impl Drop for SignalHandler {
    fn drop(&mut self) {
        // The handler stays registered, so that an event that comes while the process ends after this is ignored,
        // instead of ending the process before it has restored the console.
        *lock(&STATE) = None;
    }
}

// ---

unsafe extern "system" fn handler(ctrl_type: u32) -> BOOL {
    log::debug!("console control handler received event {ctrl_type}");

    let signal = match ctrl_type {
        CTRL_C_EVENT => SIGINT,
        CTRL_BREAK_EVENT => SIGBREAK,
        // Let the next handler (ultimately the default one) process other events.
        _ => return FALSE,
    };

    let end = {
        let mut state = lock(&STATE);
        // Without a state, the process is already ending, and returns from `main` on its own.
        let Some(state) = state.as_mut() else {
            return TRUE;
        };
        if signal == SIGINT {
            log::info!("received Ctrl-C");
            state.interrupt(Instant::now())
        } else {
            // Ctrl-Break is a request to terminate, as SIGTERM is on Unix, so it is never ignored.
            log::info!("received Ctrl-Break");
            Some(state.terminate())
        }
    };

    // The lock is released before ending, so that dropping the handler does not wait for it.
    match end {
        Some((status, stop)) => shutdown(signal, status, &stop),
        None => TRUE,
    }
}
