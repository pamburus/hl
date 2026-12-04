use std::{
    io::{self, Cursor, Read},
    panic::{AssertUnwindSafe, catch_unwind},
};

use itertools::Itertools;

use super::*;
use crate::{index::IndexerSettings, vfs::LocalFileSystem};

fn poison<T>(mutex: &Mutex<T>) {
    let panic = catch_unwind(AssertUnwindSafe(|| {
        let _guard = mutex.lock().unwrap();
        panic!("poison test mutex");
    }));
    assert!(panic.is_err());
}

struct ChunkedReader<I>(I);

impl<'a, I: Iterator<Item = io::Result<&'a [u8]>>> Read for ChunkedReader<I> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let chunk = self.0.next().transpose()?.unwrap_or_default();
        assert!(chunk.len() <= buf.len());
        buf[..chunk.len()].copy_from_slice(chunk);
        Ok(chunk.len())
    }
}

struct FailingReader;

impl Read for FailingReader {
    fn read(&mut self, _buf: &mut [u8]) -> io::Result<usize> {
        Err(io::Error::other("read error"))
    }
}

impl Seek for FailingReader {
    fn seek(&mut self, from: SeekFrom) -> io::Result<u64> {
        match from {
            SeekFrom::Start(0) => Ok(0),
            SeekFrom::Current(0) => Ok(0),
            SeekFrom::End(0) => Ok(0),
            _ => Err(io::Error::other("seek error")),
        }
    }
}

impl Meta for FailingReader {
    fn metadata(&self) -> std::io::Result<Option<Metadata>> {
        Ok(None)
    }
}

struct UnseekableReader<R>(R);

impl<R: Read> Read for UnseekableReader<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.0.read(buf)
    }
}

impl<R> Seek for UnseekableReader<R> {
    fn seek(&mut self, _: SeekFrom) -> io::Result<u64> {
        Err(io::Error::other("seek error"))
    }
}

impl<R> Meta for UnseekableReader<R> {
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        Ok(None)
    }
}

/// Fails reads once they have returned more than `limit` bytes in all, so that code that reads the same data over and
/// over fails instead of hanging.
struct LimitedReader<R> {
    inner: R,
    limit: usize,
}

impl<R: Read> Read for LimitedReader<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let n = self.inner.read(buf)?;
        self.limit = self
            .limit
            .checked_sub(n)
            .ok_or_else(|| io::Error::other("read limit exceeded"))?;
        Ok(n)
    }
}

impl<R: Seek> Seek for LimitedReader<R> {
    fn seek(&mut self, from: SeekFrom) -> io::Result<u64> {
        self.inner.seek(from)
    }
}

impl<R> Meta for LimitedReader<R> {
    fn metadata(&self) -> io::Result<Option<Metadata>> {
        Ok(None)
    }
}

#[test]
fn test_input_reference() {
    let reference = InputReference::Stdin;
    assert_eq!(reference.description(), "<stdin>");
    assert_eq!(reference.path(), None);
    let reference = InputReference::File(InputPath::ephemeral(PathBuf::from("test.log")));
    assert_eq!(reference.description(), "file \u{1b}[33m\"test.log\"\u{1b}[0m");
    assert_eq!(reference.path(), Some(&PathBuf::from("test.log")));
}

#[test]
fn test_stream() {
    let stream = Stream::Sequential(Box::new(Cursor::new(b"test")));
    let stream = stream.verified().decoded().tagged(InputReference::Stdin);
    assert!(matches!(stream, Stream::Sequential(_)));
    let mut buf = Vec::new();
    let n = stream.into_sequential().read_to_end(&mut buf).unwrap();
    assert_eq!(n, 4);
    assert_eq!(buf, b"test");

    let stream = Stream::RandomAccess(Box::new(UnseekableReader(Cursor::new(b"test"))));
    let stream = stream.tagged(InputReference::Stdin).verified();
    assert!(matches!(stream, Stream::Sequential(_)));
    let mut buf = Vec::new();
    let n = stream.into_sequential().read_to_end(&mut buf).unwrap();
    assert_eq!(n, 4);
    assert_eq!(buf, b"test");

    let stream = Stream::RandomAccess(Box::new(UnseekableReader(Cursor::new(b"test"))));
    assert!(matches!(stream.metadata(), Ok(None)));
    let stream = stream.tagged(InputReference::Stdin).decoded();
    assert!(matches!(stream, Stream::Sequential(_)));
    assert!(matches!(stream.metadata(), Ok(None)));
    let mut buf = Vec::new();
    let n = stream.into_sequential().read_to_end(&mut buf).unwrap();
    assert_eq!(n, 4);
    assert_eq!(buf, b"test");

    // echo 't' | gzip -cf | xxd -p | sed 's/\(..\)/\\x\1/g'
    let data = b"\x1f\x8b\x08\x00\x03\x87\x55\x67\x00\x03\x2b\xe1\x02\x00\x13\x47\x5f\xea\x02\x00\x00\x00";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data).with_metadata(None)));
    let stream = stream.tagged(InputReference::Stdin).decoded();
    assert!(matches!(stream, Stream::Sequential(_)));
    let mut buf = Vec::new();
    let n = stream.into_sequential().read_to_end(&mut buf).unwrap();
    assert_eq!(n, 2);
    assert_eq!(buf, b"t\n");

    let stream = Stream::RandomAccess(Box::new(FailingReader));
    let stream = stream.tagged(InputReference::Stdin).decoded();
    assert!(matches!(stream, Stream::Sequential(_)));
    let mut buf = [0; 128];
    let result = stream.into_sequential().read(&mut buf);
    assert!(result.is_err());
    let err = result.unwrap_err();
    assert_eq!(err.kind(), io::ErrorKind::Other);
}

#[test]
fn test_input_read_error() {
    let reference = InputReference::File(InputPath::ephemeral(PathBuf::from("test.log")));
    let input = Input::new(reference, Stream::Sequential(Box::new(FailingReader)));
    let mut buf = [0; 128];
    let result = input.stream.into_sequential().read(&mut buf);
    assert!(result.is_err());
    let err = result.unwrap_err();
    assert_eq!(err.kind(), io::ErrorKind::Other);
    assert!(err.to_string().contains("test.log"));
}

#[test]
fn test_detection_retries_interrupted_first_read() {
    let source = ChunkedReader([Err(io::ErrorKind::Interrupted.into()), Ok(&b"ok\n"[..])].into_iter());
    let mut stream = Stream::Sequential(Box::new(source.with_metadata(None))).decoded();
    let mut buf = [0; 32];
    let n = stream.read(&mut buf).unwrap();
    assert_eq!(&buf[..n], b"ok\n");
}

#[test]
fn test_detection_returns_prefix_with_buffered_continuation() {
    let source = ChunkedReader([Ok(&b"B"[..]), Ok(&b"1234\n  continuation\n"[..])].into_iter());
    let mut stream = Stream::Sequential(Box::new(source.with_metadata(None))).decoded();
    let mut buf = [0; 32];
    let n = stream.read(&mut buf).unwrap();
    assert_eq!(&buf[..n], b"B1234\n  continuation\n");
}

#[test]
fn test_input_gzip() {
    use std::io::Cursor;
    let data = Cursor::new(
        // echo 'test' | gzip -cf | xxd -p | sed 's/\(..\)/\\x\1/g'
        b"\x1f\x8b\x08\x00\x9e\xdd\x48\x67\x00\x03\x2b\x49\x2d\x2e\xe1\x02\x00\xc6\x35\xb9\x3b\x05\x00\x00\x00",
    );
    let mut stream = Stream::Sequential(Box::new(data)).verified().decoded();
    let mut buf = Vec::new();
    let result = stream.read_to_end(&mut buf);
    assert!(result.is_ok());
    assert_eq!(result.unwrap(), 5);
    assert_eq!(buf, b"test\n");
}

#[test]
fn test_indexed_input_stdin() {
    let data = br#"{"ts":"2024-10-01T01:02:03Z","level":"info","msg":"some test message"}\n"#;
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let indexer = Indexer::<LocalFileSystem>::new(1, PathBuf::new(), IndexerSettings::with_fs(LocalFileSystem));
    let input = IndexedInput::from_stream(InputReference::Stdin, stream, Delimiter::default(), &indexer).unwrap();
    let mut blocks = input.into_blocks().collect_vec();
    assert_eq!(blocks.len(), 1);
    let block = blocks.drain(..).next().unwrap();
    assert_eq!(block.entries_valid(), 1);
    let mut lines = block.into_entries().unwrap().collect_vec();
    let line = lines.drain(..).next().unwrap();
    assert_eq!(line.bytes(), data);
}

#[test]
fn test_metadata_returns_error_when_lock_is_poisoned() {
    let input = Mutex::new(Cursor::new(b"test"));
    assert!(input.metadata().unwrap().is_none());
    poison(&input);

    let error = input.metadata().expect_err("metadata lock error");
    assert_eq!(error.kind(), io::ErrorKind::Other);
    assert_eq!(error.to_string(), "metadata lock is poisoned");
}

#[test]
fn test_block_entries_return_error_when_input_lock_is_poisoned() {
    let data = b"ts=2024-10-01T01:02:03Z msg=test\n";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let fs = crate::vfs::mem::FileSystem::new();
    let indexer = Indexer::new(1, PathBuf::new(), IndexerSettings::with_fs(fs));
    let input = IndexedInput::from_stream(InputReference::Stdin, stream, Delimiter::Newline, &indexer).unwrap();
    poison(&input.stream);

    let block = input.into_blocks().next().unwrap();
    let error = block.into_entries().err().expect("input stream lock error");
    assert_eq!(error.to_string(), "input stream lock is poisoned");
}

#[test]
fn test_concat_reader_reads_across_inputs_and_propagates_open_errors() {
    let input = |data: &'static [u8]| {
        Ok(Input::new(
            InputReference::Stdin,
            Stream::Sequential(Box::new(Cursor::new(data))),
        ))
    };
    let error = Err(io::Error::new(io::ErrorKind::PermissionDenied, "cannot open input"));
    let mut reader = ConcatReader::new([input(b"ab"), input(b""), error, input(b"cd")].into_iter());
    let mut buf = [0; 2];
    reader.read_exact(&mut buf[..1]).unwrap();
    reader.read_exact(&mut buf[1..]).unwrap();
    assert_eq!(&buf, b"ab");
    assert_eq!(
        reader.read(&mut buf).unwrap_err().kind(),
        io::ErrorKind::PermissionDenied
    );
    reader.read_exact(&mut buf).unwrap();
    assert_eq!(&buf, b"cd");
    assert_eq!(reader.read(&mut buf).unwrap(), 0);
}

// ---

#[test]
fn test_failing_reader_seek_error() {
    use std::io::SeekFrom;

    let mut reader = FailingReader;

    // These should succeed (zero seeks)
    assert!(reader.seek(SeekFrom::Start(0)).is_ok());
    assert!(reader.stream_position().is_ok());
    assert!(reader.seek(SeekFrom::End(0)).is_ok());

    // This should fail (non-zero seek)
    let result = reader.seek(SeekFrom::Start(10));
    assert!(result.is_err());
    assert_eq!(result.unwrap_err().to_string(), "seek error");
}

#[test]
fn test_input_tail_with_json_delimiter() {
    use std::io::Cursor;

    let data = b"{\"a\":1}\n{\"b\":2}\n{\"c\":3}\n{\"d\":4}\n{\"e\":5}";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    // Request last 2 entries with JSON delimiter
    let input = input.tail(2, Delimiter::Json).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    // Should get last 2 JSON objects
    assert_eq!(buf, b"{\"d\":4}\n{\"e\":5}");
}

#[test]
fn test_input_tail_with_auto_delimiter() {
    use std::io::Cursor;

    // Multi-line JSON with continuation lines (closing braces)
    let data = b"{\"a\":1,\n  \"nested\":true\n}\n{\"b\":2\n}";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    // Request last 1 entry with Auto delimiter
    let input = input.tail(1, Delimiter::PrettyCompatible).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    // Should get last JSON object (multi-line entry)
    assert_eq!(buf, b"{\"b\":2\n}");
}

#[test]
fn test_input_tail_with_byte_delimiter() {
    use std::io::Cursor;

    let data = b"line1\nline2\nline3\nline4\nline5";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    // Request last 2 entries with LF delimiter
    let input = input.tail(2, Delimiter::Byte(b'\n')).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, b"line4\nline5");
}

#[test]
fn test_input_tail_ending_with_delimiter() {
    use std::io::Cursor;

    let data = b"line1\nline2\nline3\n";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    // Request last 1 entry
    let input = input.tail(1, Delimiter::Newline).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    // Should skip trailing delimiter and get last line
    assert_eq!(buf, b"line3\n");
}

#[test]
fn test_input_tail_json_with_spaces() {
    use std::io::Cursor;

    let data = b"{\"a\":1}\n  \n{\"b\":2}\n\t\n{\"c\":3}";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    // Request last 1 entry with JSON delimiter
    let input = input.tail(1, Delimiter::Json).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, b"{\"c\":3}");
}

#[test]
fn test_input_tail_more_than_available() {
    use std::io::Cursor;

    let data = b"line1\nline2";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    // Request more entries than available
    let input = input.tail(10, Delimiter::Newline).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    // Should get all data
    assert_eq!(buf, b"line1\nline2");
}

#[test]
fn test_input_tail_with_crlf() {
    use std::io::Cursor;

    let data = b"line1\r\nline2\r\nline3\r\n";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    // Request last 2 entries
    let input = input.tail(2, Delimiter::Newline).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, b"line2\r\nline3\r\n");
}

#[test]
fn test_input_tail_partial_match_handling() {
    use std::io::Cursor;

    // Data that might have partial delimiter at buffer boundary
    let data = b"line1\nline2\nline3\nline4\nline5\nline6\nline7\nline8";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    let input = input.tail(3, Delimiter::Newline).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, b"line6\nline7\nline8");
}

#[test]
fn test_input_tail_with_crlf_across_read_boundary() {
    // The tail is read backwards in 64 KiB parts. The last part starts with the line feed of a
    // CRLF whose carriage return ends the part before it, which has no other line break.
    let mut data = b"line1\nline2\n".to_vec();
    data.extend(std::iter::repeat_n(b'x', 64 * 1024));
    data.extend(b"\r\n");
    data.extend(std::iter::repeat_n(b'y', 64 * 1024 - 3));
    data.extend(b"\r\n");

    let stream = Stream::RandomAccess(Box::new(Cursor::new(data.clone())));
    let input = Input::new(InputReference::Stdin, stream);

    let input = input.tail(2, Delimiter::Newline).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, data[12..]);
}

#[test]
fn test_input_tail_json_partial_match() {
    let mut data = Vec::new();
    for i in 0..100 {
        data.extend_from_slice(format!("{{\"id\":{}}}\n", i).as_bytes());
    }

    let stream = Stream::RandomAccess(Box::new(Cursor::new(data.clone())));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    let input = input.tail(5, Delimiter::Json).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    let expected_start = b"{\"id\":95}\n";
    assert!(buf.starts_with(expected_start));
}

#[test]
fn test_input_tail_json_triggers_partial_match() {
    let mut data = Vec::new();
    for i in 0..100 {
        data.extend_from_slice(format!("{{\"id\":{}}}\n", i).as_bytes());
    }

    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    let result = input.tail(10, Delimiter::Json);
    assert!(result.is_ok());
}

#[test]
fn test_input_tail_json_with_trailing_whitespace() {
    let data = b"{\"a\":1}  \n{\"b\":2}\t\n{\"c\":3} \t \n{\"d\":4}\n";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let reference = InputReference::Stdin;
    let input = Input::new(reference, stream);

    let input = input.tail(2, Delimiter::Json).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, b"{\"c\":3} \t \n{\"d\":4}\n");
}

#[test]
fn test_block_entry_methods() {
    use crate::scanning::Delimiter;

    let data = include_bytes!("testdata/two_messages.jsonl");
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let indexer = Indexer::<LocalFileSystem>::new(1, PathBuf::new(), IndexerSettings::with_fs(LocalFileSystem));
    let input = IndexedInput::from_stream(InputReference::Stdin, stream, Delimiter::Newline, &indexer).unwrap();

    let blocks = input.into_blocks().collect_vec();
    assert!(!blocks.is_empty());

    // Test entries_valid method - should have at least one valid entry across all blocks
    let total_valid: u64 = blocks.iter().map(|b| b.entries_valid()).sum();
    assert!(total_valid > 0);
}

#[test]
fn test_indexed_input_with_json_delimiter() {
    use std::io::Cursor;

    let data = b"{\"a\":1}\n{\"b\":2}\n{\"c\":3}";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let indexer = Indexer::<LocalFileSystem>::new(1, PathBuf::new(), IndexerSettings::with_fs(LocalFileSystem));
    let input = IndexedInput::from_stream(InputReference::Stdin, stream, Delimiter::Json, &indexer).unwrap();

    let blocks = input.into_blocks().collect_vec();
    assert!(!blocks.is_empty());

    // Should successfully parse with JSON delimiter - verify we can iterate entries
    let total_entries: usize = blocks
        .into_iter()
        .map(|block| block.into_entries().unwrap().count())
        .sum();
    assert!(total_entries > 0);
}

#[test]
fn test_indexed_input_with_auto_delimiter() {
    use std::io::Cursor;

    // Multi-line entries with continuation characters
    let data = b"line1\n  continued\nline2\n}also continued\nline3";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let indexer = Indexer::<LocalFileSystem>::new(1, PathBuf::new(), IndexerSettings::with_fs(LocalFileSystem));
    let input =
        IndexedInput::from_stream(InputReference::Stdin, stream, Delimiter::PrettyCompatible, &indexer).unwrap();

    let blocks = input.into_blocks().collect_vec();
    assert!(!blocks.is_empty());

    // Should successfully parse with Auto delimiter - verify we can iterate entries
    let total_entries: usize = blocks
        .into_iter()
        .map(|block| block.into_entries().unwrap().count())
        .sum();
    assert!(total_entries > 0);
}

#[test]
fn test_block_entry_empty() {
    use std::io::Cursor;

    let data = b"\n\n";
    let stream = Stream::RandomAccess(Box::new(Cursor::new(data)));
    let indexer = Indexer::<LocalFileSystem>::new(1, PathBuf::new(), IndexerSettings::with_fs(LocalFileSystem));
    let input = IndexedInput::from_stream(InputReference::Stdin, stream, Delimiter::Newline, &indexer).unwrap();

    let blocks = input.into_blocks().collect_vec();
    assert!(!blocks.is_empty());

    // Should be able to iterate entries even for empty/invalid input - verify it doesn't panic
    for block in blocks {
        let _entries = block.into_entries().unwrap().collect_vec();
    }
}

#[test]
fn test_input_descriptor_from() {
    let expected = |index, name: &str| InputDescriptor {
        index,
        name: name.into(),
    };

    assert_eq!(InputDescriptor::from((1, "a.log".to_owned())), expected(1, "a.log"));

    let inputs = [
        InputReference::File(InputPath::ephemeral("a.log".into())),
        InputReference::Stdin,
    ];
    assert_eq!(
        inputs.iter().enumerate().map(InputDescriptor::from).collect_vec(),
        vec![expected(0, "a.log"), expected(1, "<stdin>")]
    );
}

#[test]
fn test_input_holder_of_stdin_follows_stdin() {
    let holder = InputHolder::new(InputReference::Stdin, None);
    let (_, following) = holder.into_follow(0, Delimiter::default()).unwrap();
    assert!(matches!(following, Following::Stdin));
}

#[test]
fn test_input_reference_follow_error_tells_the_input() {
    let reference = InputReference::File(InputPath::ephemeral("a.log".into()));
    let err = reference.follow_error(&io::Error::new(io::ErrorKind::PermissionDenied, "denied"));
    assert_eq!(err.kind(), io::ErrorKind::PermissionDenied);
    assert_eq!(
        err.to_string(),
        format!("failed to follow {}: denied", reference.description())
    );
}

// A whitespace-only line is an entry of its own wherever it is in the file, also past the first block read from its end
// (spec 006, Auto-Detection).
#[rstest::rstest]
#[case::small(0)]
#[case::large(100_000)]
fn test_input_tail_with_auto_delimiter_and_whitespace_only_line(#[case] prefix: usize) {
    let mut data = b"msg=x\n".repeat(prefix / 6);
    data.extend_from_slice(b"msg=a\n   \nmsg=b\n");
    let input = Input::new(InputReference::Stdin, Stream::RandomAccess(Box::new(Cursor::new(data))));

    let input = input.tail(2, Delimiter::PrettyCompatible).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, b"   \nmsg=b\n");
}

// A block read from the end of the file can start in the indentation of a line that continues an entry,
// which then must not count as a whitespace-only line of its own (spec 006, Auto-Detection).
#[test]
fn test_input_tail_with_auto_delimiter_and_block_starting_in_indentation() {
    const BLOCK: usize = Input::TAIL_BLOCK_SIZE;
    let head = b"msg=p\n{\n ";
    let mut block = b"  \"k\": 1\n}\nmsg=xxxxxx\n".to_vec();
    let lines = (BLOCK - block.len()) / 6;
    block.extend_from_slice(&b"msg=x\n".repeat(lines));
    assert_eq!(block.len(), BLOCK);
    let data = [&head[..], &block].concat();
    let input = Input::new(
        InputReference::Stdin,
        Stream::RandomAccess(Box::new(Cursor::new(data.clone()))),
    );

    let input = input.tail(lines as u64 + 2, Delimiter::PrettyCompatible).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, &data[6..]);
}

// A block read from the end of the file can start in the whitespace between objects in an array,
// which then must not count as a boundary between two JSON entries, so that the last `--tail` entries are
// whole entries (spec 011, FR-008).
#[test]
fn test_input_tail_with_json_delimiter_and_block_starting_in_array() {
    const BLOCK: usize = Input::TAIL_BLOCK_SIZE;
    let head = br#"{"a":[{"x":1},"#;
    let entry = b"{\"m\":1}\n";
    let object = |pad: usize| format!("\n{{\"y\":\"{}\"}}]}}\n", "z".repeat(pad)).into_bytes();
    let mut block = object((BLOCK - object(0).len()) % entry.len());
    let entries = (BLOCK - block.len()) / entry.len();
    block.extend_from_slice(&entry.repeat(entries));
    assert_eq!(block.len(), BLOCK);
    let data = [&head[..], &block].concat();
    let input = Input::new(
        InputReference::Stdin,
        Stream::RandomAccess(Box::new(Cursor::new(data.clone()))),
    );

    let input = input.tail(entries as u64 + 1, Delimiter::Json).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, data);
}

// A gap between two JSON entries holding a blank line is one boundary between them, wherever it is in the file.
// The last `--tail` entries are counted by these boundaries (spec 011, FR-008).
#[rstest::rstest]
#[case::small(10, false)]
#[case::large(20_000, false)]
#[case::small_trailing_blank_line(10, true)]
#[case::large_trailing_blank_line(20_000, true)]
fn test_input_tail_with_json_delimiter_and_blank_lines(#[case] entries: usize, #[case] trailing_blank_line: bool) {
    let mut data = Vec::new();
    for i in 0..entries {
        if i != 0 {
            data.extend_from_slice(b"\n\n");
        }
        data.extend_from_slice(format!("{{\"i\":{i:06}}}").as_bytes());
    }
    data.extend_from_slice(if trailing_blank_line { b"\n\n" } else { b"\n" });
    let input = Input::new(
        InputReference::Stdin,
        Stream::RandomAccess(Box::new(Cursor::new(data.clone()))),
    );

    let input = input.tail(3, Delimiter::Json).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    let n = entries - 3;
    let expected = format!("{{\"i\":{n:06}}}\n\n{{\"i\":{:06}}}\n\n{{\"i\":{:06}}}", n + 1, n + 2);
    assert_eq!(
        String::from_utf8(buf).unwrap(),
        expected + if trailing_blank_line { "\n\n" } else { "\n" }
    );
}

// A JSON entry larger than a block read from the end of the file is found whole, so that `--tail` shows it, and the
// entry before it, instead of reading the same block over and over (spec 011, FR-008).
#[rstest::rstest]
#[case::no_newline("")]
#[case::newline("\n")]
#[case::spaces_and_newline("  \n")]
fn test_input_tail_with_json_delimiter_and_entry_larger_than_block(#[case] suffix: &str, #[values(1, 2)] entries: u64) {
    let first = b"{\"m\":0}\n";
    let mut large = b"{\"a\":[".to_vec();
    while large.len() <= Input::TAIL_BLOCK_SIZE {
        large.extend_from_slice(b"{\"b\":1},");
    }
    large.extend_from_slice(b"{\"b\":1}]}");
    large.extend_from_slice(suffix.as_bytes());
    let data = [&first[..], &large].concat();

    let reader = LimitedReader {
        inner: Cursor::new(data.clone()),
        limit: 4 * data.len(),
    };
    let input = Input::new(InputReference::Stdin, Stream::RandomAccess(Box::new(reader)));
    let input = input.tail(entries, Delimiter::Json).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, if entries == 1 { large } else { data });
}

// The last `--tail` entries do not depend on where the edges of the blocks that the input is read backwards in fall,
// so every block size finds the entries that one block holding all of the input finds (spec 011, FR-008).
#[rstest::rstest]
#[case::auto_indented_line(Delimiter::PrettyCompatible, b"msg=p\n{\n   \"msg\": \"obj\"\n}\nmsg=x\nmsg=y\n")]
#[case::auto_whitespace_only_line(Delimiter::PrettyCompatible, b"a\n      \nb\n   \t \n")]
#[case::auto_whitespace_only_line_crlf(Delimiter::PrettyCompatible, b"a\r\n    \r\nb\r\n \r\r\nc\r\n")]
#[case::auto_indented_text(Delimiter::PrettyCompatible, b"a\n     x\n\tx\nb\n")]
#[case::auto_cr_inside_line(Delimiter::PrettyCompatible, b"a\n \r x\n \r\r\nb\r\n")]
#[case::auto_close(Delimiter::PrettyCompatible, b"{\n  \"a\": 1\n}\n}\nb\n")]
#[case::auto_trailing_whitespace(Delimiter::PrettyCompatible, b"a\nb\n     ")]
#[case::json_newline_after_object(Delimiter::Json, b"{\"m\":0}\n{\"a\":\"xxxxxxxx\"}\n")]
#[case::json_whitespace_between_objects(Delimiter::Json, b"{\"m\":0}\n{\"m\":1}       \n   {\"z\":1}\n")]
#[case::json_text_after_object(Delimiter::Json, b"{\"a\":1}\ngarbage\n{\"b\":2}\n")]
#[case::json_nested(Delimiter::Json, b"{\"a\":[{},\n  {}]}\n{\"b\":{\n}}\n,\n{}\n")]
#[case::json_crlf(Delimiter::Json, b"{\"a\":1}\r\n\r\n{\"b\":2}\r\n  {}")]
#[case::str(Delimiter::from("<>"), b"a<>bb<><>c<>")]
#[case::str_overlapping(Delimiter::from("aa"), b"xaaayaa aaaa")]
#[case::newline_crlf(Delimiter::Newline, b"a\r\nb\r\n\r\nc")]
fn test_input_tail_with_any_block_size(
    #[case] delimiter: Delimiter,
    #[case] data: &[u8],
    #[values(1, 2, 3, 4, 5, 6)] entries: u64,
    #[values(1, 2, 3, 5, 8)] block: usize,
) {
    let position = |block: usize| {
        Input::tail_position_in_blocks(&mut Cursor::new(data), entries, delimiter.clone(), &mut vec![0; block]).unwrap()
    };

    assert_eq!(position(block), position(data.len()));
}

// A whitespace-only line that ends the file without a trailing newline is an entry of its own, as it is when reading
// the file forwards, so the last `--tail` entries start with the record before it (spec 006, Auto-Detection).
#[test]
fn test_input_tail_with_auto_delimiter_and_whitespace_only_line_at_end() {
    let input = Input::new(
        InputReference::Stdin,
        Stream::RandomAccess(Box::new(Cursor::new(b"msg=x\nmsg=a\n   ".to_vec()))),
    );

    let input = input.tail(2, Delimiter::PrettyCompatible).unwrap();
    let mut buf = Vec::new();
    input.stream.into_sequential().read_to_end(&mut buf).unwrap();

    assert_eq!(buf, b"msg=a\n   ");
}
