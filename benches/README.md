# Single-input scanner baseline

The [scanner benchmark](bench/ws/hl/scanner.rs) runs the single-input reader from in-memory bytes through the production scanner and jumbo segment assembly. It times reads, boundary searches, buffer management, and emitting and dropping segments. Input generation, worker dispatch, parsing, formatting, and output I/O are outside the measurement. Before timing, each case checks that its emitted segments reproduce the input bytes in order.

Run from the repository root with the benchmark sources in this revision:

```sh
cargo bench --locked --bench bench -- 'ws:hl:scanner' --noplot --save-baseline scanner-before
```

For a comparison on the same machine with the same workloads, keep the Criterion results under `target/criterion` and replace `--save-baseline scanner-before` with `--baseline scanner-before`. Use `--test` on its own for a smoke run.

## Results

Measured on 2026-12-02 on an Apple M5 Max (macOS 27.2.1, arm64) using Rust 1.95.0 (`59807616e`) and Criterion 0.8.2. The scanner revision was `dd06a018be214ab90c968b1c11a2af861fe4ee8f`, with the benchmark harness applied. Each case used a 1-second warmup, a 2-second target measurement window, 30 samples, and a 64 MiB maximum message size. The tables report Criterion's point estimates over all input bytes.

### Buffer-sized reads

The input repeats a whole record or object to reach at least 4 MiB. Each read fills the available scanner buffer space, up to EOF. The multiline objects span multiple buffers and have 512 indented field lines of 64 bytes each. Sizes in the tables include line endings. Auto and literal LF cover logfmt. Forced JSON frames JSON objects.

| Input | Buffer (bytes) | Message (bytes) | Total (bytes) | Auto (GiB/s) | Forced JSON (GiB/s) | Literal LF (GiB/s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Dense JSONL | 262,144 | 58 | 4,194,328 | 72.75 | 72.61 | 72.61 |
| Logfmt | 262,144 | 48 | 4,194,336 | 75.42 | — | 75.38 |
| Multiline JSON | 4,096 | 32,772 | 4,194,816 | 8.69 | 15.97 | 38.93 |
| Multiline JSON | 16,384 | 32,772 | 4,194,816 | 5.93 | 13.59 | 52.21 |

### One line per read

Each iteration reads one object into a 262,144-byte scanner buffer. Each read supplies one line, with two bytes each for the opener and closer. The object fits in the buffer so that repeated searches of its growing prefix show up in the timings. Literal LF emits individual lines in these cases.

| Object (bytes) | Field line (bytes) | Auto (MiB/s) | Forced JSON (MiB/s) | Literal LF (MiB/s) |
| ---: | ---: | ---: | ---: | ---: |
| 4,100 | 64 | 254.54 | 1,327.92 | 2,191.56 |
| 4,100 | 256 | 1,697.89 | 4,411.49 | 7,237.94 |
| 16,388 | 64 | 76.66 | 408.18 | 2,251.16 |
| 16,388 | 256 | 599.43 | 1,556.48 | 8,086.94 |
| 65,540 | 64 | 20.02 | 110.15 | 2,282.09 |
| 65,540 | 256 | 169.49 | 434.19 | 8,333.72 |
