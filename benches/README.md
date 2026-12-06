# Single-input benchmark baselines

## Scanner

The [scanner benchmark](bench/ws/hl/scanner.rs) runs the single-input reader from in-memory bytes through the production scanner and jumbo segment assembly. It times reads, boundary searches, buffer management, and emitting and dropping segments. Input generation, worker dispatch, parsing, formatting, and output I/O are outside the measurement. Before timing, each case checks that its emitted segments reproduce the input bytes in order.

Run from the repository root with the benchmark sources in this revision:

```sh
cargo bench --locked --bench bench -- 'ws:hl:scanner' --noplot --save-baseline scanner-before
```

For a comparison on the same machine with the same workloads, keep the Criterion results under `target/criterion` and replace `--save-baseline scanner-before` with `--baseline scanner-before`. Use `--test` on its own for a smoke run.

### Results

Measured on 2026-12-02 on an Apple M5 Max (macOS 27.2.1, arm64) using Rust 1.95.0 (`59807616e`) and Criterion 0.8.2. The scanner revision was `dd06a018be214ab90c968b1c11a2af861fe4ee8f`, with the benchmark harness applied. Each case used a 1-second warmup, a 2-second target measurement window, 30 samples, and a 64 MiB maximum message size. The tables report Criterion's point estimates over all input bytes.

#### Buffer-sized reads

The input repeats a whole record or object to reach at least 4 MiB. Each read fills the available scanner buffer space, up to EOF. The multiline objects span multiple buffers and have 512 indented field lines of 64 bytes each. Sizes in the tables include line endings. Auto and literal LF cover logfmt. Forced JSON frames JSON objects.

| Input | Buffer (bytes) | Message (bytes) | Total (bytes) | Auto (GiB/s) | Forced JSON (GiB/s) | Literal LF (GiB/s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Dense JSONL | 262,144 | 58 | 4,194,328 | 72.75 | 72.61 | 72.61 |
| Logfmt | 262,144 | 48 | 4,194,336 | 75.42 | — | 75.38 |
| Multiline JSON | 4,096 | 32,772 | 4,194,816 | 8.69 | 15.97 | 38.93 |
| Multiline JSON | 16,384 | 32,772 | 4,194,816 | 5.93 | 13.59 | 52.21 |

#### One line per read

Each iteration reads one object into a 262,144-byte scanner buffer. Each read supplies one line, with two bytes each for the opener and closer. The object fits in the buffer so that repeated searches of its growing prefix show up in the timings. Literal LF emits individual lines in these cases.

| Object (bytes) | Field line (bytes) | Auto (MiB/s) | Forced JSON (MiB/s) | Literal LF (MiB/s) |
| ---: | ---: | ---: | ---: | ---: |
| 4,100 | 64 | 254.54 | 1,327.92 | 2,191.56 |
| 4,100 | 256 | 1,697.89 | 4,411.49 | 7,237.94 |
| 16,388 | 64 | 76.66 | 408.18 | 2,251.16 |
| 16,388 | 256 | 599.43 | 1,556.48 | 8,086.94 |
| 65,540 | 64 | 20.02 | 110.15 | 2,282.09 |
| 65,540 | 256 | 169.49 | 434.19 | 8,333.72 |

## Cat worker scaling

The [cat benchmark](bench/ws/hl/cat.rs) runs one in-memory input through `App::run` in cat mode with 1, 2, 4, and 8 parser and formatter workers, plus a dedicated reader and ordered writer. It uses the [follow benchmark's generated records](bench/ws/hl/app.rs), with timestamps, levels, messages, and request fields. The same records are measured as dense JSONL and as indented objects, in both auto and forced JSON modes. For each layout and mode, the worker count is the only option that changes. The read buffer is 256 KiB, the message limit is 64 MiB, and output uses the `universal` theme and a single newline per record.

Timed cat runs use `std::io::sink()`. Formatting, dispatch, thread startup, and ordered output handoff are timed. The sink discards bytes in memory, so terminal, pipe, and disk write costs are outside the measurement. Before timing, the benchmark checks the number of formatted records and compares parallel output byte for byte with one-worker output.

Each `reader` case uses the same input bytes, delimiter, buffer size, and message limit. It times the scanner with a warm buffer pool and drops the emitted segments directly. Use it alongside the cat curve to gauge the reader's capacity without worker backpressure. The [scanner benchmark](bench/ws/hl/scanner.rs) above covers additional input shapes, including objects larger than the read buffer and line-sized reads.

Run from the repository root on an otherwise idle machine:

```sh
# Verify the workloads without collecting timings.
cargo bench --locked --bench bench -- 'ws:hl:cat' --test

# Measure against the point where the branch forked from develop.
just bench-compare origin/develop 'ws:hl:cat' --noplot
```

For changes to the scanner, use the same machine and pass the benchmark-bearing revision that precedes the change as the base. Compare the reader rate and the 1-, 2-, 4-, and 8-worker curves. The benchmark IDs include input sizes and hashes so changed fixtures do not silently compare against earlier ones.

### Cat results

Measured on 2026-12-02 on an Apple M5 Max (18 cores, 64 GB RAM, macOS 27.2.1, arm64) using Rust 1.95.0 (`59807616e`) and Criterion 0.8.2. The production revision was `03a7a24313135fb0fb6b83c867c8cceb357b4089`, with this benchmark applied. The base of that `just bench-compare` run predates the cat benchmark, so the results establish the curve to compare once the scanner refactor lands.

Each case used a 1-second warmup, a 2-second target measurement window, and 30 samples. The compact input is 8,388,650 bytes and the pretty input is 9,954,256 bytes. Both contain 54,192 records. Rates are Criterion throughput point estimates over input bytes, so the two layouts use different byte counts for the same number of records.

| Input | Mode | Reader (MiB/s) | 1 worker (MiB/s) | 2 workers (MiB/s) | 4 workers (MiB/s) | 8 workers (MiB/s) | 8-worker speedup |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Dense JSONL | Auto | 73,615 | 329 | 649 | 1,276 | 2,189 | 6.66× |
| Dense JSONL | Forced JSON | 70,383 | 322 | 638 | 1,242 | 2,144 | 6.65× |
| Pretty JSON | Auto | 70,972 | 340 | 676 | 1,271 | 2,175 | 6.39× |
| Pretty JSON | Forced JSON | 71,640 | 371 | 734 | 1,369 | 2,352 | 6.33× |

Throughput nearly doubles from one to two workers and rises about 1.7× from four to eight. The reader alone is about 30–34× faster than the eight-worker pipeline on these inputs, so standalone scanning capacity is unlikely to explain the diminishing returns. Dispatch, parsing and formatting, and the ordered writer all contribute to the pipeline result. These measurements cannot isolate their individual costs, and a real output sink could limit scaling sooner.
