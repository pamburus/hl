//! Opening a file given by path for reading.

use std::{
    fs::{self, File},
    io::{self, Read},
};

use fsio::open;
#[cfg(unix)]
use rstest::rstest;

/// A regular file is opened for reading.
#[test]
fn test_open_file() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("app.log");
    fs::write(&path, "record\n").unwrap();

    let mut data = String::new();
    open(&path).unwrap().read_to_string(&mut data).unwrap();
    assert_eq!(data, "record\n");
}

/// A directory is told apart by the kind of the error, also on Windows, where it cannot be opened as a file.
#[test]
fn test_open_dir_is_error() {
    let dir = tempfile::tempdir().unwrap();
    let err = open(dir.path()).err().unwrap();
    assert_eq!(err.kind(), io::ErrorKind::IsADirectory, "{err}");
}

/// A missing file fails as opening it does.
#[test]
fn test_open_missing_file_is_error() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("missing.log");
    let expected = File::open(&path).err().unwrap().kind();
    assert_eq!(open(&path).err().unwrap().kind(), expected);
}

/// A terminal opened for reading does not become the controlling terminal of a process that has none, so that its
/// hangups and job control signals do not reach the process.
///
/// The test runs itself again in a new session, which has no controlling terminal, and the case named in the
/// environment of that run opens the terminal and checks that the session still has none.
#[cfg(unix)]
#[rstest]
#[case::blocking("blocking", false)]
#[case::nonblocking("nonblocking", true)]
fn test_open_terminal_is_not_controlling(#[case] name: &str, #[case] nonblocking: bool) {
    use std::{os::unix::process::CommandExt, process::Command};

    const CHILD: &str = "FSIO_TEST_TERMINAL_CHILD";

    if let Some(case) = std::env::var_os(CHILD) {
        if case != name {
            return;
        }
        let (_master, path) = crate::pty::open();
        let _terminal = fsio::OpenOptions::new().nonblocking(nonblocking).open(&path).unwrap();
        let err = File::open("/dev/tty").expect_err("the terminal became the controlling terminal");
        assert_eq!(err.raw_os_error(), Some(libc::ENXIO), "{err}");
        return;
    }

    let mut command = Command::new(std::env::current_exe().unwrap());
    command
        .arg("open::test_open_terminal_is_not_controlling::")
        .env(CHILD, name);
    // SAFETY: `setsid` is async-signal-safe.
    unsafe {
        command.pre_exec(|| match libc::setsid() {
            -1 => Err(io::Error::last_os_error()),
            _ => Ok(()),
        });
    }
    let output = command.output().unwrap();
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(
        output.status.success(),
        "{stdout}{}",
        String::from_utf8_lossy(&output.stderr)
    );
    assert!(stdout.contains("2 passed"), "{stdout}");
}
