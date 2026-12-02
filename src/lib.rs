// public modules
pub mod app;
pub mod appdirs;
pub mod cli;
pub mod condition;
pub mod config;
pub mod datefmt;
pub mod error;
pub mod fmtx;
pub mod formatting;
pub mod help;
pub mod index;
#[allow(
    clippy::unwrap_used,
    reason = "Cap'n Proto generates pointer setters that call unwrap"
)]
pub mod index_capnp;
pub mod input;
pub mod iox;
pub mod level;
pub mod output;
pub mod pager;
pub mod query;
pub mod settings;
pub mod stop;
pub mod syntax;
pub mod theme;
pub mod themecfg;
pub mod timeparse;
pub mod timestamp;
pub mod timezone;
pub mod types;

// private modules
mod console;
mod eseq;
mod filtering;
mod model;
mod number;
mod pool;
mod replay;
mod scanning;
mod serdex;
mod signal_common;
mod tee;
mod vfs;
mod xerr;

// test utilities
#[cfg(test)]
pub(crate) mod testing;

// conditional public modules
#[cfg_attr(unix, path = "signal_unix.rs")]
#[cfg_attr(windows, path = "signal_windows.rs")]
pub mod signal;

// public uses
pub use app::{App, FieldOptions, Options, SegmentProcessor};
pub use datefmt::{DateTimeFormatter, LinuxDateFormat};
pub use filtering::DefaultNormalizing;
pub use formatting::RecordFormatter;
pub use model::{FieldFilterSet, Filter, Level, Origin, Parser, ParserSettings, RecordFilter};
pub use query::Query;
pub use scanning::{Delimit, Delimiter, SearchExt};
// Let the Criterion target exercise the same reader as the application.
#[doc(hidden)]
pub use scanning::{Scanner, SegmentBufFactory};
pub use settings::Settings;
pub use theme::Theme;

// public uses (platform-specific)
pub use console::{enable_ansi_support, hold_console_utf8};

// public type aliases
pub type IncludeExcludeKeyFilter = filtering::IncludeExcludeKeyFilter<DefaultNormalizing>;
pub type ExactIncludeExcludeKeyFilter = filtering::IncludeExcludeKeyFilter<filtering::NoNormalizing>;
pub type KeyMatchOptions = filtering::MatchOptions<DefaultNormalizing>;
pub type QueryNone = model::RecordFilterNone;
