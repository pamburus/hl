use std::io::{self, Cursor, Read};
use std::sync::Arc;

use rstest::rstest;

use super::json::JsonDelimitSearcher;
use super::*;

struct FailingReader;

impl Read for FailingReader {
    fn read(&mut self, _buf: &mut [u8]) -> io::Result<usize> {
        Err(io::Error::other("read error"))
    }
}

/// Delivers each of its chunks in a read of its own, as a pipe does with data written in parts, and then fails, so that
/// a scanner that reads after the last chunk before returning what it holds is caught. A chunk larger than the space
/// left in the buffer is delivered in as many reads as it takes, as a pipe does.
struct ChunkedReader(VecDeque<&'static [u8]>);

impl Read for ChunkedReader {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let chunk = self
            .0
            .pop_front()
            .ok_or_else(|| io::Error::other("read after the last chunk"))?;
        let (head, tail) = chunk.split_at(chunk.len().min(buf.len()));
        buf[..head.len()].copy_from_slice(head);
        if !tail.is_empty() {
            self.0.push_front(tail);
        }
        Ok(head.len())
    }
}

/// Checks that the first segments the auto delimiter gives for `chunks`, read one by one, hold the `expected` data.
fn assert_auto_chunked_segments(chunks: &[&'static str], live: bool, expected: &[&str]) {
    let scanner = Scanner::new(Arc::new(SegmentBufFactory::new(1024)), Delimiter::PrettyCompatible);
    let mut stream = ChunkedReader(chunks.iter().map(|chunk| chunk.as_bytes()).collect());
    let items = scanner.items(&mut stream);
    let items = if live { items.live() } else { items };
    let data: Vec<_> = items
        .take(expected.len())
        .map(|segment| segment.unwrap().data().to_vec())
        .collect();
    let expected: Vec<_> = expected.iter().map(|entry| entry.as_bytes()).collect();
    assert_eq!(data, expected);
}

/// Checks that `input`, read with `delimiter` in parts of 8 bytes and joined into segments of up to 64 bytes, gives
/// complete segments with the `expected` data.
fn assert_jumbo_segments(delimiter: Delimiter, input: &str, expected: &[&str]) {
    let scanner = Scanner::new(Arc::new(SegmentBufFactory::new(8)), delimiter);
    let joined = scanner
        .items(&mut Cursor::new(input.as_bytes()))
        .with_max_segment_size(64)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    let expected: Vec<_> = expected
        .iter()
        .map(|entry| Segment::Complete(entry.as_bytes().into()))
        .collect();
    assert_eq!(joined, expected);
}

#[test]
fn test_empty() {
    let searcher = b'/'.into_searcher();
    let buf = b"";
    let mut iter = searcher.split(buf);

    assert_eq!(iter.next(), None);
}

#[test]
fn test_delimiter_json_into_searcher() {
    let delimiter = Delimiter::Json;
    let searcher = delimiter.into_searcher();
    let buf = b"{\"a\":1}\n{\"b\":2}";
    let result = searcher.search_l(buf, false);
    assert_eq!(result, Some(7..8));

    let pm = searcher.partial_match_r(b"}  ");
    assert_eq!(pm, Some(1));

    let pm = searcher.partial_match_l(b"  {");
    assert_eq!(pm, Some(2));
}

#[test]
fn test_delimiter_json_partial_match_l_via_arc() {
    let searcher = Delimiter::Json.into_searcher();
    let buf = b"  {";
    let result = searcher.partial_match_l(buf);
    assert_eq!(result, Some(2));
}

#[test]
fn test_scanner_with_json_delimiter() {
    let factory = Arc::new(SegmentBufFactory::new(1024));
    let scanner = Scanner::new(factory, Delimiter::Json);

    let data = b"{\"a\":1}\n{\"b\":2}\n";
    let mut stream = Cursor::new(data);

    let items: Vec<_> = scanner.items(&mut stream).collect::<Result<Vec<_>, _>>().unwrap();
    assert_eq!(items.len(), 2);
}

/// A record at the end of what a live stream has delivered so far is returned before more is read, also with a
/// delimiter that otherwise waits for what comes next, as more may come much later.
#[rstest]
fn test_live_scanner_returns_entry_before_reading_more(
    #[values(Delimiter::Json, Delimiter::PrettyCompatible)] delimiter: Delimiter,
) {
    let scanner = Scanner::new(Arc::new(SegmentBufFactory::new(1024)), delimiter);
    let data = b"{\"a\":1}\n";
    let mut stream = Cursor::new(data).chain(FailingReader);

    let first = scanner.items(&mut stream).live().next().unwrap().unwrap();
    assert!(
        matches!(first, Segment::Complete(_)),
        "the record was not returned whole"
    );
    assert_eq!(first.data(), data);
}

/// A record that reaches a live stream in several reads is one entry once its delimiter arrives, also when a read ends
/// inside the indentation of a continuation line (spec 011, FR-030).
#[test]
fn test_live_scanner_joins_record_split_inside_indentation() {
    let scanner = Scanner::new(Arc::new(SegmentBufFactory::new(1024)), Delimiter::PrettyCompatible);
    let mut stream = Cursor::new(&b"{\n  "[..]).chain(Cursor::new(&b"\"a\":1\n}\n"[..]));

    let first = scanner.items(&mut stream).live().next().unwrap().unwrap();
    assert_eq!(first.data(), b"{\n  \"a\":1\n}\n");
}

/// A large JSON entry whose last part reaches a live stream after the ones before is returned once its closing `}` and
/// line break arrive, before more is read, as more may come much later.
#[test]
fn test_live_scanner_returns_large_json_entry_before_reading_more() {
    let scanner = Scanner::new(Arc::new(SegmentBufFactory::new(4)), Delimiter::Json);
    let data = b"{\"abc\":1}\n";
    let mut stream = Cursor::new(data).chain(FailingReader);

    let first = scanner
        .items(&mut stream)
        .live()
        .with_max_segment_size(64)
        .next()
        .unwrap()
        .unwrap();
    assert_eq!(first, Segment::Complete(data.into()));
}

/// A large record whose part on a live stream ends inside the indentation of a continuation line is one entry once its
/// delimiter arrives (spec 011, FR-030).
#[test]
fn test_live_scanner_joins_large_record_split_inside_indentation() {
    let scanner = Scanner::new(Arc::new(SegmentBufFactory::new(4)), Delimiter::PrettyCompatible);
    let mut stream = Cursor::new(&b"abcde\n "[..]).chain(Cursor::new(&b" x\ny\n"[..]));

    let first = scanner
        .items(&mut stream)
        .live()
        .with_max_segment_size(64)
        .next()
        .unwrap()
        .unwrap();
    assert_eq!(first, Segment::Complete(b"abcde\n  x\n".into()));
}

/// A live stream is not split where a read fills the buffer, as more of the record may follow at once.
#[test]
fn test_live_scanner_does_not_split_at_full_buffer() {
    let data = b"{\"a\":{\"b\":1}\n}\n";
    let inner = b"{\"a\":{\"b\":1}\n".len();
    let scanner = Scanner::new(Arc::new(SegmentBufFactory::new(inner)), Delimiter::Json);
    let mut stream = Cursor::new(data);

    let first = scanner.items(&mut stream).live().next().unwrap().unwrap();
    assert!(matches!(first, Segment::Incomplete(..)), "split at {:?}", first.data());
}

/// A pretty-printed JSON object whose read ends at the line break after its opening line or after an indented line is
/// one entry, as when it is read at once, see spec 006, Auto-Detection.
#[rstest]
#[case::open_line(&["{\n", "  \"a\": 1\n}\n"], &["{\n  \"a\": 1\n}\n"])]
#[case::field(&["{\n  \"a\": 1\n", "}\n"], &["{\n  \"a\": 1\n}\n"])]
#[case::each_line(&["{\n", "  \"a\": 1,\n", "  \"b\": {\n", "    \"c\": 2\n", "  }\n", "}\n"], &["{\n  \"a\": 1,\n  \"b\": {\n    \"c\": 2\n  }\n}\n"])]
#[case::after_entry(&["x\n{\n  \"a\": 1\n", "}\n"], &["x\n", "{\n  \"a\": 1\n}\n"])]
#[case::crlf(&["{\r", "\n  \"a\": 1\r\n", "}\r\n"], &["{\r\n  \"a\": 1\r\n}\r\n"])]
fn test_auto_scanner_joins_object_read_by_lines(
    #[case] chunks: &[&'static str],
    #[case] expected: &[&str],
    #[values(false, true)] live: bool,
) {
    assert_auto_chunked_segments(chunks, live, expected);
}

/// A pretty-printed JSON object whose read fills the buffer and ends at the line break after an indented line is one
/// entry, joined from its parts, see spec 006, Auto-Detection.
#[rstest]
fn test_auto_scanner_joins_object_filling_buffer(#[values(false, true)] live: bool) {
    let head = b"{\n  \"a\": 1\n";
    let scanner = Scanner::new(
        Arc::new(SegmentBufFactory::new(head.len())),
        Delimiter::PrettyCompatible,
    );
    let mut stream = Cursor::new(&head[..]).chain(Cursor::new(&b"}\n"[..]));
    let items = scanner.items(&mut stream);
    let items = if live { items.live() } else { items };
    let segments = items.with_max_segment_size(64).collect::<Result<Vec<_>>>().unwrap();
    assert_eq!(segments, [Segment::Complete(b"{\n  \"a\": 1\n}\n".into())]);
}

/// An entry whose read ends at a line break is returned before more is read, unless it is a pretty-printed JSON
/// object that goes on, also for an indented line, see spec 006, Auto-Detection.
#[rstest]
#[case::json_line("{\"a\":1}\n")]
#[case::closed_object("{\n  \"a\": 1\n}\n")]
#[case::indented_text("Error\n  at foo()\n")]
#[case::json_line_with_indented_text("{\"a\":1}\n  at foo()\n")]
#[case::closed_object_with_indented_text("{\n  \"a\": 1\n}\n  at foo()\n")]
#[case::text_ending_with_brace("fn main() {\n")]
fn test_auto_scanner_returns_entry_before_reading_more(#[case] chunk: &'static str, #[values(false, true)] live: bool) {
    assert_auto_chunked_segments(&[chunk], live, &[chunk]);
}

#[test]
fn test_delimiter_char_into_searcher() {
    let delimiter = Delimiter::Char('|');
    let searcher = delimiter.into_searcher();
    let buf = b"a|b|c";
    let result = searcher.search_l(buf, false);
    assert_eq!(result, Some(1..2));
}

#[test]
fn test_arc_searcher_partial_match_l() {
    fn call_partial_match_l(searcher: &Arc<dyn Search>, buf: &[u8]) -> Option<usize> {
        searcher.partial_match_l(buf)
    }

    let searcher = Delimiter::Json.into_searcher();
    let result = call_partial_match_l(&searcher, b"  {");
    assert_eq!(result, Some(2));
}

/// A boxed or shared searcher finds what the searcher in it finds.
#[rstest]
#[case::search_r(|s: &dyn Search, buf: &[u8]| s.search_r(buf, false).map(|r| r.start), b"{\"a\":1}\n{\"b\":2}\n{", Some(15))]
#[case::search_r_within(|s: &dyn Search, buf: &[u8]| s.search_r_within(buf, false, &Lookahead::End).map(|r| r.start), b"{\"a\":1}\n{\"b\":2}", Some(7))]
#[case::lookahead(|s: &dyn Search, buf: &[u8]| s.search_r_within(b"{}", false, &s.lookahead(buf, &Lookahead::End)).map(|r| r.start), b"\n{}", Some(2))]
#[case::search_l(|s: &dyn Search, buf: &[u8]| s.search_l(buf, false).map(|r| r.start), b"{\"a\":1}\n{\"b\":2}", Some(7))]
#[case::search_l_within(|s: &dyn Search, buf: &[u8]| s.search_l_within(buf, true, false).map(|r| r.start), b"{\"a\":1}\n", None)]
#[case::start_after(|s: &dyn Search, buf: &[u8]| Some(usize::from(s.start_after(buf, true))), b"[", Some(0))]
#[case::search_l_after(|s: &dyn Search, buf: &[u8]| s.search_l_after(buf, Start::AfterLineBreak, false).map(|r| r.start), b"{}", Some(0))]
#[case::context_after(|s: &dyn Search, buf: &[u8]| Some(usize::from(s.context_after(buf, Start::Allowed) == Start::AfterLineBreak)), b"x\n", Some(1))]
#[case::extends_partial_match(|s: &dyn Search, buf: &[u8]| s.extends_partial_match(buf).map(usize::from), b" ", Some(1))]
#[case::partial_match_r(|s: &dyn Search, buf: &[u8]| s.partial_match_r(buf), b"}  ", Some(1))]
#[case::partial_match_l(|s: &dyn Search, buf: &[u8]| s.partial_match_l(buf), b"  {", Some(2))]
fn test_box_searcher_forwards(
    #[case] call: fn(&dyn Search, &[u8]) -> Option<usize>,
    #[case] buf: &[u8],
    #[case] expected: Option<usize>,
) {
    let boxed: Box<dyn Search> = Box::new(JsonDelimitSearcher);
    let shared: Arc<dyn Search> = Arc::new(JsonDelimitSearcher);
    assert_eq!(call(&JsonDelimitSearcher, buf), expected);
    assert_eq!(call(&boxed, buf), expected);
    assert_eq!(call(&shared, buf), expected);
}

#[test]
fn test_only_delim() {
    let searcher = b'/'.into_searcher();
    let buf = b"/";
    let mut iter = searcher.split(buf);

    assert_eq!(iter.next(), Some(&b""[..]));
    assert_eq!(iter.next(), None);
}

#[test]
fn test_only_delim_auto() {
    let searcher = Newline.into_searcher();
    let buf = b"\n";
    let mut iter = searcher.split(buf);

    assert_eq!(iter.next(), Some(&b""[..]));
    assert_eq!(iter.next(), None);
}

#[test]
fn test_delim_combo_auto() {
    let searcher = Newline.into_searcher();
    let buf = b"a\n\r\nb\naaaa\n\r\nbbbb\n";
    let mut iter = searcher.split(buf);

    assert_eq!(iter.next(), Some(&b"a"[..]));
    assert_eq!(iter.next(), Some(&b""[..]));
    assert_eq!(iter.next(), Some(&b"b"[..]));
    assert_eq!(iter.next(), Some(&b"aaaa"[..]));
    assert_eq!(iter.next(), Some(&b""[..]));
    assert_eq!(iter.next(), Some(&b"bbbb"[..]));
    assert_eq!(iter.next(), None);
}

#[test]
fn test_no_delim() {
    let searcher = b'/'.into_searcher();
    let buf = b"some";
    let mut iter = searcher.split(buf);

    assert_eq!(iter.next(), Some(&b"some"[..]));
    assert_eq!(iter.next(), None);
}

#[test]
fn test_split_iter_byte() {
    let searcher = b'/'.into_searcher();
    let buf = b"test/token/";
    let mut iter = searcher.split(buf);

    assert_eq!(iter.next(), Some(&b"test"[..]));
    assert_eq!(iter.next(), Some(&b"token"[..]));
    assert_eq!(iter.next(), None);
}

#[test]
fn test_split_iter_substr() {
    let input = b"test/token/";

    let searcher = SubStrSearcher::new(b"t/");
    let mut iter = searcher.split(input);
    assert_eq!(iter.next(), Some(&b"tes"[..]));
    assert_eq!(iter.next(), Some(&b"token/"[..]));
    assert_eq!(iter.next(), None);

    let searcher = SubStrSearcher::new(b"/t");
    let mut iter = searcher.split(input);
    assert_eq!(iter.next(), Some(&b"test"[..]));
    assert_eq!(iter.next(), Some(&b"oken/"[..]));
    assert_eq!(iter.next(), None);
}

#[test]
fn test_substr_search_l() {
    let input = b"test/token/";

    let searcher = SubStrSearcher::new(b"t/");
    assert_eq!(searcher.search_l(input, false), Some(3..5));
    assert_eq!(searcher.search_l(input, true), Some(3..5));

    let searcher = SubStrSearcher::new(b"/t");
    assert_eq!(searcher.search_l(input, false), Some(4..6));
    assert_eq!(searcher.search_l(input, true), Some(4..6));

    let searcher = SubStrSearcher::new(b"n/");
    assert_eq!(searcher.search_l(input, false), Some(9..11));
    assert_eq!(searcher.search_l(input, true), Some(9..11));

    let searcher = SubStrSearcher::new(b"te");
    assert_eq!(searcher.search_l(input, false), Some(0..2));
    assert_eq!(searcher.search_l(input, true), Some(0..2));

    let searcher = SubStrSearcher::new(b"xt");
    assert_eq!(searcher.search_l(input, false), None);
    assert_eq!(searcher.search_l(input, true), None);

    let searcher = SubStrSearcher::new(b"/x");
    assert_eq!(searcher.search_l(input, false), None);
    assert_eq!(searcher.search_l(input, true), None);
}

#[test]
fn test_substr_search_r() {
    let input = b"test/token/";

    let searcher = SubStrSearcher::new(b"t/");
    assert_eq!(searcher.search_r(input, false), Some(3..5));
    assert_eq!(searcher.search_r(input, true), Some(3..5));

    let searcher = SubStrSearcher::new(b"/t");
    assert_eq!(searcher.search_r(input, false), Some(4..6));
    assert_eq!(searcher.search_r(input, true), Some(4..6));

    let searcher = SubStrSearcher::new(b"n/");
    assert_eq!(searcher.search_r(input, false), Some(9..11));
    assert_eq!(searcher.search_r(input, true), Some(9..11));

    let searcher = SubStrSearcher::new(b"te");
    assert_eq!(searcher.search_r(input, false), Some(0..2));
    assert_eq!(searcher.search_r(input, true), Some(0..2));

    let searcher = SubStrSearcher::new(b"xt");
    assert_eq!(searcher.search_r(input, false), None);
    assert_eq!(searcher.search_r(input, true), None);
}

// A delimiter that starts in the buffer and ends in the data after it is found, and the lookahead keeps only as many
// bytes as such a delimiter can reach.
#[rstest]
#[case::split(b"a<", b"->b", Some(1..4))]
#[case::split_late(b"a<-", b">b", Some(1..4))]
#[case::closer_to_end_first(b"<-<", b"->", Some(2..5))]
#[case::not_completed(b"a<", b"-b", None)]
#[case::after_too_short(b"a<", b"-", None)]
#[case::inside(b"<->a", b">", Some(0..3))]
#[case::nothing_after(b"a<-", b"", None)]
fn test_substr_search_r_within_lookahead(
    #[case] input: &[u8],
    #[case] after: &[u8],
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = SubStrSearcher::new(b"<->");
    let after = searcher.lookahead(after, &Lookahead::End);
    assert_eq!(searcher.search_r_within(input, false, &after), expected);
}

// A delimiter shorter than two bytes is never split by the end of the buffer, and an empty one is never found.
#[rstest]
#[case::empty(b"", b"abc", b"def", None)]
#[case::single(b"-", b"ab", b"-c", None)]
fn test_substr_search_r_within_lookahead_short(
    #[case] delimiter: &[u8],
    #[case] input: &[u8],
    #[case] after: &[u8],
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = SubStrSearcher::new(delimiter);
    let after = searcher.lookahead(after, &Lookahead::End);
    assert_eq!(searcher.search_r_within(input, false, &after), expected);
}

// The lookahead of the data after a buffer keeps up to one byte less than the delimiter, from the data and from what
// comes after it.
#[rstest]
#[case::long(b"abcd", b"", b"ab")]
#[case::short(b"a", b"bcd", b"ab")]
#[case::empty(b"", b"bcd", b"bc")]
fn test_substr_lookahead(#[case] buf: &[u8], #[case] after: &[u8], #[case] expected: &[u8]) {
    let searcher = SubStrSearcher::new(b"<->");
    let after = searcher.lookahead(after, &Lookahead::End);
    assert_eq!(
        searcher.lookahead(buf, &after),
        Lookahead::Bytes(BytesLookahead {
            prefix: expected.to_vec()
        })
    );
}

// A lookahead of another searcher is a mistake of the caller.
#[cfg(debug_assertions)]
#[rstest]
#[case::substr_search_r_within(|after: &Lookahead| _ = SubStrSearcher::new(b"<->").search_r_within(b"a", false, after), Lookahead::More)]
#[case::substr_lookahead(|after: &Lookahead| _ = SubStrSearcher::new(b"<->").lookahead(b"a", after), Lookahead::More)]
#[case::default_search_r_within(|after: &Lookahead| _ = NewlineSearcher.search_r_within(b"a", false, after), Lookahead::Bytes(BytesLookahead::default()))]
#[case::default_lookahead(|after: &Lookahead| _ = NewlineSearcher.lookahead(b"a", after), Lookahead::Bytes(BytesLookahead::default()))]
#[should_panic(expected = "lookahead of another searcher")]
fn test_lookahead_of_another_searcher(#[case] call: fn(&Lookahead), #[case] after: Lookahead) {
    call(&after);
}

#[rstest]
#[case::fitting(2, b"x", b"abx")]
#[case::filling(3, b"x", b"abcx")]
#[case::growing(3, b"xy", b"abcxy")]
#[case::growing_full(4, b"x", b"abcdx")]
#[case::growing_more(4, b"xyz", b"abcdxyz")]
fn test_segment_buf_extend_from_slice(#[case] len: usize, #[case] data: &[u8], #[case] expected: &[u8]) {
    let sf = Arc::new(SegmentBufFactory::new(4));
    let mut buf = sf.new_segment();
    buf.extend_from_slice(&b"abcd"[..len]);
    buf.extend_from_slice(data);
    assert_eq!(buf.data(), expected);
    // The buffer grows only as much as needed, as it is not extended again.
    assert_eq!(buf.buf.capacity(), expected.len().max(4));
}

#[test]
fn test_small_token() {
    let sf = Arc::new(SegmentBufFactory::new(20));
    let scanner = Scanner::new(sf.clone(), b'/');
    let mut data = std::io::Cursor::new(b"token");
    let tokens = scanner.items(&mut data).collect::<Result<Vec<_>>>().unwrap();
    assert_eq!(tokens, vec![Segment::Complete(b"token".into())])
}

#[test]
fn test_empty_token_and_small_token() {
    let sf = Arc::new(SegmentBufFactory::new(20));
    let scanner = Scanner::new(sf.clone(), b'/');
    let mut data = std::io::Cursor::new(b"/token");
    let tokens = scanner.items(&mut data).collect::<Result<Vec<_>>>().unwrap();
    assert_eq!(
        tokens,
        vec![Segment::Complete(b"/".into()), Segment::Complete(b"token".into())]
    )
}

#[test]
fn test_small_token_and_empty_token() {
    let sf = Arc::new(SegmentBufFactory::new(20));
    let scanner = Scanner::new(sf.clone(), b'/');
    let mut data = std::io::Cursor::new(b"token/");
    let tokens = scanner.items(&mut data).collect::<Result<Vec<_>>>().unwrap();
    assert_eq!(tokens, vec![Segment::Complete(b"token/".into())])
}

#[test]
fn test_two_small_tokens() {
    let sf = Arc::new(SegmentBufFactory::new(20));
    let scanner = Scanner::new(sf.clone(), b'/');
    let mut data = std::io::Cursor::new(b"test/token/");
    let tokens = scanner.items(&mut data).collect::<Result<Vec<_>>>().unwrap();
    assert_eq!(tokens, vec![Segment::Complete(b"test/token/".into())])
}

#[test]
fn test_two_tokens_over_segment_size() {
    let sf = Arc::new(SegmentBufFactory::new(10));
    let scanner = Scanner::new(sf.clone(), b'/');
    let mut data = std::io::Cursor::new(b"test/token/");
    let tokens = scanner.items(&mut data).collect::<Result<Vec<_>>>().unwrap();
    assert_eq!(
        tokens,
        vec![Segment::Complete(b"test/".into()), Segment::Complete(b"token/".into())]
    )
}

#[test]
fn test_jumbo_1() {
    let sf = Arc::new(SegmentBufFactory::new(2));
    let scanner = Scanner::new(sf.clone(), '/');
    let mut data = std::io::Cursor::new(b"test/token/very/large/");
    let tokens = scanner
        .items(&mut data)
        .with_max_segment_size(6)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Complete(b"test/".into()),
            Segment::Complete(b"token/".into()),
            Segment::Complete(b"very/".into()),
            Segment::Complete(b"large/".into()),
        ]
    )
}

#[test]
fn test_jumbo_2() {
    let sf = Arc::new(SegmentBufFactory::new(3));
    let scanner = Scanner::new(sf.clone(), "/:");
    let mut data = std::io::Cursor::new(b"test/:token/:very/:large/:x/");
    let tokens = scanner
        .items(&mut data)
        .with_max_segment_size(7)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Complete(b"test/:".into()),
            Segment::Complete(b"token/:".into()),
            Segment::Complete(b"very/:".into()),
            Segment::Complete(b"large/:".into()),
            Segment::Complete(b"x/".into()),
        ]
    )
}

#[test]
fn test_jumbo_0() {
    let sf = Arc::new(SegmentBufFactory::new(3));
    let scanner = Scanner::new(sf.clone(), "");
    let mut data = std::io::Cursor::new(b"test/:token/:very/:large/:");
    let tokens = scanner
        .items(&mut data)
        .with_max_segment_size(7)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Incomplete(b"tes".into(), PartialPlacement::First, 0),
            Segment::Incomplete(b"t/:".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b"tok".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b"en/".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b":ve".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b"ry/".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b":la".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b"rge".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b"/:".into(), PartialPlacement::Last, 0),
        ]
    )
}

#[test]
fn test_jumbo_smart_new_line() {
    let sf = Arc::new(SegmentBufFactory::new(3));
    let scanner = Scanner::new(sf.clone(), Newline);
    let mut data = std::io::Cursor::new(b"test\r\ntoken\r\nvery\r\nlarge\nx/");
    let tokens = scanner
        .items(&mut data)
        .with_max_segment_size(7)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Complete(b"test\r\n".into()),
            Segment::Complete(b"token\r\n".into()),
            Segment::Complete(b"very\r\n".into()),
            Segment::Complete(b"large\n".into()),
            Segment::Complete(b"x/".into()),
        ]
    )
}

#[test]
fn test_jumbo_smart_new_line_2() {
    let sf = Arc::new(SegmentBufFactory::new(3));
    let scanner = Scanner::new(sf.clone(), Newline);
    let mut data = std::io::Cursor::new(b"test token\r\neof\r\n");
    let tokens = scanner
        .items(&mut data)
        .with_max_segment_size(9)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Incomplete(b"tes".into(), PartialPlacement::First, 0),
            Segment::Incomplete(b"t t".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b"oke".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b"n\r\n".into(), PartialPlacement::Last, 2),
            Segment::Complete(b"eof\r\n".into()),
        ]
    )
}

#[rstest]
#[case::too_long(4, &[Segment::Incomplete(b"abc".into(), PartialPlacement::First, 0), Segment::Incomplete(b"def".into(), PartialPlacement::Next, 0), Segment::Incomplete(b"".into(), PartialPlacement::Last, 0)])]
#[case::fits(7, &[Segment::Complete(b"abcdef".into())])]
#[case::fits_exactly(6, &[Segment::Complete(b"abcdef".into())])]
fn test_jumbo_ends_on_buffer_boundary(#[case] max_segment_size: usize, #[case] expected: &[Segment]) {
    let sf = Arc::new(SegmentBufFactory::new(3));
    let scanner = Scanner::new(sf.clone(), b'\n');
    let mut data = Cursor::new(b"abcdef");
    let items = scanner.items(&mut data).with_max_segment_size(max_segment_size);
    let tokens = items.collect::<Result<Vec<_>>>().unwrap();
    assert_eq!(tokens, expected);
}

#[test]
fn test_jumbo_reaches_limit_before_last_part() {
    let sf = Arc::new(SegmentBufFactory::new(3));
    let scanner = Scanner::new(sf.clone(), b'\n');
    let mut data = Cursor::new(b"abcdefg\nx\n");
    let tokens = scanner
        .items(&mut data)
        .with_max_segment_size(6)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Incomplete(b"abc".into(), PartialPlacement::First, 0),
            Segment::Incomplete(b"def".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b"g\n".into(), PartialPlacement::Last, 1),
            Segment::Complete(b"x\n".into()),
        ]
    );
}

/// A part of a large entry that ends inside the indentation of a line does not end the entry there, as the line may go
/// on in the next part (spec 006, Auto-Detection).
#[test]
fn test_jumbo_auto_part_ends_inside_indentation() {
    let sf = Arc::new(SegmentBufFactory::new(4));
    let scanner = Scanner::new(sf.clone(), Delimiter::PrettyCompatible);
    let mut data = Cursor::new(b"abcdef\n  x\ny\n");
    let tokens = scanner.items(&mut data).collect::<Result<Vec<_>>>().unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Incomplete(b"abcd".into(), PartialPlacement::First, 0),
            Segment::Incomplete(b"ef\n ".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b" x\n".into(), PartialPlacement::Last, 1),
            Segment::Complete(b"y\n".into()),
        ]
    );
}

/// A token exactly as large as the limit fits when its last part holds nothing but the delimiter.
#[test]
fn test_jumbo_fits_exactly_before_delimiter_part() {
    let sf = Arc::new(SegmentBufFactory::new(8));
    let scanner = Scanner::new(sf.clone(), Delimiter::Json);
    let mut data = Cursor::new(b"{\"a\":\"xxxxxxx\"}\n{\"b\":1}\n");
    let tokens = scanner
        .items(&mut data)
        .with_max_segment_size(15)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Complete(b"{\"a\":\"xxxxxxx\"}\n".into()),
            Segment::Complete(b"{\"b\":1}\n".into()),
        ]
    );
}

#[test]
fn test_segment_buf_from_vec_keeps_the_allocation() {
    let data = b"abcdefg\n".to_vec();
    let ptr = data.as_ptr();
    let buf = SegmentBuf::from(data);
    assert_eq!(buf.data(), b"abcdefg\n");
    assert_eq!(buf.data().as_ptr(), ptr);
}

#[test]
fn test_segment_buf_from_slice_copies() {
    let data = b"abcdefg\n".to_vec();
    let buf = SegmentBuf::from(data.as_slice());
    assert_eq!(buf.data(), b"abcdefg\n");
    assert_ne!(buf.data().as_ptr(), data.as_ptr());
}

#[test]
fn test_jumbo_joined_entry_is_sized_exactly() {
    let sf = Arc::new(SegmentBufFactory::new(3));
    let scanner = Scanner::new(sf.clone(), b'\n');
    let mut data = Cursor::new(b"abcdefg\nx\n");
    let mut tokens = scanner
        .items(&mut data)
        .with_max_segment_size(16)
        .collect::<Result<Vec<_>>>()
        .unwrap()
        .into_iter();
    let joined = match tokens.next() {
        Some(Segment::Complete(joined)) => joined,
        other => panic!("expected a complete segment, got {:?}", other),
    };
    assert_eq!(joined.data(), b"abcdefg\n");
    // The Vec itself, not SegmentBuf::capacity (the buffer's length): allocated once at its exact size.
    assert_eq!(joined.buf.capacity(), joined.len());
    assert_eq!(tokens.next(), Some(Segment::Complete(b"x\n".into())));
}

#[test]
fn test_substr_searcher_partial_match_l() {
    // Test multi-character delimiter partial matching from left
    let searcher = SubStrSearcher::new("abc".as_bytes());

    // Empty buffer - no range to iterate over
    let buf = b"";
    let result = searcher.partial_match_l(buf);
    assert_eq!(result, None);

    // Buffer that could have a partial match - always finds empty string match
    let buf = b"bc";
    let result = searcher.partial_match_l(buf);
    assert_eq!(result, Some(0)); // "abc".ends_with("") is true

    // Buffer with no meaningful match - still finds empty string
    let buf = b"xy";
    let result = searcher.partial_match_l(buf);
    assert_eq!(result, Some(0));

    // Test single character delimiter (returns None due to len < 2 check)
    let searcher = SubStrSearcher::new("a".as_bytes());
    let buf = b"a";
    let result = searcher.partial_match_l(buf);
    assert_eq!(result, None);
}

#[test]
fn test_smart_newline_searcher_partial_match_l() {
    let searcher = NewlineSearcher;

    // Buffer starting with \n
    let buf = b"\n";
    let result = searcher.partial_match_l(buf);
    assert_eq!(result, Some(1));

    // Buffer starting with \n followed by other characters
    let buf = b"\ntest";
    let result = searcher.partial_match_l(buf);
    assert_eq!(result, Some(1));

    // Buffer not starting with \n
    let buf = b"test";
    let result = searcher.partial_match_l(buf);
    assert_eq!(result, None);

    // Empty buffer
    let buf = b"";
    let result = searcher.partial_match_l(buf);
    assert_eq!(result, None);

    // Buffer starting with \r (not \n)
    let buf = b"\rtest";
    let result = searcher.partial_match_l(buf);
    assert_eq!(result, None);
}

#[rstest]
#[case(b"test\n", false, Some(4..5))] // case 1
#[case(b"test\n", true, Some(4..5))] // case 2
#[case(b"test\r\n", false, Some(4..6))] // case 3
#[case(b"test\r\n", true, Some(4..6))] // case 4
#[case(b"\n", false, None)] // case 5
#[case(b"\n", true, Some(0..1))] // case 6
#[case(b"\r\n", false, Some(0..2))] // case 7
#[case(b"\r\n", true, Some(0..2))] // case 8
#[case(b"no newline", false, None)] // case 9
#[case(b"no newline", true, None)] // case 10
#[case(b"", false, None)] // case 11
#[case(b"", true, None)] // case 12
fn test_smart_newline_search_l_edge_cases(
    #[case] buf: &[u8],
    #[case] edge: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = NewlineSearcher;
    let result = searcher.search_l(buf, edge);
    assert_eq!(result, expected);
}

#[rstest]
#[case(b"first\nsecond\n", false, Some(5..6))] // case 1
#[case(b"first\nsecond\n", true, Some(5..6))] // case 2
#[case(b"first\r\nsecond\r\n", false, Some(5..7))] // case 3
#[case(b"first\r\nsecond\r\n", true, Some(5..7))] // case 4
#[case(b"a\nb\nc\n", false, Some(1..2))] // case 5
#[case(b"a\nb\nc\n", true, Some(1..2))] // case 6
#[case(b"a\r\nb\r\nc\r\n", false, Some(1..3))] // case 7
#[case(b"a\r\nb\r\nc\r\n", true, Some(1..3))] // case 8
fn test_smart_newline_search_l_multiple_newlines(
    #[case] buf: &[u8],
    #[case] edge: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = NewlineSearcher;
    let result = searcher.search_l(buf, edge);
    assert_eq!(result, expected);
}

#[rstest]
#[case(b"test\n", Some(4..5))] // case 1
#[case(b"test\r\n", Some(4..6))] // case 2
#[case(b"\n", Some(0..1))] // case 3
#[case(b"\r\n", Some(0..2))] // case 4
#[case(b"no newline", None)] // case 5
#[case(b"", None)] // case 6
#[case(b"first\nsecond\n", Some(12..13))] // case 7
#[case(b"first\r\nsecond\r\n", Some(13..15))] // case 8
fn test_smart_newline_search_r(#[case] buf: &[u8], #[case] expected: Option<Range<usize>>) {
    let searcher = NewlineSearcher;
    let result = searcher.search_r(buf, false);
    assert_eq!(result, expected);
    let result = searcher.search_r(buf, true);
    assert_eq!(result, expected);
}

#[rstest]
#[case(b"\r", Some(0))] // case 1
#[case(b"test\r", Some(4))] // case 2
#[case(b"", None)] // case 3
#[case(b"test", None)] // case 4
#[case(b"test\n", None)] // case 5
#[case(b"test\r\n", None)] // case 6
fn test_smart_newline_partial_match_r(#[case] buf: &[u8], #[case] expected: Option<usize>) {
    let searcher = NewlineSearcher;
    let result = searcher.partial_match_r(buf);
    assert_eq!(result, expected);
}

#[test]
fn test_smart_newline_split_mixed_line_endings() {
    let searcher = NewlineSearcher;
    let buf = b"line1\nline2\r\nline3\nline4\r\n";
    let parts: Vec<_> = searcher.split(buf).collect();
    assert_eq!(parts, vec![&b"line1"[..], &b"line2"[..], &b"line3"[..], &b"line4"[..]]);
}

#[test]
fn test_smart_newline_split_only_lf() {
    let searcher = NewlineSearcher;
    let buf = b"a\nb\nc\n";
    let parts: Vec<_> = searcher.split(buf).collect();
    assert_eq!(parts, vec![&b"a"[..], &b"b"[..], &b"c"[..]]);
}

#[test]
fn test_smart_newline_split_only_crlf() {
    let searcher = NewlineSearcher;
    let buf = b"a\r\nb\r\nc\r\n";
    let parts: Vec<_> = searcher.split(buf).collect();
    assert_eq!(parts, vec![&b"a"[..], &b"b"[..], &b"c"[..]]);
}

#[test]
fn test_smart_newline_split_empty_lines() {
    let searcher = NewlineSearcher;
    let buf = b"a\n\nb\r\n\r\nc\n";
    let parts: Vec<_> = searcher.split(buf).collect();
    assert_eq!(parts, vec![&b"a"[..], &b""[..], &b"b"[..], &b""[..], &b"c"[..]]);
}

#[test]
fn test_smart_newline_search_l_edge_false_with_crlf() {
    let searcher = NewlineSearcher;

    // When edge=false, search_l skips the first byte
    // This test verifies correct offset calculation for both LF and CRLF

    // CRLF with edge=false at position 1
    let buf = b"x\r\ntest";
    let result = searcher.search_l(buf, false);
    assert_eq!(
        result,
        Some(1..3),
        "CRLF should be found at correct position with edge=false"
    );

    // LF with edge=false at position 1
    let buf = b"x\ntest";
    let result = searcher.search_l(buf, false);
    assert_eq!(
        result,
        Some(1..2),
        "LF should be found at correct position with edge=false"
    );

    // CRLF with edge=false at later position
    let buf = b"abc\r\ndefg";
    let result = searcher.search_l(buf, false);
    assert_eq!(
        result,
        Some(3..5),
        "CRLF at position 3 should be found correctly with edge=false"
    );

    // Verify edge=true still works correctly
    let buf = b"\r\ntest";
    let result = searcher.search_l(buf, true);
    assert_eq!(result, Some(0..2), "CRLF at start should be found with edge=true");
}

#[test]
fn test_delimiter_arc_types() {
    // Test Arc<[u8]> delimiter
    let bytes: Arc<[u8]> = Arc::from(b"::".as_slice());
    let delimiter = Delimiter::from(bytes);
    let searcher = delimiter.into_searcher();
    let buf = b"a::b::c";
    assert_eq!(searcher.search_l(buf, false), Some(1..3));

    // Test Arc<str> delimiter
    let s: Arc<str> = Arc::from("::");
    let delimiter = Delimiter::from(s);
    let searcher = delimiter.into_searcher();
    let buf = b"a::b::c";
    assert_eq!(searcher.search_l(buf, false), Some(1..3));
}

#[test]
fn test_delimiter_enum_conversions() {
    // Test conversion from u8
    let delimiter = Delimiter::from(b'/');
    assert_eq!(delimiter, Delimiter::Byte(b'/'));

    // Test conversion from Vec<u8>
    let delimiter = Delimiter::from(vec![b':', b':']);
    match delimiter {
        Delimiter::Bytes(b) => assert_eq!(&*b, &[b':', b':'][..]),
        _ => panic!("Expected Delimiter::Bytes"),
    }

    // Test conversion from String
    let delimiter = Delimiter::from(String::from("::"));
    match delimiter {
        Delimiter::Str(s) => assert_eq!(&*s, "::"),
        _ => panic!("Expected Delimiter::Str"),
    }

    // Test conversion from Newline
    let delimiter = Delimiter::from(Newline);
    assert_eq!(delimiter, Delimiter::Newline);
}

#[test]
fn test_delimiter_default() {
    let delimiter = Delimiter::default();
    assert_eq!(delimiter, Delimiter::PrettyCompatible);
}

#[test]
fn test_auto_delimiter_with_mixed_newlines() {
    use super::auto::PrettyCompatibleSearcher;
    let searcher = PrettyCompatibleSearcher;

    // Mix of LF and CRLF
    let buf = b"line1\nline2\r\nline3";
    let mut iter = searcher.split(buf);
    assert_eq!(iter.next(), Some(&b"line1"[..]));
    assert_eq!(iter.next(), Some(&b"line2"[..]));
    assert_eq!(iter.next(), Some(&b"line3"[..]));
    assert_eq!(iter.next(), None);
}

#[test]
fn test_searcher_arc_delegation() {
    // Test that Arc<dyn Search> properly delegates to inner searcher
    let searcher: Arc<dyn Search> = Arc::new(b'/'.into_searcher());
    let buf = b"a/b/c";
    assert_eq!(searcher.search_l(buf, false), Some(1..2));
    assert_eq!(searcher.search_r(buf, false), Some(3..4));
    assert_eq!(searcher.partial_match_l(buf), None);
    assert_eq!(searcher.partial_match_r(buf), None);
}

#[test]
fn test_auto_delimiter_with_scanner() {
    use super::auto::PrettyCompatibleDelimiter;

    // Test that AutoDelimiter works correctly with Scanner
    let sf = Arc::new(SegmentBufFactory::new(10));
    let scanner = Scanner::new(sf.clone(), PrettyCompatibleDelimiter);

    // Test case: buffer ends with LF
    let mut data = std::io::Cursor::new(b"test\nmore");
    let tokens = scanner.items(&mut data).collect::<Result<Vec<_>>>().unwrap();

    // Should successfully parse the data
    assert!(!tokens.is_empty());
}

#[test]
fn test_partial_match_r_position_semantics() {
    use super::NewlineSearcher;

    // Verify NewlineSearcher correctly returns positions
    let searcher = NewlineSearcher;

    // Buffer ending with CR
    let buf = b"test\r";
    let result = searcher.partial_match_r(buf);
    // Should return position where CR starts (4)
    assert_eq!(result, Some(4));

    // Verify this works correctly in split calculation
    let bs = buf.len(); // 5
    if let Some(n) = result {
        let length = bs - n; // 5 - 4 = 1 (length of partial match to extract)
        assert_eq!(length, 1);
        // Would copy buf[4..5] = "\r"
        assert_eq!(&buf[bs - length..bs], b"\r");
    }

    // Test with SubStrSearcher for multi-byte delimiter
    let searcher = SubStrSearcher::new(b"abc");
    let buf = b"xyzab";
    let result = searcher.partial_match_r(buf);
    // Should return position where "ab" starts (3)
    assert_eq!(result, Some(3));
    assert_eq!(searcher.extends_partial_match(b"c"), None);

    if let Some(n) = result {
        let bs = buf.len(); // 5
        let length = bs - n; // 5 - 3 = 2 (length of "ab")
        assert_eq!(length, 2);
        assert_eq!(&buf[bs - length..bs], b"ab");
    }
}

#[rstest]
#[case::newline(Delimiter::Newline, b"abcdefghij\nx\n", b"ij\n", 1)]
#[case::crlf(Delimiter::Newline, b"abcdefghij\r\nx\n", b"ij\r\n", 2)]
#[case::unterminated(Delimiter::Newline, b"abcdefghij", b"ij", 0)]
#[case::newline_at_part_start(Delimiter::Newline, b"abcdefgh\nx\n", b"\n", 1)]
#[case::auto_newline_at_part_start(Delimiter::PrettyCompatible, b"abcdefgh\nx\n", b"\n", 1)]
#[case::json_after_object(Delimiter::Json, b"{\"a\":\"bcdefg\"}\n{}\n", b"defg\"}\n", 1)]
#[case::json_before_object(Delimiter::Json, b"abcdefghij\n{}\n", b"ij\n", 1)]
#[case::json_before_indented_object(Delimiter::Json, b"abcdefghij\n  {}\n", b"ij\n  ", 3)]
fn test_last_part_delimiter(
    #[case] delimiter: Delimiter,
    #[case] input: &[u8],
    #[case] expected: &[u8],
    #[case] expected_delimiter: usize,
) {
    let sf = Arc::new(SegmentBufFactory::new(8));
    let scanner = Scanner::new(sf, delimiter);
    let mut data = Cursor::new(input);
    let last = scanner.items(&mut data).find_map(|item| match item.unwrap() {
        Segment::Incomplete(buf, PartialPlacement::Last, delimiter) => Some((buf, delimiter)),
        _ => None,
    });
    assert_eq!(last, Some((SegmentBuf::from(expected), expected_delimiter)));
}

/// A part of a JSON entry larger than the buffer that ends after an inner `}` and a newline does not end the entry, as
/// the rest of the entry may follow the part.
#[test]
fn test_jumbo_json_part_ends_after_inner_brace() {
    let sf = Arc::new(SegmentBufFactory::new(8));
    let scanner = Scanner::new(sf.clone(), Delimiter::Json);
    let input = b"{\"a\":{\"bbbb\":1}\n }\n";
    let tokens = scanner
        .items(&mut Cursor::new(input))
        .collect::<Result<Vec<_>>>()
        .unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Incomplete(b"{\"a\":{\"b".into(), PartialPlacement::First, 0),
            Segment::Incomplete(b"bbb\":1}".into(), PartialPlacement::Next, 0),
            Segment::Incomplete(b"\n }\n".into(), PartialPlacement::Last, 0),
        ]
    );
    let joined = scanner
        .items(&mut Cursor::new(input))
        .with_max_segment_size(64)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    assert_eq!(joined, vec![Segment::Complete(input.as_slice().into())]);
}

/// A part of a JSON entry larger than the buffer that starts with a line break and a `{` starts a new entry, unless the
/// part before ends with a `[`, `,` or `:`, as when the entry is read at once.
#[rstest]
#[case::after_bracket("{\"abc\":[\n  {\"x\":1}]}\n", &["{\"abc\":[\n  {\"x\":1}]}\n"])]
#[case::after_comma("{\"a\":[1,\n  {\"x\":1}]}\n", &["{\"a\":[1,\n  {\"x\":1}]}\n"])]
#[case::after_comma_and_blank_part("{\"a\":[1,        \n  {\"x\":1}]}\n", &["{\"a\":[1,        \n  {\"x\":1}]}\n"])]
#[case::after_colon("{\"abcd\":\n  {\"x\":1}}\n", &["{\"abcd\":\n  {\"x\":1}}\n"])]
#[case::after_object("{\"a\":\"bcdef\"}\n  {\"x\":1}\n", &["{\"a\":\"bcdef\"}\n  ", "{\"x\":1}\n"])]
#[case::after_text("abcdefgh\n{\"x\":1}\n", &["abcdefgh\n", "{\"x\":1}\n"])]
fn test_jumbo_json_part_starts_with_object(#[case] input: &str, #[case] expected: &[&str]) {
    assert_jumbo_segments(Delimiter::Json, input, expected);
}

/// Spec 006, JSON Objects: short reads across indentation keep the boundary pending until the next non-space byte.
#[rstest]
#[case::object(b"{}", &["xxxxxxxxxxxxx", "{}"])]
#[case::text(b"tail", &["xxxxxxxxxxxxx\n          tail"])]
fn test_jumbo_json_delimiter_extended_by_short_reads(#[case] tail: &'static [u8], #[case] expected: &[&str]) {
    let scanner = Scanner::new(Arc::new(SegmentBufFactory::new(8)), Delimiter::Json);
    let mut input = ChunkedReader(
        [
            b"xxxxxxxx".as_slice(),
            b"xxxxx\n  ",
            b"     ",
            b" ",
            b" ",
            b" ",
            tail,
            b"",
        ]
        .into(),
    )
    .chain(io::empty());
    let segments = scanner
        .items(&mut input)
        .live()
        .with_max_segment_size(32)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    let messages: Vec<_> = segments
        .iter()
        .map(|segment| match segment {
            Segment::Complete(buf) => buf.message_data(),
            segment => panic!("unexpected incomplete segment {segment:?}"),
        })
        .collect();
    assert_eq!(
        messages,
        expected.iter().map(|entry| entry.as_bytes()).collect::<Vec<_>>()
    );
}

/// A part of an auto-mode message larger than the buffer that starts with the line break before a line continues the
/// message with that line if it starts with `}`, a space or a tab, as when the message is read at once, see spec 006,
/// Auto-Detection.
#[rstest]
#[case::indent("abcdefgh\n  xy\nz\n", &["abcdefgh\n  xy\n", "z\n"])]
#[case::tab("abcdefgh\n\txy\nz\n", &["abcdefgh\n\txy\n", "z\n"])]
#[case::close("abcdefgh\n}\nz\n", &["abcdefgh\n}\n", "z\n"])]
#[case::crlf_indent("abcdefg\r\n  xy\nz\n", &["abcdefg\r\n  xy\n", "z\n"])]
#[case::other("abcdefgh\nz\n", &["abcdefgh\n", "z\n"])]
#[case::blank("abcdefgh\n  \nz\n", &["abcdefgh\n", "  \nz\n"])]
fn test_jumbo_auto_part_starts_with_newline(#[case] input: &str, #[case] expected: &[&str]) {
    assert_jumbo_segments(Delimiter::PrettyCompatible, input, expected);
}

#[test]
fn test_tokens_after_long_token() {
    let sf = Arc::new(SegmentBufFactory::new(8));
    let scanner = Scanner::new(sf.clone(), b'/');
    let mut data = std::io::Cursor::new(b"abcdefghij/x/y/z");
    let tokens = scanner.items(&mut data).collect::<Result<Vec<_>>>().unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Incomplete(b"abcdefgh".into(), PartialPlacement::First, 0),
            Segment::Incomplete(b"ij/".into(), PartialPlacement::Last, 1),
            Segment::Complete(b"x/y/".into()),
            Segment::Complete(b"z".into()),
        ]
    )
}

#[test]
fn test_tokens_after_long_token_without_more_input() {
    let sf = Arc::new(SegmentBufFactory::new(8));
    let scanner = Scanner::new(sf.clone(), b'/');
    let mut data = Cursor::new(b"abcdefghij/x/y/").chain(FailingReader);
    let mut tokens = scanner.items(&mut data);
    assert_eq!(
        tokens.next().unwrap().unwrap(),
        Segment::Incomplete(b"abcdefgh".into(), PartialPlacement::First, 0)
    );
    assert_eq!(
        tokens.next().unwrap().unwrap(),
        Segment::Incomplete(b"ij/".into(), PartialPlacement::Last, 1)
    );
    assert_eq!(tokens.next().unwrap().unwrap(), Segment::Complete(b"x/y/".into()));
    assert!(tokens.next().unwrap().is_err());
}

#[test]
fn test_jumbo_tokens_after_long_token() {
    let sf = Arc::new(SegmentBufFactory::new(8));
    let scanner = Scanner::new(sf.clone(), Newline);
    let mut data = Cursor::new(b"abcdefghij\r\nx\r\ny\n");
    let tokens = scanner
        .items(&mut data)
        .with_max_segment_size(16)
        .collect::<Result<Vec<_>>>()
        .unwrap();
    assert_eq!(
        tokens,
        vec![
            Segment::Complete(b"abcdefghij\r\n".into()),
            Segment::Complete(b"x\r\n".into()),
            Segment::Complete(b"y\n".into()),
        ]
    )
}
