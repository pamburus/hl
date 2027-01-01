# Scripts

This directory contains development tools for the HL project.

## Python scripts

The Python scripts here, in [`build/ci`](../build/ci) and in [`contrib/bin`](../contrib/bin), are [uv](https://docs.astral.sh/uv/) scripts: each has the `#!/usr/bin/env -S uv run --script` shebang and lists the Python version and the dependencies it requires in its [inline metadata](https://packaging.python.org/en/latest/specifications/inline-script-metadata/), so uv runs it with them, and none has to be installed. The scripts in this directory share code in the [`lib`](lib) package, which they import from their own directory. Where a shebang does not work, as on Windows, run a script with `uv run <script>`.

[`lint-python.py`](lint-python.py) checks all Python files of the repository with [ruff](https://docs.astral.sh/ruff/), [Pylint](https://pylint.readthedocs.io/), and [mypy](https://mypy.readthedocs.io/), as configured in [`pyproject.toml`](../pyproject.toml): ruff with all its rules, except those that conflict with each other or with the scripts, Pylint with only `redefined-outer-name` enabled, and mypy in strict mode, in an environment with the dependencies of each script. It fails for a Python file outside a package that is not a uv script. ruff runs at the version in [`.github/tool-versions.json`](../.github/tool-versions.json): the one on PATH if it has that version, as in the CI workflow, which sets it up with its action, or else with `uv tool run`.

```bash
# Lint, type check and check the formatting, as `just ci` and the CI workflow do
just lint-python

# Format, and fix what ruff can
just fmt-python
just fix
```

[`lint-shell.py`](lint-shell.py) checks the GitHub Actions workflows with [actionlint](https://github.com/rhysd/actionlint), including the shell code of their `run` steps, and the shell scripts of the repository, found by their `.sh` suffix or their shebang, with [ShellCheck](https://www.shellcheck.net). It leaves out the scripts of `.specify/`, which are kept the same as upstream, and the composite actions of `.github/actions/`, which actionlint does not read. Both tools are pinned in the script, so `just lint-shell` and the CI workflow run the same versions.

[`lint-spelling.py`](lint-spelling.py) checks the spelling of the files of the repository, including the hidden ones such as the workflows, with [typos](https://github.com/crate-ci/typos). The script gives typos the files of the repository by name, so that the developer's own ignore files leave none out, and [`.typos.toml`](../.typos.toml) lists the files it leaves out, such as those that speckit generates, and the words that are spelled so on purpose, each for the type of the files it occurs in. The CI workflow runs typos with its action, which finds the same files in a clean checkout, and the script runs the version that the action bundles, as set in [`.github/tool-versions.json`](../.github/tool-versions.json).

[`check-tool-versions.py`](check-tool-versions.py) checks that each action that bundles a tool, and takes no version input, bundles the version of it in [`.github/tool-versions.json`](../.github/tool-versions.json), which the recipes run, by reading the files of the action at each commit the workflows pin. It downloads them with `gh`, which needs to be authenticated, and tries again when that fails. An update of such an action then fails CI until the versions file follows it. It is part of `just ci` (`just check-tool-versions`), and the repository checks workflow runs it.

[`lint-yaml.py`](lint-yaml.py) checks the YAML files of the repository with [yamllint](https://yamllint.readthedocs.io), as configured in [`.yamllint`](../.yamllint). It takes its files from the same list as `lint-python.py` and `lint-shell.py`. yamllint is pinned in the script, so `just lint-yaml` and the CI workflow run the same version.

[`test-lint-files.py`](test-lint-files.py) lists the files of a test repository, as the linters do, with `GIT_INDEX_FILE` set to the index of another repository, as a git hook can have it, and checks that the list leaves out the files that only the other index tracks. It also checks that the list leaves out the vendored files of `.specify/`, but not those of `.specify/memory/`, which the repository maintains. It is part of `just ci` (`just test-lint-files`), and the repository checks workflow runs it.

[`test-setup-run.py`](test-setup-run.py) checks how [`contrib/bin/setup.py`](../contrib/bin/setup.py) runs a tool without installing it, how the just recipes install uv, and that the recipes that need Docker or Nix exit with status 69 without them, with fake commands in a temporary directory for PATH. It is part of `just ci` (`just test-setup-run`), and the repository checks workflow runs it. With `--worktree`, it checks instead that setup in a linked worktree of a new git repository stores the tools in the main worktree, with git isolated from the configuration and the variables of the caller. That case runs with `just test-setup-worktree`, which `just ci` leaves out, since it makes a new git repository, and the repository checks workflow runs it.

[`run-recipes.py`](run-recipes.py) runs just recipes at the same time, at most one for each processor, and prints a line when each ends. All of them run to the end. The output of the failed ones follows last, each in one piece, and the output of the others is left out. The `ci` recipe runs most checks with it, so each of them must be able to run next to the others:

- It must not change the checkout, whose files the others read.
- A tool that [`contrib/bin/setup.py`](../contrib/bin/setup.py) installs for it, or runs with npx, must also be among those that the `ci` recipe sets up before, so that no two recipes install it at the same time. uv needs no such care, since it locks its cache.

[`test-run-recipes.py`](test-run-recipes.py) checks it with a program that stands in for just. Run it with `scripts/test-run-recipes.py` after a change. The repository checks workflow runs it too.

## stress-test.py

Runs a built `hl` on large inputs in each of its modes (`cat`, sorting a file, stdin or a gzip file, following stdin or a file). Each case runs at two sizes, the second 4 times the first, and checks three things:

- **Output**: exactly what the input should give
- **CPU time**: the ratio of the two runs stays within what the case allows, so a change from linear to quadratic fails
- **Peak memory**: the ratio of the two runs stays within what the case allows, so data that cannot be parsed does not pile up

Comparing two runs of the same build makes the checks independent of how fast the machine is.

Cases and size profiles live in [`stress-test.toml`](stress-test.toml). A check that fails because of an open issue is listed under the case's `known` table; it does not fail the run, and once it passes the run fails until the entry is removed. An entry for a check that fails only at times, depending on timing, is marked as intermittent, and passing does not fail the run.

### Running

```bash
# Quick profile, under a minute (also run by the hosted CI workflow)
just stress-test

# Full profile, with larger lines, limits and inputs; takes several minutes
just stress-test full

# Narrow down to one case or mode, or override a profile setting
just stress-test full --case long-line --mode follow-file --set limit=256MiB
```

The script itself takes the binary with `--hl`, so it can also check another build, for example a release:

```bash
./scripts/stress-test.py --hl ~/.cargo/bin/hl --profile quick
```

Requires [uv](https://docs.astral.sh/uv/), which runs the script, and a Unix-like system.

## perf-gate.py

Compares the number of instructions two builds of `hl` execute on the same inputs, to catch changes that make it slower by a constant factor, which the stress test does not see. The `perf-gate` recipe compares the working tree with the merge base of the supplied revision, which defaults to `origin/develop`.

- **Inputs**: the records from [`sample`](../sample), repeated with new timestamps, as JSON and as logfmt
- **Modes**:
  - `cat`
  - sorting a file, a gzip file and stdin
  - sorting two files together
  - sorting a file that is already indexed
  - `cat` and sorting a file with 4 processing threads
  - following stdin
- **Counts**: from cachegrind, with one processing thread unless the mode sets more and an empty cache unless the mode needs an index, so repeated runs differ by well under 1%
- **Runs**: once per input and mode on each build by default, as many at a time as there are CPUs. With `--repeat N`, the medians are compared. `N` must be positive
- **Check**: fails when the head exceeds the base by more than 1% in any input and mode. Use `--threshold RATIO` to set a finite head-to-base ratio

Following a file is left out, because how much `hl` reads per wakeup depends on timing.

In pull requests to `stable` and `develop`, the `Performance / Gate` job runs with the other extended checks. It builds the tested merge commit and compares it with its first parent. Both builds use the same Rust toolchain and generated inputs. The job skips builds and measurements when the performance inputs are unchanged, while still reporting the check. Pushes cache the release build for pull requests with the same base and build environment. To measure again, re-run the job.

The job shows the counts in its summary and uploads a report for the `perf-gate-report` workflow to post on the pull request. If a run has no report, the reporter removes the previous comment when its head, base, or acceptance mode is stale. Comment updates and cleanup share a queue that preserves pending reports. The comment links the run attempt that measured it, and a report never replaces one for the same head, base and mode from an attempt that started later. A legacy passing comment on the same head and base is preserved when label history cannot establish its mode, such as when the comment update and label event share a timestamp. The comment workflow takes effect when it reaches `master`. Adding or removing `perf-regression-accepted` reruns the gate, once the other extended checks have finished. For a pull request from a fork, re-run the job by hand. With the label, the gate reports regressions without failing the check.

### Comparing builds

For pull requests, set `base` using the [upstream target procedure](../docs/guidelines/index-and-performance.md#performance).

```bash
# Compare with the merge base of the upstream pull request target
just perf-gate "$base"

# Compare with another revision, in some modes only
just perf-gate v0.36.5 --mode sort

# Compare two builds directly
./scripts/perf-gate.py --base-hl path/to/base/hl --hl path/to/head/hl

# Build only the candidate and compare it with a supplied base executable
./scripts/perf-gate.py --base-hl path/to/base/hl
```

When building the candidate against a supplied executable, the gate copies the baseline before running Cargo. This preserves the baseline for measurement even if Cargo replaces the executable at the supplied path.

The base is checked out by [`lib/worktree.py`](lib/worktree.py), in the `.worktrees/base-<sha>` worktree of the main worktree of the clone, or of the git common directory where no worktree can find the main one, as in a bare clone, which every worktree of the clone comparing with the same commit shares. Local changes in it are discarded, and base worktrees unused for 14 days are removed. The `.worktrees/perf-gate-base` worktree of earlier versions is removed when found.

All bases build in turns in `target/base` in the same directory, so that dependencies are built once, and each comparison keeps its own copy of its base binary while it runs. Local comparisons use the candidate's active Rust toolchain for both builds and let Cargo decide which build artifacts to reuse. Before a build of another base, the files that differ from the base built last are touched, so that cargo rebuilds only what they affect. The version of a base build may lack the `.dirty` mark and other git information, which the comparison does not depend on.

Requires uv and valgrind, which runs on Linux only. Elsewhere, the script runs itself in a Docker container, keeping the Linux builds and toolchains in Docker volumes. The Docker fallback builds both binaries from source. To compare a supplied binary, run on Linux with Valgrind.

Comparisons from one clone wait for a running Docker comparison before preparing another base checkout, even if its host process exits while Docker is launching. If Docker cannot remove an unfinished container, the next comparison retries cleanup on the original Docker daemon before preparing the checkout. Docker mounts the candidate worktree read-only. After changing a schema, run `just check` before the Docker comparison, because the build updates the schema references and theme versions of the default TOML files, which it cannot do there.

## bench-compare.py

Compares the wall-clock time of the working tree's benchmarks with those at the merge base with the supplied revision. Run `just bench-compare` to use the recipe’s default base. For pull requests, set `base` using the [upstream target procedure](../docs/guidelines/index-and-performance.md#performance). The comparison shows effects of caches, memory access and threads that instruction counts do not show. Timings on shared CI runners vary too much, so it runs locally only, on an otherwise idle machine.

- **Builds**: builds the benchmarks in the base worktree and in the working tree. The base worktree and its build are shared with `perf-gate` as described there, and the base builds under the same lock as the base builds of `perf-gate`. Both executables are then copied out of their target directories, so that the lock is not held while the benchmarks run, and a build there meanwhile, such as of an edited working tree, does not change what is measured.
- **Benchmarks**: without a filter, compares only the pipeline benchmarks, which parse and format whole log samples, with the filter `--help` shows. A filter selects other benchmarks, and `--all` selects every one. Lists the selected benchmarks of both builds with criterion's `--list`, with the same filter and environment, and matches them by exact name. Benchmarks that only one revision has are reported separately and not measured. Sets `HL_BENCH_NO_REFERENCE` for both builds. Revisions that honor it skip the reference benchmarks, which measure third-party code and language or library primitives. Older bases still run matching reference benchmarks. Use a filter that selects workspace benchmarks to skip those references.
- **Pairs**: measures one benchmark at a time, the base and the working tree back to back as a pair, until the benchmark is classified, then moves to the next one. Pairs come in rounds of two, the base first in one and the working tree first in the other, so that a steady drift of the machine's speed adds as much to both. Each run is a separate criterion run with a criterion directory of its own, and its time is criterion's median time of an iteration.
- **Classification**: after each round from `--min-pairs` on, the mean of the logarithms of the pairs' time ratios, with a Student's t confidence interval, estimates the change. The benchmark is slower or faster when the interval lies beyond the noise threshold (`--threshold`), within noise when it lies inside it, and inconclusive when it reaches `--max-pairs` or `--max-seconds` first. Since the interval is checked after every round, each check runs at a confidence level raised by the number of checks the pair limit allows (Bonferroni), so that the classification keeps the overall `--confidence`. `scripts/bench-compare.py --help` shows the defaults of these options.
- **Results**: after each benchmark, writes `report.md` and `details.json` to `--output`. The report has one signed percentage change of the elapsed time per benchmark, positive when slower, only for the benchmarks that are slower or faster, and counts the benchmarks of each classification. Until every benchmark is compared, the report and the details say they are incomplete. A filter that selects no benchmark both revisions have fails the run, and leaves the earlier results. Otherwise, the run removes them first. The details keep every benchmark: its classification, estimate, confidence interval and level, and the timings of each pair with the revision that went first, and the benchmarks that only one revision has. An end of an interval too wide for floating-point numbers is null.
- **Duration**: unless `--max-seconds` ends it earlier, each benchmark takes at least `--min-pairs` pairs, each of which is a criterion run of both revisions. The default selection keeps it short, while `--all` can take hours. Shorter criterion runs save less time than the selection does, and make the pairs noisier, so that more benchmarks need the most pairs. Benchmark groups that set their own times keep them.
- **Concurrency**: one run at a time in the clone, under a lock in the git common directory; another run fails right away. Separate clones run independently.

The recipe takes the base, then a criterion filter or `--all`, and options, in any order, as `cargo bench` takes them. The filter and the options `--warm-up-time`, `--measurement-time` and `--sample-size` have criterion's names and meanings: the filter selects the benchmarks, and the options apply to every run. The script runs criterion itself, so it takes no other criterion arguments, and fails on them before it builds anything.

```bash
# Compare with the merge base of the upstream pull request target
just bench-compare "$base"

# Compare with another revision, only the benchmarks matching a criterion filter
just bench-compare v0.36.5 timestamp

# Compare every benchmark, with a noise threshold of 3%
just bench-compare "$base" --all --threshold 3
```

[`test-bench-compare.py`](test-bench-compare.py) checks the classification with simulated timings: known speedups and slowdowns, unchanged and too noisy benchmarks, a steady drift, and the limits of pairs and time, and checks the report and the details. It is part of `just ci` (`just test-bench-compare`), and the repository checks workflow runs it.

Requires [uv](https://docs.astral.sh/uv/), which runs the script.

## generate-logs.py

Writes random JSON log records, to measure and check `hl` on large inputs of a known shape, for example with `hl` builds before and after a change.

- **Outputs**: the records pretty-printed with an indent of 2 (`--pretty`), one per line (`--jsonl`), or both, which then hold the same records, so a comparison of the two shows only the effect of the layout
- **Size**: records are written until an output reaches `--size`, given in bytes, KiB, MiB or GiB; with both outputs, it is the pretty-printed one, and the other is about a quarter smaller
- **Records**: a timestamp, a level, a logger and a message, followed by random fields; most records take a few hundred bytes, and one in a hundred has up to 200 fields nested up to 5 levels deep, which take tens of KiB
- **Values**: strings, numbers, booleans, nulls, objects and arrays; some strings hold braces, quotes and escaped line breaks
- **Seed**: the same `--seed` gives the same output

```bash
# 1 GiB of pretty-printed records, and the same records one per line
./scripts/generate-logs.py --pretty pretty.log --jsonl records.log --size 1GiB

# Other records of the default size, 64 MiB
./scripts/generate-logs.py --jsonl records.log --seed 2
```

Requires [uv](https://docs.astral.sh/uv/), which runs the script.

## wait-pr.py

Waits until a pull request is merged into a target branch, or until something on it needs attention, so that an agent can wait for it in the background instead of polling by itself. It checks the pull request with `gh` right away, then after 15 seconds and at doubling intervals up to 15 minutes, for at most 24 hours. Between the checks, it waits with `gh event listen` and checks right away when a review is submitted, the state of the pull request changes, a check suite completes or a merge conflict appears. The scheduled checks still catch comments, which have no events, and events lost while the stream reconnects. When `gh event listen` fails, for example because event subscriptions, a preview of `gh`, are not enabled for the account, it sleeps until the next check instead, and tries to listen again after it. It is used in [pull request follow-up](../AGENTS.md#waiting-for-the-pull-request) and in the procedure for [pre-existing bugs found by new tests](../AGENTS.md#pre-existing-bugs-found-by-new-tests).

```bash
# Wait for pull request PR to be merged into develop
./scripts/wait-pr.py PR develop

# Keep waiting after handling activity using the whole cursor it printed
./scripts/wait-pr.py PR develop --since '2026-11-25T10:00:00Z/IC_example|2026-11-25T09:00:00Z'
```

It exits with:

- 0 when the pull request is merged into the target branch
- 1 when it is closed without being merged, or moved to another target branch
- 2 when the timeout expires (`--timeout`, in seconds)
- 3 when a new or edited review or comment, or a failed or cancelled check, appears after the resume point, and prints `activity CURSOR`. It prints `conflict` if GitHub reports a conflict for the same head and base across observations at least 15 seconds apart
- 4 on an error such as wrong arguments, a missing `gh`, or GitHub reporting `UNKNOWN` for the same head and base for two minutes

A bare `--since` accepts an ISO 8601 timestamp with a timezone and excludes activity at that instant. A printed cursor tracks discussion and checks separately. Each part identifies the items already seen at its timestamp, so a rerun can report another item with that same timestamp. Quote the cursor when passing it to the shell. Without `--since`, the resume point is the pull request creation time. The watcher uses GitHub’s edit history to distinguish edits to one item in the same second. When that history is unavailable, it can distinguish versions with different text.

Requires uv and an authenticated `gh`.

Run the watcher regression tests with `scripts/test-wait-pr.py`.

## forward-merge.py and test-forward-merge.py

Merges a release line into a newer one, as [fixes for released lines](../docs/guidelines/branches-and-versioning.md#fixes-for-released-lines) require, and resolves the conflicts that every such merge has. Run it on a branch made from the target, with the source as the argument and the name of the target line in `--into`:

- **Versions**: the source must be an older line, whose release has a lower major or minor version than that of the target; otherwise the script stops before it changes anything. Each crate of the workspace keeps the version of the target, and one whose version the source changed since the merge base gets the next pre-release of the higher of its two versions, as `just bump` does, so that it is not lower than either (`0.1.2` on the target and `0.1.3` on the source → `0.1.4-alpha.1`), so a merge of changes that cannot affect the built program, such as CI workflows, keeps the versions as they are. A crate that inherits the version of the workspace is bumped with it, once. The merge starts from copies of the merge base, the target and the source in which each crate has the higher of its two versions, set by `cargo set-version` in temporary worktrees, which cannot lower a version. So no version conflicts, and a conflict left in a manifest is a real one. The final version of each crate is the one it has after the merge, or the next pre-release of it, so `cargo set-version` then raises the versions in the work tree to the final ones, at their own lines, and a run with `--continue` finds them set. If the work tree then has no `hl` package, as after a resolution that removed or renamed it, or versions that differ from the final ones, as after a resolution that made crates with different final versions inherit the version of the workspace, the script stops with the cause before the commit, with the changes staged. Conflict markers name the two sides `worktree/forward-merge/HEAD` and `worktree/forward-merge/<source>`, after the refs of the worktree that the copies have while they merge. The merge commit has the target and the source themselves as its parents
- **Dependency pins**: when both lines change the version of the same action, runner image, Python dependency, or Renovate-managed tool, the merge compares the versions and reports each choice. It reads workflow and composite action pins, annotated workflow versions, direct and matrix runner labels, PEP 723 metadata, and independent entries in `.github/tool-versions.json`. It uses Semantic Versioning for actions and SemVer tools, PEP 440 for PyPI packages, and numeric comparison for runner labels. An action SHA and its release annotation move together. Two different SHAs for the same release, package replacements, versions that cannot be compared, and conflicting non-version edits remain in conflict. For compatible Cargo dependency requirement bumps, the higher bound wins within the target's minor series. A source bound with fewer version components keeps the target requirement. The target requirement also stays when it is an exact pin, when the minor series differs, or when a `0.0.x` caret bump is incompatible. A change in requirement operators, package source, or conflicting features needs manual review.
- **`Cargo.lock`**: the lock file of the target, with the newer package versions of the source replayed on it by `cargo update --precise`: each version that the source locked and the merge base did not replaces an older one of the same package in the same series, the part that a caret requirement keeps, such as `1.x` or `0.4.x`, or one that cargo picked during the merge, for a requirement or a dependency that the source added, wherever the requirements of the manifests allow it. A version of another series is left alone even where a wider requirement allows it, and is listed as not taken. Cargo makes that check, so a version that a requirement of the target rejects stays out. The newer version wins, so a package that the target pinned back only in its lock file goes up again once the source updates it: **a pin belongs in the manifest**, as `=x.y.z`. The versions of the source that the result lacks, other than those it kept from the merge base, are listed in the summary, and so are the packages from git that the source changed, which a person updates
- **Anything else**: left for a person. The script stops with the list of files that conflict; once they are resolved and added, the same command with `--continue` finishes the merge, also when the source has moved on in the meantime, as after a fetch

The script exits with status 3 for Git conflicts that need manual resolution, including conflicts Git can only report in a message.

When it stops on any other error once the merge has started, the merge stays in progress for the same `--continue` once the cause is fixed, and the error says so. The merge is made apart from the work tree, which then moves to it in one step, so if git cannot make the merge at all, as when an untracked file is in the way, or finds a conflict that it can only report, not leave in a file, the work tree stays as it was, and the merge is not started. So it is when an ignored file is in the way, which git would replace, and the script refuses itself: once the cause is fixed, the same command runs again without `--continue`. It refuses to start with local changes, since it changes the manifests and replaces the lock file. It commits the merge with a summary of what it did, naming the source line without its remote, such as `release/0.36` for `origin/release/0.36`, and prints the summary, for the description of the pull request.

```bash
git switch -c merge/release-0.36-into-develop origin/develop
./scripts/forward-merge.py origin/release/0.36 --into develop

# After resolving the files it listed
git add <files>
./scripts/forward-merge.py origin/release/0.36 --into develop --continue
```

The script reads the versions and the locked packages of each line with `cargo metadata`, with all the features on, in temporary worktrees, and never parses `Cargo.toml` or `Cargo.lock` itself. Requires uv, cargo, cargo-edit, which `just bump` uses too, and git 2.40 or newer, for `git merge-tree --merge-base`.

With `--versions-only`, the script merges two lines with the same crates, as `master` into `stable`. It resolves only the dependency pins, as above, and makes the merge commit. If anything else conflicts, it exits with status 3 and leaves the branch as it was. The merge of `master` into `stable` uses it when git finds a conflict.

[`test-forward-merge.py`](test-forward-merge.py) runs the script on a repository with two release lines, in each of the cases above, and checks the result. It runs with `just test-forward-merge`, which `just ci` leaves out because it takes minutes, and the repository checks workflow runs it. It needs crates.io.

## check-merge-result.py

Checks a forward merge that another job made before the forward-merge workflow publishes it. Git merges the two lines again, and the script accepts only the differences that `forward-merge.py` makes:

- in `Cargo.toml` and in conflicting files with dependency pins, versions that one of the lines has for the same dependency, and new versions of the workspace crates
- in `Cargo.lock`, packages that one of the lines locks

The commit must have the two lines as its parents, and the bot as its author and committer. `test-forward-merge.py` runs this script on the merges that `forward-merge.py` makes, so that the two stay in step.

The merge of `master` into `stable` changes no manifest and no lock file, because `check-master-paths.sh` refuses such a merge before this check. The script needs only git and Python 3.12. The job that publishes runs it with `python3`, so that it installs nothing. The tests of the workflow in `test-forward-merge-ci.py` cover it.

## Coverage builds

`just coverage` and `just uncovered` build without debug information. They keep kache caching enabled but skip
worktree seeding until kache ships a fix for [remapped source paths](https://github.com/kunobi-ninja/kache/issues/2290).
If a report still shows paths under `/src/` from an earlier build, run `cargo clean --target-dir target/coverage`
once and rerun coverage.

## coverage-diff-analysis.py

A comprehensive tool that compares test coverage between two Git commits to identify exactly which changed lines lack test coverage.

### Features

- **Full Workspace Support**: Analyzes coverage across the entire Rust workspace, including all crates
- **Precise Line Analysis**: Shows exact line numbers and ranges for changed and uncovered code
- **Intersection Detection**: Identifies the specific lines that were changed but remain uncovered
- **Automatic Coverage Generation**: Runs `just coverage` or `make coverage` automatically
- **Git Integration**: Safely switches between commits and restores original HEAD
- **Actionable Reports**: Provides clear summary with coverage gap percentages

### Usage

```bash
./scripts/coverage-diff-analysis.py <base>
```

**Note**: The script analyzes changes from the old commit to your current working directory, including both staged and unstaged changes. This means you can analyze coverage impact before committing!

### Example

```bash
# Compare current working directory (including uncommitted changes) with a specific commit
./scripts/coverage-diff-analysis.py bcce60036a98e08987669d0339c362dc893cae75

# Compare current working directory with main branch
./scripts/coverage-diff-analysis.py main

# Analyze your feature branch changes before committing
git checkout feature-branch
./scripts/coverage-diff-analysis.py main
```

### Output

The script generates a comprehensive report with three main sections:

1. **Changed Ranges**: All lines modified between the old commit and working directory (including uncommitted changes)
2. **Uncovered Ranges**: All lines not covered by tests in the current working directory
3. **Intersection**: Lines that were changed but remain uncovered (these need tests!)

### Example Output

```text
📝 CHANGED RANGES (by file)
src/app.rs: 8 23 143 225 257-258 (5 lines)
src/model.rs: 479 576-579 601-603 (7 lines)

🔍 UNCOVERED RANGES (by file)
src/app.rs: 239 350-362 447 501 (15 lines)
src/model.rs: 479 577 601 (3 lines)

🎯 INTERSECTION: CHANGED BUT UNCOVERED
src/app.rs: 257-258 (2 lines)
src/model.rs: 479 577 601 (3 lines)

📋 SUMMARY
Coverage gap in changed code: 5/12 lines (41.7%)
```

### Requirements

- uv, which runs the script
- Git repository with the specified old commit
- Current working directory with code you want to analyze for coverage (including any uncommitted changes)
- `just coverage` or `make coverage` command that generates `target/lcov.info`

### Use Cases

- **Pre-commit Analysis**: Check coverage gaps in your uncommitted changes before committing
- **Development Workflow**: Identify exactly which lines in your working changes need test coverage
- **Interactive Development**: Run analysis while coding to see real-time coverage impact
- **Avoiding Test Duplication**: Focus testing efforts only on uncovered changed lines
- **Coverage Quality**: Distinguish between meaningful coverage improvements and "test profanation"

### Integration

This tool is designed to be part of your development workflow:

1. **During Development**: Run analysis on your current branch to see what needs testing
2. **Before Committing**: Ensure your changes have adequate test coverage
3. **Code Review**: Include coverage analysis in review process
4. **CI/CD**: Compare feature branches against main branch for coverage validation

### Benefits of Working Directory Analysis

- **No Git State Changes**: Analyzes your current working directory without any checkouts
- **Includes Uncommitted Changes**: See coverage impact of your work-in-progress code
- **Simple Usage**: Just specify the base commit to compare against
- **Safe Operation**: No risk of losing uncommitted changes or getting into detached HEAD state
- **Interactive Development**: Perfect for iterative development and testing
- **Fast Analysis**: Uses current coverage data without rebuilding/retesting

## cliff-merged-pr.py and test-release-notes.py

The release notes are made by git-cliff with [`cliff.toml`](../cliff.toml). [`cliff-merged-pr.py`](cliff-merged-pr.py) is its commit preprocessor: it gives each commit of a pull request landed as a merge commit the number of that pull request, as a squashed commit has it. The commits of a pull request landed with rebase and merge keep no number, because nothing in the history names it.

[`test-release-notes.py`](test-release-notes.py) builds a repository with each way a change can land, renders its release notes and compares them with the expected ones kept in the script. It is part of `just ci`, and the `release-notes` job of the CI workflow runs it with the version of git-cliff that the release workflow uses.

```bash
just test-release-notes

# Print the notes, to update the expected ones after a deliberate change
scripts/test-release-notes.py --print
```

To render the notes of a range that does not end at HEAD, pass its end to `just changes`, which runs [`cliff-changes.py`](cliff-changes.py) and passes the end to the preprocessor as well. The start defaults to the latest release before the end, and the heading is the release tag at the end, or the current version:

```bash
just changes v0.36.3 v0.36.4
```

git-cliff reads the authors from GitHub, starting at the end of the range. For an unpushed HEAD, `just changes` warns and renders the notes without GitHub author metadata. For another unpushed commit, it stops with an error.

Requires uv, git-cliff, and git 2.34 or later with ssh-keygen, to sign a test merge. `just changes` also needs cargo and gh with a login. `just` installs the version of git-cliff that CI uses, from [`.github/tool-versions.json`](../.github/tool-versions.json), and runs it ahead of any other version on PATH, as described in [Development Tools](../docs/guidelines/tooling.md#pinned-tools-in-the-recipes).

## label-resolved-issues.py and test-label-resolved-issues.py

[`label-resolved-issues.py`](label-resolved-issues.py) keeps the `resolved` label on the open issues that commits on release lines close, as described in [Issue references](../docs/guidelines/commits.md#issue-references). Its docstring explains how it reads reverts and backports.

[`test-label-resolved-issues.py`](test-label-resolved-issues.py) builds a release line with squashed backports, each of which records original commits that close the same issue, some of them released or reverted, and runs the script there in a dry run, with a stub of `gh`. It checks which issues lose the label, also when each is reopened. `just ci` leaves it out, as it does all [tests of the hosted workflows](../docs/guidelines/tooling.md#the-tooling-module), and the repository checks workflow runs it.

```bash
just tooling::test-label-resolved-issues
```
