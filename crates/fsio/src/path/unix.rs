use std::{
    fs, io,
    path::{Path, PathBuf},
};

/// There are no named pipe paths here, as a FIFO is a file at any path.
pub fn is_pipe_path(_path: &Path) -> bool {
    false
}

/// A FIFO, socket or device is only made absolute on Linux, since it may be given by a link on procfs, such as
/// `/dev/stdin`, that points to a name such as `pipe:[123]`, which is no path to resolve.
#[cfg(target_os = "linux")]
pub fn canonicalize(path: &Path) -> io::Result<PathBuf> {
    use std::os::unix::fs::FileTypeExt;

    let kind = fs::metadata(path)?.file_type();
    if kind.is_fifo() || kind.is_socket() || kind.is_block_device() || kind.is_char_device() {
        return std::path::absolute(path);
    }
    fs::canonicalize(path)
}

#[cfg(not(target_os = "linux"))]
pub fn canonicalize(path: &Path) -> io::Result<PathBuf> {
    fs::canonicalize(path)
}
