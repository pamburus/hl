use std::{
    collections::VecDeque,
    io::{BufReader, Write},
};

use rstest::rstest;

use super::*;

/// A live input, which returns one chunk per read, and fails when read past them, as an input with no more data yet
/// would block.
struct LiveInput {
    chunks: Vec<io::Result<Vec<u8>>>,
}

impl LiveInput {
    fn new<'a>(chunks: impl IntoIterator<Item = &'a [u8]>) -> BufReader<Self> {
        Self::with_results(chunks.into_iter().map(|chunk| Ok(chunk.to_vec())))
    }

    fn with_results(chunks: impl IntoIterator<Item = io::Result<Vec<u8>>>) -> BufReader<Self> {
        let mut chunks: Vec<_> = chunks.into_iter().collect();
        chunks.reverse();
        BufReader::new(Self { chunks })
    }
}

impl Read for LiveInput {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        match self.chunks.pop() {
            Some(Ok(chunk)) => {
                buf[..chunk.len()].copy_from_slice(&chunk);
                Ok(chunk.len())
            }
            Some(Err(e)) => Err(e),
            None => panic!("read past the data of a live input"),
        }
    }
}

/// An input that holds its chunks in its buffer, as a `BufRead` does, and fails to fill it once, at the given call.
struct FailingBuffer {
    chunks: VecDeque<Vec<u8>>,
    calls: usize,
    fail_at: usize,
}

impl FailingBuffer {
    fn new<'a>(chunks: impl IntoIterator<Item = &'a [u8]>, fail_at: usize) -> Self {
        let chunks = chunks.into_iter().map(<[u8]>::to_vec).collect();
        Self {
            chunks,
            calls: 0,
            fail_at,
        }
    }
}

impl Read for FailingBuffer {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let data = self.fill_buf()?;
        let n = data.len().min(buf.len());
        buf[..n].copy_from_slice(&data[..n]);
        self.consume(n);
        Ok(n)
    }
}

impl BufRead for FailingBuffer {
    fn fill_buf(&mut self) -> io::Result<&[u8]> {
        self.calls += 1;
        if self.calls == self.fail_at {
            return Err(io::Error::other("failed"));
        }
        while self.chunks.front().is_some_and(Vec::is_empty) {
            self.chunks.pop_front();
        }
        Ok(self.chunks.front().map_or(&[][..], Vec::as_slice))
    }

    fn consume(&mut self, n: usize) {
        if let Some(chunk) = self.chunks.front_mut() {
            chunk.drain(..n);
        }
    }
}

fn bzip2(data: &[u8]) -> Vec<u8> {
    let mut encoder = bzip2::write::BzEncoder::new(Vec::new(), bzip2::Compression::fast());
    encoder.write_all(data).unwrap();
    encoder.finish().unwrap()
}

fn gzip(data: &[u8]) -> Vec<u8> {
    let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
    encoder.write_all(data).unwrap();
    encoder.finish().unwrap()
}

fn zlib(data: &[u8]) -> Vec<u8> {
    let mut encoder = flate2::write::ZlibEncoder::new(Vec::new(), flate2::Compression::fast());
    encoder.write_all(data).unwrap();
    encoder.finish().unwrap()
}

fn xz(data: &[u8]) -> Vec<u8> {
    let mut encoder = liblzma::write::XzEncoder::new(Vec::new(), 1);
    encoder.write_all(data).unwrap();
    encoder.finish().unwrap()
}

/// `ok\n` as a zstd frame, as `zstd --no-check` writes it.
const ZSTD_OK: &[u8] = &[0x28, 0xb5, 0x2f, 0xfd, 0x00, 0x58, 0x19, 0x00, 0x00, 0x6f, 0x6b, 0x0a];

// ---

/// A short first entry of a live input is returned without reading past it, also when it comes in parts that may be
/// the start of compressed data.
#[rstest]
#[case::one_read(&["ok\n"], "ok\n")]
#[case::one_byte(&["o"], "o")]
#[case::prefix_of_magic_first(&["BZ", "\n"], "BZ\n")]
#[case::zlib_cmf_first(&["x", "\n"], "x\n")]
fn test_short_first_entry_of_live_input(#[case] chunks: &[&str], #[case] expected: &str) {
    let mut decoder = AnyDecoder::new(LiveInput::new(chunks.iter().map(|chunk| chunk.as_bytes())));
    let mut data = Vec::new();
    while data.len() < expected.len() {
        let mut buf = [0; 16];
        let n = decoder.read(&mut buf).unwrap();
        data.extend_from_slice(&buf[..n]);
    }
    assert_eq!(data, expected.as_bytes());
}

/// The first read returns the bytes read for detection together with the rest of the data that came with them, as
/// reading the input as is would, so a live input is not split where detection stopped.
#[rstest]
#[case::one_read(&["x\n  continued\n"], "x\n  continued\n")]
#[case::detected_in_second_read(&["x", "\n  continued\n"], "x\n  continued\n")]
#[case::detected_in_first_read(&["{\"msg\":\"ok\"}\n"], "{\"msg\":\"ok\"}\n")]
fn test_first_read_of_live_input(#[case] chunks: &[&str], #[case] expected: &str) {
    let mut decoder = AnyDecoder::new(LiveInput::new(chunks.iter().map(|chunk| chunk.as_bytes())));
    let mut buf = [0; 64];
    let n = decoder.read(&mut buf).unwrap();
    assert_eq!(&buf[..n], expected.as_bytes());
}

/// A vectored read returns the bytes read for detection together with the rest of the data that came with them.
#[test]
fn test_read_vectored_of_live_input() {
    let mut decoder = AnyDecoder::new(LiveInput::new(["x".as_bytes(), b"\n  continued\n"]));
    let (mut empty, mut buf) = ([0; 0], [0; 64]);
    let n = decoder
        .read_vectored(&mut [io::IoSliceMut::new(&mut empty), io::IoSliceMut::new(&mut buf)])
        .unwrap();
    assert_eq!(&buf[..n], b"x\n  continued\n");
}

/// Reads smaller than the bytes read for detection return them in turn, followed by the rest of the input.
#[test]
fn test_small_reads_of_live_input() {
    let mut decoder = AnyDecoder::new(LiveInput::new(["BZ".as_bytes(), b"\nrest"]));
    let mut data = Vec::new();
    while data.len() < b"BZ\nrest".len() {
        let mut buf = [0; 1];
        let n = decoder.read(&mut buf).unwrap();
        data.extend_from_slice(&buf[..n]);
    }
    assert_eq!(data, b"BZ\nrest");
}

/// An input that is not compressed is read as is, with the format detected as verbatim, whatever its length.
#[rstest]
#[case::empty(b"")]
#[case::short(b"ok\n")]
#[case::long(b"{\"msg\":\"hello\"}\n")]
#[case::longest_magic_not_completed(b"\xfd7zXZ1\n")]
fn test_verbatim_input(#[case] input: &[u8]) {
    let mut decoder = AnyDecoder::new(BufReader::new(input));
    assert_eq!(decoder.kind().unwrap(), Format::Verbatim);
    let mut data = Vec::new();
    decoder.read_to_end(&mut data).unwrap();
    assert_eq!(data, input);
}

/// An input compressed in any format that deko detects is decoded.
#[rstest]
#[case::gzip(gzip(b"ok\n"), Format::Gz)]
#[case::bzip2(bzip2(b"ok\n"), Format::Bz)]
#[case::zlib(zlib(b"ok\n"), Format::Zlib)]
#[case::xz(xz(b"ok\n"), Format::Xz)]
#[case::zstd(ZSTD_OK.to_vec(), Format::Zstd)]
fn test_compressed_input(#[case] input: Vec<u8>, #[case] format: Format) {
    let mut decoder = AnyDecoder::new(BufReader::new(&input[..]));
    assert_eq!(decoder.kind().unwrap(), format);
    let mut data = Vec::new();
    decoder.read_to_end(&mut data).unwrap();
    assert_eq!(data, b"ok\n");
}

/// The rest of the input after the compressed data is left to be read from it.
#[test]
fn test_rest_after_compressed_input() {
    let mut input = bzip2(b"ok\n");
    input.extend_from_slice(b"rest");
    let mut decoder = AnyDecoder::new(BufReader::new(&input[..]));
    let mut data = Vec::new();
    decoder.read_to_end(&mut data).unwrap();
    assert_eq!(data, b"ok\n");
    let mut rest = Vec::new();
    decoder.get_mut().read_to_end(&mut rest).unwrap();
    assert_eq!(rest, b"rest");
}

/// Vectored reads return the same data as other reads, from an input that is compressed or not.
#[rstest]
#[case::verbatim(b"ok\n".to_vec())]
#[case::compressed(bzip2(b"ok\n"))]
fn test_read_vectored(#[case] input: Vec<u8>) {
    let mut decoder = AnyDecoder::new(BufReader::new(&input[..]));
    let mut data: Vec<u8> = Vec::new();
    loop {
        let (mut first, mut second) = ([0; 2], [0; 16]);
        let n = decoder
            .read_vectored(&mut [io::IoSliceMut::new(&mut first), io::IoSliceMut::new(&mut second)])
            .unwrap();
        if n == 0 {
            break;
        }
        data.extend(first.iter().chain(&second).take(n).copied());
    }
    assert_eq!(data, b"ok\n");
}

/// The input is returned as is before the format is detected and after it is detected as verbatim.
#[test]
fn test_get_mut_of_verbatim_input() {
    let mut decoder = AnyDecoder::new(BufReader::new(&b"ok\nrest"[..]));
    assert_eq!(decoder.get_mut().fill_buf().unwrap(), b"ok\nrest");
    let mut buf = [0; 3];
    decoder.read_exact(&mut buf).unwrap();
    assert_eq!(&buf, b"ok\n");
    let mut rest = Vec::new();
    decoder.get_mut().read_to_end(&mut rest).unwrap();
    assert_eq!(rest, b"rest");
}

/// A read that is interrupted during detection is retried, and one that fails keeps the bytes read before it, so the
/// next read goes on from them.
#[test]
fn test_errors_during_detection() {
    let mut decoder = AnyDecoder::new(LiveInput::with_results([
        Ok(b"B".to_vec()),
        Err(io::ErrorKind::Interrupted.into()),
        Err(io::Error::other("failed")),
        Ok(b"Z\n".to_vec()),
    ]));
    let mut buf = [0; 16];
    assert_eq!(decoder.read(&mut buf).unwrap_err().to_string(), "failed");
    let n = decoder.read(&mut buf).unwrap();
    assert_eq!(&buf[..n], b"BZ\n");
}

/// A read that fails to get the rest of the data that came with the bytes read for detection leaves them to the next
/// read.
#[test]
fn test_error_after_detection() {
    let mut decoder = AnyDecoder::new(FailingBuffer::new(["x".as_bytes(), b"\n rest"], 3));
    let mut buf = [0; 16];
    assert_eq!(decoder.read(&mut buf).unwrap_err().to_string(), "failed");
    let n = decoder.read(&mut buf).unwrap();
    assert_eq!(&buf[..n], b"x\n rest");
}

/// Detection needs more bytes only while they may still be the start of magic bytes of a format.
#[rstest]
#[case::empty(b"", true)]
#[case::gzip_start(b"\x1f", true)]
#[case::zlib_cmf(b"x", true)]
#[case::bzip2_start(b"BZ", true)]
#[case::xz_start(b"\xfd7zX", true)]
#[case::plain_byte(b"o", false)]
#[case::plain(b"ok\n", false)]
#[case::bzip2(b"BZh", false)]
#[case::zlib_header(b"x\x9c", false)]
#[case::max_length(b"\xfd7zXZ\0", false)]
fn test_needs_more_magic(#[case] prefix: &[u8], #[case] expected: bool) {
    assert_eq!(needs_more_magic(prefix), expected);
}

/// The bytes that deko detects as the start of a compressed stream.
#[rstest]
#[case::xz(b"\xfd7zXZ\0", true)]
#[case::zstd(b"\x28\xb5\x2f\xfd", true)]
#[case::gzip(b"\x1f\x8b\x08", true)]
#[case::bzip2(b"BZh", true)]
#[case::zlib(b"x\x9c", true)]
#[case::plain(b"ok\n", false)]
#[case::zlib_cmf_only(b"x", false)]
#[case::zlib_cmf_bad_check(b"x\x9d", false)]
fn test_may_be_compressed(#[case] prefix: &[u8], #[case] expected: bool) {
    assert_eq!(may_be_compressed(prefix), expected);
}
