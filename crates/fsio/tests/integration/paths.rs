//! Resolving the paths of inputs.

#[cfg(windows)]
use std::{fs, path::PathBuf};
#[cfg(unix)]
use std::{os::fd::AsRawFd, path::Path};

// ---

/// A pipe given by a link to it, such as `/dev/stdin` when the input is piped, resolves to that link, as on Linux the
/// link leads to a name that is no path, such as `pipe:[123]`.
#[cfg(unix)]
#[test]
fn test_pipe_given_by_link_is_resolved() {
    let (reader, _writer) = std::io::pipe().unwrap();
    let path = format!("/dev/fd/{}", reader.as_raw_fd());

    let canonical = fsio::canonicalize(Path::new(&path)).unwrap();
    assert!(canonical.is_absolute(), "{canonical:?}");
}

/// A file on a volume given by a path in the device namespace, such as `\\.\C:\logs\a.log`, resolves as any other
/// path to it does, so that a follower knows it is local (FR-010 in `specs/011-file-following/spec.md`).
#[cfg(windows)]
#[test]
fn test_file_given_in_device_namespace_is_resolved() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("a.log");
    fs::write(&path, "").unwrap();
    let canonical = fs::canonicalize(&path).unwrap();
    let local = canonical.to_str().unwrap().trim_start_matches(r"\\?\");
    let device = PathBuf::from(format!(r"\\.\{local}"));

    assert_eq!(fsio::canonicalize(&device).unwrap(), canonical);
}
