// std imports
use std::ops::Range;

// third-party imports
use memchr::{memmem, memrchr};

// relative imports
use super::Lookahead as AnyLookahead;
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
/// followed by a line that does not continue the previous one, see [`Lookahead::continues`].
pub struct PrettyCompatibleSearcher;

impl Search for PrettyCompatibleSearcher {
    /// Whitespace that runs up to the end of the buffer continues the line before it, also with `edge`, which a reader
    /// passes once it has read all the data available so far, as the line may still go on after that.
    ///
    /// A line break that ends the buffer is a delimiter at once, so that an entry is not held back until the next line
    /// arrives, unless the line before it shows by its layout that a pretty-printed JSON object goes on: it is the
    /// opening line of an object, see [`opens_object`], or an indented line of a message whose first line is one and
    /// no line of which starts with `}`. A line that starts with `}` closes the object, as the content of a
    /// pretty-printed object is indented.
    #[inline]
    fn search_r(&self, buf: &[u8], _edge: bool) -> Option<Range<usize>> {
        if buf.last() != Some(&b'\n') {
            return search_r(buf, buf.len(), true, Lookahead::MORE);
        }
        let last = NewlineSearcher.search_r(buf, false)?;
        let start = memrchr(b'\n', &buf[..last.start]).map_or(0, |i| i + 1);
        // The search before the line starts at the line break that ends the line before it, which it finds at once.
        let before = || search_r(buf, start, true, Lookahead::MORE);
        match &buf[start..last.start] {
            [b' ' | b'\t', ..] => {
                let delimiter = before();
                let message = &buf[delimiter.as_ref().map_or(0, |range| range.end)..start];
                let end = NewlineSearcher
                    .search_l(message, true)
                    .map_or(message.len(), |range| range.start);
                // A line of the message that starts with `}` has closed the object already.
                if opens_object(&message[..end]) && memmem::find(&message[end..], b"\n}").is_none() {
                    return delimiter;
                }
            }
            line if opens_object(line) => return before(),
            _ => {}
        }
        Some(last)
    }

    /// The `\r` of a `\r\n` may be at the end of the buffer before, so a `\n` that starts the buffer is left to it,
    /// unless `start` tells that nothing is before, and a `\n` that the data after the buffer starts with is found
    /// together with the `\r` before it, or, after an empty buffer, left to the buffer before in the same way.
    #[inline]
    fn search_r_within(&self, buf: &[u8], start: bool, after: &AnyLookahead) -> Option<Range<usize>> {
        let after = Lookahead::from(after);
        let mut r = buf.len();
        if let Some(boundary) = after.newline {
            let l = if buf.last() == Some(&b'\r') { r - 1 } else { r };
            if boundary {
                return (start || r != 0).then_some(l..r + 1);
            }
            r = l;
        }
        search_r(buf, r, start, after)
    }

    #[inline]
    fn lookahead(&self, buf: &[u8], after: &AnyLookahead) -> AnyLookahead {
        AnyLookahead::Auto(Lookahead::from(after).fold(buf))
    }

    /// Whitespace that runs up to the end of the buffer is a whitespace-only line with `edge`, which tells that the
    /// buffer holds whole entries.
    ///
    /// With `edge`, the buffer starts at the start of the data, so a delimiter that starts it ends an empty message,
    /// whatever the line after it is.
    #[inline]
    fn search_l(&self, buf: &[u8], edge: bool) -> Option<Range<usize>> {
        if !edge {
            return search_l(buf, false, Lookahead::MORE);
        }
        // A `\n` or `\r\n` that starts the buffer fits in its first 2 bytes; searching only those keeps the whole buffer
        // to a single search when the buffer starts otherwise.
        NewlineSearcher
            .search_l(&buf[..buf.len().min(2)], true)
            .filter(|range| range.start == 0)
            .or_else(|| search_l(buf, true, Lookahead::END))
    }

    /// Whitespace that runs up to the end of the buffer continues the line before it, also with `end`, which a reader
    /// passes once it has read all the data available so far, as the line may still go on after that, see
    /// [`Self::search_r`].
    ///
    /// The buffer is a part of a message that goes on before it, so a `\n` that starts the buffer ends a line of that
    /// message, which the line after it may continue, as any other `\n` does.
    #[inline]
    fn search_l_within(&self, buf: &[u8], start: bool, end: bool) -> Option<Range<usize>> {
        _ = end;
        search_l(buf, start, Lookahead::MORE)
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

/// Tells whether `line`, without its line ending, is the opening line of a pretty-printed JSON object: it starts and
/// ends with `{`, so the object goes on in the lines after it. A JSON-L record, which ends with `}`, is not one.
#[inline]
fn opens_object(line: &[u8]) -> bool {
    matches!(line, [b'{'] | [b'{', .., b'{'])
}

/// Searches for the delimiter from the right in `buf[..r]`, where `after` describes the data after `buf`, see
/// [`Lookahead::continues`]. Unless `start` is true, a `\n` that starts the buffer is not found.
#[inline]
fn search_r(buf: &[u8], mut r: usize, start: bool, after: Lookahead) -> Option<Range<usize>> {
    while let Some(range) = NewlineSearcher.search_r(&buf[..r], false) {
        if range.start == 0 && !start && buf[0] == b'\n' {
            return None;
        }
        if !after.continued_by(&buf[range.end..]) {
            return Some(range);
        }

        r = range.start;
    }
    None
}

/// Searches for the delimiter from the left in `buf`, where `after` describes the data after `buf`, see
/// [`Lookahead::continues`]. With `start`, a `\n` that starts the buffer is a delimiter, not the end of a `\r\n` whose
/// `\r` is before the buffer.
#[inline]
fn search_l(buf: &[u8], start: bool, after: Lookahead) -> Option<Range<usize>> {
    let mut l = 0;
    while let Some(range) = NewlineSearcher.search_l(&buf[l..], start) {
        let range = (l + range.start)..(l + range.end);

        if !after.continued_by(&buf[range.end..]) {
            return Some(range);
        }

        l = range.end;
    }
    None
}

/// Describes the start of the data after a buffer, see [`AnyLookahead`]: how its first line starts, whether that line
/// holds only spaces and tabs, and, when the data starts with a `\n`, whether the line after it starts an entry.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Lookahead {
    first: First,
    blank: bool,
    newline: Option<bool>,
}

/// How a line starts.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum First {
    /// With a `}`.
    Close,
    /// With a space or a tab.
    Indent,
    /// With anything else, or the line is empty.
    Other,
}

impl First {
    #[inline]
    fn of(c: u8) -> Self {
        match c {
            b'}' => Self::Close,
            b' ' | b'\t' => Self::Indent,
            _ => Self::Other,
        }
    }
}

impl Lookahead {
    /// The end of the data, which ends the line.
    const END: Self = Self {
        first: First::Other,
        blank: true,
        newline: None,
    };

    /// Data that may go on after the buffer, as when a reader has read all the data available so far, or when a large
    /// entry is read in parts. It counts as something else than whitespace, so that whitespace that runs up to the
    /// end of the buffer continues the line before it.
    const MORE: Self = Self {
        first: First::Other,
        blank: false,
        newline: None,
    };

    /// Tells whether the line continues the previous line: it starts with `}`, or with a space or a tab and holds
    /// something else than spaces and tabs before its line end. A line holding only spaces and tabs is an empty line,
    /// which does not continue the previous one.
    #[inline]
    fn continues(self) -> bool {
        match self.first {
            First::Close => true,
            First::Indent => !self.blank,
            First::Other => false,
        }
    }

    /// Tells whether the line at the start of the data that starts with `buf` and goes on as `self` describes
    /// continues the previous line, see [`Self::continues`].
    ///
    /// It gives the same answer as `self.head(buf).continues()`, but decides by the first byte alone unless the line
    /// is indented, which keeps the search for delimiters as fast as it is without a lookahead.
    #[inline]
    fn continued_by(self, buf: &[u8]) -> bool {
        match buf.first() {
            None => self.continues(),
            Some(b'}') => true,
            Some(b' ' | b'\t') => self.head(buf).continues(),
            Some(_) => false,
        }
    }

    /// Returns the lookahead for the data that starts with `buf` and goes on as `self` describes.
    #[inline]
    fn fold(self, buf: &[u8]) -> Self {
        let head = self.head(buf);
        match buf.first() {
            Some(b'\n') => Self {
                newline: Some(!self.head(&buf[1..]).continues()),
                ..head
            },
            _ => head,
        }
    }

    /// Returns the lookahead for the data that starts with `buf` and goes on as `self` describes, apart from whether
    /// the data starts with a `\n`.
    #[inline]
    fn head(self, buf: &[u8]) -> Self {
        let Some(&first) = buf.first() else {
            return self;
        };
        let blank = match buf.iter().position(|&b| b != b' ' && b != b'\t') {
            None => self.blank,
            Some(i) => match &buf[i..] {
                [b'\n', ..] | [b'\r', b'\n', ..] => true,
                [b'\r'] => self.newline.is_some(),
                _ => false,
            },
        };
        Self {
            first: First::of(first),
            blank,
            newline: None,
        }
    }
}

impl From<&AnyLookahead> for Lookahead {
    /// Takes the end of the data for [`AnyLookahead::End`]. A lookahead of another searcher is a mistake of the
    /// caller, which also counts as the end of the data in a release build.
    #[inline]
    fn from(after: &AnyLookahead) -> Self {
        after.debug_check(matches!(after, AnyLookahead::Auto(_)));
        match after {
            AnyLookahead::Auto(after) => *after,
            _ => Self::END,
        }
    }
}

#[cfg(test)]
mod tests;
