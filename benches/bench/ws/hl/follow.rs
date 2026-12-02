// std imports
use std::{io::Cursor, time::Duration};

// third-party imports
use const_str::concat as strcat;
use criterion::{BatchSize, BenchmarkId, Criterion, Throughput};

// local imports
use super::{
    BencherExt, ND,
    app::{generate, options},
    hash,
};
use hl::{
    App, Options,
    input::{InputHolder, InputReference},
};

const GROUP: &str = strcat!(super::GROUP, ND, "follow");

const INPUT_SIZE: usize = 4 << 20;
const INPUTS: [usize; 2] = [1, 4];

/// Runs the whole follow mode pipeline, from reading the inputs to writing the merged output,
/// on inputs that end, so that each run ends when they are read.
pub(super) fn bench(c: &mut Criterion) {
    let mut c = c.benchmark_group(GROUP);
    c.warm_up_time(Duration::from_secs(1));
    c.measurement_time(Duration::from_secs(5));

    let app = App::new(Options {
        follow: true,
        ..options()
    });

    for inputs in INPUTS {
        // The timestamps of the inputs interleave, so their records have to be sorted when merged.
        let data: Vec<&'static [u8]> = (0..inputs).map(|i| &*generate(i, inputs, INPUT_SIZE).leak()).collect();
        let param = format!("json:{}:x{}", hash(data[0]), inputs);
        c.throughput(Throughput::Bytes(data.iter().map(|x| x.len() as u64).sum()));

        c.bench_function(BenchmarkId::new("run", &param), |b| {
            let setup = || {
                data.iter()
                    .map(|&data| InputHolder::new(InputReference::Stdin, Some(Box::new(Cursor::new(data)))))
                    .collect::<Vec<_>>()
            };

            b.iter_batched_fixed(
                setup,
                |inputs| app.run(inputs, &mut std::io::sink()).unwrap(),
                BatchSize::LargeInput,
            );
        });
    }
}
