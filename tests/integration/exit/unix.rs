//! Exit codes of `hl` on Unix.

use std::{
    fs,
    io::{ErrorKind, Read, Write},
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
    process::Command,
    thread,
    time::{Duration, Instant},
};

use rstest::rstest;
use tempfile::TempDir;

use super::{TIMEOUT, entry, large_file, wait_for_file};
use crate::support::hl::Hl;

/// Returns a pager that reads the first line of its input, creates `done`, and exits with `code`.
pub fn exiting_pager(done: &Path, code: i32) -> String {
    format!(
        "sh -c 'head -n 1 >/dev/null; touch \"{}\"; exit {code}'",
        done.display()
    )
}

/// Writes a pager to `dir` that reads its input with the shell command `read`, then creates `ready` in `dir` and runs
/// until `done` is created there.
fn held_pager(dir: &Path, read: &str) -> String {
    let script = dir.join("pager.sh");
    fs::write(
        &script,
        format!(
            "{read}\ntouch '{dir}/ready'\nwhile [ ! -e '{dir}/done' ]; do sleep 0.01; done\n",
            dir = dir.display()
        ),
    )
    .unwrap();
    format!("sh '{}'", script.display())
}

/// Ends the pager of [`held_pager`] when released or dropped, so that it does not outlive a failed test.
struct Release(PathBuf);

impl Release {
    fn release(&self) {
        fs::write(&self.0, "").unwrap();
    }
}

impl Drop for Release {
    fn drop(&mut self) {
        fs::write(&self.0, "").ok();
    }
}

/// Sends the signal and checks the exit status and signal-handling diagnostics.
fn assert_signal_exit(mut hl: Hl, signal: libc::c_int, expected: i32) {
    hl.signal(signal);
    let status = hl.wait_exit(|| {}).expect("hl did not exit after the signal");
    assert_eq!(status.code(), Some(expected), "unexpected exit status {status}");
    let errors = hl.errors();
    let name = if signal == libc::SIGINT { "SIGINT" } else { "SIGTERM" };
    assert!(errors.contains(&format!("received {name}")), "{errors}");
    assert!(
        errors.contains(&format!("shutdown complete on signal {signal}")),
        "{errors}"
    );
}

/// Waits for a diagnostic from the running subprocess.
fn wait_for_log(log: &Path, message: &str) {
    let deadline = Instant::now() + TIMEOUT;
    loop {
        let text = fs::read_to_string(log).unwrap();
        if text.contains(message) {
            return;
        }
        assert!(Instant::now() < deadline, "missing {message:?} in {text}");
        thread::sleep(Duration::from_millis(10));
    }
}

// ---

/// A failed write to an explicit output destination is reported even when it is a broken pipe (FR-004b).
#[test]
fn test_exit_code_after_output_file_write_fails() {
    let dir = TempDir::new().unwrap();
    let output = dir.path().join("output");
    assert!(Command::new("mkfifo").arg(&output).status().unwrap().success());

    let mut reader = Some(
        fs::OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(&output)
            .unwrap(),
    );
    let mut hl = Hl::spawn([large_file(&dir).as_os_str(), "--output".as_ref(), output.as_os_str()]);
    let status = hl
        .wait_exit(|| {
            if let Some(pipe) = &mut reader {
                match pipe.read(&mut [0]) {
                    // An empty pipe returns EOF until the writer opens it.
                    Ok(0) => {}
                    // Receiving data or WouldBlock means the writer has opened the pipe.
                    Ok(_) => reader = None,
                    Err(err) if err.kind() == ErrorKind::WouldBlock => reader = None,
                    Err(err) => panic!("failed to read the output pipe: {err}"),
                }
            }
        })
        .expect("hl did not exit after the output write failed");
    assert_eq!(status.code(), Some(1), "unexpected exit status {status}");
    let errors = hl.errors();
    let error = std::io::Error::from_raw_os_error(libc::EPIPE);
    assert!(errors.contains(&error.to_string()), "{errors}");
}

#[rstest]
#[case::interrupted(&[], libc::SIGINT, 130)]
#[case::terminated(&[], libc::SIGTERM, 143)]
#[case::interrupted_while_following(&["--follow"], libc::SIGINT, 0)]
#[case::terminated_while_following(&["--follow"], libc::SIGTERM, 0)]
fn test_exit_code_after_signal(#[case] args: &[&str], #[case] signal: libc::c_int, #[case] expected: i32) {
    let args = args.iter().copied().chain(["--interrupt-ignore-count=0"]);
    let (mut hl, mut stdin) =
        Hl::spawn_with_stdin_and_env(args, &[("HL_DEBUG_LOG", "debug"), ("HL_DEBUG_LOG_STYLE", "never")]);
    stdin.write_all(entry("ready").as_bytes()).unwrap();
    // Once an entry is shown, the signals are handled as the options ask, such as in follow mode.
    hl.wait_entry("ready", TIMEOUT).expect("the record was not shown");

    assert_signal_exit(hl, signal, expected);
}

#[rstest]
#[case::interrupted(libc::SIGINT)]
#[case::terminated(libc::SIGTERM)]
fn test_exit_code_after_signal_while_following_file(#[case] signal: libc::c_int) {
    let dir = TempDir::new().unwrap();
    let input = dir.path().join("input.log");
    fs::write(&input, entry("ready")).unwrap();
    let mut hl = Hl::spawn_with_debug_log(["--follow".as_ref(), input.as_os_str()], "debug");
    hl.wait_entry("ready", TIMEOUT).expect("the record was not shown");
    assert_signal_exit(hl, signal, 0);
}

#[test]
fn test_termination_is_not_ignored_while_waiting_for_input() {
    let dir = TempDir::new().unwrap();
    let log = dir.path().join("debug.log");
    let (mut hl, _stdin) = Hl::spawn_with_stdin_and_debug_log(["--interrupt-ignore-count=3"], &log);
    wait_for_log(&log, "signal handler configured");

    hl.signal(libc::SIGTERM);
    let status = hl.wait_exit(|| {}).expect("hl did not exit after SIGTERM");
    assert_eq!(status.code(), Some(143), "unexpected exit status {status}");
}

#[test]
fn test_exit_code_after_ignored_interrupts_while_waiting_for_input() {
    let dir = TempDir::new().unwrap();
    let log = dir.path().join("debug.log");
    let (mut hl, _stdin) = Hl::spawn_with_stdin_and_debug_log(["--interrupt-ignore-count=2"], &log);
    wait_for_log(&log, "signal handler configured");

    hl.signal(libc::SIGINT);
    wait_for_log(&log, "interrupt ignored (1/2)");
    hl.signal(libc::SIGINT);
    wait_for_log(&log, "interrupt ignored (2/2)");
    hl.signal(libc::SIGINT);
    let status = hl.wait_exit(|| {}).expect("hl did not exit after repeated interrupts");
    assert_eq!(status.code(), Some(130), "unexpected exit status {status}");
    let errors = fs::read_to_string(log).unwrap();
    assert!(errors.contains("shutdown complete on signal 2"), "{errors}");
}

/// Closing the pager's stdin while it is still running makes a failed write exit with 141 (FR-036).
#[test]
fn test_exit_code_after_pager_closes_stdin() {
    let dir = TempDir::new().unwrap();
    let pager = held_pager(dir.path(), "read -r line; exec 0<&-");
    let input = large_file(&dir);
    let mut hl = Hl::spawn_with_env(
        ["--paging".as_ref(), "always".as_ref(), input.as_os_str()],
        &[("HL_PAGER", &pager)],
    );
    // Keep the pager alive until hl exits, so its process status cannot determine hl's exit status.
    let _release = Release(dir.path().join("done"));
    let status = hl
        .wait_exit(|| {})
        .expect("hl did not exit after the pager closed its input");
    assert_eq!(status.code(), Some(141), "unexpected exit status {status}");
}

/// An interrupt while a pager runs is ignored, so `hl` ends when the pager does: while it waits for the pager to exit
/// after it has written everything, while the pager shows the help, and while it follows its input.
///
/// FR-043 of `specs/010-pager/spec.md`.
#[rstest]
#[case::view(&[], "cat >/dev/null")]
#[case::help(&["--help"], "cat >/dev/null")]
#[case::follow(&["--follow"], "head -n 1 >/dev/null")]
fn test_interrupt_ignored_while_pager_runs(#[case] args: &[&str], #[case] read: &str) {
    let dir = TempDir::new().unwrap();
    let pager = held_pager(dir.path(), read);
    let follow = args.contains(&"--follow");
    let args = args
        .iter()
        .copied()
        .chain(["--paging", "always", "--interrupt-ignore-count", "3"]);
    let (mut hl, mut stdin) = Hl::spawn_with_stdin_and_env(args, &[("HL_PAGER", &pager), ("HL_FOLLOW_PAGER", &pager)]);
    // Dropped before `hl`, which waits for the output of the pager to close.
    let release = Release(dir.path().join("done"));
    stdin.write_all(entry("shown").as_bytes()).unwrap();
    // While following, the input stays open, so that `hl` keeps following until the pager exits.
    let _stdin = follow.then_some(stdin);
    // The pager has read what it waits for, so `hl` has written the entry.
    wait_for_file(&dir.path().join("ready"));

    hl.signal(libc::SIGINT);
    // The pager runs for a few more polls, which gives an interrupt that is not ignored the time to end `hl` first.
    let mut polls = 0;
    let status = hl
        .wait_exit(|| {
            polls += 1;
            if polls == 3 {
                release.release();
            }
        })
        .expect("hl did not exit after the pager");
    // While following, an interrupt that is not ignored ends `hl` with success too, so it is told apart by the time.
    assert!(polls >= 3, "hl exited before its pager, with status {status}");
    assert_eq!(status.code(), Some(0), "unexpected exit status {status}");
}
