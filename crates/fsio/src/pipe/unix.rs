use std::io;

/// A pipe is never disconnected here, so its end is the read that returns zero.
pub fn end_of_pipe(result: io::Result<usize>) -> io::Result<usize> {
    result
}
