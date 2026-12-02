// std imports
use std::{io::Write, num::NonZeroUsize, sync::Arc, time::Duration};

// third-party imports
use chrono::{Offset, Utc};

// local imports
use hl::{
    Delimiter, FieldOptions, LinuxDateFormat, Options, Theme,
    settings::{AsciiMode, ExpansionMode, Formatting},
    timezone::Tz,
};

pub(super) const BUFFER_SIZE: usize = 256 << 10;
pub(super) const MAX_MESSAGE_SIZE: usize = 64 << 20;

const THEME: &str = "universal";

/// Generates the data of input `i` of `n`: JSON records with timestamps that grow by a millisecond,
/// shifted for each input, so that the records of all inputs alternate.
pub(super) fn generate(i: usize, n: usize, size: usize) -> Vec<u8> {
    let mut data = Vec::with_capacity(size + 256);
    let mut j = 0;
    while data.len() < size {
        let us = j * 1000 + i * 1000 / n;
        writeln!(
            data,
            r#"{{"ts":"2026-07-06T10:{:02}:{:02}.{:06}Z","level":"info","logger":"bench","msg":"request {j} of input {i} handled","method":"GET","status":200,"duration":0.{:03}}}"#,
            us / 60_000_000 % 60,
            us / 1_000_000 % 60,
            us % 1_000_000,
            j % 1000,
        )
        .unwrap();
        j += 1;
    }
    data
}

pub(super) fn options() -> Options {
    Options {
        theme: Arc::new(Theme::embedded(THEME).unwrap()),
        time_format: LinuxDateFormat::new("%b %d %T.%3N").compile(),
        raw: false,
        raw_fields: false,
        allow_prefix: false,
        buffer_size: NonZeroUsize::new(BUFFER_SIZE).unwrap(),
        max_message_size: NonZeroUsize::new(MAX_MESSAGE_SIZE).unwrap(),
        concurrency: 4,
        filter: Default::default(),
        fields: FieldOptions::default(),
        formatting: Formatting::default(),
        time_zone: Tz::FixedOffset(Utc.fix()),
        hide_empty_fields: false,
        sort: false,
        follow: false,
        sync_interval: Duration::from_millis(100),
        input_info: Default::default(),
        input_format: None,
        dump_index: false,
        app_dirs: None,
        tail: 0,
        delimiter: Delimiter::default(),
        unix_ts_unit: None,
        flatten: false,
        ascii: AsciiMode::Off,
        expand: ExpansionMode::default(),
        output_delimiter: "\n".to_string(),
    }
}
