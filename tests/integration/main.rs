//! Integration tests that run the `hl` binary or library against the file system of the OS.
//!
//! All of them are in one test binary, so the library is linked once.
//! Each area of behaviour has a module of its own, and helpers shared by the modules are in `support`.

mod support;

mod config;
mod delimiter;
mod exit;
mod follow;
mod help;
mod index;
mod input;
mod pager;
mod query;
mod theme;
mod timestamp;
