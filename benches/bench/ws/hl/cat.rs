// std imports
use std::{
    cell::OnceCell,
    hint::black_box,
    io::{self, Cursor},
    sync::Arc,
    time::Duration,
};

// third-party imports
use const_str::concat as strcat;
use criterion::{BatchSize, BenchmarkId, Criterion, Throughput};
use memchr::memmem::Finder;

// local imports
use super::{
    BencherExt, ND,
    app::{BUFFER_SIZE, MAX_MESSAGE_SIZE, generate, options},
    hash,
};
use hl::{
    App, Delimiter, Options, Scanner, SegmentBufFactory,
    app::InputFormat,
    input::{InputHolder, InputReference},
};

const GROUP: &str = strcat!(super::GROUP, ND, "cat");
const INPUT_SIZE: usize = 8 << 20;
const WORKERS: [usize; 4] = [1, 2, 4, 8];

pub(super) fn bench(c: &mut Criterion) {
    let mut group = c.benchmark_group(GROUP);
    group.warm_up_time(Duration::from_secs(1));
    group.measurement_time(Duration::from_secs(2));
    group.sample_size(30);

    let compact = generate(0, 1, INPUT_SIZE);
    let mut pretty = Vec::new();
    let mut records = 0;
    for line in compact.split_inclusive(|&byte| byte == b'\n') {
        let record: json::Value = json::from_slice(line).unwrap();
        json::to_writer_pretty(&mut pretty, &record).unwrap();
        pretty.push(b'\n');
        records += 1;
    }

    for (layout, input) in [("jsonl", compact), ("pretty", pretty)] {
        let data: Arc<[u8]> = input.into();
        let source = || {
            vec![InputHolder::new(
                InputReference::Stdin,
                Some(Box::new(Cursor::new(data.clone()))),
            )]
        };
        let params = format!("buf{BUFFER_SIZE}:{}:{}", data.len(), hash(&data));
        group.throughput(Throughput::Bytes(data.len() as u64));

        for (mode, delimiter, input_format) in [
            ("auto", Delimiter::PrettyCompatible, None),
            ("json", Delimiter::Json, Some(InputFormat::Json)),
        ] {
            let reader = OnceCell::new();
            group.bench_function(BenchmarkId::new(format!("{layout}:{mode}:reader"), &params), |b| {
                let scanner = reader.get_or_init(|| {
                    let scanner = Scanner::new(Arc::new(SegmentBufFactory::new(BUFFER_SIZE)), &delimiter);
                    let mut unread = data.as_ref();
                    for item in scanner
                        .items(&mut data.as_ref())
                        .with_max_segment_size(MAX_MESSAGE_SIZE)
                    {
                        unread = unread
                            .strip_prefix(item.unwrap().data())
                            .expect("scanner changed input bytes");
                    }
                    assert!(unread.is_empty(), "scanner did not emit the full input");
                    scanner
                });

                b.iter(|| {
                    for item in scanner
                        .items(&mut data.as_ref())
                        .with_max_segment_size(MAX_MESSAGE_SIZE)
                    {
                        black_box(item.unwrap());
                    }
                });
            });

            let serial_output = OnceCell::new();
            let make_app = |concurrency| {
                App::new(Options {
                    concurrency,
                    delimiter: delimiter.clone(),
                    input_format,
                    ..options()
                })
            };
            for workers in WORKERS {
                let validated_app = OnceCell::new();
                group.bench_function(BenchmarkId::new(format!("{layout}:{mode}:w{workers}"), &params), |b| {
                    let app = validated_app.get_or_init(|| {
                        let app = make_app(workers);
                        // Check formatting and output order once, even when a single worker count is selected.
                        let expected = serial_output.get_or_init(|| {
                            let mut output = Vec::new();
                            make_app(1).run(source(), &mut output).unwrap();
                            let lines = output.split_inclusive(|&byte| byte == b'\n');
                            assert_eq!(lines.clone().count(), records);
                            let message = Finder::new(b" of input 0 handled");
                            for (index, line) in lines.enumerate() {
                                assert!(
                                    !line.trim_ascii_start().starts_with(b"{") && message.find(line).is_some(),
                                    "expected a formatted message at line {index} for {layout}:{mode}: {:?}",
                                    String::from_utf8_lossy(line)
                                );
                            }
                            output
                        });
                        if workers != 1 {
                            let mut output = Vec::new();
                            app.run(source(), &mut output).unwrap();
                            assert!(
                                output == *expected,
                                "output differed with {workers} workers for {layout}:{mode}"
                            );
                        }
                        app
                    });

                    b.iter_batched_fixed(
                        source,
                        |inputs| app.run(inputs, &mut io::sink()).unwrap(),
                        BatchSize::LargeInput,
                    );
                });
            }
        }
    }
}
