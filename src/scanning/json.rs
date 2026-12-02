// std imports
use std::ops::Range;

// third-party imports
use memchr::{memchr, memchr2_iter, memrchr, memrchr2_iter};

// relative imports
use super::Lookahead as AnyLookahead;
use super::{Delimit, Search, Start};

#[derive(Clone)]
pub struct JsonDelimiter;

impl Delimit for JsonDelimiter {
    type Searcher = JsonDelimitSearcher;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        Self::Searcher {}
    }
}

/// Searches for a whitespace boundary between two top-level JSON objects.
pub struct JsonDelimitSearcher;

impl Search for JsonDelimitSearcher {
    #[inline]
    fn search_r(&self, buf: &[u8], edge: bool) -> Option<Range<usize>> {
        search_r(buf, edge, edge)
    }

    /// A boundary after a `}` needs the next object, or something else than JSON, to start after it. So the end of
    /// the data is no boundary, and nor is the end of the whitespace before a delimiter found before, which is only a
    /// part of the whitespace between two objects.
    #[inline]
    fn search_r_within(&self, buf: &[u8], start: bool, after: &AnyLookahead) -> Option<Range<usize>> {
        let t = buf.iter().rposition(|&c| !whitespace(c)).map_or(0, |i| i + 1);
        let after = Lookahead::from(after).fold(&buf[t..]);
        if let Some(newline) = after.newline {
            match (t.checked_sub(1).map(|i| buf[i]), after.next) {
                (Some(c), _) if continues_value(c) => {}
                (Some(_), Next::Open(open)) => return Some(t..t.saturating_add(open)),
                (Some(b'}'), Next::Other) => return Some(t..t.saturating_add(newline)),
                (None, Next::Open(open)) if start => return Some(t..t.saturating_add(open)),
                _ => {}
            }
        }
        search_r(buf, start, false)
    }

    #[inline]
    fn lookahead(&self, buf: &[u8], after: &AnyLookahead) -> AnyLookahead {
        AnyLookahead::Json(Lookahead::from(after).fold(buf))
    }

    #[inline]
    fn search_l(&self, buf: &[u8], edge: bool) -> Option<Range<usize>> {
        self.search_l_within(buf, edge, edge)
    }

    /// A boundary after a `}` that runs up to the end of the buffer needs `end`, as the next object, or something else
    /// than JSON, has to start after it.
    #[inline]
    fn search_l_within(&self, buf: &[u8], start: bool, end: bool) -> Option<Range<usize>> {
        for i in memchr2_iter(b'{', b'}', buf) {
            if let Some(range) = resolve_delimiter(buf, i, start, end) {
                return Some(range);
            }
        }
        None
    }

    #[inline]
    fn search_l_after(&self, buf: &[u8], start: Start, end: bool) -> Option<Range<usize>> {
        if start == Start::AfterLineBreak
            && let Some(i) = memchr(b'{', buf)
            && whitespace_only(&buf[..i])
        {
            // The delimiter is longer than the scanner could hold. These are the bytes still available of it.
            return Some(find_left_boundary_begin(&buf[..i], true).unwrap_or(0)..i);
        }
        self.search_l_within(buf, start.allows_boundary(), end)
    }

    #[inline]
    fn start_after(&self, buf: &[u8], start: bool) -> bool {
        self.context_after(buf, start.into()).allows_boundary()
    }

    /// Whitespace before a `{` is no boundary after a byte that [`continues_value`]. Otherwise, keep a trailing LF
    /// as context when its whitespace is too long to fit in the scanner's buffer.
    #[inline]
    fn context_after(&self, buf: &[u8], start: Start) -> Start {
        let mut newline = false;
        for &c in buf.iter().rev() {
            if !whitespace(c) {
                return if continues_value(c) {
                    Start::Blocked
                } else if newline {
                    Start::AfterLineBreak
                } else {
                    Start::Allowed
                };
            }
            newline |= c == b'\n';
        }
        if newline && start.allows_boundary() {
            Start::AfterLineBreak
        } else {
            start
        }
    }

    #[inline]
    fn partial_match_r(&self, buf: &[u8]) -> Option<usize> {
        if let Some(i) = memrchr(b'}', buf)
            && whitespace_only(&buf[i + 1..])
        {
            return Some(i + 1);
        }
        // A following opening brace can make the trailing line break and indentation a delimiter.
        find_left_boundary_begin(buf, true).or_else(|| {
            // The LF of a CRLF may be in the next read.
            (buf.last() == Some(&b'\r')).then(|| buf.len() - 1)
        })
    }

    #[inline]
    fn extends_partial_match(&self, buf: &[u8]) -> Option<bool> {
        Some(whitespace_only(buf))
    }

    #[inline]
    fn partial_match_l(&self, buf: &[u8]) -> Option<usize> {
        if let Some(i) = memchr(b'{', buf)
            && whitespace_only(&buf[..i])
        {
            return Some(i);
        }
        None
    }
}

#[inline]
fn search_r(buf: &[u8], start: bool, end: bool) -> Option<Range<usize>> {
    for i in memrchr2_iter(b'{', b'}', buf) {
        if let Some(range) = resolve_delimiter(buf, i, start, end) {
            return Some(range);
        }
    }
    None
}

#[inline]
fn whitespace_only(s: &[u8]) -> bool {
    s.iter().all(|&c| whitespace(c))
}

#[inline]
fn whitespace(c: u8) -> bool {
    matches!(c, b' ' | b'\t' | b'\n' | b'\r')
}

/// Tells that a JSON value goes on after `c`, so that whitespace after it, before a `{`, is no boundary.
#[inline]
fn continues_value(c: u8) -> bool {
    matches!(c, b',' | b'[' | b':')
}

/// Describes the start of the data after a buffer, see [`AnyLookahead`]: the whitespace it starts with, and what comes
/// after it. The offsets count from the start of the data after the buffer.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Lookahead {
    /// The offset right after the first `\n` of the whitespace.
    newline: Option<usize>,
    next: Next,
}

/// What comes after the whitespace that the data starts with.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Next {
    /// The end of the data.
    End,
    /// A `{` at the given offset.
    Open(usize),
    /// A byte that is only found inside a JSON value: `,`, `[`, `]` or `}`.
    Inner,
    /// Anything else.
    Other,
}

impl Lookahead {
    /// The end of the data.
    const END: Self = Self {
        newline: None,
        next: Next::End,
    };

    /// Returns the lookahead for the data that starts with `buf` and goes on as `self` describes.
    ///
    /// An offset that does not fit in `usize` saturates, which only whitespace longer than the address space can make.
    #[inline]
    fn fold(self, buf: &[u8]) -> Self {
        let mut newline = None;
        for (i, &c) in buf.iter().enumerate() {
            let next = match c {
                c if whitespace(c) => {
                    if c == b'\n' {
                        newline = newline.or(Some(i + 1));
                    }
                    continue;
                }
                b'{' => Next::Open(i),
                b',' | b'[' | b']' | b'}' => Next::Inner,
                _ => Next::Other,
            };
            return Self { newline, next };
        }
        let shift = |offset: usize| buf.len().saturating_add(offset);
        Self {
            newline: newline.or(self.newline.map(shift)),
            next: match self.next {
                Next::Open(offset) => Next::Open(shift(offset)),
                next => next,
            },
        }
    }
}

impl From<&AnyLookahead> for Lookahead {
    /// Takes the end of the data for [`AnyLookahead::End`]. A lookahead of another searcher is a mistake of the
    /// caller, which also counts as the end of the data in a release build.
    #[inline]
    fn from(after: &AnyLookahead) -> Self {
        after.debug_check(matches!(after, AnyLookahead::Json(_)));
        match after {
            AnyLookahead::Json(after) => *after,
            _ => Self::END,
        }
    }
}

#[inline]
fn find_left_boundary_begin(s: &[u8], edge: bool) -> Option<usize> {
    let mut first_newline = None;
    for (i, &c) in s.iter().enumerate().rev() {
        match c {
            b' ' | b'\t' => {}
            b'\n' => {
                if first_newline.is_none() {
                    first_newline = Some(i)
                }
            }
            b'\r' => {
                if first_newline == Some(i + 1) {
                    first_newline = Some(i);
                }
            }
            c if continues_value(c) => return None,
            _ => return first_newline,
        }
    }
    if edge { first_newline } else { None }
}

#[inline]
fn find_right_boundary_end(s: &[u8], edge: bool) -> Option<usize> {
    let mut first_newline = None;
    for (i, &c) in s.iter().enumerate() {
        match c {
            b' ' | b'\t' | b'\r' => {}
            b'\n' => {
                if first_newline.is_none() {
                    first_newline = Some(i + 1);
                }
            }
            b',' | b'[' | b']' | b'}' => return None,
            _ => return first_newline,
        }
    }
    if edge { first_newline } else { None }
}

/// Resolves the delimiter at the brace at `i`, where `start` and `end` tell that `buf` starts at the start of the data
/// and ends at the end of the data.
#[inline]
fn resolve_delimiter(buf: &[u8], i: usize, start: bool, end: bool) -> Option<Range<usize>> {
    let c = buf[i];
    match c {
        b'}' => {
            let i = i + 1;
            if i < buf.len()
                && let Some(j) = find_right_boundary_end(&buf[i..], end)
            {
                let j = i + j;
                return Some(i..j);
            }
        }
        b'{' => {
            if i != 0
                && let Some(j) = find_left_boundary_begin(&buf[..i], start)
            {
                return Some(j..i);
            }
        }
        _ => unreachable!(),
    }
    None
}

#[cfg(test)]
mod tests;
