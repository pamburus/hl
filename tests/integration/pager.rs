//! Lookup of pager executables on the file system of the OS.

use std::env;

use hl::pager::{Error, ExeChecker, PagerWatcher, SystemExeChecker, is_available};

use crate::support::{hl::Hl, log::append_record, repo::repo_file};

const PAGER_START: &str = "<pager input>";
const PAGER_END: &str = "</pager input>";
const FAIL_ON_CLOSED_STDOUT: &str = "TEST_PAGER_FAIL_ON_CLOSED_STDOUT";
const PAGER_ARGS: &[&str] = &["--exact", "pager::child_runs_test_pager", "--ignored", "--nocapture"];

/// An executable pager on every supported platform, using the integration test binary itself.
fn copy_pager() -> String {
    let exe = env::current_exe().unwrap();
    let args = [exe.to_str().unwrap()].into_iter().chain(PAGER_ARGS.iter().copied());
    shellwords::join(&args.collect::<Vec<_>>())
}

/// Extracts the pager's input from the child test harness's output.
fn paged_input(stdout: &str) -> &str {
    let (_, body) = stdout
        .split_once(PAGER_START)
        .unwrap_or_else(|| panic!("pager did not start: {stdout}"));
    let (body, _) = body
        .split_once(PAGER_END)
        .unwrap_or_else(|| panic!("pager did not finish: {stdout}"));
    body
}

/// A program that is on `PATH` on every supported platform.
const ALWAYS_ON_PATH: &str = if cfg!(windows) { "cmd" } else { "sh" };

/// A command that exits at once with the given code, on every supported platform.
fn exit_command(code: i32) -> Vec<String> {
    let flag = if cfg!(windows) { "/C" } else { "-c" };
    vec![ALWAYS_ON_PATH.into(), flag.into(), format!("exit {code}")]
}

/// Runs a pager the way hl does, detached and watched, and returns what the watcher reports.
fn watch_pager(command: Vec<String>) -> Result<(), Error> {
    let mut pager = pagepipe::Pager::custom(command).start().unwrap().unwrap();
    let process = pager.detach_process().unwrap();
    drop(pager);
    let mut outcome = None;
    drop(PagerWatcher::new(process, |result| outcome = Some(result)));
    outcome.expect("the watcher must report the pager's exit when dropped")
}

#[test]
fn test_program_on_path_is_available() {
    assert!(SystemExeChecker.is_available(ALWAYS_ON_PATH));
    assert!(is_available(ALWAYS_ON_PATH));
}

#[test]
fn test_program_at_absolute_path_is_available() {
    let exe = env::current_exe().unwrap();
    assert!(SystemExeChecker.is_available(exe.to_str().unwrap()));
}

#[test]
fn test_missing_program_is_not_available() {
    let missing = "_nonexistent_binary_xyz_abc_123";
    assert!(!SystemExeChecker.is_available(missing));
    assert!(!is_available(missing));
}

#[cfg(unix)]
#[test]
fn test_file_without_execute_permission_is_not_available() {
    use std::{fs, os::unix::fs::PermissionsExt};

    let file = tempfile::NamedTempFile::new().unwrap();
    fs::set_permissions(file.path(), fs::Permissions::from_mode(0o644)).unwrap();
    assert!(!SystemExeChecker.is_available(file.path().to_str().unwrap()));
}

/// Runs as a subprocess and copies the pager input byte for byte, or exits early when the profile requests it.
#[test]
#[ignore = "run by the pager integration tests"]
fn child_runs_test_pager() {
    use std::io::{self, BufRead, ErrorKind, Write};

    if env::var_os(FAIL_ON_CLOSED_STDOUT).is_some() {
        let mut line = String::new();
        io::stdin().lock().read_line(&mut line).unwrap();
        let mut stdout = io::stdout().lock();
        stdout.write_all(line.as_bytes()).unwrap();
        stdout.flush().unwrap();
        // Outlast the pipe buffer so a write fails after the parent reads the first line and closes its pipe.
        let block = [b'x'; 8192];
        for _ in 0..1024 {
            match stdout.write_all(&block) {
                Err(err) if err.kind() == ErrorKind::BrokenPipe => std::process::exit(3),
                result => result.unwrap(),
            }
        }
        return;
    }

    let mut stdout = io::stdout().lock();
    stdout.write_all(PAGER_START.as_bytes()).unwrap();
    io::copy(&mut io::stdin().lock(), &mut stdout).unwrap();
    stdout.write_all(PAGER_END.as_bytes()).unwrap();
}

// FR-039 of spec 010: the watcher waits for the pager, so no zombie process is left.
#[rstest::rstest]
#[case::success(0, None)]
#[case::failure(3, Some(3))]
fn test_watcher_reaps_pager(#[case] code: i32, #[case] failure_code: Option<i32>) {
    let reported = match watch_pager(exit_command(code)) {
        Ok(()) => None,
        Err(Error::PagerFailed { exit_code, .. }) => Some(exit_code),
        Err(err) => panic!("the watcher failed to wait for the pager: {err}"),
    };
    assert_eq!(reported, failure_code);
}

// FR-025 and SC-010 of spec 010: the pager can be selected through either environment variable.
#[rstest::rstest]
#[case::hl_pager("HL_PAGER", None)]
#[case::pager("PAGER", None)]
#[case::nul("HL_PAGER", Some("nul"))]
fn test_cli_sends_records_to_environment_pager(#[case] var: &str, #[case] delimiter: Option<&str>) {
    let input = repo_file("sample/prometheus.log");
    let direct = Hl::command().arg(&input).output().unwrap();
    assert!(direct.status.success());

    let mut command = Hl::command();
    command
        .args(["--paging=always"])
        .arg(input)
        .env(var, copy_pager())
        .env_remove(FAIL_ON_CLOSED_STDOUT);
    if let Some(delimiter) = delimiter {
        command.env("HL_PAGER_DELIMITER", delimiter);
    }
    let output = command.output().unwrap();
    let stdout = String::from_utf8(output.stdout).unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    let body = paged_input(&stdout);
    let expected = String::from_utf8(direct.stdout).unwrap();
    let expected = if delimiter.is_some() {
        expected.replace('\n', "\0")
    } else {
        expected
    };
    assert_eq!(body, expected);
}

#[test]
fn test_cli_pages_colored_help() {
    let output = Hl::command()
        .args(["--help", "--color=always", "--paging=always"])
        .env("HL_PAGER", copy_pager())
        .env_remove(FAIL_ON_CLOSED_STDOUT)
        .output()
        .unwrap();
    let stdout = String::from_utf8(output.stdout).unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    let body = paged_input(&stdout);
    assert!(body.contains("\x1b[") && body.contains("Usage:"), "{body}");
}

#[test]
fn test_cli_reports_missing_environment_pager() {
    let dir = tempfile::tempdir().unwrap();
    let missing = dir.path().join("missing-pager");
    let output = Hl::command()
        .args(["--paging=always"])
        .arg(repo_file("sample/prometheus.log"))
        .env("HL_PAGER", shellwords::escape(missing.to_str().unwrap()))
        .output()
        .unwrap();
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert_eq!(output.status.code(), Some(1), "{stderr}");
    assert!(
        stderr.contains("HL_PAGER") && stderr.contains("missing-pager") && stderr.contains("not found in PATH"),
        "{stderr}"
    );
    assert!(output.stdout.is_empty(), "{:?}", output.stdout);
}

/// Closing the downstream reader ends the pager while `hl` is still following its input.
#[test]
fn test_cli_exits_when_downstream_reader_closes() {
    use std::{
        fs,
        io::{BufRead, BufReader},
        sync::mpsc,
        thread,
        time::Duration,
    };

    let dir = tempfile::tempdir().unwrap();
    let config = dir.path().join("config.json");
    let input = dir.path().join("app.log");
    append_record(&input, "first record");
    let mut settings: json::Value =
        json::from_str(include_str!("../../src/testing/assets/pagers/close-downstream.json")).unwrap();
    settings["pager"]["profiles"][0]["command"] = json::to_value(env::current_exe().unwrap()).unwrap();
    fs::write(&config, settings.to_string()).unwrap();
    let (mut hl, stdout) = Hl::spawn_unread([
        "--config".as_ref(),
        config.as_os_str(),
        "--follow".as_ref(),
        "--tail=1".as_ref(),
        "--paging=always".as_ref(),
        input.as_os_str(),
    ]);
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        let record = BufReader::new(stdout)
            .lines()
            .map_while(Result::ok)
            .find(|line| line.contains("first record"));
        // The temporary reader has closed the pipe before the parent checks the exit status.
        let _ = tx.send(record);
    });
    assert!(
        rx.recv_timeout(Duration::from_secs(10)).ok().flatten().is_some(),
        "the pager did not show the first record"
    );
    let status = hl.stop(|| {}).expect("hl did not exit after the pager failed");
    let stderr = hl.errors();
    assert_eq!(status.code(), Some(1), "{stderr}");
    assert!(stderr.contains("exited with code 3"), "{stderr}");
}

// Scenario 3 of User Story 3 and FR-040 of spec 010: it is reported as killed however far the output has got.
#[cfg(unix)]
#[rstest::rstest]
#[case::after_reading_everything("cat >/dev/null; kill -9 $$", 1, &[1])]
// The code depends on what is noticed first: the end of the pager or the failed write.
#[case::while_hl_is_writing("head -c 1 >/dev/null; kill -9 $$", 100_000, &[1, 141])]
fn test_cli_reports_killed_pager(#[case] script: &str, #[case] records: usize, #[case] exit_codes: &[i32]) {
    let dir = tempfile::tempdir().unwrap();
    let input = dir.path().join("app.log");
    std::fs::write(&input, "{\"msg\":\"some record\"}\n".repeat(records)).unwrap();
    let output = Hl::command()
        .arg("--paging=always")
        .arg(input)
        .env("HL_PAGER", shellwords::join(&["sh", "-c", script]))
        .output()
        .unwrap();
    let exit_code = output.status.code().unwrap();
    assert!(exit_codes.contains(&exit_code), "{exit_code}");
    assert_eq!(String::from_utf8_lossy(&output.stderr), "hl: pager killed\n");
    // The formatting is reset only on a terminal.
    assert!(output.stdout.is_empty(), "{:?}", output.stdout);
}

// FR-038b of spec 010: a pager that ends because its own output was closed is not reported.
#[cfg(unix)]
#[test]
fn test_cli_does_not_report_pager_ended_by_sigpipe() {
    let dir = tempfile::tempdir().unwrap();
    let input = dir.path().join("app.log");
    std::fs::write(&input, "{\"msg\":\"some record\"}\n".repeat(100_000)).unwrap();
    let output = Hl::command()
        .arg("--paging=always")
        .arg(input)
        .env(
            "HL_PAGER",
            shellwords::join(&["sh", "-c", "head -c 1 >/dev/null; kill -PIPE $$"]),
        )
        .output()
        .unwrap();
    assert_eq!(String::from_utf8_lossy(&output.stderr), "");
}

// FR-040a and FR-040b of spec 010.
#[cfg(unix)]
#[test]
fn test_cli_restores_terminal_after_killed_pager() {
    use crate::support::pty::Pty;

    let pty = Pty::open();
    assert!(pty.echo());
    // If the pager cannot turn the echo off, it ends without being killed, so the test fails.
    let script = "stty -echo <&1 || exit 1; cat >/dev/null; printf '\\033[31mred'; kill -9 $$";
    let output = Hl::command()
        .arg("--paging=always")
        .arg(repo_file("sample/prometheus.log"))
        .env("HL_PAGER", shellwords::join(&["sh", "-c", script]))
        .stdin(pty.terminal())
        .stdout(pty.terminal())
        .output()
        .unwrap();
    assert_eq!(String::from_utf8_lossy(&output.stderr), "hl: pager killed\n");
    assert!(pty.echo());
    assert_eq!(pty.output(), "\x1b[31mred\x1b[0m");
}
