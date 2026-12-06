//! Opens and reads files given by path, including pipes, devices and named pipes on Windows, the same way whether
//! they are read once or followed.
//!
//! A named pipe on Windows is told apart by its path alone, as any query of the path opens it, and its server takes
//! each open as a client, so it is opened only once.

mod kind;
mod open;
mod path;
mod pipe;

pub use kind::{is_regular, is_regular_file};
pub use open::{OpenOptions, open};
pub use path::{canonicalize, is_pipe_path};
pub use pipe::end_of_pipe;
