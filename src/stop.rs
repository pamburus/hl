//! Ending the process from any thread by returning its exit code from `main`.
//!
//! The work runs on a thread of its own, see [`run`], so that the main thread is free to return the exit code that
//! another thread asks for with [`Stop::exit`]. The process then ends as it does when `main` returns, so the
//! destructors of the main thread run, and so does everything the runtime does at exit, such as writing the coverage
//! data of an instrumented build.

// std imports
use std::{
    panic::resume_unwind,
    sync::mpsc::{Sender, channel},
    thread,
};

// workspace imports
use lifecycle::DropNotifier;

// ---

/// The stack size of the thread that runs the work, the usual size of the main thread on Linux and macOS.
const STACK_SIZE: usize = 8 << 20;

// ---

/// What ended the work started by [`run`].
#[derive(Debug, PartialEq, Eq)]
pub enum Outcome<T> {
    /// The work returned this value.
    Done(T),
    /// A thread asked to end the process with this exit code.
    Exit(u8),
}

/// Runs `f` on a thread of its own, giving it a [`Stop`], and waits until either it returns or a thread asks to end
/// the process.
///
/// A panic in `f` is resumed in the caller.
///
/// Panics if the thread cannot be started, as [`thread::spawn`] does.
pub fn run<T, F>(f: F) -> Outcome<T>
where
    T: Send + 'static,
    F: FnOnce(Stop) -> T + Send + 'static,
{
    let (tx, rx) = channel();
    let stop = Stop(tx.clone());
    let worker = thread::Builder::new()
        .name("run".into())
        .stack_size(STACK_SIZE)
        .spawn(move || {
            // Tells the waiting thread that the work has ended, also when it ends by a panic.
            let _done = DropNotifier::new((), move || {
                tx.send(Event::Done).ok();
            });
            f(stop)
        })
        .expect("failed to start the thread that runs the work");

    match rx.recv() {
        Ok(Event::Exit(code)) => Outcome::Exit(code),
        // The work has returned or panicked, so the join does not block. The channel cannot close before that, as the
        // notifier above holds a sender until it has sent `Done`, so a closed channel is joined the same way.
        Ok(Event::Done) | Err(_) => Outcome::Done(resume_thread_panic(worker.join())),
    }
}

/// Returns a joined thread's value or resumes its panic in the caller.
pub(crate) fn resume_thread_panic<T>(result: thread::Result<T>) -> T {
    match result {
        Ok(value) => value,
        Err(panic) => resume_unwind(panic),
    }
}

// ---

/// Asks the thread waiting in [`run`] to end the process.
#[derive(Clone, Debug)]
pub struct Stop(Sender<Event>);

impl Stop {
    /// Asks to end the process with exit `code`, then blocks the calling thread until it ends.
    ///
    /// Blocking keeps the calling thread from doing anything more, as if the process had ended right here.
    pub fn exit(&self, code: u8) -> ! {
        self.request(code);
        loop {
            thread::park();
        }
    }

    /// Asks to end the process with exit `code`, without waiting for it.
    fn request(&self, code: u8) {
        // An error means that `run` has already returned, and so the process is ending anyway.
        self.0.send(Event::Exit(code)).ok();
    }
}

// ---

#[derive(Debug)]
enum Event {
    Exit(u8),
    Done,
}

#[cfg(test)]
mod tests;
