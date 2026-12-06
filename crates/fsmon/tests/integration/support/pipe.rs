//! Named pipes on Windows, also used by the integration tests of hl.

use std::{
    fs::File,
    path::{Path, PathBuf},
    sync::{Arc, Barrier},
    thread,
};

/// Returns the name of a named pipe of this process, told apart from its others by `name`.
pub fn name(name: &str) -> String {
    format!("test-{}-{name}", std::process::id())
}

/// Returns the path of a named pipe of this process, told apart from its others by `name`.
pub fn path(name: &str) -> PathBuf {
    PathBuf::from(format!(r"\\.\pipe\{}", self::name(name)))
}

/// Makes a named pipe at `path` that takes one client, with the `access` of its server, such as `PIPE_ACCESS_INBOUND`,
/// which denies a client that opens it to read it. A client that opens it by a path through the network, such as
/// `\\localhost\pipe\name`, is taken too.
pub fn server(path: &Path, access: u32) -> File {
    use std::{
        io,
        os::windows::{ffi::OsStrExt, io::FromRawHandle},
        ptr,
    };
    use windows_sys::Win32::{
        Foundation::INVALID_HANDLE_VALUE,
        System::Pipes::{CreateNamedPipeW, PIPE_TYPE_BYTE, PIPE_WAIT},
    };

    let wide: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    let mode = PIPE_TYPE_BYTE | PIPE_WAIT;
    // SAFETY: `wide` is a null-terminated string that outlives the call, and no security attributes are given.
    let handle = unsafe { CreateNamedPipeW(wide.as_ptr(), access, mode, 1, 4096, 4096, 0, ptr::null()) };
    assert_ne!(handle, INVALID_HANDLE_VALUE, "{}", io::Error::last_os_error());
    // SAFETY: `handle` is a valid handle that nothing else owns.
    unsafe { File::from_raw_handle(handle) }
}

/// Makes a named pipe at `path` with a single instance, as a pipe server does, and returns a thread that writes `data`
/// to it once a client connects, and then waits until the client has read it, and either closes the pipe, or
/// disconnects it if `disconnect` is set, as a server does to serve its next client.
///
/// A pipe with a single instance takes one client, so a second open of its path fails while the first is connected,
/// and once the first has closed it, the pipe takes no other client.
pub fn serve(path: &Path, data: String, disconnect: bool) -> thread::JoinHandle<()> {
    serve_until(path, data, disconnect, Arc::new(Barrier::new(1)))
}

/// Same as [`serve`], but once the client has read `data`, waits on `release` before it ends the pipe, so that a test
/// can check what the client does with the data while the pipe is still open.
pub fn serve_until(path: &Path, data: String, disconnect: bool, release: Arc<Barrier>) -> thread::JoinHandle<()> {
    use std::{
        io::{self, Write},
        os::windows::io::AsRawHandle,
        ptr,
    };
    use windows_sys::Win32::{
        Foundation::{ERROR_NO_DATA, ERROR_PIPE_CONNECTED},
        Storage::FileSystem::PIPE_ACCESS_OUTBOUND,
        System::Pipes::{ConnectNamedPipe, DisconnectNamedPipe},
    };

    let mut pipe = server(path, PIPE_ACCESS_OUTBOUND);
    thread::spawn(move || {
        // A client that has closed the pipe, before it is served or while it is, has taken its only connection.
        fn left(err: &io::Error) -> ! {
            panic!("the client closed the pipe before it was served, so it was opened more than once: {err}")
        }
        // SAFETY: the handle of `pipe` is an open named pipe, and the call waits for a client, as no overlapped is given.
        if unsafe { ConnectNamedPipe(pipe.as_raw_handle(), ptr::null_mut()) } == 0 {
            let err = io::Error::last_os_error();
            match err.raw_os_error() {
                Some(code) if code == ERROR_PIPE_CONNECTED as i32 => {}
                Some(code) if code == ERROR_NO_DATA as i32 => left(&err),
                _ => panic!("{err}"),
            }
        }
        pipe.write_all(data.as_bytes()).unwrap_or_else(|err| left(&err));
        // Closing or disconnecting the pipe drops what the client has not read yet, so this waits until it has read it all.
        pipe.sync_all().unwrap_or_else(|err| left(&err));
        release.wait();
        // SAFETY: the handle of `pipe` is an open named pipe.
        if disconnect && unsafe { DisconnectNamedPipe(pipe.as_raw_handle()) } == 0 {
            panic!("{}", io::Error::last_os_error());
        }
    })
}
