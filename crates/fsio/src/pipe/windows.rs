use std::io;

use windows_sys::Win32::Foundation::ERROR_PIPE_NOT_CONNECTED;

pub fn end_of_pipe(result: io::Result<usize>) -> io::Result<usize> {
    match result {
        Err(err) if err.raw_os_error() == Some(ERROR_PIPE_NOT_CONNECTED as i32) => Ok(0),
        result => result,
    }
}
