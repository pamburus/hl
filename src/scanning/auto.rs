// std imports
use std::ops::Range;

// relative imports
use super::{Delimit, NewlineSearcher, Search};

#[derive(Clone)]
pub struct PrettyCompatibleDelimiter;

impl Delimit for PrettyCompatibleDelimiter {
    type Searcher = PrettyCompatibleSearcher;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        Self::Searcher {}
    }
}

/// Searches for a new line in a byte slice that can be either LF or CRLF
/// followed by a line that does not continue the previous one, see [`continues`].
pub struct PrettyCompatibleSearcher;

impl Search for PrettyCompatibleSearcher {
    /// Whitespace that runs up to the end of the buffer continues the line before it, also with `edge`, which a reader
    /// passes once it has read all the data available so far, as the line may still go on after that.
    #[inline]
    fn search_r(&self, buf: &[u8], _edge: bool) -> Option<Range<usize>> {
        search_r(buf, false)
    }

    #[inline]
    fn search_r_within(&self, buf: &[u8], _start: bool, end: bool) -> Option<Range<usize>> {
        search_r(buf, end)
    }

    #[inline]
    fn search_l(&self, buf: &[u8], edge: bool) -> Option<Range<usize>> {
        let mut l = 0;
        while let Some(range) = NewlineSearcher.search_l(&buf[l..], edge) {
            let range = (l + range.start)..(l + range.end);

            if edge && range.start == 0 {
                return Some(range);
            }

            // The data may go on after the buffer, as when a large entry is read in parts.
            if !continues(&buf[range.end..], false) {
                return Some(range);
            }

            l = range.end;
        }
        None
    }

    #[inline]
    fn partial_match_r(&self, buf: &[u8]) -> Option<usize> {
        if let Some(m) = NewlineSearcher.partial_match_r(buf) {
            return Some(m);
        }
        if let Some(&b'\n') = buf.last() {
            if buf.len() >= 2 && buf[buf.len() - 2] == b'\r' {
                return Some(buf.len() - 2);
            }
            return Some(buf.len() - 1);
        }
        None
    }

    #[inline]
    fn partial_match_l(&self, buf: &[u8]) -> Option<usize> {
        NewlineSearcher.partial_match_l(buf)
    }
}

/// Searches for the delimiter from the right, where `end` tells that the line at the end of the buffer ends there,
/// see [`continues`].
#[inline]
fn search_r(buf: &[u8], end: bool) -> Option<Range<usize>> {
    let mut r = buf.len();
    while let Some(range) = NewlineSearcher.search_r(&buf[..r], end) {
        if !continues(&buf[range.end..], end) {
            return Some(range);
        }

        r = range.start;
    }
    None
}

/// Tells whether the line at the start of `buf` continues the previous line:
/// it starts with `}`, or with a space or a tab and holds something else than whitespace.
/// A line holding only whitespace is an empty line, which does not continue the previous one.
/// Unless `end` is true, the line may go on after `buf`, so whitespace that runs up to its end continues.
#[inline]
fn continues(buf: &[u8], end: bool) -> bool {
    match buf.first() {
        Some(b'}') => true,
        Some(b' ' | b'\t') => {
            let i = buf.iter().position(|&b| b != b' ' && b != b'\t').unwrap_or(buf.len());
            match &buf[i..] {
                [b'\n', ..] | [b'\r', b'\n', ..] => false,
                [] | [b'\r'] => !end,
                _ => true,
            }
        }
        _ => false,
    }
}

#[cfg(test)]
mod tests;
