//! Input files.

use std::{
    fs::{self, File, Metadata},
    io::{self, BufRead, Read, Seek, SeekFrom},
    path::{Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use assert_matches::assert_matches;
use hl::{
    Delimiter,
    index::{Indexer, IndexerSettings},
    input::{Following, IndexedInput, Input, InputHolder, InputPath, InputReference, Meta, Stream},
};
use itertools::Itertools;
use nonzero_ext::nonzero;
use tempfile::TempDir;

#[cfg(unix)]
use crate::support::fifo;
#[cfg(windows)]
use crate::support::pipe;
use crate::support::{hl::Hl, log::append_record, repo::repo_file};

/// The modification time the saved index is given, to tell whether it is written again.
fn saved() -> SystemTime {
    UNIX_EPOCH + Duration::from_secs(1_000_000_000)
}

/// A file that cannot be seeked, so that it is read as a sequential stream that still has the metadata of the file.
struct UnseekableFile(File);

impl Read for UnseekableFile {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.0.read(buf)
    }
}

impl Seek for UnseekableFile {
    fn seek(&mut self, _: SeekFrom) -> io::Result<u64> {
        Err(io::Error::other("seek error"))
    }
}

impl Meta for UnseekableFile {
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        self.0.metadata().map(Some)
    }
}

/// Indexes the input at `path`, which is not a regular file, and checks that no index is saved for it. Returns the
/// number of valid entries it has.
fn index_with_no_saved_index(path: PathBuf) -> u64 {
    let cache = TempDir::new().unwrap();
    let indexer: Indexer = Indexer::new(1, cache.path().to_path_buf(), IndexerSettings::default());
    let input = InputHolder::new(InputReference::File(InputPath::resolve(path).unwrap()), None)
        .index(&indexer, Delimiter::default())
        .unwrap();
    let valid = input.into_blocks().map(|block| block.entries_valid()).sum();
    assert_eq!(fs::read_dir(cache.path()).unwrap().count(), 0);
    valid
}

/// Holds the directory `dir` as an input with `prepare` applied to it, and checks that it is told apart as a
/// directory. The directory is restored with `restore` before anything can fail, so that it can be removed.
fn check_hold_error_is_dir(prepare: impl FnOnce(&Path), restore: impl FnOnce(&Path)) {
    let dir = TempDir::new().unwrap();
    let reference = InputReference::File(InputPath::ephemeral(dir.path().to_path_buf()));
    prepare(dir.path());
    let result = reference.hold();
    restore(dir.path());
    let err = result.err().unwrap();
    assert_eq!(err.kind(), io::ErrorKind::IsADirectory);
    assert!(err.to_string().contains("is a directory"));
}

#[test]
fn test_shows_records_of_all_files() {
    // Created before the process, so it is removed after the process has stopped.
    let dir = TempDir::new().unwrap();
    let names = ["a", "b"];
    let files = names.map(|name| {
        let file = dir.path().join(format!("{name}.log"));
        append_record(&file, &format!("record-of-{name}"));
        file
    });

    let mut hl = Hl::spawn(&files);
    for name in names {
        assert!(
            hl.wait_entry(&format!("record-of-{name}"), Duration::from_secs(10))
                .is_some(),
            "the record of {name}.log was not shown"
        );
    }

    let status = hl.stop(|| {}).expect("hl did not exit");
    assert!(status.success(), "hl exited with {status}");
}

/// A file input that is held is followed through its open file, by the path it was given.
#[test]
fn test_input_holder_follows_held_file_through_it() {
    let dir = TempDir::new().unwrap();
    let path = dir.path().join("app.log");
    append_record(&path, "record");
    let holder = InputReference::File(InputPath::resolve(path.clone()).unwrap())
        .hold()
        .unwrap();

    let (_, following) = holder.into_follow(0, Delimiter::default()).unwrap();
    let Following::File { path: followed, .. } = following else {
        panic!("a held file is not followed through its open file");
    };
    assert_eq!(followed, path);
}

/// A file input that is not held is waited for by the path it was given.
#[test]
fn test_input_holder_waits_for_file_not_held() {
    let dir = TempDir::new().unwrap();
    let path = dir.path().join("app.log");
    let holder = InputHolder::new(InputReference::File(InputPath::ephemeral(path.clone())), None);

    let (_, following) = holder.into_follow(0, Delimiter::default()).unwrap();
    let Following::Waiting(waited) = following else {
        panic!("a file that is not held is not waited for");
    };
    assert_eq!(waited, path);
}

/// A held regular file is followed from where its last entries start, as is, without decoding it.
#[test]
fn test_input_holder_follows_regular_file_from_its_tail() {
    let dir = TempDir::new().unwrap();
    let path = dir.path().join("app.log");
    append_record(&path, "first");
    let tail = std::fs::metadata(&path).unwrap().len();
    append_record(&path, "second");
    let holder = InputReference::File(InputPath::resolve(path).unwrap()).hold().unwrap();

    let (_, following) = holder.into_follow(1, Delimiter::default()).unwrap();
    let Following::File { start, decode, .. } = following else {
        panic!("a held regular file is not followed as a file");
    };
    assert_eq!((start, decode), (tail, false));
}

#[test]
fn test_input_holder_of_file_opens_it_for_random_access() {
    let reference = InputReference::File(InputPath::ephemeral(repo_file("sample/test.log")));
    let holder = InputHolder::new(reference, None);
    let mut stream = holder.open().unwrap().stream;
    let mut buf = Vec::new();
    let n = stream.read_to_end(&mut buf).unwrap();
    assert!(matches!(stream, Stream::RandomAccess(_)));
    let stream = stream.as_sequential();
    let meta = stream.metadata().unwrap();
    assert!(meta.is_some());
    assert_matches!(n, 147 | 149);
    assert_eq!(buf.len(), n);
}

#[test]
fn test_input_of_stdin_is_sequential() {
    let input = InputReference::Stdin.open().unwrap();
    assert_eq!(input.reference, InputReference::Stdin);

    let mut input = Input::stdin().unwrap();
    assert!(matches!(input.stream, Stream::Sequential(_)));
    assert_eq!(input.reference.description(), "<stdin>");
    // A sequential stream is never seeked, so it is taken to start from zero.
    assert_eq!(input.position().unwrap(), 0);

    let input = input.tail(1, Delimiter::Newline).unwrap();
    assert!(matches!(input.stream, Stream::Sequential(_)));
}

#[test]
fn test_input_of_file_supports_random_access() {
    // A relative path is relative to the current directory, which cargo sets to the package root for tests.
    let input = Input::open(Path::new("sample/prometheus.log")).unwrap();
    assert!(matches!(input.stream, Stream::RandomAccess(_)));
    // The input is described by its path as given, not by its canonical path.
    assert_eq!(
        input.reference.description(),
        "file \u{1b}[33m\"sample/prometheus.log\"\u{1b}[0m"
    );
}

#[rstest::rstest]
#[case::one_of_two("sample/test.log", 1, 1)]
#[case::two_of_two("sample/test.log", 2, 2)]
#[case::more_than_available("sample/test.log", 3, 2)]
#[case::two_of_many("sample/prometheus.log", 2, 2)]
fn test_input_tail_of_file(#[case] file: &str, #[case] requested: u64, #[case] expected: usize) {
    let input = Input::open(&repo_file(file))
        .unwrap()
        .tail(requested, Delimiter::Newline)
        .unwrap();
    let mut buf = Vec::new();
    let n = input.stream.into_sequential().read_to_end(&mut buf).unwrap();
    assert!(n > 0);
    assert_eq!(buf.as_slice().lines().count(), expected);
}

#[test]
fn test_input_position_of_file() {
    // A file seeked to its tail is read from the tail.
    let path = repo_file("sample/test.log");
    let mut input = Input::open(&path).unwrap();
    assert_eq!(input.position().unwrap(), 0);
    let size = fs::metadata(&path).unwrap().len();
    let mut input = input.tail(1, Delimiter::Newline).unwrap();
    let position = input.position().unwrap();
    let mut buf = Vec::new();
    let n = input.stream.into_sequential().read_to_end(&mut buf).unwrap();
    assert_eq!(position + n as u64, size);
    assert!(position > 0);
}

/// A directory is told apart.
#[test]
fn test_input_hold_error_is_dir() {
    check_hold_error_is_dir(|_| {}, |_| {});
}

/// A directory with no read permission is told apart, as one that cannot be opened is.
#[cfg(unix)]
#[test]
fn test_input_hold_error_is_unreadable_dir() {
    use std::os::unix::fs::PermissionsExt;

    let set_mode = |mode| move |dir: &Path| fs::set_permissions(dir, fs::Permissions::from_mode(mode)).unwrap();
    check_hold_error_is_dir(set_mode(0o000), set_mode(0o700));
}

/// A directory that cannot be read is told apart, as one that can is.
#[cfg(windows)]
#[test]
fn test_input_hold_error_is_unreadable_dir() {
    let icacls = |args: &'static [&'static str]| {
        move |dir: &Path| {
            let status = std::process::Command::new("icacls")
                .arg(dir)
                .args(args)
                .status()
                .unwrap();
            assert!(status.success(), "icacls {args:?} failed with {status}");
        }
    };
    // Denies everyone the listing of the directory, which reading it takes.
    check_hold_error_is_dir(
        icacls(&["/deny", "*S-1-1-0:(RD)", "/q"]),
        icacls(&["/remove:d", "*S-1-1-0", "/q"]),
    );
}

/// A named pipe that cannot be read is opened only once, so its only instance is left for the client that writes to it.
#[cfg(windows)]
#[test]
fn test_input_hold_error_pipe_is_not_probed() {
    let path = pipe::path("hold-denied");
    let _server = pipe::server(&path, windows_sys::Win32::Storage::FileSystem::PIPE_ACCESS_INBOUND);
    let reference = InputReference::File(InputPath::ephemeral(path.clone()));

    let err = reference.hold().err().unwrap();
    assert_eq!(err.kind(), io::ErrorKind::PermissionDenied, "{err}");
    fs::OpenOptions::new()
        .write(true)
        .open(&path)
        .expect("the pipe was opened again, which took its only instance");
}

/// A named pipe given by a path through the network, such as `\\localhost\pipe\name`, is not opened to resolve the
/// path, so its only instance is left for the client that reads it.
///
/// The pipe is then opened by its local path, which reaches the same instance without the network client, so that the
/// check does not depend on it.
#[cfg(windows)]
#[test]
fn test_input_path_of_remote_pipe_is_not_opened() {
    let local = pipe::path("resolve-unc");
    let _server = pipe::server(&local, windows_sys::Win32::Storage::FileSystem::PIPE_ACCESS_OUTBOUND);
    let path = PathBuf::from(format!(r"\\localhost\pipe\{}", pipe::name("resolve-unc")));

    InputPath::resolve(path).unwrap();
    File::open(&local).expect("the pipe was opened to resolve its path, which took its only instance");
}

/// A named pipe given by path is read to its end, whether its server closes it or disconnects it
/// (specs/001-concatenation, handling of input read failures).
#[cfg(windows)]
#[rstest::rstest]
#[case::closed(false)]
#[case::disconnected(true)]
fn test_input_pipe_is_read_to_its_end(#[case] disconnect: bool) {
    let path = pipe::path(&format!("read-{disconnect}"));
    let server = pipe::serve(&path, "record\n".to_owned(), disconnect);

    let mut input = InputReference::File(InputPath::resolve(path).unwrap()).open().unwrap();
    let mut data = String::new();
    input.stream.as_sequential().read_to_string(&mut data).unwrap();
    assert_eq!(data, "record\n");
    server.join().unwrap();
}

#[rstest::rstest]
#[case::hold(false)]
#[case::open(true)]
fn test_input_error_not_found(#[case] open: bool) {
    let dir = TempDir::new().unwrap();
    let filename = "AKBNIJGHERHBNMCKJABHSDJ";
    let reference = InputReference::File(InputPath::ephemeral(dir.path().join(filename)));
    let err = if open {
        InputHolder::new(reference, None).open().err().unwrap()
    } else {
        reference.hold().err().unwrap()
    };
    assert_eq!(err.kind(), io::ErrorKind::NotFound);
    assert!(err.to_string().contains(filename), "{err}");
}

/// A device is read as it comes, with no random access, as a pipe is (specs/001-concatenation, handling of input read
/// failures).
#[cfg(unix)]
#[test]
fn test_input_device_is_sequential() {
    let input = InputReference::File(InputPath::resolve("/dev/null".into()).unwrap())
        .open()
        .unwrap();
    assert!(matches!(input.stream, Stream::Sequential(_)));
}

/// A device given by path is indexed with no index saved, as what it gives changes neither its size nor its
/// modification time, which tell whether a saved index still describes a file.
#[cfg(unix)]
#[test]
fn test_indexed_input_of_device() {
    assert_eq!(index_with_no_saved_index("/dev/null".into()), 0);
}

/// A FIFO given by path is read to its end and indexed with no index saved, as what it gave before cannot be read
/// again (specs/001-concatenation, handling of input read failures).
#[cfg(unix)]
#[test]
fn test_indexed_input_of_fifo() {
    let dir = TempDir::new().unwrap();
    let path = dir.path().join("fifo");
    fifo::make(&path);
    let writer = fifo::write(
        &path,
        "{\"msg\":\"a\"}\n{\"msg\":\"b\"}\n".to_owned(),
        Duration::from_secs(10),
    );

    assert_eq!(index_with_no_saved_index(path), 2);
    writer.join().unwrap();
}

/// A named pipe given by path is indexed with no index saved, as what it gives changes neither its size nor its
/// modification time, so an index saved for what it gave earlier would be taken for what it gives later.
#[cfg(windows)]
#[rstest::rstest]
#[case::closed(false)]
#[case::disconnected(true)]
fn test_indexed_input_of_pipe(#[case] disconnect: bool) {
    let path = pipe::path(&format!("index-{disconnect}"));
    let server = pipe::serve(&path, "{\"msg\":\"a\"}\n{\"msg\":\"b\"}\n".to_owned(), disconnect);

    assert_eq!(index_with_no_saved_index(path), 2);
    server.join().unwrap();
}

/// A file is indexed from a random access stream and from a sequential one, the second time from the saved index.
#[rstest::rstest]
#[case::random_access(false)]
#[case::sequential(true)]
fn test_indexed_input_of_file(#[case] sequential: bool) {
    let cache = TempDir::new().unwrap();
    let path = repo_file("sample/test.log");

    for pass in 0..2 {
        let indexer: Indexer = Indexer::new(
            1,
            cache.path().to_path_buf(),
            IndexerSettings {
                buffer_size: nonzero!(64u32).into(),
                ..IndexerSettings::default()
            },
        );
        let input = if sequential {
            let reference = InputReference::File(InputPath::resolve(path.clone()).unwrap());
            let stream = Box::new(UnseekableFile(File::open(&path).unwrap()));
            InputHolder::new(reference, Some(stream))
                .index(&indexer, Delimiter::default())
                .unwrap()
        } else {
            IndexedInput::open(&path, &indexer, Delimiter::Newline).unwrap()
        };
        let mut blocks = input.into_blocks().sorted().collect_vec();
        assert_eq!(blocks.len(), 2);
        assert_eq!(blocks[0].entries_valid(), 1);
        assert_matches!(blocks[0].size(), 74 | 75);
        assert_eq!(blocks[1].entries_valid(), 1);
        assert_matches!(blocks[1].size(), 73 | 74);
        let lines = blocks.pop().unwrap().into_entries().unwrap().collect_vec();
        assert_eq!(lines.len(), 1);
        assert_matches!(lines[0].len(), 73 | 74);
        let lines = blocks.pop().unwrap().into_entries().unwrap().collect_vec();
        assert_eq!(lines.len(), 1);
        assert_matches!(lines[0].len(), 74 | 75);

        // Building the index again would write the index file again and update its modification time.
        let index = fs::read_dir(cache.path())
            .unwrap()
            .map(|entry| entry.unwrap().path())
            .exactly_one()
            .unwrap();
        if pass == 0 {
            File::options()
                .write(true)
                .open(&index)
                .unwrap()
                .set_modified(saved())
                .unwrap();
        } else {
            let modified = fs::metadata(&index).unwrap().modified().unwrap();
            assert_eq!(modified, saved(), "the saved index was not used");
        }
    }
}

#[rstest::rstest]
#[case::empty(&[], b"", "")]
#[case::concurrency(&["--concurrency=4"], b"\n", "\n")]
#[case::explicit_stdin(&["-"], b"{\"level\":\"info\",\"msg\":\"ready\"}\n", "####-##-## ##:##:##.### [INF] ready\n")]
#[case::follow(&["--follow"], b"{\"level\":\"info\",\"msg\":\"ready\"}\n", "####-##-## ##:##:##.### [INF] ready\n")]
#[case::crlf(
    &["--delimiter=crlf"],
    b"{\"level\":\"info\",\"msg\":\"a\"}\n{\"level\":\"info\",\"msg\":\"b\"}\r\n",
    "####-##-## ##:##:##.### [INF] a\n####-##-## ##:##:##.### [INF] b\n",
)]
fn test_cli_reads_stdin(#[case] args: &[&str], #[case] input: &[u8], #[case] expected: &str) {
    use std::{io::Write, process::Stdio};

    let mut child = Hl::command()
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(input).unwrap();
    let output = child.wait_with_output().unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    assert_eq!(String::from_utf8(output.stdout).unwrap(), expected);
}

#[test]
fn test_cli_writes_to_explicit_output() {
    let dir = TempDir::new().unwrap();
    let destination = dir.path().join("output.log");
    let output = Hl::command()
        .env("HL_DEBUG_LOG", "info")
        .arg(repo_file("sample/prometheus.log"))
        .arg("--output")
        .arg(&destination)
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    assert!(output.stdout.is_empty(), "{:?}", output.stdout);
    assert!(
        fs::read_to_string(destination)
            .unwrap()
            .contains("Starting Prometheus Server")
    );
}

#[rstest::rstest]
#[cfg_attr(unix, case::unix("/dev/null"))]
#[cfg_attr(windows, case::windows("NUL"))]
fn test_cli_writes_to_null_device(#[case] device: &str) {
    let output = Hl::command()
        .env("HL_DEBUG_LOG", "info")
        .arg(repo_file("sample/prometheus.log"))
        .args(["-P", "-o", device])
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    assert!(output.stdout.is_empty(), "{:?}", output.stdout);
}

/// An entry at the start of an input that is shorter than the longest magic bytes of a compression format is shown
/// once its writes rule out every format, while the input stays open with no more data, also when it is followed.
#[rstest::rstest]
#[case::one_write(&["ok\n"], "ok")]
#[case::prefix_of_magic_first(&["BZ", "\n"], "BZ")]
fn test_shows_short_first_entry_of_live_input(
    #[case] writes: &[&str],
    #[case] entry: &str,
    #[values(false, true)] follow: bool,
) {
    use std::io::Write;

    let args: &[&str] = if follow { &["--follow"] } else { &[] };
    let (mut hl, mut stdin) = Hl::spawn_with_stdin(args);
    for (i, data) in writes.iter().enumerate() {
        if i != 0 {
            // A pause, so that the writes reach hl in separate reads.
            std::thread::sleep(Duration::from_millis(100));
        }
        stdin.write_all(data.as_bytes()).unwrap();
        stdin.flush().unwrap();
    }

    // The input is kept open while the entry is waited for.
    assert_eq!(
        hl.wait_entry(entry, Duration::from_secs(5)).as_deref(),
        Some(entry),
        "the entry was not shown while the input was open"
    );
}
