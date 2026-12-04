use super::*;

use std::{
    cell::Cell,
    panic::{AssertUnwindSafe, catch_unwind},
};

struct DropFailedWorker<'a>(&'a Cell<bool>);

impl Drop for DropFailedWorker<'_> {
    fn drop(&mut self) {
        let result = catch_unwind(|| resume_worker_panic(Err(Box::new("worker panic"))));
        self.0.set(result.is_ok());
    }
}

#[test]
fn test_signal_shutdown_propagates_worker_panic() {
    let panic = catch_unwind(|| resume_worker_panic(Err(Box::new("worker panic")))).unwrap_err();
    assert_eq!(panic.downcast_ref::<&str>(), Some(&"worker panic"));
}

#[test]
fn test_signal_shutdown_preserves_an_active_panic() {
    let dropped_without_panic = Cell::new(false);
    let panic = catch_unwind(AssertUnwindSafe(|| {
        let _worker = DropFailedWorker(&dropped_without_panic);
        panic!("active panic");
    }))
    .unwrap_err();

    assert!(dropped_without_panic.get());
    assert_eq!(panic.downcast_ref::<&str>(), Some(&"active panic"));
}
