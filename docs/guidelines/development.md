# Build and test hl

[Back to contributing](../../CONTRIBUTING.md)

## Development Setup

hl is written in Rust. The common tasks are [just](https://just.systems) recipes, which install the tools they need on first use, or run them without installing them where they can, such as the linters of Markdown and YAML files. When they find no way to get a tool other than the prerequisites below, they tell how to install it and exit with status 69. Run `just` to list them.

## Prerequisites

- [Rust](https://rustup.rs/) via rustup, which picks the toolchain from `rust-toolchain.toml`; formatting additionally uses the nightly toolchain
- [just](https://just.systems/man/en/packages.html) 1.53.0 or newer
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which runs the Python scripts of the repository, including the one with which the just recipes install or run their tools, see [`scripts/README.md`](../../scripts/README.md#python-scripts); the just recipes install it with cargo-binstall if it is missing
- [GitHub CLI](https://cli.github.com) (`gh`), authenticated with `gh auth login`
- [jq](https://jqlang.org/download/), which the recipes that still use it need, see [#2067](https://github.com/pamburus/hl/issues/2067)
- bash, which the recipes that still run shell scripts need; on Windows, it comes with [Git for Windows](https://gitforwindows.org), see [#2067](https://github.com/pamburus/hl/issues/2067)
- A Rust-compatible IDE or editor (VS Code with rust-analyzer, IntelliJ IDEA, etc.)

## Building from Source

Choose the [target branch](branches-and-versioning.md#branches) for your change. Replace `TARGET` with its name and `my-change` with your topic branch name. Fetch the target from upstream even if your fork only has its default branch.

```bash
# Clone your fork
git clone https://github.com/YOUR_USERNAME/hl.git
cd hl
git fetch https://github.com/pamburus/hl.git TARGET
git switch -c my-change FETCH_HEAD

# Build the project
just build

# Run hl
just run --help
```

## Running Tests

```bash
# Run all tests
just test

# Run the tests whose names contain the given text, with output
just test test-name -- --nocapture
```

## Code Style

- Format the code with `just fmt`. Rust code is formatted with nightly `rustfmt`, because `rustfmt.toml` uses unstable options; stable `cargo fmt` ignores them, including the exclusion of generated code
- Resolve everything that `just lint` reports
- Configure Rust lints in `[workspace.lints]` of the root `Cargo.toml`, not in a single crate. Every crate inherits them with `lints.workspace = true`, so a new crate needs that too
- Write clear, descriptive variable and function names
- Add comments for complex logic or non-obvious behavior
- Keep platform-specific code in platform modules, see [Platform-Specific Code](#platform-specific-code)

## Platform-Specific Code

Code that differs between platforms goes into a submodule per platform, next to the module that uses it, such as `path/unix.rs` and `path/windows.rs` for `path.rs`. The module imports the one for the platform it is built for under a common name, and calls it through that name:

```rust
use std::path::Path;

#[cfg(unix)]
mod unix;
#[cfg(unix)]
use unix as imp;
#[cfg(windows)]
mod windows;
#[cfg(windows)]
use windows as imp;

/// Whether `path` names a named pipe.
pub fn is_pipe_path(path: &Path) -> bool {
    imp::is_pipe_path(path)
}
```

- Each platform module defines the same items with the same signatures, so the code that uses them is the same on every platform, and a platform that lacks something gets a definition that says so, such as a function that returns `false` or `None`
- `unix` and `windows` together cover every target that hl is built for. When the modules cover less, such as `linux.rs`, `macos.rs` and `windows.rs`, a fallback module, selected with `#[cfg(not(any(...)))]`, covers the rest
- Apart from the conditions that select a platform module, a module that is not platform-specific has no `#[cfg(...)]`, `#[cfg_attr(...)]` or `cfg!` for a platform: not on its items, statements, fields, variants or match arms. Tests have their own rule below
- Platform modules may hold code that differs between the platforms they cover, such as Linux and macOS within `unix.rs`
- In tests, a platform condition may apply to a whole test function, test case or test module, but not to code inside a test or a test helper. A test helper that differs between platforms uses platform modules, as above. When a test splits into one test per platform, the part they share goes into a helper, so that it is not repeated

Some existing code still has platform conditions inline. It may stay as it is. Code that a change adds, changes, moves or rewrites follows these rules: an item the change touches is brought in line with them, but a change does not have to restructure the rest of the module.
