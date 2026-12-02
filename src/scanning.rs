// std imports
use std::cmp::min;
use std::collections::VecDeque;
use std::convert::From;
use std::io::Read;
use std::ops::{Deref, Range};
use std::sync::Arc;

// third-party imports
use memchr::{memchr, memmem, memrchr};
use serde::{Deserialize, Serialize};

// local imports
use crate::error::*;
use crate::pool::{Pool, Pooled, Recycler};

// ---

mod auto;
mod json;

pub use auto::PrettyCompatibleDelimiter;
pub use json::JsonDelimiter;

/// Scans input stream and splits it into segments containing a whole number of tokens delimited by the given delimiter.
/// If a single token exceeds size of a buffer allocated by SegmentBufFactory, it is split into multiple Incomplete segments.
pub struct Scanner<D> {
    delimiter: D,
    sf: Arc<SegmentBufFactory>,
}

impl<D: Delimit> Scanner<D> {
    /// Returns a new Scanner with the given parameters.
    #[inline]
    pub fn new(sf: Arc<SegmentBufFactory>, delimiter: D) -> Self {
        Self { delimiter, sf }
    }

    /// Returns an iterator over segments found in the input.
    #[inline]
    pub fn items<'a, 'b>(&'a self, input: &'b mut dyn Read) -> ScannerIter<'a, 'b, D> {
        ScannerIter::new(self, input)
    }
}

// ---

/// Defines a token delimiter for Scanner.
#[derive(Clone, Debug, PartialEq, Eq, Hash, Serialize, Deserialize, Default)]
pub enum Delimiter {
    #[default]
    PrettyCompatible,
    Byte(u8),
    Bytes(Arc<[u8]>),
    Char(char),
    Str(Arc<str>),
    Newline,
    Json,
}

impl From<u8> for Delimiter {
    #[inline]
    fn from(d: u8) -> Self {
        Self::Byte(d)
    }
}

impl From<Arc<[u8]>> for Delimiter {
    #[inline]
    fn from(d: Arc<[u8]>) -> Self {
        Self::Bytes(d)
    }
}

impl From<Vec<u8>> for Delimiter {
    #[inline]
    fn from(d: Vec<u8>) -> Self {
        Self::Bytes(d.into())
    }
}

impl From<&[u8]> for Delimiter {
    #[inline]
    fn from(d: &[u8]) -> Self {
        Self::Bytes(d.into())
    }
}

impl From<char> for Delimiter {
    #[inline]
    fn from(d: char) -> Self {
        Self::Char(d)
    }
}

impl From<&str> for Delimiter {
    #[inline]
    fn from(d: &str) -> Self {
        Self::Str(d.into())
    }
}

impl From<Arc<str>> for Delimiter {
    #[inline]
    fn from(d: Arc<str>) -> Self {
        Self::Str(d)
    }
}

impl From<String> for Delimiter {
    #[inline]
    fn from(d: String) -> Self {
        Self::Str(d.into())
    }
}

impl From<Newline> for Delimiter {
    #[inline]
    fn from(_: Newline) -> Self {
        Self::Newline
    }
}

impl Delimit for Delimiter {
    type Searcher = Arc<dyn Search>;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        match self {
            Self::Byte(b) => Arc::new(b.into_searcher()),
            Self::Bytes(b) => Arc::new(b.into_searcher()),
            Self::Char(c) => Arc::new(c.into_searcher()),
            Self::Str(s) => Arc::new(s.into_searcher()),
            Self::Newline => Arc::new(Newline.into_searcher()),
            Self::Json => Arc::new(JsonDelimiter.into_searcher()),
            Self::PrettyCompatible => Arc::new(PrettyCompatibleDelimiter.into_searcher()),
        }
    }
}

// ---

/// Defines a trait for token delimiters for Scanner.
pub trait Delimit: Clone {
    type Searcher: Search;

    fn into_searcher(self) -> Self::Searcher;
}

impl Delimit for u8 {
    type Searcher = u8;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        self
    }
}

impl Delimit for &[u8] {
    type Searcher = SubStrSearcher<Self>;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        SubStrSearcher::new(self)
    }
}

impl Delimit for char {
    type Searcher = SubStrSearcher<heapless::Vec<u8, 4>>;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        let mut buf = [0; 4];
        self.encode_utf8(&mut buf);
        SubStrSearcher::new(heapless::Vec::from_slice(&buf[..self.len_utf8()]).unwrap())
    }
}

impl Delimit for &str {
    type Searcher = SubStrSearcher<Self>;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        SubStrSearcher::new(self)
    }
}

impl Delimit for &String {
    type Searcher = SubStrSearcher<Self>;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        SubStrSearcher::new(self)
    }
}

impl Delimit for String {
    type Searcher = SubStrSearcher<Self>;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        SubStrSearcher::new(self)
    }
}

impl Delimit for Vec<u8> {
    type Searcher = SubStrSearcher<Self>;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        SubStrSearcher::new(self)
    }
}

impl Delimit for Arc<[u8]> {
    type Searcher = SubStrSearcher<Self>;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        SubStrSearcher::new(self)
    }
}

impl Delimit for Arc<str> {
    type Searcher = SubStrSearcher<Self>;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        SubStrSearcher::new(self)
    }
}

impl Delimit for &Delimiter {
    type Searcher = Arc<dyn Search>;

    #[inline]
    fn into_searcher(self) -> Self::Searcher {
        self.clone().into_searcher()
    }
}

// ---

/// Defines a smart new line delimiter that can be either LF or CRLF.
#[derive(Clone)]
pub struct Newline;

impl Delimit for Newline {
    type Searcher = NewlineSearcher;

    #[inline(always)]
    fn into_searcher(self) -> Self::Searcher {
        Self::Searcher {}
    }
}

// ---

/// Describes the data after a buffer, as far as a searcher needs it to decide on a delimiter at the end of the buffer.
///
/// A reader that reads data backwards in blocks makes it with [`Search::lookahead`] from the blocks it has read, so
/// that it finds the delimiters it would find in all of the data at once.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Lookahead {
    /// Nothing after the buffer belongs to the entry it ends with, as the buffer ends at the end of the data, or right
    /// before a delimiter the searcher found before.
    End,
    /// More data follows the buffer, which a searcher whose delimiters do not depend on the data after them keeps
    /// nothing of.
    More,
    /// The data after the buffer for [`JsonDelimitSearcher`](json::JsonDelimitSearcher).
    Json(json::Lookahead),
    /// The data after the buffer for [`PrettyCompatibleSearcher`](auto::PrettyCompatibleSearcher).
    Auto(auto::Lookahead),
    /// The data after the buffer for a searcher of a fixed sequence of bytes.
    Bytes(BytesLookahead),
}

/// Holds the first bytes of the data after a buffer, as many as a delimiter that starts in the buffer can reach.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct BytesLookahead {
    prefix: Vec<u8>,
}

impl Lookahead {
    /// Checks in a debug build that the lookahead is [`Lookahead::End`] or, as `own` tells, one that the searcher makes
    /// itself, as a lookahead of another searcher is a mistake of the caller.
    #[inline]
    fn debug_check(&self, own: bool) {
        debug_assert!(own || *self == Self::End, "lookahead of another searcher: {self:?}");
    }
}

// ---

/// Context carried from the preceding part of a message into a forward search.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Start {
    /// A delimiter can start at the left edge.
    Allowed,
    /// The preceding part shows that the message continues across the left edge.
    Blocked,
    /// An LF and any whitespace after it were emitted with preceding parts.
    AfterLineBreak,
}

impl Start {
    #[inline]
    fn allows_boundary(self) -> bool {
        self != Self::Blocked
    }
}

impl From<bool> for Start {
    #[inline]
    fn from(allowed: bool) -> Self {
        if allowed { Self::Allowed } else { Self::Blocked }
    }
}

/// Defines a token delimiter search algorithm.
pub trait Search {
    /// Searches for the delimiter in the buffer from the right.
    ///
    /// The `edge` flag tells that the buffer ends at the end of the data, and, for a searcher that looks at the start
    /// of the buffer too, that it starts at the start of the data, see [`Search::search_r_within`].
    #[must_use]
    fn search_r(&self, buf: &[u8], edge: bool) -> Option<Range<usize>>;

    /// Searches for the delimiter in the buffer from the right, telling apart what is known about each edge of it.
    ///
    /// The `start` flag tells that the buffer starts at the start of the data.
    /// The `after` lookahead describes the data after the buffer, see [`Lookahead`]. A delimiter that the data after
    /// the buffer completes or decides starts in the buffer, and its range ends after it.
    /// A searcher that does not need `start` or `after` to decide a delimiter may ignore them.
    #[must_use]
    #[inline]
    fn search_r_within(&self, buf: &[u8], start: bool, after: &Lookahead) -> Option<Range<usize>> {
        _ = start;
        after.debug_check(*after == Lookahead::More);
        self.search_r(buf, *after == Lookahead::End)
    }

    /// Returns the lookahead for the data that starts with `buf` and goes on as `after` describes.
    ///
    /// The default keeps nothing of the data, for a searcher whose delimiters do not depend on the data after them.
    #[must_use]
    #[inline]
    fn lookahead(&self, buf: &[u8], after: &Lookahead) -> Lookahead {
        _ = buf;
        after.debug_check(*after == Lookahead::More);
        Lookahead::More
    }

    /// Searches for the delimiter in the buffer from the left.
    ///
    /// The `edge` flag tells that the buffer starts at the start of the data, and, for a searcher that looks at the end
    /// of the buffer too, that it ends at the end of the data, see [`Search::search_l_within`].
    #[must_use]
    fn search_l(&self, buf: &[u8], edge: bool) -> Option<Range<usize>>;

    /// Searches for the delimiter in the buffer from the left, telling apart what is known about each edge of it.
    ///
    /// The `start` flag tells whether the data before the buffer allows a delimiter at its left edge,
    /// see [`Search::start_after`].
    /// The `end` flag tells that the buffer ends at the end of the data, as the `edge` of [`Search::search_r`] does,
    /// and not, as in a part of a large entry, that the data may go on after it.
    /// The default calls [`Search::search_l`] with `start`, for a searcher that does not need `end` to decide a
    /// delimiter.
    #[must_use]
    #[inline]
    fn search_l_within(&self, buf: &[u8], start: bool, end: bool) -> Option<Range<usize>> {
        _ = end;
        self.search_l(buf, start)
    }

    /// Searches forward using the context from the preceding part of a message.
    #[must_use]
    #[inline]
    fn search_l_after(&self, buf: &[u8], start: Start, end: bool) -> Option<Range<usize>> {
        self.search_l_within(buf, start.allows_boundary(), end)
    }

    /// Returns the `start` of [`Search::search_l_within`] for the data after `buf`, where `start` is the one for `buf`.
    ///
    /// The default allows a delimiter, for a searcher whose delimiter does not depend on the data before it.
    #[must_use]
    #[inline]
    fn start_after(&self, buf: &[u8], start: bool) -> bool {
        _ = (buf, start);
        true
    }

    /// Returns the context to carry after the emitted part of an unfinished message.
    #[must_use]
    #[inline]
    fn context_after(&self, buf: &[u8], start: Start) -> Start {
        self.start_after(buf, start.allows_boundary()).into()
    }

    /// Searches for a partial match of the delimiter at the right edge of the buffer.
    ///
    /// Returns the position (index from the beginning of the buffer) where a potential
    /// partial delimiter match starts at the end of the buffer.
    ///
    /// For example, if delimiter is "abc" and buffer is "xyzab", this returns Some(3)
    /// because "ab" at position 3 could be the start of "abc".
    ///
    /// Used in Scanner as: `bs - position` to calculate the length of bytes to extract.
    #[must_use]
    fn partial_match_r(&self, buf: &[u8]) -> Option<usize>;

    /// For a partial match filling the previous buffer, tells whether new bytes extend it without deciding it.
    /// Returns `None` if the searcher needs to inspect the combined bytes.
    #[must_use]
    #[inline]
    fn extends_partial_match(&self, buf: &[u8]) -> Option<bool> {
        _ = buf;
        None
    }

    /// Searches for a partial match of the delimiter at the left edge of the buffer.
    ///
    /// Returns the position (index from the beginning of the buffer) where a potential
    /// partial delimiter match ends at the start of the buffer.
    ///
    /// For example, if delimiter is "abc" and buffer is "bcxyz", this returns Some(2)
    /// because "bc" at buf[0..2] could be the end of "abc".
    ///
    /// Since the match starts at position 0, the returned position also equals the length
    /// of the partial match.
    #[must_use]
    fn partial_match_l(&self, buf: &[u8]) -> Option<usize>;
}

impl Search for u8 {
    #[inline(always)]
    fn search_r(&self, buf: &[u8], _: bool) -> Option<Range<usize>> {
        memrchr(*self, buf).map(|x| x..x + 1)
    }

    #[inline(always)]
    fn search_l(&self, buf: &[u8], _: bool) -> Option<Range<usize>> {
        memchr(*self, buf).map(|x| x..x + 1)
    }

    #[inline(always)]
    fn partial_match_l(&self, _: &[u8]) -> Option<usize> {
        None
    }

    #[inline(always)]
    fn partial_match_r(&self, _: &[u8]) -> Option<usize> {
        None
    }
}

impl Search for Box<dyn Search> {
    #[inline(always)]
    fn search_r(&self, buf: &[u8], edge: bool) -> Option<Range<usize>> {
        self.as_ref().search_r(buf, edge)
    }

    #[inline(always)]
    fn search_r_within(&self, buf: &[u8], start: bool, after: &Lookahead) -> Option<Range<usize>> {
        self.as_ref().search_r_within(buf, start, after)
    }

    #[inline(always)]
    fn lookahead(&self, buf: &[u8], after: &Lookahead) -> Lookahead {
        self.as_ref().lookahead(buf, after)
    }

    #[inline(always)]
    fn search_l(&self, buf: &[u8], edge: bool) -> Option<Range<usize>> {
        self.as_ref().search_l(buf, edge)
    }

    #[inline(always)]
    fn search_l_within(&self, buf: &[u8], start: bool, end: bool) -> Option<Range<usize>> {
        self.as_ref().search_l_within(buf, start, end)
    }

    #[inline(always)]
    fn search_l_after(&self, buf: &[u8], start: Start, end: bool) -> Option<Range<usize>> {
        self.as_ref().search_l_after(buf, start, end)
    }

    #[inline(always)]
    fn start_after(&self, buf: &[u8], start: bool) -> bool {
        self.as_ref().start_after(buf, start)
    }

    #[inline(always)]
    fn context_after(&self, buf: &[u8], start: Start) -> Start {
        self.as_ref().context_after(buf, start)
    }

    #[inline(always)]
    fn partial_match_r(&self, buf: &[u8]) -> Option<usize> {
        self.as_ref().partial_match_r(buf)
    }

    #[inline(always)]
    fn extends_partial_match(&self, buf: &[u8]) -> Option<bool> {
        self.as_ref().extends_partial_match(buf)
    }

    #[inline(always)]
    fn partial_match_l(&self, buf: &[u8]) -> Option<usize> {
        self.as_ref().partial_match_l(buf)
    }
}

impl Search for Arc<dyn Search> {
    #[inline(always)]
    fn search_r(&self, buf: &[u8], edge: bool) -> Option<Range<usize>> {
        self.as_ref().search_r(buf, edge)
    }

    #[inline(always)]
    fn search_r_within(&self, buf: &[u8], start: bool, after: &Lookahead) -> Option<Range<usize>> {
        self.as_ref().search_r_within(buf, start, after)
    }

    #[inline(always)]
    fn lookahead(&self, buf: &[u8], after: &Lookahead) -> Lookahead {
        self.as_ref().lookahead(buf, after)
    }

    #[inline(always)]
    fn search_l(&self, buf: &[u8], edge: bool) -> Option<Range<usize>> {
        self.as_ref().search_l(buf, edge)
    }

    #[inline(always)]
    fn search_l_within(&self, buf: &[u8], start: bool, end: bool) -> Option<Range<usize>> {
        self.as_ref().search_l_within(buf, start, end)
    }

    #[inline(always)]
    fn search_l_after(&self, buf: &[u8], start: Start, end: bool) -> Option<Range<usize>> {
        self.as_ref().search_l_after(buf, start, end)
    }

    #[inline(always)]
    fn start_after(&self, buf: &[u8], start: bool) -> bool {
        self.as_ref().start_after(buf, start)
    }

    #[inline(always)]
    fn context_after(&self, buf: &[u8], start: Start) -> Start {
        self.as_ref().context_after(buf, start)
    }

    #[inline(always)]
    fn partial_match_r(&self, buf: &[u8]) -> Option<usize> {
        self.as_ref().partial_match_r(buf)
    }

    #[inline(always)]
    fn extends_partial_match(&self, buf: &[u8]) -> Option<bool> {
        self.as_ref().extends_partial_match(buf)
    }

    #[inline(always)]
    fn partial_match_l(&self, buf: &[u8]) -> Option<usize> {
        self.as_ref().partial_match_l(buf)
    }
}

// ---

// Extends Search with a split method.
pub trait SearchExt: Search {
    #[inline]
    fn split<'a, 'b>(&'a self, buf: &'b [u8]) -> SplitIter<'a, 'b, Self>
    where
        Self: Sized,
    {
        SplitIter {
            searcher: self,
            buf,
            pos: 0,
        }
    }
}

impl<T: Search> SearchExt for T {}

// Iterates over the input buffer and returns slices of the buffer separated by the delimiter.
pub struct SplitIter<'a, 'b, S: Search + ?Sized> {
    searcher: &'a S,
    buf: &'b [u8],
    pos: usize,
}

impl<'a, 'b, S: Search> Iterator for SplitIter<'a, 'b, S> {
    type Item = &'b [u8];

    #[inline]
    fn next(&mut self) -> Option<Self::Item> {
        if self.pos >= self.buf.len() {
            return None;
        }

        let buf = &self.buf[self.pos..];
        let range = self.searcher.search_l(buf, true);
        if let Some(range) = range {
            self.pos += range.end;
            Some(&buf[..range.start])
        } else {
            self.pos = self.buf.len();
            Some(buf)
        }
    }
}

// ---

/// Searches for a substring in a byte slice.
pub struct SubStrSearcher<D> {
    delimiter: D,
}

impl<D> SubStrSearcher<D>
where
    D: Deref,
    D::Target: AsRef<[u8]>,
{
    #[inline]
    pub fn new(delimiter: D) -> Self {
        Self { delimiter }
    }

    #[inline]
    fn len(&self) -> usize {
        self.delimiter.deref().as_ref().len()
    }
}

impl<D> Search for SubStrSearcher<D>
where
    D: Deref,
    D::Target: AsRef<[u8]>,
{
    #[inline]
    fn search_r(&self, buf: &[u8], _edge: bool) -> Option<Range<usize>> {
        let needle = self.delimiter.deref().as_ref();
        if needle.is_empty() {
            return None;
        }

        let b = needle[0];
        let mut pos = buf.len();
        loop {
            if let Some(i) = memrchr(b, &buf[..pos]) {
                pos = i;
            } else {
                return None;
            }
            if buf[pos..].starts_with(needle) {
                return Some(pos..pos + needle.len());
            }
        }
    }

    /// Also finds a delimiter that starts at the end of the buffer and ends in the bytes after it.
    #[inline]
    fn search_r_within(&self, buf: &[u8], _start: bool, after: &Lookahead) -> Option<Range<usize>> {
        after.debug_check(matches!(after, Lookahead::Bytes(_)));
        let needle = self.delimiter.deref().as_ref();
        // A delimiter shorter than two bytes cannot be split by the end of the buffer.
        if needle.len() > 1
            && let Lookahead::Bytes(after) = after
        {
            // Neither the end of the buffer nor the lookahead holds a whole delimiter, so any delimiter found in them
            // together starts in the buffer and ends after it.
            let tail = &buf[buf.len() - min(needle.len().saturating_sub(1), buf.len())..];
            if let Some(i) = memmem::rfind(&[tail, &after.prefix].concat(), needle) {
                let start = buf.len() - tail.len() + i;
                return Some(start..start + needle.len());
            }
        }
        self.search_r(buf, false)
    }

    #[inline]
    fn lookahead(&self, buf: &[u8], after: &Lookahead) -> Lookahead {
        let n = self.len().saturating_sub(1);
        let mut prefix = buf[..min(n, buf.len())].to_vec();
        after.debug_check(matches!(after, Lookahead::Bytes(_)));
        if let Lookahead::Bytes(after) = after {
            let rest = n - prefix.len();
            prefix.extend_from_slice(&after.prefix[..min(rest, after.prefix.len())]);
        }
        Lookahead::Bytes(BytesLookahead { prefix })
    }

    #[inline]
    fn search_l(&self, buf: &[u8], _edge: bool) -> Option<Range<usize>> {
        let needle = self.delimiter.deref().as_ref();
        if needle.is_empty() {
            return None;
        }

        let b = needle[0];
        let mut pos = 0;
        loop {
            if let Some(i) = memchr(b, &buf[pos..]) {
                pos += i;
            } else {
                return None;
            }
            if buf[pos..].starts_with(needle) {
                return Some(pos..pos + needle.len());
            }
            pos += 1;
        }
    }

    #[inline]
    fn partial_match_r(&self, buf: &[u8]) -> Option<usize> {
        if self.len() < 2 {
            return None;
        }

        let end = buf.len();
        let begin = end.saturating_sub(self.len() - 1);
        (begin..end).find(|&i| self.delimiter.as_ref().starts_with(&buf[i..]))
    }

    #[inline]
    fn partial_match_l(&self, buf: &[u8]) -> Option<usize> {
        if self.len() < 2 {
            return None;
        }

        let begin = 0;
        let end = begin + min(buf.len(), self.len() - 1);
        (begin..end)
            .rev()
            .find(|&i| self.delimiter.as_ref().ends_with(&buf[..i]))
    }
}

// ---

/// Searches for a new line in a byte slice that can be either LF or CRLF.
pub struct NewlineSearcher;

impl Search for NewlineSearcher {
    #[inline]
    fn search_r(&self, buf: &[u8], _edge: bool) -> Option<Range<usize>> {
        memrchr(b'\n', buf).map(|i| {
            if i > 0 && buf[i - 1] == b'\r' {
                i - 1..i + 1
            } else {
                i..i + 1
            }
        })
    }

    #[inline]
    fn search_l(&self, buf: &[u8], edge: bool) -> Option<Range<usize>> {
        if buf.is_empty() {
            return None;
        }

        let b = if edge { 0 } else { 1 };

        memchr(b'\n', &buf[b..]).map(|i| {
            let i = b + i;
            if i > 0 && buf[i - 1] == b'\r' {
                i - 1..i + 1
            } else {
                i..i + 1
            }
        })
    }

    #[inline]
    fn partial_match_r(&self, buf: &[u8]) -> Option<usize> {
        if !buf.is_empty() && buf[buf.len() - 1] == b'\r' {
            Some(buf.len() - 1)
        } else {
            None
        }
    }

    #[inline]
    fn partial_match_l(&self, buf: &[u8]) -> Option<usize> {
        if !buf.is_empty() && buf[0] == b'\n' {
            Some(1)
        } else {
            None
        }
    }
}

// ---

/// Contains a pre-allocated data buffer for a Segment and data size.
///
/// A buffer taken from a [`SegmentBufFactory`] returns to it when dropped.
pub struct SegmentBuf {
    buf: Pooled<SegmentBufRecycler>,
    size: usize,
    trailing_delimiter: usize,
}

impl SegmentBuf {
    /// Returns a reference to the contained data.
    #[inline]
    pub fn data(&self) -> &[u8] {
        &self.buf[..self.size]
    }

    /// Returns the data to process, excluding the known delimiter of a reassembled message.
    /// The delimiter stays in the buffer so that offsets into the input still count its bytes.
    #[inline]
    pub fn message_data(&self) -> &[u8] {
        &self.data()[..self.size - self.trailing_delimiter]
    }

    /// Returns data size.
    #[inline]
    pub fn len(&self) -> usize {
        self.size
    }

    /// Returns the size of the buffer, which the data may not fill.
    #[inline]
    pub fn capacity(&self) -> usize {
        self.buf.len()
    }

    /// Shortens the data to the given length, keeping the buffer.
    /// Has no effect if the data is already shorter.
    #[inline]
    pub fn truncate(&mut self, len: usize) {
        self.size = self.size.min(len);
    }

    /// Appends the given data, growing the buffer only if it does not fit.
    #[inline]
    pub fn extend_from_slice(&mut self, data: &[u8]) {
        let end = self.size + data.len();
        if end > self.buf.len() {
            // Growing it by the default amortized policy could double the buffer for a few bytes.
            // The length is read first, as two-phase borrows do not reach through `DerefMut`.
            let additional = end - self.buf.len();
            self.buf.reserve_exact(additional);
            self.buf.resize(end, 0);
        }
        self.buf[self.size..end].copy_from_slice(data);
        self.size = end;
    }

    #[inline]
    fn zero() -> Self {
        Self {
            buf: Pooled::detached(Vec::new()),
            size: 0,
            trailing_delimiter: 0,
        }
    }

    #[inline]
    fn replace(&mut self, mut other: Self) -> Self {
        std::mem::swap(self, &mut other);
        other
    }
}

impl Eq for SegmentBuf {}

impl PartialEq for SegmentBuf {
    #[inline]
    fn eq(&self, other: &Self) -> bool {
        self.size == other.size && self.data().eq(other.data())
    }
}

impl std::fmt::Debug for SegmentBuf {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        if let Ok(s) = std::str::from_utf8(self.data()) {
            write!(f, "{:?}", s)
        } else {
            write!(f, "{:?}", self.data())
        }
    }
}

impl From<Vec<u8>> for SegmentBuf {
    /// Returns a SegmentBuf holding the given data without copying it, in a buffer that does not belong to any pool.
    #[inline]
    fn from(data: Vec<u8>) -> Self {
        let size = data.len();
        Self {
            buf: Pooled::detached(data),
            size,
            trailing_delimiter: 0,
        }
    }
}

impl From<&[u8]> for SegmentBuf {
    /// Returns a SegmentBuf holding a copy of the given data, in a buffer that does not belong to any pool.
    #[inline]
    fn from(data: &[u8]) -> Self {
        data.to_vec().into()
    }
}

impl<const N: usize> From<&[u8; N]> for SegmentBuf {
    /// Returns a SegmentBuf holding a copy of the given data, in a buffer that does not belong to any pool.
    #[inline]
    fn from(data: &[u8; N]) -> Self {
        data.as_slice().into()
    }
}

// ---

/// Segment is an output of Scanner.
/// Complete segment contains a whole number of tokens.
/// Incomplete segment contains a part of a token.
#[derive(Debug, Eq, PartialEq)]
pub enum Segment {
    Complete(SegmentBuf),
    /// Also holds the length of the delimiter the part ends with, zero unless it is the last part,
    /// and for the last part if the input ended without one.
    Incomplete(SegmentBuf, PartialPlacement, usize),
}

impl Segment {
    /// Returns the data of the segment, whether it is complete or not.
    #[inline]
    pub fn data(&self) -> &[u8] {
        match self {
            Self::Complete(buf) | Self::Incomplete(buf, ..) => buf.data(),
        }
    }

    /// Returns a new Segment containing the given SegmentBuf.
    #[inline]
    fn new(buf: SegmentBuf, placement: Option<PartialPlacement>, delimiter: usize) -> Self {
        if let Some(placement) = placement {
            Self::Incomplete(buf, placement, delimiter)
        } else {
            Self::Complete(buf)
        }
    }
}

// ---

/// Defines partial segment placement in a sequence.
#[derive(Debug, Eq, PartialEq, Clone, Copy)]
pub enum PartialPlacement {
    First,
    Next,
    Last,
}

// ---

/// Constructs new SegmentBuf's with the configured size and takes back the ones dropped, see [`SegmentBufRecycler`].
pub type SegmentBufFactory = Pool<SegmentBufRecycler>;

impl SegmentBufFactory {
    /// Returns a new SegmentBufFactory with the given parameters.
    #[inline]
    pub fn new(buf_size: usize) -> Self {
        Self::with_recycler(SegmentBufRecycler { buf_size })
    }

    /// Returns a new or recycled SegmentBuf, which returns to the factory when dropped.
    #[inline]
    pub fn new_segment(self: &Arc<Self>) -> SegmentBuf {
        SegmentBuf {
            buf: self.take(),
            size: 0,
            trailing_delimiter: 0,
        }
    }
}

/// Creates the buffers of a [`SegmentBufFactory`] and decides which returned ones it keeps.
///
/// Only buffers of exactly the configured size are kept, as the scanner reads into the whole buffer.
pub struct SegmentBufRecycler {
    buf_size: usize,
}

impl Recycler for SegmentBufRecycler {
    type Item = Vec<u8>;

    #[inline]
    fn create(&self) -> Vec<u8> {
        vec![0; self.buf_size]
    }

    #[inline]
    fn reuse(&self, buf: &mut Vec<u8>) {
        buf.resize(buf.capacity(), 0);
    }

    #[inline]
    fn keep(&self, buf: &Vec<u8>) -> bool {
        buf.capacity() == self.buf_size
    }
}

// ---

/// Iterates over the input stream and returns segments containing one or more tokens.
pub struct ScannerIter<'a, 'b, D: Delimit> {
    scanner: &'a Scanner<D>,
    input: &'b mut dyn Read,
    next: SegmentBuf,
    partial_limit: usize,
    searcher: D::Searcher,
    placement: Option<PartialPlacement>,
    /// The context of [`Search::search_l_after`] for `next`, see [`Search::context_after`].
    start: Start,
    pending: bool,
    done: bool,
    live: bool,
}

impl<'a, 'b, D: Delimit> ScannerIter<'a, 'b, D> {
    /// Takes the end of the data read so far as the end of the input when searching for the delimiter, as for a
    /// stream that is still written to, so that an entry at its end is returned before more is read, which may
    /// come much later, also with a delimiter that otherwise waits for what comes next. A read that fills the buffer
    /// is not taken as the end, as more may follow at once. An entry that fits in the buffer and that the data read
    /// so far shows to go on is still held until its end is read, as with a pretty-printed JSON object for the auto
    /// delimiter, see [`Search::search_r`] of [`auto::PrettyCompatibleSearcher`].
    #[inline]
    pub fn live(mut self) -> Self {
        self.live = true;
        self
    }

    #[inline]
    pub fn with_max_segment_size(mut self, max_segment_size: usize) -> ScannerJumboIter<'a, 'b, D> {
        self.partial_limit = self.partial_limit.max(max_segment_size.saturating_add(1));
        ScannerJumboIter::new(self, max_segment_size)
    }

    #[inline]
    fn new(scanner: &'a Scanner<D>, input: &'b mut dyn Read) -> Self {
        let next = scanner.sf.new_segment();
        Self {
            scanner,
            input,
            // Always leave room for a byte that can decide a delimiter filling a whole read.
            partial_limit: next.capacity().saturating_add(1),
            next,
            searcher: scanner.delimiter.clone().into_searcher(),
            placement: None,
            start: Start::Allowed,
            pending: false,
            done: false,
            live: false,
        }
    }

    /// Splits off the data after the last token, or after an incomplete token,
    /// returning it along with the length of the delimiter it was split at, if any.
    #[inline]
    fn split(&mut self, flush: bool, edge: bool) -> Option<(SegmentBuf, Option<usize>)> {
        if self.next.len() < 1 {
            return None;
        }

        let buf = self.next.data();
        let bs = buf.len();
        // An incomplete token ends at the first delimiter, and the tokens after it start a new segment.
        // The rest of the token may follow the buffer, so its end is the end of the data only with `edge`.
        let found = if self.placement.is_some() {
            self.searcher.search_l_after(buf, self.start, edge)
        } else {
            self.searcher.search_r(buf, edge)
        };
        let (n, delimiter) = if let Some(range) = found {
            (range.end, Some(range.len()))
        } else if flush {
            let n = self.searcher.partial_match_r(buf)?;
            if n == 0 && bs == self.next.capacity() && bs < self.partial_limit {
                // Keep the possible delimiter until a read decides it or it reaches the size limit.
                self.next.buf.resize(bs.saturating_mul(2).min(self.partial_limit), 0);
            }
            (n, None)
        } else {
            return None;
        };
        if n == 0 && delimiter.is_none() {
            return None;
        }
        Some((self.split_n(bs - n), delimiter))
    }

    /// Moves on to the part after the one that `next` holds, of a token that goes on after it.
    #[inline]
    fn next_part(&mut self) -> Option<PartialPlacement> {
        self.start = self.searcher.context_after(self.next.data(), self.start);
        self.placement = self
            .placement
            .and(Some(PartialPlacement::Next))
            .or(Some(PartialPlacement::First));
        self.placement
    }

    #[inline]
    fn split_n(&mut self, n: usize) -> SegmentBuf {
        let bs = self.next.len();

        let mut result = self.scanner.sf.new_segment();
        if result.buf.len() <= n {
            // A suffix from a grown buffer can fill the new one. Leave room for a real read.
            result.buf.resize(n + 1, 0);
        }

        if n > 0 {
            result.buf[..n].copy_from_slice(&self.next.buf[bs - n..bs]);
            result.size = n;
            self.next.size -= n;
        }

        result
    }
}

impl<'a, 'b, D: Delimit> Iterator for ScannerIter<'a, 'b, D> {
    type Item = Result<Segment>;

    fn next(&mut self) -> Option<Self::Item> {
        if self.next.capacity() == 0 {
            return None;
        }

        let mut holding_partial = false;

        loop {
            let begin = self.next.size;
            let end = self.next.capacity();
            // Tokens left after an incomplete token are split before reading more input.
            let n = if std::mem::take(&mut self.pending) {
                None
            } else {
                match self.input.read(&mut self.next.buf[begin..end]) {
                    Ok(n) => Some(n),
                    Err(err) => {
                        self.done = true;
                        return Some(Err(err.into()));
                    }
                }
            };

            self.next.size += n.unwrap_or(0);
            let full = self.next.size == end;

            // Short reads can extend a retained delimiter many times. Only check the newly read bytes
            // until one decides it or the buffer is full again.
            let extension = if holding_partial && !full && self.next.size > begin {
                self.searcher
                    .extends_partial_match(&self.next.buf[begin..self.next.size])
            } else {
                None
            };
            if extension == Some(true) {
                continue;
            }
            let decided = extension == Some(false);

            let (next, placement, delimiter) = if n == Some(0) {
                self.done = true;
                (
                    SegmentBuf::zero(),
                    self.placement.take().and(Some(PartialPlacement::Last)),
                    0,
                )
            } else {
                match self.split(full || decided, self.done || (self.live && !full)) {
                    Some((next, Some(delimiter))) => {
                        self.pending = self.placement.is_some() && next.len() != 0;
                        let result = (next, self.placement.and(Some(PartialPlacement::Last)), delimiter);
                        self.placement = None;
                        self.start = Start::Allowed;
                        result
                    }
                    Some((next, None)) => (next, self.next_part(), 0),
                    None => {
                        // Once the retained suffix is decided, send it on instead of scanning it again.
                        if self.next.size < self.next.capacity() && !decided {
                            holding_partial |= full;
                            continue;
                        }
                        (self.scanner.sf.new_segment(), self.next_part(), 0)
                    }
                }
            };

            let result = self.next.replace(next);
            // A token split into parts always ends with its last part, empty if the input ended right after a whole part.
            return if result.size != 0 || placement == Some(PartialPlacement::Last) {
                Some(Ok(Segment::new(result, placement, delimiter)))
            } else {
                None
            };
        }
    }
}

// ---

/// Iterates over the input stream and returns segments containing tokens.
/// Unlike ScannerIter ScannerJumboIter joins incomplete segments into a single complete segment
/// if its size does not exceed max_segment_size.
pub struct ScannerJumboIter<'a, 'b, D: Delimit> {
    inner: ScannerIter<'a, 'b, D>,
    max_segment_size: usize,
    fetched: VecDeque<(SegmentBuf, PartialPlacement, usize)>,
    next: Option<Result<Segment>>,
}

impl<'a, 'b, D: Delimit> ScannerJumboIter<'a, 'b, D> {
    #[inline]
    fn new(inner: ScannerIter<'a, 'b, D>, max_segment_size: usize) -> Self {
        Self {
            inner,
            max_segment_size,
            fetched: VecDeque::new(),
            next: None,
        }
    }

    #[inline]
    fn push(&mut self, buf: SegmentBuf, placement: PartialPlacement, delimiter: usize) {
        self.fetched.push_back((buf, placement, delimiter));
    }

    #[inline]
    fn pop(&mut self) -> Option<(SegmentBuf, PartialPlacement, usize)> {
        self.fetched.pop_front()
    }

    #[inline]
    fn can_complete(&self) -> bool {
        !self.fetched.is_empty()
            && self.fetched.front().map(|x| x.1) == Some(PartialPlacement::First)
            && self.fetched.back().map(|x| x.1) == Some(PartialPlacement::Last)
    }

    #[inline]
    fn complete(&mut self) -> Option<Result<Segment>> {
        // One allocation of the exact size, filled part by part.
        let total = self.fetched.iter().map(|(buf, ..)| buf.len()).sum();
        let mut buf = Vec::with_capacity(total);
        for (part, ..) in &self.fetched {
            buf.extend_from_slice(part.data());
        }
        let trailing_delimiter = self.fetched.back().unwrap().2;
        // The parts return to their pool.
        self.fetched.clear();

        // From<Vec<u8>> moves the joined Vec in, without another copy.
        let mut buf = SegmentBuf::from(buf);
        buf.trailing_delimiter = trailing_delimiter;
        Some(Ok(Segment::Complete(buf)))
    }
}

impl<'a, 'b, D: Delimit> Iterator for ScannerJumboIter<'a, 'b, D> {
    type Item = Result<Segment>;

    fn next(&mut self) -> Option<Self::Item> {
        loop {
            if let Some((buf, placement, delimiter)) = self.pop() {
                return Some(Ok(Segment::Incomplete(buf, placement, delimiter)));
            }
            if let Some(next) = self.next.take() {
                return Some(next);
            }

            let mut total = 0;

            loop {
                let next = self.inner.next();
                match next {
                    Some(Ok(Segment::Incomplete(buf, placement, delimiter))) => {
                        total += buf.len();
                        self.push(buf, placement, delimiter);
                        if self.can_complete() {
                            return self.complete();
                        }
                        if placement == PartialPlacement::Last {
                            break;
                        }
                    }
                    next @ Some(_) => {
                        self.next = next;
                        break;
                    }
                    None => {
                        if self.fetched.is_empty() && self.next.is_none() {
                            return None;
                        }
                        break;
                    }
                };
                if total >= self.max_segment_size {
                    // A token exactly as large as the limit still fits if the input ends right after it, or the
                    // last part holds nothing but the delimiter.
                    if total == self.max_segment_size {
                        match self.inner.next() {
                            Some(Ok(Segment::Incomplete(buf, PartialPlacement::Last, delimiter)))
                                if buf.len() == delimiter =>
                            {
                                self.push(buf, PartialPlacement::Last, delimiter);
                                if self.can_complete() {
                                    return self.complete();
                                }
                            }
                            next => self.next = next,
                        }
                    }
                    break;
                }
            }
        }
    }
}

// ---

#[cfg(test)]
mod tests;
