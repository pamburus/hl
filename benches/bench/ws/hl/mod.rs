// third-party imports
use const_str::concat as strcat;
use criterion::criterion_group;

// local imports
use super::{BencherExt, ND, hash, reference, samples};

mod app;
mod cat;
mod combined;
mod delimiter;
mod follow;
mod scanner;
mod theme;
mod timestamp;

criterion_group!(
    benches,
    cat::bench,
    combined::bench,
    delimiter::bench,
    follow::bench,
    scanner::bench,
    theme::bench,
    timestamp::parsing::bench,
    timestamp::formatting::bench
);

const GROUP: &str = strcat!(super::GROUP, ND, "hl");
