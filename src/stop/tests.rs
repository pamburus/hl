// std imports
use std::{panic::catch_unwind, sync::mpsc, thread};

// third-party imports
use rstest::rstest;

// local imports
use super::*;

// ---

#[test]
fn test_run_returns_value_of_work() {
    assert_eq!(run(|_| 42), Outcome::Done(42));
}

#[rstest]
#[case::work_thread(false)]
#[case::other_thread(true)]
fn test_exit_ends_run_while_work_is_blocked(#[case] other_thread: bool) {
    let (blocked_tx, blocked_rx) = mpsc::channel::<()>();
    let outcome = run(move |stop| {
        if other_thread {
            thread::spawn(move || stop.exit(3));
            // Blocks for as long as the test runs, since the sender is never dropped.
            blocked_rx.recv().ok();
        } else {
            stop.exit(3);
        }
    });
    assert_eq!(outcome, Outcome::<()>::Exit(3));
    drop(blocked_tx);
}

#[test]
fn test_run_resumes_panic_of_work() {
    let result = catch_unwind(|| run(|_| -> () { panic!("work failed") }));
    let panic = result.expect_err("the panic of the work was not resumed");
    assert_eq!(panic.downcast_ref::<&str>(), Some(&"work failed"));
}

/// After `run` has returned, a request to exit is ignored, so that `exit` then only blocks its thread.
#[test]
fn test_exit_request_after_run_returned_is_ignored() {
    let (stop_tx, stop_rx) = mpsc::channel();
    let outcome = run(move |stop| stop_tx.send(stop).unwrap());
    assert_eq!(outcome, Outcome::Done(()));

    stop_rx.recv().unwrap().request(1);
}
