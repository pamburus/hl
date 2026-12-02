// std imports
use std::{
    hint::black_box,
    io::{self, Read, Write},
    sync::Arc,
    time::Duration,
};

// third-party imports
use const_str::concat as strcat;
use criterion::{BenchmarkGroup, BenchmarkId, Criterion, Throughput, measurement::WallTime};

// local imports
use super::ND;
use hl::{Delimiter, Scanner, SegmentBufFactory};

const GROUP: &str = strcat!(super::GROUP, ND, "scanner");
const BUFFER_SIZE: usize = 256 << 10;
const MAX_MESSAGE_SIZE: usize = 64 << 20;
const INPUT_SIZE: usize = 4 << 20;
const MODES: [(&str, Delimiter); 3] = [
    ("auto", Delimiter::PrettyCompatible),
    ("json", Delimiter::Json),
    ("newline", Delimiter::Byte(b'\n')),
];

struct Workload<'a> {
    name: &'a str,
    input: &'a [u8],
    message_size: usize,
    buffer_size: usize,
    field_line_size: Option<usize>,
}

pub(super) fn bench(c: &mut Criterion) {
    let mut group = c.benchmark_group(GROUP);
    group.warm_up_time(Duration::from_secs(1));
    group.measurement_time(Duration::from_secs(2));
    group.sample_size(30);

    for (name, record, modes) in [
        (
            "jsonl",
            &br#"{"level":"info","message":"request handled","status":200}"#[..],
            &MODES[..],
        ),
        // Forced JSON requires object boundaries and does not batch logfmt as newline-delimited records.
        (
            "logfmt",
            &br#"level=info message="request handled" status=200"#[..],
            &[MODES[0].clone(), MODES[2].clone()][..],
        ),
    ] {
        let record = [record, b"\n"].concat();
        let input = record.repeat(INPUT_SIZE.div_ceil(record.len()));
        let workload = Workload {
            name,
            input: &input,
            message_size: record.len(),
            buffer_size: BUFFER_SIZE,
            field_line_size: None,
        };
        scan(&mut group, &workload, modes, || input.as_slice());
    }

    let object = pretty_object(512, 64);
    let input = object.repeat(INPUT_SIZE.div_ceil(object.len()));
    for buffer_size in [4 << 10, 16 << 10] {
        let workload = Workload {
            name: "multiline",
            input: &input,
            message_size: object.len(),
            buffer_size,
            field_line_size: None,
        };
        scan(&mut group, &workload, &MODES, || input.as_slice());
    }

    for size in [4 << 10, 16 << 10, 64 << 10] {
        for line_size in [64, 256] {
            let object = pretty_object(size / line_size, line_size);
            let lines: Vec<_> = object.split_inclusive(|&byte| byte == b'\n').collect();
            let workload = Workload {
                name: "line-reads",
                input: &object,
                message_size: object.len(),
                buffer_size: BUFFER_SIZE,
                field_line_size: Some(line_size),
            };
            scan(&mut group, &workload, &MODES, || LineReads {
                lines: &lines,
                pending: &[],
            });
        }
    }
}

fn scan<R: Read>(
    group: &mut BenchmarkGroup<'_, WallTime>,
    workload: &Workload<'_>,
    modes: &[(&str, Delimiter)],
    reader: impl Fn() -> R,
) {
    let &Workload {
        name,
        input,
        message_size,
        buffer_size,
        field_line_size,
    } = workload;
    let factory = Arc::new(SegmentBufFactory::new(buffer_size));
    let read = field_line_size.map_or_else(|| "buffer".to_owned(), |size| format!("line{size}"));
    let params = format!("buf{buffer_size}:{read}:msg{message_size}");
    group.throughput(Throughput::Bytes(input.len() as u64));

    for (mode, delimiter) in modes {
        let scanner = Scanner::new(factory.clone(), delimiter);

        // Check that the full input reaches the emitted segments and warm the buffer pool before timing.
        let mut unread = input;
        for item in scanner.items(&mut reader()).with_max_segment_size(MAX_MESSAGE_SIZE) {
            unread = unread
                .strip_prefix(item.unwrap().data())
                .expect("scanner changed input bytes");
        }
        assert!(unread.is_empty(), "scanner did not emit the full input");

        group.bench_function(BenchmarkId::new(format!("{name}:{mode}"), &params), |b| {
            b.iter(|| {
                for item in scanner.items(&mut reader()).with_max_segment_size(MAX_MESSAGE_SIZE) {
                    // This stands in for handing the segment to a worker. Dropping it returns pooled buffers.
                    black_box(item.unwrap());
                }
            });
        });
    }
}

// The opening and closing lines have two bytes each. Every indented field line has exactly line_size bytes.
fn pretty_object(fields: usize, line_size: usize) -> Vec<u8> {
    let mut object = Vec::with_capacity(fields * line_size + 4);
    object.extend_from_slice(b"{\n");
    for field in 0..fields {
        let end = object.len() + line_size;
        write!(object, "  \"field{field:04}\": \"").unwrap();
        object.resize(end - 3, b'x');
        let comma = if field + 1 == fields { b' ' } else { b',' };
        object.extend_from_slice(&[b'"', comma, b'\n']);
    }
    object.extend_from_slice(b"}\n");
    object
}

// Split only the in-memory source. All scanner and delimiter work stays in the timed loop.
struct LineReads<'a> {
    lines: &'a [&'a [u8]],
    pending: &'a [u8],
}

impl Read for LineReads<'_> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if self.pending.is_empty()
            && let Some((line, rest)) = self.lines.split_first()
        {
            self.pending = line;
            self.lines = rest;
        }
        self.pending.read(buf)
    }
}
