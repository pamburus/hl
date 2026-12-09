//! Following appended log records with `hl --follow`.

use std::{
    ffi::OsStr,
    time::{Duration, Instant},
};

use tempfile::TempDir;

use crate::support::{hl::Hl, log::append_record};

#[test]
fn test_shows_records_appended_to_a_followed_file() {
    let dir = TempDir::new().unwrap();
    let file = dir.path().join("app.log");
    append_record(&file, "initial-record");

    let mut hl = Hl::spawn([OsStr::new("--follow"), file.as_os_str()]);
    let timeout = Duration::from_secs(10);
    assert!(hl.wait_line("initial-record", timeout), "initial record missing");

    for message in ["first-append", "second-append"] {
        append_record(&file, message);
        let deadline = Instant::now() + timeout;
        while !hl.wait_line(message, Duration::from_millis(200)) {
            assert!(Instant::now() < deadline, "{message} was not shown");
            // A write can land between the initial read and watcher registration. Wake the watcher without repeating
            // the record under test, so it still has to read that record from the file.
            append_record(&file, "wake-watcher");
        }
    }

    // Give the child a chance to exit and flush its coverage profile. Stable can keep watching after
    // stdout closes (#1774), so let the harness kill it on drop if it is still running.
    hl.stop(|| append_record(&file, "after-output-closed"));
}
