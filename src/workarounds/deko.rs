//! Workaround for format detection of deko 0.6, which waits for 6 bytes, or for the end of the input, before it
//! returns any data, so a live input that starts with a shorter entry, such as `ok\n` written to a pipe that stays
//! open, is held back until more data comes (<https://github.com/igankevich/deko/issues/20>).
//!
//! [`AnyDecoder`] waits only for as many bytes as it takes to rule out every compressed format, and reads the input as
//! is when they do, returning the first bytes together with the rest of the data that came with them. It hands the
//! input to deko only if its first bytes match magic bytes of a format deko detects, and such an input still waits for
//! 6 bytes, or for the end of the input, as before. The magic bytes are copied from deko, so its version is pinned
//! while this module exists.
//!
//! To remove it once a release of deko has <https://github.com/igankevich/deko/pull/21>, import
//! `deko::bufread::AnyDecoder` instead of this one where it is used, and delete this module, and its parent if it has
//! no other module left.

use std::io::{self, BufRead, Chain, Cursor, Read};

use deko::Format;

// ---

/// Detects whether its input is compressed, and decodes it if it is, as [`deko::bufread::AnyDecoder`] does.
pub struct AnyDecoder<R: BufRead> {
    /// Always set, except while it changes from plain to decoded.
    state: Option<State<R>>,
}

const STATE: &str = "the state is set";

enum State<R: BufRead> {
    /// The input is read as is, starting with the bytes read for detection, while its format is not known yet, or
    /// once it is known not to be compressed.
    Plain {
        prefix: Cursor<Vec<u8>>,
        inner: R,
        detected: bool,
        /// Whether `inner` holds bytes that came after the prefix and can be read without waiting, which the first
        /// read returns along with the prefix.
        buffered: bool,
    },
    /// The input may be compressed, and is decoded by deko, starting with the bytes read for detection.
    Decoded(Box<deko::bufread::AnyDecoder<Chain<Cursor<Vec<u8>>, R>>>),
}

impl<R: BufRead> AnyDecoder<R> {
    /// Returns a decoder of `inner`, which detects its format on the first read.
    pub fn new(inner: R) -> Self {
        Self {
            state: Some(State::Plain {
                prefix: Cursor::new(Vec::with_capacity(MAX_MAGIC_BYTES)),
                inner,
                detected: false,
                buffered: false,
            }),
        }
    }

    /// Returns the format of the input, detecting it if it is not known yet.
    pub fn kind(&mut self) -> io::Result<Format> {
        self.detect()?;
        match self.state.as_mut().expect(STATE) {
            State::Plain { .. } => Ok(Format::Verbatim),
            State::Decoded(decoder) => decoder.kind(),
        }
    }

    /// Returns the input, which may have been read past the bytes returned so far.
    pub fn get_mut(&mut self) -> &mut R {
        match self.state.as_mut().expect(STATE) {
            State::Plain { inner, .. } => inner,
            State::Decoded(decoder) => decoder.get_mut().get_mut().1,
        }
    }

    /// Reads the first bytes of the input until they tell whether it may be compressed, unless that is known.
    ///
    /// The bytes of a read that tell it are left in the input, and only the bytes of earlier reads, which did not, are
    /// taken into the prefix. On an error, the bytes taken so far are kept, and the next call goes on from them.
    fn detect(&mut self) -> io::Result<()> {
        let Some(State::Plain {
            prefix,
            inner,
            detected: detected @ false,
            buffered,
        }) = &mut self.state
        else {
            return Ok(());
        };
        let prefix = prefix.get_mut();
        // The prefix, followed by the first bytes left in the input.
        let mut head = prefix.clone();
        while needs_more_magic(&head) {
            let buf = match inner.fill_buf() {
                Ok(buf) => buf,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(e),
            };
            if buf.is_empty() {
                break;
            }
            let n = buf.len().min(MAX_MAGIC_BYTES - prefix.len());
            head.extend_from_slice(&buf[..n]);
            if needs_more_magic(&head) {
                prefix.extend_from_slice(&buf[..n]);
                inner.consume(n);
            } else {
                *buffered = true;
            }
        }
        *detected = true;

        if may_be_compressed(&head)
            && let Some(State::Plain { prefix, inner, .. }) = self.state.take()
        {
            let decoder = deko::bufread::AnyDecoder::new(prefix.chain(inner));
            self.state = Some(State::Decoded(Box::new(decoder)));
        }
        Ok(())
    }
}

impl<R: BufRead> Read for AnyDecoder<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.detect()?;
        match self.state.as_mut().expect(STATE) {
            State::Plain {
                prefix,
                inner,
                buffered,
                ..
            } => read_plain(prefix, inner, buffered, buf),
            State::Decoded(decoder) => decoder.read(buf),
        }
    }

    fn read_vectored(&mut self, bufs: &mut [io::IoSliceMut<'_>]) -> io::Result<usize> {
        self.detect()?;
        match self.state.as_mut().expect(STATE) {
            State::Plain { prefix, inner, .. } if prefix_is_read(prefix) => inner.read_vectored(bufs),
            State::Plain {
                prefix,
                inner,
                buffered,
                ..
            } => {
                let buf = bufs
                    .iter_mut()
                    .find(|buf| !buf.is_empty())
                    .map_or(&mut [][..], |buf| &mut **buf);
                read_plain(prefix, inner, buffered, buf)
            }
            State::Decoded(decoder) => decoder.read_vectored(bufs),
        }
    }

    fn read_to_end(&mut self, buf: &mut Vec<u8>) -> io::Result<usize> {
        self.detect()?;
        match self.state.as_mut().expect(STATE) {
            State::Plain { prefix, inner, .. } => {
                let n = prefix.read_to_end(buf)?;
                Ok(n + inner.read_to_end(buf)?)
            }
            State::Decoded(decoder) => decoder.read_to_end(buf),
        }
    }
}

/// Reads the input as is, starting with the prefix, which is returned together with the bytes `inner` holds after it.
fn read_plain<R: BufRead>(
    prefix: &mut Cursor<Vec<u8>>,
    inner: &mut R,
    buffered: &mut bool,
    buf: &mut [u8],
) -> io::Result<usize> {
    if prefix_is_read(prefix) {
        return inner.read(buf);
    }
    let left = prefix.get_ref().len() - prefix.position() as usize;
    if !*buffered || left >= buf.len() {
        return prefix.read(buf);
    }
    // The input holds these bytes, so this does not wait for more data. They are taken before the prefix, so that an
    // error leaves the prefix to the next read.
    let rest = inner.fill_buf()?;
    let m = rest.len().min(buf.len() - left);
    buf[left..left + m].copy_from_slice(&rest[..m]);
    inner.consume(m);
    *buffered = false;
    let n = prefix.read(&mut buf[..left])?;
    Ok(n + m)
}

/// Returns `true` if every byte of the prefix has been returned.
fn prefix_is_read(prefix: &Cursor<Vec<u8>>) -> bool {
    prefix.position() >= prefix.get_ref().len() as u64
}

// ---

/// The length of the longest magic bytes deko detects, which is the number of bytes it reads before it detects a
/// format.
const MAX_MAGIC_BYTES: usize = 6;

/// Magic bytes of the formats that deko detects by a fixed prefix: xz, zstd, gzip and bzip2.
const MAGICS: &[&[u8]] = &[
    &[0xfd, b'7', b'z', b'X', b'Z', 0],
    &[0x28, 0xb5, 0x2f, 0xfd],
    &[0x1f, 0x8b, 0x08],
    b"BZh",
];

/// Returns `true` if `cmf` may be the first byte of a zlib stream, as deko detects it.
fn is_zlib_cmf(cmf: u8) -> bool {
    cmf & 0x0f == 8 && cmf >> 4 <= 7
}

/// Returns `true` if `prefix`, the first bytes of the input, may still be the start of magic bytes longer than it.
fn needs_more_magic(prefix: &[u8]) -> bool {
    match prefix {
        _ if prefix.len() >= MAX_MAGIC_BYTES => false,
        [cmf] if is_zlib_cmf(*cmf) => true,
        _ => MAGICS.iter().any(|m| m.len() > prefix.len() && m.starts_with(prefix)),
    }
}

/// Returns `true` if `prefix`, the first bytes of the input, start with magic bytes of a format deko detects.
///
/// A prefix of the longest magic bytes that does not complete them is not compressed, as deko detects it as verbatim.
fn may_be_compressed(prefix: &[u8]) -> bool {
    match prefix {
        [cmf, flg, ..] if is_zlib_cmf(*cmf) && (u16::from(*cmf) << 8 | u16::from(*flg)) % 31 == 0 => true,
        _ => MAGICS.iter().any(|m| prefix.starts_with(m)),
    }
}

#[cfg(test)]
mod tests;
