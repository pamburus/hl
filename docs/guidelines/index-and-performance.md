# Check parsing and performance changes

[Back to contributing](../../CONTRIBUTING.md)

## The Sort Index

These steps apply to branches with the golden index test in `tests/integration/index.rs`. For a parsing change, work from the [target branch](branches-and-versioning.md#branches) so the test and its inputs match the code.

`--sort` caches an index of each file and reuses it while the index version stays the same. An index test compares what the index stores for many inputs with the golden file `src/testing/assets/index/golden.txt`, and the build script derives the index version from the contents of that file. Updating the file therefore invalidates the indexes that earlier builds cached, and there is no version to bump by hand.

- If the test fails, run `just generate` and make sure that every changed line of the golden file is intended. Never edit the file by hand.
- If a pull request changes how hl parses any entry, add that entry to the inputs of the index test and run `just generate`, in addition to any other tests of the change. Refactoring and performance changes that parse every entry as before need no new input. The rule applies when the entry:
  - was not parsed before
  - was parsed only partially
  - was parsed differently, including which field supplies the timestamp or level
  - was split differently from the entries around it
- Choose the place for the input by its form:
  - A single line goes into `src/testing/assets/index/records.log`.
  - Anything else, such as multi-line JSON, goes into a new `.log` file in `src/testing/assets/index/inputs`. The regression test of the parser should read the same file.
  - For an entry that needs other settings, add a setup to `tests/integration/index.rs` as well.
- Check that the new lines of the golden file show the result you expect. A pull request that changes parsing but not the golden file is incomplete, even if all tests pass: users would keep indexes made by the old parser.
- A change of the golden file changes the index version in the built program, so the pull request must bump the version even if it only adds inputs, see [Versioning of pull requests](branches-and-versioning.md#versioning-of-pull-requests).
- In a manual forward merge, run `just generate` instead of taking either side of a conflict in the golden file, see [Fixes for released lines](branches-and-versioning.md#fixes-for-released-lines).

## Performance

The `Performance / Gate` CI job compares the instruction counts of the pull request with those of its base, and fails when they grow by more than 1%. For local comparisons, fetch the target branch directly from `pamburus/hl` so the baseline reflects upstream. Use `develop` in place of `stable` when the pull request targets `develop`.

```bash
git fetch https://github.com/pamburus/hl.git stable && base=$(git merge-base HEAD FETCH_HEAD)
```

Run `just perf-gate "$base"`. For a change that adds cost on purpose, a maintainer adds the `perf-regression-accepted` label. See [perf-gate.py](../../scripts/README.md#perf-gatepy) for details.

Measure wall-clock time with benchmarks to see effects of caches, memory access and threads. Run the comparison on an otherwise idle machine because timings on shared CI runners vary too much. Use the same merge base for the benchmark comparison.

- Where the [benchmark comparison recipe](../../scripts/README.md#bench-comparepy) is available, run `just bench-compare "$base"`, which compares the pipeline benchmarks, or add a filter, for example `just bench-compare "$base" timestamp`, or `--all` for every benchmark. The recipe measures the base and the candidate in alternating pairs, one benchmark at a time, and reports only the changes beyond its noise threshold. It skips the reference benchmarks, which measure third-party code and language or library primitives.
- Otherwise, run `just bench` at the merge base and on the candidate with the same toolchain, options, and benchmark filters. Record the time estimates from each run and compare matching benchmarks manually. Criterion's default change percentages may refer to an earlier run in the same worktree.

For a performance-sensitive change, run the benchmark comparison once the review has settled and the pull request is ready to merge, and post its report in the pull request.

## Running Benchmarks

```bash
just bench
```
