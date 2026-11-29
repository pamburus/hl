//! Helpers shared by the integration tests.

pub mod assets;
#[cfg(unix)]
pub mod fifo;
pub mod hl;
pub mod log;
#[cfg(windows)]
pub mod pipe;
pub mod repo;
