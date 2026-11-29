//! What `hl` restores on Windows before it exits.

use std::{
    fs,
    io::Write,
    os::windows::process::CommandExt,
    path::Path,
    process::{Command, Stdio},
};

use rstest::rstest;
use tempfile::TempDir;
use windows_sys::{
    Win32::{
        Foundation::{FALSE, TRUE},
        System::{
            Console::{
                CTRL_BREAK_EVENT, CTRL_C_EVENT, GenerateConsoleCtrlEvent, GetConsoleCP, GetConsoleOutputCP,
                SetConsoleCP, SetConsoleCtrlHandler, SetConsoleOutputCP,
            },
            Threading::CREATE_NEW_CONSOLE,
        },
    },
    core::BOOL,
};

use super::{TIMEOUT, entry, large_file};
use crate::support::hl::Hl;

/// Writes a pager next to `done` that reads the first line of its input, creates `done`, and exits with `code`, and
/// returns the command that runs it.
///
/// The pager is a script, so that the path of `done` is quoted in the script, which keeps it whole also when it has
/// spaces, rather than on the command line of `cmd`, which takes such quotes apart.
pub fn exiting_pager(done: &Path, code: i32) -> String {
    let script = done.with_file_name(format!("pager-{code}.cmd"));
    let commands = format!(
        "@echo off\r\nset /p line= >nul\r\ntype nul >\"{}\"\r\nexit {code}\r\n",
        done.display()
    );
    fs::write(&script, commands).unwrap();
    shellwords::escape(&script.to_string_lossy())
}

/// A code page other than UTF-8, which `hl` switches the console to while it runs.
const CODE_PAGE: u32 = 437;

/// The UTF-8 code page.
const UTF8: u32 = 65001;

/// The environment variable that tells [`child_restores_code_pages`] which case to run.
const CASE: &str = "CODE_PAGE_TEST_CASE";

/// Starts the line on which the child reports the code pages of its console.
const REPORT: &str = "code pages:";

/// Keeps the child running when it sends a console control event to `hl`, which shares its console.
unsafe extern "system" fn ignore_ctrl(_: u32) -> BOOL {
    TRUE
}

/// Sends `event` to every process of the console, which `hl` shares with the child, once `hl` has shown an entry,
/// so that it handles the event, and returns how `hl` exits, when it ignores `ignore_count` interrupts.
fn send_ctrl_event(event: u32, ignore_count: &str) -> std::process::ExitStatus {
    // A process started with Ctrl-C turned off, as by `start /b` or a CI runner, passes that on to `hl`, which then
    // never gets Ctrl-C, so it is turned back on first.
    // SAFETY: the call turns Ctrl-C on for this process only.
    assert_ne!(unsafe { SetConsoleCtrlHandler(None, FALSE) }, FALSE);
    // SAFETY: the handler only returns, and is registered for this process only.
    assert_ne!(unsafe { SetConsoleCtrlHandler(Some(ignore_ctrl), TRUE) }, FALSE);
    let (mut hl, mut stdin) = Hl::spawn_with_stdin(["--interrupt-ignore-count", ignore_count]);
    stdin.write_all(entry("shown").as_bytes()).unwrap();
    hl.wait_entry("shown", TIMEOUT).expect("hl did not show the entry");
    // SAFETY: the calls only read the code pages of the console of this process, which `hl` shares.
    let running = unsafe { (GetConsoleOutputCP(), GetConsoleCP()) };
    assert_eq!(
        running,
        (UTF8, UTF8),
        "the console was not switched to UTF-8 while hl runs"
    );
    // SAFETY: the event goes to the processes of this console, which are this process and `hl`.
    assert_ne!(unsafe { GenerateConsoleCtrlEvent(event, 0) }, FALSE);
    hl.wait_exit(|| {}).expect("hl did not exit after the event")
}

// ---

/// The console code pages set before `hl` started are restored once it exits, however it ends.
///
/// Checks FR-002 and the acceptance scenarios of `specs/013-windows-console/spec.md`.
///
/// Each case is checked in a console of its own, by running [`child_restores_code_pages`] in it with the case in
/// [`CASE`].
#[rstest]
#[case::end_of_input("end-of-input")]
#[case::error("error")]
#[case::pager_exit("pager-exit")]
#[case::failed_write("failed-write")]
#[case::version("version")]
#[case::help("help")]
#[case::usage_error("usage-error")]
#[case::ctrl_c("ctrl-c")]
#[case::ctrl_break("ctrl-break")]
fn test_restores_console_code_pages(#[case] case: &str) {
    let output = Command::new(std::env::current_exe().unwrap())
        .args([
            "exit::windows::child_restores_code_pages",
            "--exact",
            "--ignored",
            "--nocapture",
        ])
        .env(CASE, case)
        .creation_flags(CREATE_NEW_CONSOLE)
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .unwrap();
    let stdout = String::from_utf8_lossy(&output.stdout);
    // When tests run one at a time, the test harness of the child starts the line with the name of the test.
    let report = stdout
        .lines()
        .find_map(|line| line.split_once(REPORT).map(|(_, report)| report));
    let Some(report) = report else {
        panic!(
            "the child did not report the code pages, it exited with {}:\n{stdout}{}",
            output.status,
            String::from_utf8_lossy(&output.stderr)
        );
    };
    assert_eq!(
        report.trim(),
        format!("{CODE_PAGE} {CODE_PAGE}"),
        "the code pages were not restored"
    );
}

/// Sets the code pages of its console, runs `hl` as the case in [`CASE`] asks, and reports the code pages it then
/// finds.
///
/// It does nothing unless [`CASE`] is set, so that run with the other ignored tests, it leaves the console it runs
/// in as it is.
#[test]
#[ignore = "run by test_restores_console_code_pages, in a console of its own"]
fn child_restores_code_pages() {
    let Ok(case) = std::env::var(CASE) else {
        return;
    };

    // SAFETY: the calls only change the code pages of the console of this process.
    unsafe {
        assert_ne!(SetConsoleOutputCP(CODE_PAGE), 0, "the output code page was not set");
        assert_ne!(SetConsoleCP(CODE_PAGE), 0, "the input code page was not set");
    }

    // It shares the console of this process.
    let dir = TempDir::new().unwrap();
    let (status, expected) = match case.as_str() {
        "end-of-input" => (Hl::spawn([large_file(&dir)]).wait_output(TIMEOUT).1, 0),
        "error" => (Hl::spawn([dir.path().join("missing.log")]).wait_output(TIMEOUT).1, 1),
        "pager-exit" => {
            let pager = exiting_pager(&dir.path().join("done"), 0);
            let (mut hl, mut stdin) = Hl::spawn_with_stdin_and_env(["--paging", "always"], &[("HL_PAGER", &pager)]);
            stdin.write_all(entry("shown").as_bytes()).unwrap();
            drop(stdin);
            (hl.wait_exit(|| {}).expect("hl did not exit after the pager"), 0)
        }
        "failed-write" => {
            let (mut hl, stdout) = Hl::spawn_unread([large_file(&dir)]);
            drop(stdout);
            (
                hl.wait_exit(|| {}).expect("hl did not exit once its output was closed"),
                0,
            )
        }
        "version" => (Hl::spawn(["--version"]).wait_output(TIMEOUT).1, 0),
        "help" => (Hl::spawn(["--help"]).wait_output(TIMEOUT).1, 0),
        "usage-error" => (Hl::spawn(["--no-such-option"]).wait_output(TIMEOUT).1, 2),
        // 128 plus the number of SIGINT, and of SIGBREAK of the C runtime.
        "ctrl-c" => (send_ctrl_event(CTRL_C_EVENT, "0"), 130),
        // Ctrl-Break is never ignored.
        "ctrl-break" => (send_ctrl_event(CTRL_BREAK_EVENT, "3"), 149),
        _ => panic!("unknown case {case:?}"),
    };
    assert_eq!(status.code(), Some(expected), "unexpected exit status {status}");

    // SAFETY: the calls only read the code pages of the console of this process.
    let (output, input) = unsafe { (GetConsoleOutputCP(), GetConsoleCP()) };
    println!("{REPORT} {output} {input}");
}
