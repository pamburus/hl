// Comprehensive rstest-based tests for AutoDelimitSearcher
//
// The AutoDelimitSearcher is responsible for finding newline delimiters while skipping
// continuation lines (lines starting with '}', ' ', or '\t', except lines holding only whitespace).
//
// Test coverage includes:
// 1. Basic delimiter detection (LF and CRLF)
// 2. Continuation character detection and skipping ('}', ' ', '\t'), and whitespace-only lines
// 3. Edge mode handling (delimiters at buffer boundaries)
// 4. Partial match semantics (cross-boundary delimiter detection)
// 5. Empty buffers and buffers without delimiters
// 6. Multiple consecutive newlines
// 7. Mixed line endings (LF and CRLF in same buffer)
// 8. Sequences of continuations followed by valid delimiters
// 9. Very long lines without delimiters
// 10. Exact boundary position handling
// 11. Scanner simulation scenarios (multi-chunk processing)

use super::PrettyCompatibleSearcher;
use crate::scanning::{Lookahead, Search, SearchExt};
use rstest::rstest;
use std::ops::Range;

// search_r tests
#[rstest]
#[case(b"line1\nline2", false, Some(5..6))]
#[case(b"line1\r\nline2", false, Some(5..7))]
#[case(b"line1\nline2\nline3", false, Some(11..12))]
#[case(b"a\nb\nc", false, Some(3..4))]
fn test_auto_search_r_valid_delimiters(
    #[case] input: &[u8],
    #[case] edge: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_r(input, edge), expected);
}

#[rstest]
#[case(b"line1\n}", false, None)]
#[case(b"line1\n ", false, None)]
#[case(b"line1\n\t", false, None)]
#[case(b"line1\nline2\n}", false, Some(5..6))]
#[case(b"a\n}\nb", false, Some(3..4))]
#[case(b"x\n w\n\ty\nz", false, Some(7..8))]
fn test_auto_search_r_skip_continuations(
    #[case] input: &[u8],
    #[case] edge: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_r(input, edge), expected);
}

#[rstest]
#[case(b"\nline", true, Some(0..1))]
#[case(b"line\n", true, Some(4..5))]
#[case(b"line\r\n", true, Some(4..6))]
#[case(b"", false, None)]
#[case(b"no_newline", false, None)]
fn test_auto_search_r_edge_cases(#[case] input: &[u8], #[case] edge: bool, #[case] expected: Option<Range<usize>>) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_r(input, edge), expected);
}

#[rstest]
#[case(b"a\n}", true, None)]
#[case(b"a\n x", true, None)]
#[case(b"a\n ", true, None)]
#[case(b"line\n", true, Some(4..5))]
fn test_auto_search_r_edge_mode_at_buffer_end(
    #[case] input: &[u8],
    #[case] edge: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_r(input, edge), expected);
}

/// A line break that ends the buffer is a delimiter at once, unless the layout of the line before it shows that a
/// pretty-printed JSON object goes on, see spec 006, Auto-Detection.
#[rstest]
#[case::open_line(b"{\n", None)]
#[case::open_line_crlf(b"{\r\n", None)]
#[case::open_line_with_field(b"{\"a\": {\n", None)]
#[case::open_line_after_entry(b"x\n{\n", Some(1..2))]
#[case::field(b"{\n  \"a\": 1\n", None)]
#[case::field_crlf(b"{\r\n  \"a\": 1\r\n", None)]
#[case::field_after_entry(b"x\n{\n  \"a\": 1\n", Some(1..2))]
#[case::nested_close(b"{\n  \"b\": {\n  }\n", None)]
#[case::field_after_open_line_with_field(b"{\"a\": {\n    \"b\": 1\n", None)]
#[case::json_line_with_indented_text(b"{\"a\":1}\n  at foo()\n", Some(18..19))]
#[case::json_line_with_indented_text_crlf(b"{\"a\":1}\r\n  at foo()\r\n", Some(19..21))]
#[case::json_line(b"{\"a\":1}\n", Some(7..8))]
#[case::closed_object(b"{\n  \"a\": 1\n}\n", Some(12..13))]
#[case::closed_object_with_indented_text(b"{\n  \"a\": 1\n}\n  at foo()\n", Some(23..24))]
#[case::whitespace_only_line(b"{\n  \n", Some(4..5))]
#[case::indented_text(b"Error\n  at foo()\n", Some(16..17))]
#[case::indented_text_crlf(b"Error\r\n  at foo()\r\n", Some(17..19))]
#[case::indented_brace(b" {\n", Some(2..3))]
#[case::text_ending_with_brace(b"fn main() {\n", Some(11..12))]
#[case::text(b"line\n", Some(4..5))]
#[case::empty_line(b"x\n\n", Some(2..3))]
#[case::only_newline(b"\n", Some(0..1))]
fn test_auto_search_r_newline_at_buffer_end(
    #[case] input: &[u8],
    #[case] expected: Option<Range<usize>>,
    #[values(false, true)] edge: bool,
) {
    assert_eq!(PrettyCompatibleSearcher.search_r(input, edge), expected);
}

// search_l tests
#[rstest]
#[case(b"line1\nline2", false, Some(5..6))]
#[case(b"line1\r\nline2", false, Some(5..7))]
#[case(b"line1\nline2\nline3", false, Some(5..6))]
#[case(b"a\nb\nc", false, Some(1..2))]
fn test_auto_search_l_valid_delimiters(
    #[case] input: &[u8],
    #[case] edge: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_l(input, edge), expected);
}

#[rstest]
#[case(b"line1\n}", false, None)]
#[case(b"line1\n ", false, None)]
#[case(b"line1\n\t", false, None)]
#[case(b"line1\n}line2\nline3", false, Some(12..13))]
#[case(b"a\n}\nb", false, Some(3..4))]
#[case(b"x\n w\n\ty\nz", false, Some(7..8))]
fn test_auto_search_l_skip_continuations(
    #[case] input: &[u8],
    #[case] edge: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_l(input, edge), expected);
}

#[rstest]
#[case(b"\nline", true, Some(0..1))]
#[case(b"\nline", false, None)]
#[case(b"line\n", true, Some(4..5))]
#[case(b"line\n", false, Some(4..5))]
#[case(b"", false, None)]
#[case(b"no_newline", false, None)]
fn test_auto_search_l_edge_cases(#[case] input: &[u8], #[case] edge: bool, #[case] expected: Option<Range<usize>>) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_l(input, edge), expected);
}

#[rstest]
#[case(b"\n}", true, Some(0..1))]
#[case(b"\n ", true, Some(0..1))]
#[case(b"\nline", true, Some(0..1))]
#[case(b"\r\n}", true, Some(0..2))]
#[case(b"\r\n ", true, Some(0..2))]
#[case(b"\r\n\t", true, Some(0..2))]
#[case(b"\r", true, None)]
#[case(b"x\n}\nz", true, Some(3..4))]
fn test_auto_search_l_edge_mode_at_buffer_start(
    #[case] input: &[u8],
    #[case] edge: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_l(input, edge), expected);
}

// partial_match_r tests
#[rstest]
#[case(b"line\n", Some(4))]
#[case(b"line\r\n", Some(4))]
#[case(b"line\r", Some(4))]
#[case(b"line", None)]
#[case(b"", None)]
#[case(b"\n", Some(0))]
#[case(b"\r\n", Some(0))]
#[case(b"\r", Some(0))]
fn test_auto_partial_match_r_basic(#[case] input: &[u8], #[case] expected: Option<usize>) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.partial_match_r(input), expected);
}

#[rstest]
#[case(b"abc\n", Some(3))]
#[case(b"abc\r\n", Some(3))]
#[case(b"a\n", Some(1))]
#[case(b"abcdef", None)]
fn test_auto_partial_match_r_positions(#[case] input: &[u8], #[case] expected: Option<usize>) {
    let searcher = PrettyCompatibleSearcher;
    let result = searcher.partial_match_r(input);
    assert_eq!(result, expected);

    if let Some(pos) = result {
        assert!(pos < input.len());
        assert!(input[pos] == b'\n' || input[pos] == b'\r');
    }
}

// partial_match_l tests
#[rstest]
#[case(b"\nline", Some(1))]
#[case(b"\n}", Some(1))]
#[case(b"\n ", Some(1))]
#[case(b"\n\t", Some(1))]
#[case(b"line", None)]
#[case(b"", None)]
#[case(b"\n", Some(1))]
fn test_auto_partial_match_l_basic(#[case] input: &[u8], #[case] expected: Option<usize>) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.partial_match_l(input), expected);
}

// Comprehensive edge case combinations
#[rstest]
#[case(b"\n\n\n", false, Some(1..2))]
#[case(b"\n\n\n", true, Some(0..1))]
#[case(b"a\n\n\n", false, Some(1..2))]
#[case(b"\n}\n}\n}", false, None)]
fn test_auto_multiple_newlines(#[case] input: &[u8], #[case] edge: bool, #[case] expected: Option<Range<usize>>) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_l(input, edge), expected);
}

#[rstest]
#[case(b"line1\nline2", vec![&b"line1"[..], &b"line2"[..]])]
#[case(b"a\nb\nc", vec![&b"a"[..], &b"b"[..], &b"c"[..]])]
#[case(b"x\n}y\nz", vec![&b"x\n}y"[..], &b"z"[..]])]
#[case(b"x\n y\nz", vec![&b"x\n y"[..], &b"z"[..]])]
#[case(b"x\n\ty\nz", vec![&b"x\n\ty"[..], &b"z"[..]])]
#[case(b"x\n  \ny", vec![&b"x"[..], &b"  "[..], &b"y"[..]])]
#[case(b"x\r\n\t\r\ny", vec![&b"x"[..], &b"\t"[..], &b"y"[..]])]
#[case(b"no_delim", vec![&b"no_delim"[..]])]
fn test_auto_split_combinations(#[case] input: &[u8], #[case] expected: Vec<&[u8]>) {
    let searcher = PrettyCompatibleSearcher;
    let result: Vec<&[u8]> = searcher.split(input).collect();
    assert_eq!(result, expected);
}

// Test interaction between partial_match and search methods
#[rstest]
#[case(b"line\n", b"next", b"line\nnext")]
#[case(b"line\r", b"\nnext", b"line\r\nnext")]
#[case(b"line\n", b"}", b"line\n}")]
#[case(b"line\n", b" next", b"line\n next")]
fn test_auto_cross_boundary_scenarios(#[case] left: &[u8], #[case] right: &[u8], #[case] combined: &[u8]) {
    let searcher = PrettyCompatibleSearcher;

    let partial = searcher.partial_match_r(left);
    assert!(partial.is_some(), "Should have partial match at boundary");

    let combined_result = searcher.search_l(combined, false);
    if right.first() == Some(&b'}') || right.first() == Some(&b' ') || right.first() == Some(&b'\t') {
        assert_eq!(combined_result, None, "Should skip continuation at boundary");
    } else if combined == b"line\r\nnext" {
        assert_eq!(combined_result, Some(4..6), "Should find CRLF delimiter");
    } else {
        assert!(combined_result.is_some(), "Should find delimiter across boundary");
    }
}

// A line holding only whitespace is an empty line, which does not continue the previous one,
// unless the whitespace runs up to the end of the buffer, after which the line may go on,
// even at the edge, which a reader also reaches once it has read all the data available so far.
#[rstest]
#[case(b"a\n \n }", false, Some(1..2))]
#[case(b"a\n\t \r\n }", false, Some(1..2))]
#[case(b"a\r\n  \n }", false, Some(1..3))]
#[case(b"a\n \rb\n }", false, None)]
#[case(b"a\n  ", false, None)]
#[case(b"a\n  ", true, None)]
#[case(b"a\n  \r", false, None)]
#[case(b"a\n  \r", true, None)]
#[case(b"a\r\n \t", true, None)]
fn test_auto_search_r_whitespace_only_line(
    #[case] input: &[u8],
    #[case] edge: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_r(input, edge), expected);
}

// The data after the buffer decides whether the line that the buffer ends with continues the line before it, and
// spaces and tabs that run up to the end of the data are a whitespace-only line, while a `\r` that is not a part of a
// `\r\n` is content (spec 006, Auto-Detection, and the clarification that makes LF the canonical delimiter in auto
// mode).
#[rstest]
#[case::spaces_before_text(b"a\n  ", b"x", None)]
#[case::spaces(b"a\n  ", b"", Some(1..2))]
#[case::spaces_cr(b"a\n  \r", b"", None)]
#[case::crlf_tab(b"a\r\n \t", b"", Some(1..3))]
#[case::spaces_cr_before_text(b"a\n  \r", b"x", None)]
#[case::text(b"a\n b", b"", None)]
#[case::newline_before_indented_text(b"a\n", b"  x", None)]
#[case::newline_before_close(b"a\n", b"}", None)]
#[case::newline_before_whitespace_only_line(b"a\n", b" \t\n", Some(1..2))]
#[case::newline_before_text(b"a\n", b"b", Some(1..2))]
#[case::spaces_before_newline(b"a\n  ", b" \nb", Some(1..2))]
#[case::cr_before_lf(b"a\n  \r", b"\nb", Some(4..6))]
#[case::cr_before_lf_and_indented_text(b"a\n  \r", b"\n x", Some(1..2))]
#[case::text_and_cr_before_lf_and_indented_text(b"a\n b\r", b"\n x", None)]
#[case::before_lf(b"a", b"\nb", Some(1..2))]
#[case::before_lf_and_close(b"a\n", b"\n}", Some(1..2))]
#[case::cr_before_crlf(b"a\n  \r", b"\r\n", None)]
#[case::cr_inside(b"a\n \r ", b"x\n", None)]
fn test_auto_search_r_within_lookahead(
    #[case] input: &[u8],
    #[case] after: &[u8],
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = PrettyCompatibleSearcher;
    let after = searcher.lookahead(after, &Lookahead::End);
    assert_eq!(searcher.search_r_within(input, false, &after), expected);
}

// A `\n` that starts the buffer is left to the data before it, which may hold the `\r` of a `\r\n`, unless nothing is
// before it.
#[rstest]
#[case::inside(false, None)]
#[case::start(true, Some(0..1))]
fn test_auto_search_r_within_newline_at_start(#[case] start: bool, #[case] expected: Option<Range<usize>>) {
    assert_eq!(
        PrettyCompatibleSearcher.search_r_within(b"\nb", start, &Lookahead::End),
        expected
    );
}

// A `\n` that the data after an empty buffer starts with is left to the data before the buffer in the same way.
#[rstest]
#[case::inside(false, None)]
#[case::start(true, Some(0..1))]
fn test_auto_search_r_within_empty_before_newline(#[case] start: bool, #[case] expected: Option<Range<usize>>) {
    let searcher = PrettyCompatibleSearcher;
    let after = searcher.lookahead(b"\nb", &Lookahead::End);
    assert_eq!(searcher.search_r_within(b"", start, &after), expected);
}

// With `edge`, the buffer holds whole entries, so spaces and tabs that run up to its end are a whitespace-only line,
// while a `\r` that is not a part of a `\r\n` is content (spec 006, Auto-Detection).
#[rstest]
#[case(b"a\n \nb", Some(1..2))]
#[case(b"a\n\t \r\nb", Some(1..2))]
#[case(b"a\r\n  \nb", Some(1..3))]
#[case(b"a\n \rb\nc", Some(5..6))]
#[case(b"a\n  ", Some(1..2))]
#[case(b"a\r\n \t", Some(1..3))]
#[case(b"a\n  \r", None)]
#[case(b"a\n b", None)]
fn test_auto_search_l_whitespace_only_line(#[case] input: &[u8], #[case] expected: Option<Range<usize>>) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_l(input, true), expected);
}

// Spaces and tabs that run up to the end of the buffer are a whitespace-only line only when the buffer ends at the end
// of the data, as the line may otherwise go on after it, as in a part of a large entry.
#[rstest]
#[case::spaces_end(b"a\n  ", true, Some(1..2))]
#[case::spaces_more(b"a\n  ", false, None)]
#[case::crlf_tab_end(b"a\r\n \t", true, Some(1..3))]
#[case::crlf_tab_more(b"a\r\n \t", false, None)]
#[case::text_end(b"a\n b", true, None)]
#[case::whitespace_only_line_more(b"a\n \nb", false, Some(1..2))]
fn test_auto_search_l_whitespace_only_line_at_end(
    #[case] input: &[u8],
    #[case] edge: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_l(input, edge), expected);
}

// In a part of a large entry, spaces and tabs that run up to the end of the buffer continue the line before them, also
// when the reader has read all the data available so far, as the line may still go on after that.
#[rstest]
#[case::spaces(b"a\n  ", None)]
#[case::crlf_tab(b"a\r\n \t", None)]
#[case::whitespace_only_line(b"a\n \nb", Some(1..2))]
fn test_auto_search_l_within_whitespace_at_end_continues(
    #[case] input: &[u8],
    #[values(false, true)] end: bool,
    #[case] expected: Option<Range<usize>>,
) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_l_within(input, true, end), expected);
}

// A `\n` that starts the buffer is found only when `start` tells that it is not the end of a `\r\n` before the buffer,
// and then ends a line that the line after it may continue, as any other `\n` does.
#[rstest]
#[case::start(b"\nb\nc", true, Some(0..1))]
#[case::inside(b"\nb\nc", false, Some(2..3))]
#[case::start_indent(b"\n  x\nz", true, Some(4..5))]
#[case::start_tab(b"\n\tx\nz", true, Some(3..4))]
#[case::start_close(b"\n}\nz", true, Some(2..3))]
#[case::start_crlf_indent(b"\r\n  x\nz", true, Some(5..6))]
fn test_auto_search_l_within_newline_at_start(
    #[case] input: &[u8],
    #[case] start: bool,
    #[case] expected: Option<Range<usize>>,
) {
    assert_eq!(PrettyCompatibleSearcher.search_l_within(input, start, false), expected);
}

// Test all continuation characters systematically
#[rstest]
#[case(b'}')]
#[case(b' ')]
#[case(b'\t')]
fn test_auto_all_continuation_chars_search_r(#[case] cont: u8) {
    let searcher = PrettyCompatibleSearcher;
    let mut input = Vec::from(&b"line\n"[..]);
    input.push(cont);

    let result = searcher.search_r(&input, false);
    assert_eq!(result, None, "Should skip continuation character {:?}", cont as char);
}

#[rstest]
#[case(b'}')]
#[case(b' ')]
#[case(b'\t')]
fn test_auto_all_continuation_chars_search_l(#[case] cont: u8) {
    let searcher = PrettyCompatibleSearcher;
    let mut input = Vec::from(&b"line\n"[..]);
    input.push(cont);

    let result = searcher.search_l(&input, false);
    assert_eq!(result, None, "Should skip continuation character {:?}", cont as char);
}

// Test mixed line endings
#[rstest]
#[case(b"a\nb\r\nc\nd", false)]
#[case(b"a\r\nb\nc\r\nd", false)]
fn test_auto_mixed_line_endings_search_r(#[case] input: &[u8], #[case] edge: bool) {
    let searcher = PrettyCompatibleSearcher;
    let result = searcher.search_r(input, edge);
    assert!(result.is_some(), "Should handle mixed line endings");

    let range = result.unwrap();
    let delimiter = &input[range.clone()];
    assert!(delimiter == b"\n" || delimiter == b"\r\n");
}

#[rstest]
#[case(b"a\nb\r\nc\nd", false)]
#[case(b"a\r\nb\nc\r\nd", false)]
fn test_auto_mixed_line_endings_search_l(#[case] input: &[u8], #[case] edge: bool) {
    let searcher = PrettyCompatibleSearcher;
    let result = searcher.search_l(input, edge);
    assert!(result.is_some(), "Should handle mixed line endings");

    let range = result.unwrap();
    let delimiter = &input[range.clone()];
    assert!(delimiter == b"\n" || delimiter == b"\r\n");
}

// Test sequences of all continuations followed by valid delimiter
#[rstest]
#[case(b"a\n}\n x\n\tb\nc", Some(9..10))]
#[case(b"a\n}\n}\n}b\nc", Some(8..9))]
#[case(b"x\n a\n\tb\n}y\nz", Some(10..11))]
fn test_auto_continuation_sequences_search_r(#[case] input: &[u8], #[case] expected: Option<Range<usize>>) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_r(input, false), expected);
}

#[rstest]
#[case(b"a\n}\n x\n\tb\nc", Some(9..10))]
#[case(b"a\n}\n}\n}b\nc", Some(8..9))]
#[case(b"x\n a\n\tb\n}y\nz", Some(10..11))]
fn test_auto_continuation_sequences_search_l(#[case] input: &[u8], #[case] expected: Option<Range<usize>>) {
    let searcher = PrettyCompatibleSearcher;
    assert_eq!(searcher.search_l(input, false), expected);
}

// Test very long lines
#[rstest]
#[case(1000)]
#[case(10000)]
fn test_auto_long_lines(#[case] length: usize) {
    let searcher = PrettyCompatibleSearcher;
    let mut input = vec![b'x'; length];
    input.push(b'\n');
    input.push(b'y');

    let result = searcher.search_r(&input, false);
    assert_eq!(result, Some(length..length + 1));

    let result = searcher.search_l(&input, false);
    assert_eq!(result, Some(length..length + 1));
}

// Test exact boundary positions
#[rstest]
#[case(b"\n", true, 0, 1)]
#[case(b"\r\n", true, 0, 2)]
#[case(b"x\n", true, 1, 2)]
#[case(b"x\r\n", true, 1, 3)]
fn test_auto_exact_edge_boundaries_search_r(
    #[case] input: &[u8],
    #[case] edge: bool,
    #[case] exp_start: usize,
    #[case] exp_end: usize,
) {
    let searcher = PrettyCompatibleSearcher;
    let result = searcher.search_r(input, edge);
    assert_eq!(result, Some(exp_start..exp_end));
}

#[test]
fn test_auto_exact_edge_boundaries_search_l() {
    let searcher = PrettyCompatibleSearcher;

    let result = searcher.search_l(b"\nx", true);
    assert_eq!(result, Some(0..1));

    let result = searcher.search_l(b"\nx", false);
    assert_eq!(result, None);
}

// Multi-chunk processing test
#[rstest]
#[case(b"line1\n", b"line2\n", b"line3\n")]
#[case(b"a\n", b"b\n", b"c\n")]
fn test_auto_scanner_simulation_no_extra_blocks(#[case] chunk1: &[u8], #[case] chunk2: &[u8], #[case] chunk3: &[u8]) {
    let searcher = PrettyCompatibleSearcher;

    // Simulate scanner behavior across chunk boundaries
    // Chunk 1: ends with \n
    let partial1 = searcher.partial_match_r(chunk1);
    assert!(partial1.is_some(), "Should detect partial match at end of chunk1");

    // Combine chunk1 remainder with chunk2
    let mut combined = Vec::new();
    if let Some(pos) = partial1 {
        combined.extend_from_slice(&chunk1[pos..]);
    }
    combined.extend_from_slice(chunk2);

    // Should find delimiter in combined
    let found = searcher.search_l(&combined, false);
    assert!(found.is_some(), "Should find delimiter across boundary");

    // Chunk 2: ends with \n
    let partial2 = searcher.partial_match_r(chunk2);
    assert!(partial2.is_some(), "Should detect partial match at end of chunk2");

    // Combine chunk2 remainder with chunk3
    let mut combined2 = Vec::new();
    if let Some(pos) = partial2 {
        combined2.extend_from_slice(&chunk2[pos..]);
    }
    combined2.extend_from_slice(chunk3);

    // Should find delimiter in combined2
    let found2 = searcher.search_l(&combined2, false);
    assert!(found2.is_some(), "Should find delimiter across second boundary");
}

// A lookahead of another searcher is a mistake of the caller.
#[cfg(debug_assertions)]
#[test]
#[should_panic(expected = "lookahead of another searcher")]
fn test_auto_lookahead_of_another_searcher() {
    _ = PrettyCompatibleSearcher.search_r_within(b"{}", false, &Lookahead::Bytes(Default::default()));
}
