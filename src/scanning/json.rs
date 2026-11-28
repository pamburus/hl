// std imports
use std::ops::Range;

// third-party imports
use memchr::{memchr, memchr2_iter, memrchr, memrchr2_iter};

// relative imports
use super::{Delimit, Search};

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

    /// A boundary after a `}` needs the next object to start after it, as the delimiter found before is only a part
    /// of the whitespace between two objects, so `end` does not decide it.
    #[inline]
    fn search_r_within(&self, buf: &[u8], start: bool, _end: bool) -> Option<Range<usize>> {
        search_r(buf, start, false)
    }

    #[inline]
    fn search_l(&self, buf: &[u8], edge: bool) -> Option<Range<usize>> {
        for i in memchr2_iter(b'{', b'}', buf) {
            if let Some(range) = resolve_delimiter(buf, i, edge, edge) {
                return Some(range);
            }
        }
        None
    }

    #[inline]
    fn partial_match_r(&self, buf: &[u8]) -> Option<usize> {
        if let Some(i) = memrchr(b'}', buf)
            && whitespace_only(&buf[i + 1..])
        {
            return Some(i + 1);
        }
        None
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
    s.iter().all(|&c| matches!(c, b' ' | b'\t' | b'\n' | b'\r'))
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
            b',' | b'[' | b':' => return None,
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
