//! FIFOs for tests on Unix.

use std::{
    fs,
    io::Write,
    os::unix::fs::OpenOptionsExt,
    path::Path,
    thread,
    time::{Duration, Instant},
};

#[path = "../../../crates/fsmon/tests/integration/support/fifo.rs"]
mod shared;

pub use shared::make;

/// Writes `data` to the FIFO at `path` from a thread of its own once the FIFO has a reader, which it waits for until
/// `timeout` passes, so that a test whose reader never comes does not leave it blocked.
pub fn write(path: &Path, data: String, timeout: Duration) -> thread::JoinHandle<()> {
    let path = path.to_owned();
    thread::spawn(move || {
        let deadline = Instant::now() + timeout;
        // A FIFO opened for writing without blocking fails until it has a reader.
        let mut file = loop {
            match fs::OpenOptions::new()
                .write(true)
                .custom_flags(libc::O_NONBLOCK)
                .open(&path)
            {
                Ok(file) => break file,
                Err(err) if err.raw_os_error() == Some(libc::ENXIO) && Instant::now() < deadline => {
                    thread::sleep(Duration::from_millis(10));
                }
                Err(err) => panic!("cannot open {} for writing: {err}", path.display()),
            }
        };
        // The data is far smaller than the buffer of the FIFO, so it is written at once.
        file.write_all(data.as_bytes()).unwrap()
    })
}
