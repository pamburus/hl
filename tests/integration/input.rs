//! Input files.

use std::{
    fs::{self, File, Metadata},
    io::{self, BufRead, Read, Seek, SeekFrom},
    path::Path,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use assert_matches::assert_matches;
use hl::{
    Delimiter,
    index::{Indexer, IndexerSettings},
    input::{IndexedInput, Input, InputHolder, InputPath, InputReference, Meta, Stream},
};
use itertools::Itertools;
use nonzero_ext::nonzero;
use tempfile::TempDir;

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
            hl.wait_line(&format!("record-of-{name}"), Duration::from_secs(10)),
            "the record of {name}.log was not shown"
        );
    }

    let status = hl.stop(|| {}).expect("hl did not exit");
    assert!(status.success(), "hl exited with {status}");
}

#[test]
fn test_input_of_stdin_is_sequential() {
    let input = InputReference::Stdin.open().unwrap();
    assert_eq!(input.reference, InputReference::Stdin);

    let input = Input::stdin().unwrap();
    assert!(matches!(input.stream, Stream::Sequential(_)));
    assert_eq!(input.reference.description(), "<stdin>");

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
fn test_input_hold_error_is_dir() {
    let dir = TempDir::new().unwrap();
    let reference = InputReference::File(InputPath::ephemeral(dir.path().to_path_buf()));
    let err = reference.hold().err().unwrap();
    assert_eq!(err.kind(), io::ErrorKind::InvalidInput);
    assert!(err.to_string().contains("is a directory"));
}

#[test]
fn test_input_hold_error_not_found() {
    let dir = TempDir::new().unwrap();
    let filename = "AKBNIJGHERHBNMCKJABHSDJ";
    let reference = InputReference::File(InputPath::ephemeral(dir.path().join(filename)));
    let err = reference.hold().err().unwrap();
    assert_eq!(err.kind(), io::ErrorKind::NotFound);
    assert!(err.to_string().contains(filename));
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
#[case::empty(&[], b"", "", None)]
#[case::concurrency(&["--concurrency=4"], b"\n", "\n", None)]
#[case::explicit_stdin(&["-"], b"{\"level\":\"info\",\"msg\":\"ready\"}\n", "####-##-## ##:##:##.### [INF] ready\n", None)]
#[case::follow(&["--follow"], b"{\"level\":\"info\",\"msg\":\"ready\"}\n", "####-##-## ##:##:##.### [INF] ready\n", None)]
#[case::crlf(
    &["--delimiter=crlf"],
    b"{\"level\":\"info\",\"msg\":\"a\"}\n{\"level\":\"info\",\"msg\":\"b\"}\r\n",
    "####-##-## ##:##:##.### [INF] a\n####-##-## ##:##:##.### [INF] b\n",
    None,
)]
#[case::surrogate_expansion(
    &["--expansion=always", "--ascii=always"],
    "{\"msg\":\"before\\uD800\\nafter\"}\n{\"msg\":\"second record\"}\n".as_bytes(),
    concat!(
        "####-##-## ##:##:##.### [###] ~\n",
        "                        [ ~ ]   > msg=|=>\n",
        "                        [ ~ ]      \tbefore�\n",
        "                        [ ~ ]      \tafter\n",
        "####-##-## ##:##:##.### [###] second record\n",
    ),
    Some("cannot format value"),
)]
fn test_cli_reads_stdin(
    #[case] args: &[&str],
    #[case] input: &[u8],
    #[case] expected: &str,
    #[case] diagnostic: Option<&str>,
) {
    use std::{io::Write, process::Stdio};

    let mut child = Hl::command()
        .env_remove("HL_DEBUG_LOG")
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(input).unwrap();
    let output = child.wait_with_output().unwrap();
    let stderr = String::from_utf8_lossy(&output.stderr);
    assert!(output.status.success(), "{stderr}");
    if let Some(diagnostic) = diagnostic {
        assert!(stderr.contains(diagnostic), "{stderr}");
    }
    assert_eq!(String::from_utf8(output.stdout).unwrap(), expected);
}

#[rstest::rstest]
#[case::nested_key(r#"{"test":{"a\uD800b":0,"o\u006b":1}}"#, "never", false, " :: test={ a�b=0 ok=1 }")]
#[case::flattened_nested_key(r#"{"test":{"a\uDC00b":0}}"#, "always", false, " :: test.a�b=0")]
#[case::message(r#"{"msg":"before\uD800after"}"#, "never", false, " before�after")]
#[case::field(r#"{"test":"before\uD800\u0041-end"}"#, "never", false, " :: test=before�A-end")]
#[case::array_element(r#"{"test":["before\uDC00","after"]}"#, "never", false, " :: test=[before� after]")]
#[case::pair_after_unpaired(r#"{"msg":"\uD800\uD83D\uDE00\uDFFF"}"#, "never", false, " �😀�")]
#[case::quoted_message(r#"{"msg":"é\uD800\"\\\n"}"#, "never", true, r#" "é�\"\\\n""#)]
#[case::literal_del("{\"msg\":\"before\\uD800\x7fafter\"}", "never", true, r#" "before�\u007fafter""#)]
fn test_cli_continues_after_invalid_json_escape(
    #[case] malformed: &str,
    #[case] flatten: &str,
    #[case] quote_message: bool,
    #[case] formatted: &str,
) {
    use std::{io::Write, process::Stdio};

    let mut command = Hl::command();
    let _config = quote_message.then(|| {
        let dir = TempDir::new().unwrap();
        let path = dir.path().join("config.toml");
        fs::write(&path, "formatting.message.format = 'always-double-quoted'\n").unwrap();
        command.arg("--config").arg(path);
        dir
    });
    let mut child = command
        .env_remove("HL_DEBUG_LOG")
        .args(["--flatten", flatten, "--ascii", "always"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let subsequent = r#"{"msg":"second record"}"#;
    writeln!(child.stdin.take().unwrap(), "{malformed}\n{subsequent}").unwrap();

    let output = child.wait_with_output().unwrap();
    let stderr = String::from_utf8(output.stderr).unwrap();
    assert!(output.status.success(), "{stderr}");
    assert!(stderr.contains("cannot format value"), "{stderr}");
    let stdout = String::from_utf8(output.stdout).unwrap();
    let subsequent = if quote_message {
        r#""second record""#
    } else {
        "second record"
    };
    assert_eq!(
        stdout,
        format!("####-##-## ##:##:##.### [###]{formatted}\n####-##-## ##:##:##.### [###] {subsequent}\n")
    );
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
