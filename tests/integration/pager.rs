//! Lookup of pager executables on the file system of the OS.

use std::env;

use hl::pager::{ExeChecker, SystemExeChecker};

/// A program that is on `PATH` on every supported platform.
const ALWAYS_ON_PATH: &str = if cfg!(windows) { "cmd" } else { "sh" };

#[test]
fn test_program_on_path_is_available() {
    assert!(SystemExeChecker.is_available(ALWAYS_ON_PATH));
}

#[test]
fn test_program_at_absolute_path_is_available() {
    let exe = env::current_exe().unwrap();
    assert!(SystemExeChecker.is_available(exe.to_str().unwrap()));
}

#[test]
fn test_missing_program_is_not_available() {
    assert!(!SystemExeChecker.is_available("_nonexistent_binary_xyz_abc_123"));
}

#[cfg(unix)]
#[test]
fn test_file_without_execute_permission_is_not_available() {
    use std::{fs, os::unix::fs::PermissionsExt};

    let file = tempfile::NamedTempFile::new().unwrap();
    fs::set_permissions(file.path(), fs::Permissions::from_mode(0o644)).unwrap();
    assert!(!SystemExeChecker.is_available(file.path().to_str().unwrap()));
}
