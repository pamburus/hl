//! Named pipes on Windows.

#[path = "../../../crates/fsmon/tests/integration/support/pipe.rs"]
mod shared;

pub use shared::{name, path, serve, serve_until, server};
