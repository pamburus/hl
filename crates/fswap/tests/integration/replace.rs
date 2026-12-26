use std::fs;
use std::path::PathBuf;
use std::thread;
use std::time::{Duration, Instant};

use fswap::{Outcome, read, replace};
use tempfile::TempDir;

/// A file with the content `old`, and a directory for the replaced ones.
struct Fixture {
    dir: TempDir,
    path: PathBuf,
    kept: PathBuf,
}

impl Fixture {
    fn new() -> Self {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("file.toml");
        fs::write(&path, "old").unwrap();
        let kept = dir.path().join("kept");
        fs::create_dir(&kept).unwrap();
        Self { dir, path, kept }
    }

    fn replace(&self) -> Outcome {
        replace(&self.path, b"old", b"new", &self.kept).unwrap()
    }

    fn check(&self, content: &str, kept: &[&str]) {
        assert_eq!(fs::read_to_string(&self.path).unwrap(), content);
        let mut files: Vec<_> = fs::read_dir(&self.kept)
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .filter(|path| !path.ends_with("lock"))
            .collect();
        files.sort();
        let contents: Vec<_> = files.iter().map(|file| fs::read_to_string(file).unwrap()).collect();
        assert_eq!(contents, kept);
    }
}

/// Repeats an action until it succeeds, for a time that is long enough also on a busy machine.
fn retry<T>(mut action: impl FnMut() -> std::io::Result<T>) -> T {
    let start = Instant::now();
    loop {
        match action() {
            Err(_) if start.elapsed() < Duration::from_secs(30) => thread::sleep(Duration::from_millis(1)),
            result => return result.unwrap(),
        }
    }
}

#[test]
fn test_replaced_file_is_kept() {
    let fixture = Fixture::new();
    assert_eq!(fixture.replace(), Outcome::Replaced);
    fixture.check("new", &["old"]);
    assert_eq!(fixture.replace(), Outcome::AlreadyNew);
    fixture.check("new", &["old"]);
}

#[test]
fn test_kept_files_are_never_overwritten() {
    let fixture = Fixture::new();
    fs::write(fixture.kept.join("file.toml.0"), "earlier").unwrap();
    assert_eq!(fixture.replace(), Outcome::Replaced);
    fs::write(&fixture.path, "old").unwrap();
    assert_eq!(fixture.replace(), Outcome::Replaced);
    fixture.check("new", &["earlier", "old", "old"]);
}

#[test]
fn test_changed_file_is_left_alone() {
    let fixture = Fixture::new();
    fs::write(&fixture.path, "edit").unwrap();
    assert_eq!(fixture.replace(), Outcome::Changed);
    fixture.check("edit", &[]);
}

#[test]
fn test_missing_file_is_an_error() {
    let fixture = Fixture::new();
    fs::remove_file(&fixture.path).unwrap();
    assert!(replace(&fixture.path, b"old", b"new", &fixture.kept).is_err());
}

#[cfg(unix)]
#[test]
fn test_late_write_goes_to_kept_file() {
    use std::io::Write;

    let fixture = Fixture::new();
    let mut file = fs::OpenOptions::new().append(true).open(&fixture.path).unwrap();
    assert_eq!(fixture.replace(), Outcome::Replaced);
    file.write_all(b" and edited").unwrap();
    fixture.check("new", &["old and edited"]);
}

/// Needs another user than root, who may write to any directory.
#[cfg(unix)]
#[test]
fn test_failed_exchange_changes_nothing() {
    use std::os::unix::fs::PermissionsExt;

    let fixture = Fixture::new();
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("file.toml");
    fs::write(&path, "old").unwrap();
    fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o555)).unwrap();
    let result = replace(&path, b"old", b"new", &fixture.kept);
    fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o755)).unwrap();
    assert_eq!(result.unwrap_err().kind(), std::io::ErrorKind::PermissionDenied);
    assert_eq!(fs::read_to_string(&path).unwrap(), "old");
    fixture.check("old", &[]);
}

#[cfg(unix)]
#[test]
fn test_permissions_and_symlink_are_kept() {
    use std::os::unix::fs::{PermissionsExt, symlink};

    let fixture = Fixture::new();
    fs::set_permissions(&fixture.path, fs::Permissions::from_mode(0o640)).unwrap();
    let dir = tempfile::tempdir().unwrap();
    let link = dir.path().join("link.toml");
    symlink(&fixture.path, &link).unwrap();
    assert_eq!(
        replace(&link, b"old", b"new", &fixture.kept).unwrap(),
        Outcome::Replaced
    );
    fixture.check("new", &["old"]);
    assert!(fs::symlink_metadata(&link).unwrap().is_symlink());
    assert_eq!(fs::metadata(&fixture.path).unwrap().permissions().mode() & 0o777, 0o640);
}

/// Saves the file from another thread at the same time, as editors do that write a new file and rename it.
///
/// Either side can fail on Windows while the other one uses the file, and then tries again.
#[test]
fn test_concurrent_save_is_never_lost() {
    for _ in 0..500 {
        let fixture = Fixture::new();
        let saved = fixture.dir.path().join("saved");
        fs::write(&saved, "edit").unwrap();
        let path = fixture.path.clone();
        let editor = thread::spawn(move || retry(|| fs::rename(&saved, &path)));
        retry(|| replace(&fixture.path, b"old", b"new", &fixture.kept));
        editor.join().unwrap();
        assert_eq!(fs::read_to_string(&fixture.path).unwrap(), "edit");
    }
}

/// Makes the same replacement in several threads, of which only one can do it.
#[test]
fn test_concurrent_replacements_agree() {
    for _ in 0..200 {
        let fixture = Fixture::new();
        let outcomes: Vec<_> = thread::scope(|scope| {
            let threads: Vec<_> = (0..3).map(|_| scope.spawn(|| fixture.replace())).collect();
            threads.into_iter().map(|thread| thread.join().unwrap()).collect()
        });
        let replaced = outcomes.iter().filter(|outcome| **outcome == Outcome::Replaced).count();
        assert_eq!(replaced, 1, "{outcomes:?}");
        assert!(!outcomes.contains(&Outcome::Changed), "{outcomes:?}");
        fixture.check("new", &["old"]);
    }
}

/// On Windows, neither side can open the file while the other one uses it.
#[cfg(windows)]
#[test]
fn test_open_file_is_left_alone() {
    let fixture = Fixture::new();
    let file = fs::OpenOptions::new().append(true).open(&fixture.path).unwrap();
    assert!(replace(&fixture.path, b"old", b"new", &fixture.kept).is_err());
    drop(file);
    fixture.check("old", &[]);
}

/// Replaces the file with different contents at the same time while it is saved, as builds do that read different schemas.
#[test]
fn test_save_survives_different_replacements() {
    for _ in 0..500 {
        let fixture = Fixture::new();
        let saved = fixture.dir.path().join("saved");
        fs::write(&saved, "edit").unwrap();
        thread::scope(|scope| {
            for content in [b"new 1", b"new 2"] {
                let fixture = &fixture;
                scope.spawn(move || retry(|| replace(&fixture.path, b"old", content, &fixture.kept)));
            }
            scope.spawn(|| retry(|| fs::rename(&saved, &fixture.path)));
        });
        assert_eq!(read(&fixture.path, &fixture.kept).unwrap(), b"edit");
    }
}

/// Reads the file while it is replaced, as a build does while another one updates the same files.
#[test]
fn test_read_during_replacements() {
    let fixture = Fixture::new();
    thread::scope(|scope| {
        scope.spawn(|| {
            for _ in 0..200 {
                assert_eq!(fixture.replace(), Outcome::Replaced);
                assert_eq!(
                    replace(&fixture.path, b"new", b"old", &fixture.kept).unwrap(),
                    Outcome::Replaced
                );
            }
        });
        for _ in 0..500 {
            let content = read(&fixture.path, &fixture.kept).unwrap();
            assert!(content == b"old" || content == b"new", "{content:?}");
        }
    });
}

/// Reads the file while the lock of a replacement is held, which has put something there that it takes back.
#[cfg(unix)]
#[test]
fn test_read_waits_for_replacement() {
    use rustix::fs::{FlockOperation, flock};

    let fixture = Fixture::new();
    let lock = fs::File::create(fixture.kept.join("lock")).unwrap();
    flock(&lock, FlockOperation::LockExclusive).unwrap();
    fs::write(&fixture.path, "temporary").unwrap();
    thread::scope(|scope| {
        let reader = scope.spawn(|| read(&fixture.path, &fixture.kept).unwrap());
        // Time in which the reader would return if it did not wait.
        thread::sleep(Duration::from_millis(200));
        fs::write(&fixture.path, "edit").unwrap();
        drop(lock);
        assert_eq!(reader.join().unwrap(), b"edit");
    });
}
