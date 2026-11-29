use std::{
    fs::{File, Metadata},
    io::{self, Read},
    path::{Path, PathBuf},
    time::Duration,
};

use fsio::{end_of_pipe, is_pipe_path};

use super::{Ctx, Input, Kind, Next, PipeReader, Reopened, Stream};
use crate::stop::Stop;

// ---

/// Notifications may be delayed while a file is written to, so a watched file is also checked as a polled one is.
pub const DELAYED_NOTIFICATIONS: bool = true;

/// Returns how long a watched file is waited for: until its next recheck, or its next check as a polled file.
pub fn watch_timeout(recheck: Duration, interval: Duration) -> Duration {
    recheck.min(interval)
}

/// A file deleted while it is open, as it is here, may stay at its path until it is closed, and opening it fails with
/// an access error that tells nothing more. A file that another process holds without sharing it, such as a scanner,
/// fails with another error.
pub const DENIED_WHEN_DELETED: bool = true;

/// There are no FIFOs here: a named pipe is told apart by its path, and read to its end as the only stream.
pub fn is_fifo(_meta: &Metadata) -> bool {
    false
}

/// Devices are not told apart here, as they are read to their end as the only stream.
pub fn is_device(_meta: &Metadata) -> bool {
    false
}

/// Makes the stream of `file` that is neither a directory nor a regular file, such as a named pipe or a device, read to
/// its end as the only stream.
///
/// A named pipe is not followed across clients as a FIFO is across writers on Unix, as each open of its path is another
/// client of its server, which may take only one.
pub fn pipe(ctx: &Ctx, file: File) -> Stream {
    Stream(Kind::Special(SpecialReader(PipeReader::new(ctx, Pipe::File(file)))))
}

/// Makes an input of `file` that is neither a directory nor a regular file, such as a pipe, read to its end as the
/// only stream.
pub fn add_special(ctx: &Ctx, path: PathBuf, file: File, _meta: &Metadata) -> io::Result<Input> {
    special_input(ctx, path, Special(file))
}

// ---

/// A file opened at a path that is read as it comes, which is only a named pipe here.
pub struct Special(File);

/// Tells whether `file`, which is not a regular file, is a named pipe, which is told by its path (see
/// [`is_pipe_path`]).
pub fn special(path: &Path, file: File, meta: &Metadata) -> Option<Special> {
    (is_pipe_path(path) && !meta.is_dir()).then_some(Special(file))
}

/// Makes an input of `special`, read to its end as the only stream.
pub fn special_input(ctx: &Ctx, _path: PathBuf, Special(file): Special) -> io::Result<Input> {
    Ok(ctx.input(Next::None, Some(pipe(ctx, file))))
}

/// Makes the stream of `special` that appeared at `path`, read to its end as the only stream.
pub fn special_stream(ctx: &Ctx, path: &Path, Special(file): Special, _reopened: &Reopened) -> io::Result<Stream> {
    log::info!("fsmon: following {}", path.display());
    Ok(pipe(ctx, file))
}

/// There are no FIFOs here, so nothing is opened again for a next writer.
pub fn reopened_stream(_ctx: &Ctx, _path: &Path, _reopened: &Reopened) -> Option<Stream> {
    None
}

/// Reads a file that is read as it comes, which is a pipe here.
pub struct SpecialReader(PipeReader);

impl SpecialReader {
    pub fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.0.read(buf)
    }

    /// A pipe is read to its end as the only stream.
    pub fn ends_input(&self) -> bool {
        true
    }
}

// ---

/// A pipe read to its end.
pub enum Pipe {
    Stdin,
    /// A pipe given as an open file.
    File(File),
}

/// Reads `pipe`, or returns the end of the stream once stopped.
///
/// There is no wait for a pipe to be readable here, so a stop cancels the read instead.
pub fn read_pipe(stop: &Stop, pipe: &mut Pipe, buf: &mut [u8]) -> io::Result<usize> {
    stop.read(|| {
        end_of_pipe(match pipe {
            Pipe::Stdin => io::stdin().lock().read(buf),
            Pipe::File(file) => file.read(buf),
        })
    })
}
