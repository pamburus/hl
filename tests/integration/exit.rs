//! Exit codes of `hl` for each way it can end other than by reaching the end of its input.

use std::{
    fs,
    io::Write,
    path::Path,
    thread,
    time::{Duration, Instant, SystemTime},
};

use rstest::rstest;
use tempfile::TempDir;

use crate::support::{
    hl::Hl,
    log::{append, record},
};

#[cfg(unix)]
mod unix;
#[cfg(unix)]
use unix as imp;
#[cfg(windows)]
mod windows;
#[cfg(windows)]
use windows as imp;

// ---

/// How long a test waits for what it expects to be shown.
const TIMEOUT: Duration = Duration::from_secs(10);

/// How long `hl` may take to exit after its pager has exited.
const PAGER_EXIT_LIMIT: Duration = Duration::from_secs(1);

/// Waits until `path` exists, and panics if it does not within [`TIMEOUT`].
fn wait_for_file(path: &Path) {
    let start = Instant::now();
    while !path.exists() {
        assert!(start.elapsed() < TIMEOUT, "{} was not created", path.display());
        thread::sleep(Duration::from_millis(10));
    }
}

/// Returns a record to feed `hl` with.
fn entry(msg: &str) -> String {
    record("2026-07-06T10:00:00Z", msg)
}

/// Writes a file of entries to `dir`, more than a pipe holds, so a write fails once the output is closed, whenever it is closed.
fn large_file(dir: &TempDir) -> std::path::PathBuf {
    let file = dir.path().join("a.log");
    append(
        &file,
        (0..10_000).map(|i| entry(&format!("entry {i}"))).collect::<String>(),
    );
    file
}

// ---

#[test]
fn test_exits_with_success_once_output_is_closed() {
    let dir = TempDir::new().unwrap();
    let (mut hl, stdout) = Hl::spawn_unread([large_file(&dir)]);
    drop(stdout);
    let status = hl.wait_exit(|| {}).expect("hl did not exit once its output was closed");
    assert_eq!(status.code(), Some(0), "unexpected exit status {status}");
}

#[rstest]
#[case::version(&["--version"], 0)]
#[case::usage_error(&["--no-such-option"], 2)]
fn test_exit_code_of_argument_parsing(#[case] args: &[&str], #[case] expected: i32) {
    let (_, status) = Hl::spawn(args).wait_output(TIMEOUT);
    assert_eq!(status.code(), Some(expected), "unexpected exit status {status}");
}

/// The pager exits after the first entry, so `hl` exits even while it follows its input, which stays open.
///
/// FR-038, SC-002 of `specs/010-pager/spec.md`: `hl` exits within 1 second of the pager. The follow case checks
/// acceptance scenario 2 of User Story 3 there.
// The spec asks for 141 when the pager fails, see https://github.com/pamburus/hl/issues/1857.
#[rstest]
#[case::pager_succeeds(0, 0)]
#[case::pager_fails(3, 1)]
fn test_exit_code_after_pager_exits(
    #[case] pager_code: i32,
    #[case] expected: i32,
    #[values(false, true)] follow: bool,
) {
    let dir = TempDir::new().unwrap();
    let done = dir.path().join("done");
    let pager = imp::exiting_pager(&done, pager_code);
    let args = ["--paging", "always"].into_iter().chain(follow.then_some("--follow"));
    let (mut hl, mut stdin) = Hl::spawn_with_stdin_and_env(args, &[("HL_PAGER", &pager), ("HL_FOLLOW_PAGER", &pager)]);
    stdin.write_all(entry("shown").as_bytes()).unwrap();
    if !follow {
        drop(stdin);
    }
    // The pager creates the file right before it exits, so the time is counted from when the file was created, which
    // also counts any delay of this thread in noticing it.
    wait_for_file(&done);
    let exited = fs::metadata(&done).unwrap().modified().unwrap();
    let status = hl.wait_exit(|| {}).expect("hl did not exit after the pager");
    let elapsed = SystemTime::now().duration_since(exited).unwrap_or_default();
    assert_eq!(status.code(), Some(expected), "unexpected exit status {status}");
    assert!(elapsed < PAGER_EXIT_LIMIT, "hl exited {elapsed:?} after the pager");
}
