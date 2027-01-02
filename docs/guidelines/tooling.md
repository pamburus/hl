# Development Tools

These rules apply to the scripts of the repository, the just recipes, the GitHub Actions workflows, and the tools that they run.

## Scripts

A new script that contributors run, directly or through a just recipe, MUST be a [uv script](../../scripts/README.md#python-scripts), with the Python version and the dependencies it requires pinned in its inline metadata, not a shell script, so that it runs the same on every platform.

Code that runs only in hosted workflows, and its tests, MAY be a uv script or a bash script. The same holds for a script that runs where uv is not available, such as [`contrib/bin/regenerate-capnp.sh`](../../contrib/bin/regenerate-capnp.sh), which runs inside `nix shell` with only the tools it needs.

A Python script SHOULD pass changes of the environment to the subprocess that needs them, such as with `env=os.environ | {"NAME": value}`. It changes `os.environ` only when a change is meant for everything that the script runs from then on.

### Python file names

Executable Python entry points MUST use lowercase kebab-case file names, such as `forward-merge.py`.

Importable Python library modules and packages MUST use short, lowercase names made of letters and, where meaningful, digits. Do not use underscores or hyphens in these names. Python's reserved file names, such as `__init__.py`, keep their standard spelling.

Group related library modules into packages by responsibility. Keep module names short within their package, as in `scripts/lib/merge/pin.py`, so related helpers can be added alongside them.

## Just Recipes

The main [`justfile`](../../justfile) holds what contributors run on their own machines, and is designed for their convenience. It is slim, so that `just --list` shows a contributor only what they may need. Some recipes do not follow these rules yet, see [#2067](https://github.com/pamburus/hl/issues/2067). A new or changed recipe does.

- A recipe SHOULD be one plain command. What needs more than one line goes into a uv script that the recipe runs.
- Besides just itself, a recipe may require only `cargo` with rustup, `uv`, `git` and `gh`. It installs or runs any other tool by itself, see [Pinned Tools in the Recipes](#pinned-tools-in-the-recipes). Recipes for tasks that need Nix or Docker, such as `nix-check` and `regenerate-capnp`, may require these too.
- A recipe MUST NOT use bash, neither itself nor in a script that it runs. Recipes of the [module `tooling`](#the-tooling-module) may.

Whether a task gets a recipe, and where, depends on who runs it:

- A routine task of contributors gets a public recipe with a `[doc(...)]` attribute in the main `justfile`.
- A rare task gets a `[private]` recipe, which the guide for that task names, or a recipe in a module.
- A test or check of code that runs only in hosted workflows gets a recipe in the module `tooling`, and none in the main `justfile`.
- A single test gets no recipe in the main `justfile`. It belongs to a suite that has one.

`just ci` is what contributors run before each commit, so it MUST be fast. It checks the code of hl and what contributors run to work on it. It MUST work without Nix and Docker. It MUST NOT run what only tests or checks code of hosted workflows, nor tests that take long.

### The tooling module

The module `tooling`, in [`build/ci/tooling.just`](../../build/ci/tooling.just), has the tests and checks of code that runs only in hosted workflows, such as the merge queue and the release. Run them when you change such code or its tests:

```bash
# List the recipes
just --list tooling

# Run all of them, except the slow ones
just tooling::test

# Run one of them
just tooling::test-merge-queue
```

- The recipe `test` leaves out the slow ones:
  - `test-merge-queue-git` and `test-merge-queue-courses`, which take about a minute. Run them too when you change the merge queue.
  - `test-forward-merge-ci`, which takes minutes. Run it too when you change the workflow of the forward merges. It includes the test of `scripts/forward-merge.py`.
- Some of these tests run steps of workflows with bash and jq, as the runners do. They may fail with the bash 3.2 of macOS, see [#2676](https://github.com/pamburus/hl/issues/2676), so put a newer one first on `PATH` there.
- The workflows run the same tests, each when its [inputs](#pull-request-check-inputs) change. Add a new test both to the module, including its recipe `test` unless it is slow, and to a workflow.
- A module does not see the recipes and variables of the main `justfile`. Exported variables do reach its recipes.

## Machine-Readable Interfaces

Scripts, recipes and workflows MUST NOT parse output that a tool writes for people, such as help text, messages, progress lines and formatted reports. They MUST get information through an interface the tool provides for programs, such as JSON output, a documented terse or porcelain format, exit codes or a library API. When a tool offers no such interface for some information, they MUST NOT depend on that information. They take it from their own options or configuration instead.

## Workflow Results

A failed workflow run MUST mean that something went wrong. A workflow MUST NOT fail in a situation that is part of its normal work, even when a person has to act on it. It handles the situation and succeeds:

- When it can go on by itself, it does. For example, when a branch moves during a forward merge, the workflow starts a new run for the current branches.
- When it needs a person, it asks for one where they will see it. For example, when a forward merge has conflicts that it cannot resolve, the workflow opens a draft pull request.

A run that succeeds without finishing its work MUST NOT rely on another run to finish it, unless that run is certain to happen.

A check of a change, such as a test, a linter or a policy check, fails when it finds a problem in the change, since reporting that is its purpose. Any workflow MUST fail on what is not part of its normal work, such as a broken tool, a refused request or a result that fails verification.

## The Automation Environment

The `automation` environment holds the credentials that publish releases, push branches, open pull requests and set commit statuses. [`automation-environment.json`](../../build/ci/automation-environment.json) lists the jobs that may use it, by workflow file. A job uses it when it runs in it, or when it calls a workflow with a job that does.

The `PR / Policy` check runs [`check-automation-environment.py`](../../build/ci/check-automation-environment.py) on every pull request, and fails with the name of each job that uses the environment without being on the list. It also refuses a job whose use it cannot rule out:

- one that takes the name of its environment from an expression
- one that calls a workflow of another repository or another revision

The check and the list come from the `stable` branch, whatever the target of the pull request. The [workflow that runs them](../../.github/workflows/ci-pr-policy.yml) comes from the pull request itself, and the check does not look at what a listed job does. A maintainer MUST therefore review with care each change of that workflow and of a listed job.

A job belongs on the list only when all of these hold:

- It publishes something that the token of the workflow cannot publish, such as a commit status that a ruleset expects from the app, or a push that has to start other workflows.
- It runs no code from outside the repository except pinned actions, and does not build, install or test anything. A job without credentials does that work and hands over the result.
- It checks what another job hands over before publishing it.

A job that only calls a workflow with such a job belongs on the list too, when it passes nothing from outside the repository.

Add the entry in a pull request of its own to `master`, which [owns the list](master-automation.md#ownership), and explain there how the job meets these conditions. Open the one with the job only once the entry has reached `stable`, where the check reads the list. A maintainer MUST review each addition. Remove an entry only after the job is gone from `master` and every [release line](branches-and-versioning.md#branches), because the check would otherwise fail for every pull request to a branch that still has it.

## The pull_request_target Trigger

A workflow on `pull_request_target` runs with the credentials of the repository for a pull request of anyone, so it MUST NOT run code of the pull request. Only two workflows may use it, both for pull requests to `master`:

- [`ci-master-paths.yml`](../../.github/workflows/ci-master-paths.yml), which checks the changed files
- [`retarget-opened-pr.yml`](../../.github/workflows/retarget-opened-pr.yml), which moves pull requests to `develop`

Two Actions policies of the repository enforce this. One allows the trigger for these two workflows, and the other blocks it for all others. Keep both: GitHub blocks the trigger in public repositories by default, but with only the first policy in place, it also let a workflow start that the policy did not name.

The check described in [The Automation Environment](#the-automation-environment) also fails when:

- another workflow uses the trigger
- one of the two uses `actions/checkout` for anything but the commit of the default branch, uses an action of the work tree, or calls another workflow
- a script in one of the two contains an expression, because the text of a pull request, such as its title, could then add commands (pass the value through `env` instead)

The check cannot see what a script or another action fetches by itself. A maintainer MUST therefore review with care each change of these two workflows, of the scripts they run and of the actions they use: they may read a pull request only as data.

Do not use the trigger in another workflow. Use `pull_request` when the workflow needs no credentials.

## Tools in CI and Locally

These rules apply to the tools that check or format the files of the repository, such as the linters, to git-cliff, which renders the release notes, and to every other tool that both a just recipe and a CI workflow install, such as cargo-edit, rustfilt and cargo-audit. The Rust toolchain and its components, such as Clippy and rustfmt, come from `rust-toolchain.toml`, or from the latest nightly toolchain for rustfmt, both locally and in CI, and the Nix tools come from `flake.lock`.

When both a just recipe and a CI workflow run such a tool, they MUST run the same version of it on the same files with the same options, so that a local run gives the same result as CI. The files and the options SHOULD come from the configuration file of the tool rather than from the command lines.

- Where the project of the tool publishes an action that can set the tool up without running it, the workflow MUST set the tool up with that action, and then run it the same way as the recipe: with the same script, or with the same command. Such are tombi and ruff.
- Where the action of the project can only run the tool, the workflow MUST run the tool with it. Such are typos and markdownlint-cli2.
- Where the action of the project can neither set the tool up for the later steps nor run it as CI needs, the workflow MAY set the tool up and run it with the same script as the recipe. Such are mypy, whose action runs it in an environment without the dependencies of the scripts, while [`scripts/lint-python.py`](../../scripts/lint-python.py) runs it once for each set of them, and git-cliff, whose action runs it once in its own way, while [`scripts/test-release-notes.py`](../../scripts/test-release-notes.py) runs it once for each case. The release workflow sets git-cliff up the same way as that test, so that the test covers the git-cliff that renders the release notes.
- Where the project of the tool publishes no action, the workflow MAY set it up with a maintained action of another author that takes the version of the tool as an input, or it runs the same script as the recipe.
- Every action MUST be pinned to the SHA of a commit, with its version in a comment.
- The version of a tool that an action sets up or runs MUST be defined once, in [`.github/tool-versions.json`](../../.github/tool-versions.json), together with where Renovate finds newer ones. The workflow sets the tool up with [`.github/actions/setup-tool`](../../.github/actions/setup-tool/action.yml), which takes only the name of the tool and passes its version to the action that installs it, and the recipe gets the tool at that version with [`contrib/bin/setup.py`](../../contrib/bin/setup.py) or a script of the repository.
- An action that takes no version input bundles the version of the tool that its own version decides. Its entry names the action in `bundled-by`, and holds the version that the pinned action bundles, which [`scripts/check-tool-versions.py`](../../scripts/check-tool-versions.py) checks.
- A tool that the workflow runs with the same script as the recipe is pinned in that script, in its inline metadata, such as yamllint in [`scripts/lint-yaml.py`](../../scripts/lint-yaml.py), or in `.github/tool-versions.json`, such as git-cliff.

## Pinned Tools in the Recipes

The recipes run some pinned tools by name, such as taplo, git-cliff, rustfilt and termframe. [`contrib/bin/setup.py`](../../contrib/bin/setup.py) installs each of them with cargo-binstall into `.tools/<os>/<arch>/share/<tool>/<version>` of the main worktree, which all worktrees share, so that each version is downloaded once for each system, and hard-links it into `.tools/<os>/<arch>/bin` of the worktree, which git ignores. The system and the machine have the names that just gives them, such as `macos` and `aarch64`, which `just platform` prints, so that checkouts on several systems, such as Windows and WSL, can share a worktree. The justfile puts that `bin` first on PATH, so that a recipe runs the pinned version even when another one, such as one from Homebrew, comes first on the PATH of the developer, which the recipes leave as it is outside them. It gives setup the name in `HL_TOOLS_PLATFORM`, and setup run on its own asks `just platform`, installing just with cargo-binstall when it is not found. The Makefile only runs just recipes, so that the justfile alone names the system and the machine. Setup installs nothing when the tool first on PATH already has the pinned version, such as one that CI installs. The cargo subcommands cargo-edit and cargo-audit go into the store too, since cargo looks a subcommand up on PATH, and first in the bin directory of cargo only when that is not on PATH. bat, which only shows the output of `just changes` and has no pin, is installed into the bin directory of cargo. Setup runs no package manager: tools without a cargo package, such as gh and jq, are prerequisites, see [Prerequisites](development.md#prerequisites).

## Vendored Files

The linters MUST leave out the files that an installer brings into the repository as they are, such as those of `.specify/`, which spec-kit replaces on upgrades, so that an upgrade does not need them reformatted. A file in such a directory that the repository maintains itself is included by its path.

## Investigating LLVM coverage mismatches

When `just coverage` warns that functions have mismatched data, keep the executables and profiles from that run together.
Add `"--dump"` to the `llvm-cov report` arguments in [coverage.py](../../build/ci/coverage.py) for a diagnostic run.
Save stderr before demangling so the original names remain available for comparison. In Bash on macOS or Linux,
add the worktree tools and the active Rust toolchain's LLVM tools to the shell's search path for the analysis.

```bash
mkdir -p target
just coverage 2>target/coverage.stderr
host=$(rustc -vV | sed -n 's/^host: //p')
export PATH="$PWD/.tools/$(just platform)/bin:$(rustc --print sysroot)/lib/rustlib/$host/bin:$PATH"
grep 'hash-mismatch' target/coverage.stderr | rustfilt | sort | uniq -c
```

Count the records by function name and requested hash.
The same function can appear in several executables. Use the LLVM tools from the same Rust toolchain throughout.

For [#2445](https://github.com/pamburus/hl/issues/2445), both reports at `f87d804e` warned about 11 functions
on aarch64 macOS with Rust 1.95.0 and kache 2.5.1. All 11 records requested hash zero for three functions in
`memchr` 2.8.4.

| Function | Mismatched records |
| --- | ---: |
| `memchr::arch::aarch64::memchr::memrchr2_raw` | 4 |
| `<memchr::vector::aarch64neon::NeonMoveMask as memchr::vector::MoveMask>::count_ones` | 4 |
| `<memchr::memmem::FindIter>::new` | 3 |

The warning caused no observed loss of workspace coverage. To check a similar warning, compare reports from the same run.

1. Run `llvm-profdata merge --text target/coverage.profdata -o target/profile.txt`. Match the mangled names from the
   saved `target/coverage.stderr` against the profile. Here each had a nonzero hash and a positive entry count.
2. Repeat the LCOV export without the filename exclusions. Here all three `FNDA` counts matched the profile.
   The normal export excludes these dependency files under `.cargo`.
3. For a control, make a copy of the text profile without the complete records for those three names.
   Rebuild each profile with `llvm-profdata merge -o target/control.profdata target/control.txt`, changing the
   filenames for the unedited copy. Repeat both reports with the original objects and exclusions, changing only
   `--instr-profile`. Here the unedited copy reproduced the warning. Removing the three records cleared it and
   left the summary and LCOV output byte-for-byte identical.

Check new mismatches separately, especially those in workspace code.

## Pull request check inputs

A push to a pull request to `stable`, `develop` or `release/*` starts only the basic checks: `PR / Policy`, and those in [`ci-basic.yml`](../../.github/workflows/ci-basic.yml). The [merge queue](automation-policy.md#the-merge-queue) starts the extended checks, which [`ci-extended.yml`](../../.github/workflows/ci-extended.yml) calls. Until then, they are missing, which blocks the merge. Pull requests to `master` have no queue and run all checks at once.

- Put a check that takes long into a workflow that `ci-extended.yml` calls. A job of `ci-extended.yml` itself would count as passed when it is skipped.
- Give each call only the permissions that the jobs of its workflow need, and no secrets.
- Do not give `ci-extended.yml` a schedule. GitHub disables a workflow with one, with all its triggers, when the repository has had no activity for 60 days.
- The name of a called check has the name of the call in front, such as `Coverage / Summary`.

Give each job a `timeout-minutes`, because GitHub stops one that hangs only after six hours. Use 30 minutes for a job that builds or tests, and 10 for any other, unless it needs a limit of its own.

The [CI input detector](../../scripts/ci-inputs.py) compares the merge commit tested by GitHub Actions with its base parent. Update its input groups when a check gains an input, such as a fixture, config file or build tool. Changes to shared workflow files, actions and tool versions run all groups. The release rehearsal is the exception: its group names the workflows that it uses, so add a new one there. Pushes also run all groups, as do pull requests when the detector cannot verify the diff.

Gate the work inside required jobs so GitHub still reports the same check names. The release rehearsal reports its outcome as `Rehearse / Summary`, which also passes when its builds are left out because no change can affect the release. Require this check, and not the one of each target, which is missing then. Coverage uses Codecov's empty upload when a pull request leaves coverage inputs unchanged, so Codecov can report its own required statuses. Fork pull requests use the normal coverage report upload because the empty-upload command requires a token. The PR policy workflow runs on its existing events.

## Issue resolution workflow

[`sync-issue-statuses.py`](../../scripts/sync-issue-statuses.py) uses the current open pull requests and resolved labels to
reconcile issue statuses. For pull request activity, the Issue Resolution Signal workflow wakes Issue / Resolution.
The signal has no token permissions and passes no pull request data to the sync. The sync runs default-branch code and
reads pull request state and description history from GitHub.

The hourly schedule catches pull request activity that cannot start a signal, including activity on
merge-conflicted pull requests. Each reconciliation checks for closures and description edits since the last
successful reconciliation. The first run looks back one hour. The status sync keeps an issue in review or in progress
when a current pull request still closes it, and skips merged pull requests when recovering dropped references.
The new triggers take effect when their workflows reach `master`.

[`test-sync-issue-statuses.py`](../../scripts/test-sync-issue-statuses.py) tests reconciliation with recorded pull request
activity and a stubbed checkpoint lookup. Run it with `just tooling::test-sync-issue-statuses`.
