# Automated dependency updates

Renovate opens pull requests against `master`, `stable` and `develop`. A compatible update of an Action goes to the branch that [owns the workflow](master-automation.md#ownership), and updates of shared tools and scripts go to `stable`. The forward merges carry both on to `develop`. The [lockfile refresh](#cargo-lockfile-refresh) updates Cargo dependencies within the current requirements, early on Friday UTC on `stable` and early on Saturday UTC on `develop`. Renovate proposes the Cargo updates that change a requirement in `Cargo.toml`, batched on Friday UTC on `develop`. The daily RustSec workflow proposes Cargo security patches. On Saturday UTC, compatible Actions and standalone tool updates share a batch per target branch, and runner images have a separate batch per image family. The [hosted app’s run cadence](https://docs.renovatebot.com/mend-hosted/job-scheduling/) fits these full-day windows. Breaking upgrades, including 0.x minors, stay outside the routine batches. Renovate waits seven days for releases where it has release timestamps. Renovate runs Cargo 1.100.0 and passes the seven-day minimum publication age to Cargo for registry resolution. This toolchain setting applies only to Renovate artifact generation. Required CI and the target branch’s review rules apply to all updates.

| Update | Destination |
| --- | --- |
| Routine Cargo lockfile maintenance within existing requirements | `stable` and `develop`, in one batch per branch, through the lockfile refresh |
| Targeted Cargo security patch | `stable`, through the RustSec workflow |
| Cargo updates on develop that change a manifest requirement | `develop`, through Renovate |
| Compatible updates in workflows that `master` owns | `master` |
| Other compatible updates of Actions, tools and scripts, including eligible action SHA refreshes | `stable` |
| Compatible updates in workflows and scripts that only `develop` has | `develop` |
| Breaking Actions or tool changes, including 0.x minor migrations, and develop-only tools | `develop` |
| Runner labels | Saturday batches by image family, on the branch that owns the workflow |
| Rust toolchains | Review manually on the branch that can use the change |
| Shared Nix inputs | `stable`, through the weekly `flake.lock` refresh by Renovate, which auto-merges after the required checks |

For ordinary direct crates.io dependencies on `stable`, use a tilde requirement for crates at 1.0 or later (such as `foo = "~1.2"`) and the major and minor for 0.x crates (such as `bar = "0.15"`). Both forms allow patches within the current minor series. Keep intentional pins and preserve any higher minimum the code needs, such as `"~1.2.3"` or `"0.15.4"`. When reviewing a maintenance PR, keep direct crates on their existing minor series even if an older manifest requirement allows more. Cargo can update transitive minors within their own requirements.

On `stable`, the lockfile refresh asks Cargo to resolve the lockfile against existing manifest requirements. Cargo prefers releases compatible with the declared MSRV. The refresh changes no manifests or pins, and its required checks include the MSRV jobs and the [vulnerability check](#vulnerability-check). Cargo can still select an incompatible version when release metadata is incomplete or when the requirements force one. If the MSRV job fails, use a maintainer branch to keep the affected crate or its parent on a compatible version, then rerun CI on the revised lockfile. A deliberate stable update outside the current requirement needs a maintainer pull request explaining the patch release impact and demonstrating MSRV compatibility. Move changes beyond patch release scope to `develop`.

On both branches, Renovate leaves Cargo updates that the current requirements already allow to the lockfile refresh. On `develop`, it proposes updates that change a requirement in `Cargo.toml`, and compatible ones share the Friday batch. If a stable range change conflicts during the forward merge, preserve develop’s dependency features and use the minor series already resolved on develop. Check the merged manifest against the develop lockfile before merging. Cap'n Proto runtime and generator updates share a dedicated PR. When an update changes the compiler or the generator, the [Code Generation](../../.github/workflows/regenerate-capnp.yml) workflow regenerates the bindings, and [Code Generation / Write Back](../../.github/workflows/write-back-capnp.yml) commits them to the branch of the update. If it does not commit them, run `just regenerate-capnp` on the branch and commit the result. Cross-platform regeneration and forced CI verification are tracked in [#2088](https://github.com/pamburus/hl/issues/2088).

The rules for `master` and `stable` in `.github/renovate.json` list the workflows that `master` does not own. Change them together with the owner of a workflow in `build/ci/workflow-owners.json`; a test fails when they differ. When a new runner label is newer than the pinned actionlint, add it to `.github/actionlint.yaml` on `master` before the update.

When a PR advances an Action or tool on `develop` to a line whose patches `stable` cannot take, add a `develop` exception to `.github/renovate.json` in a PR to `master`, which [owns that file](master-automation.md#ownership). Match the manager, package, and current version range, and put the exception after the rule that suppresses shared updates. Dry-run the proposed configuration to check the new and shared lines. The hosted app reads the configuration on `master`. Use maintainer PRs for the new line until the exception is on `master`. Before releasing from `develop`, review these exceptions against the dependency set the release will promote to `stable` and repeat the routing dry run after promotion.

A daily RustSec audit checks the `stable` lockfile at 17:00 UTC for advisories affecting direct or transitive crates. It proposes a PR against `stable` for fixes that update only the affected crate within its patch line, preserve manifests and pins, declare a compatible Rust version when one is published, and pass an Ubuntu check with the stable Rust version. The regular PR checks then verify the stable MSRV on Linux, macOS, and Windows. Fixes that require broader changes are reported for manual review. Security PRs require human review. A security patch can be younger than the refresh's cooldown, and the next refresh then keeps it as a recently published locked version.

The Actions manager preserves SHA pins and their version comments. The PEP 723 manager reads Python script metadata under `build/`, `contrib/` and `scripts/`. The JSONata manager reads the development tools that recipes and CI share from `.github/tool-versions.json`, as the [tooling guidelines](tooling.md#tools-in-ci-and-locally) require. For an entry with `bundled-by`, update the entry by hand in the same PR as the action, using the version the action actually bundles; `just check-tool-versions` fails until they match. For a tool that only a workflow installs, put a `# renovate: datasource=… depName=…` annotation in `.github/workflows/*.yml` or `.github/workflows/*.yaml`, immediately above a quoted version assignment with an uppercase variable name.

## Cargo lockfile refresh

The **Updates / Cargo** workflow refreshes `Cargo.lock` within the existing manifest requirements. It runs from `master` early on Friday UTC for `stable` and early on Saturday UTC for `develop`, and can also be started by hand for either branch. Each branch has one long-lived PR, rebuilt from the branch tip on every run, which [merges automatically](#auto-merge). When the latest merged `stable` refresh has not yet reached `develop` through the forward merge, the `develop` PR says so. The refresh changes only `Cargo.lock` and leaves Git dependencies as they are. A run fails when it would change anything else, such as `Cargo.toml`.

The workflow runs [`scripts/cargo-lock-refresh.py`](../../scripts/cargo-lock-refresh.py) from the branch it refreshes, with the policy in [`.github/cargo-lock-refresh.toml`](../../.github/cargo-lock-refresh.toml) on that branch:

* Releases younger than the cooldown that the policy sets stay out of the lockfile. The script reads the publication time of each version from the crates.io index.
* A locked version younger than the cooldown stays locked. The script names every other locked crates.io package in `cargo update`, because a full update with a minimum publication age fails or downgrades such a version until Cargo includes [rust-lang/cargo#17850](https://github.com/rust-lang/cargo/pull/17850).
* Releases of trusted publishers skip the cooldown, and their crates are updated to their newest compatible release. A publisher is trusted when the crates.io user that published the release is listed in `crates-io-users`, or when the release came through trusted publishing from a GitHub repository whose owner is listed in `github-owners`. Packages that such an update brings in still go through the cooldown. If one of them has no older release that fits, the trusted crate keeps its locked version.
* Cargo prefers releases compatible with the branch's minimum supported Rust version.

The PR description lists the changes and the locked versions the refresh kept back, from the summary the script writes with `--summary`. Add a publisher to the policy only when its releases need no cooldown, such as crates maintained together with hl.

## Minimum supported Rust version

An update on `develop` can need a newer Rust than `rust-version` in `Cargo.toml` declares. When Renovate opens or updates a pull request into `develop` that changes a `Cargo.toml` or `Cargo.lock`, the [Rust Version](../../.github/workflows/rust-version.yml) workflow looks for the highest version that the locked dependencies declare. When it is higher than that of `develop`, [Rust Version / Write Back](../../.github/workflows/write-back-rust-version.yml) commits it to the branch of the update. The commit message names the packages that need it.

* The version is never lowered, and never raised above the toolchain in `rust-toolchain.toml` of `develop`. An update that needs a newer toolchain is left alone, and its MSRV checks fail. Update the toolchain first, or close the update.
* Some packages declare no Rust version, or a wrong one. The MSRV checks catch these, and a maintainer raises the version by hand.
* When Renovate rebuilds the branch without the commit, the workflows make it again.

A maintainer decides whether the update is worth a newer Rust. The [merge queue](automation-policy.md#the-merge-queue) describes how to accept it.

Each pull request into `develop` that changes `rust-version` has the label `msrv`, also when the change was made by hand. [Rust Version / Label](../../.github/workflows/label-rust-version.yml) adds and removes it.

On `stable` and `master`, nothing raises the version, and an update that needs a newer Rust fails its MSRV checks. The lockfile refresh prefers versions that fit the declared Rust version on each branch, so it does not raise it either.

## Vulnerability check

The required **Test / Other** check of a pull request that changes `Cargo.lock` runs `cargo audit` on the lockfile with and without the pull request, and fails when the pull request adds a vulnerability. Vulnerabilities that the base already has do not fail it, so that a new advisory does not block unrelated pull requests. The daily RustSec workflow handles those on `stable`. Informational warnings, such as those about unmaintained or unsound crates, do not count, as they do not fail `just audit`.

A lockfile refresh that fails this check needs no action. The next runs rebuild the PR, and it lands once a refresh passes, such as when a fixed release of the affected crate leaves the cooldown.

## Auto-merge

Renovate enables GitHub auto-merge with squash merging for eligible minor, patch, digest and pin updates to `stable` and `develop`. A maintainer reviews and merges the updates to `master`, because its workflows run with credentials, and because a merge into `master` stops a release that is being published. Every update in a batch must be eligible for the batch to auto-merge. Breaking updates, minor updates to 0.x dependencies, runner labels, Rust toolchains and clap fork revisions stay on the manual merge path. An update that changes `rust-version` also [waits for a maintainer](#minimum-supported-rust-version), even when auto-merge is enabled. Renovate proposes clap fork revisions separately from the routine Cargo batch. GitHub enforces the target branch's required checks and review rules before merging.

The **Updates / Cargo** workflow enables auto-merge with squash merging on every lockfile refresh PR. The [merge queue](automation-policy.md#the-merge-queue) updates one that falls behind its base. One that leaves the queue, for example because of a conflict, waits for the next weekly or manual run, which rebuilds it. To keep a refresh PR from landing, turn its auto-merge off. The next run turns it on again.

After the auto-merge rule reaches `master`, trigger a hosted Renovate scan. While an eligible pull request still has required checks pending, run `gh pr view <PR> --json autoMergeRequest,statusCheckRollup`. Confirm that `autoMergeRequest.mergeMethod` is `SQUASH` and GitHub waits for the required checks before merging. When Renovate opens a pull request in a manual-merge category, confirm that its `autoMergeRequest` is null.

## Activation

1. Merge the migration into `stable` and check that the normal forward merge carries it into `develop`. Resolve any config or workflow conflicts as part of that merge.
2. Wait for a release containing the migration to fast-forward `master`. The hosted app discovers the configuration on the default branch, and GitHub reads Dependabot's version-update configuration and scheduled workflows there. Keep `master` on the release workflow path. Dependabot version updates stop after its config is removed from `master`. Keep GitHub dependency alerts enabled. Verify the daily security workflow once it reaches `master`, and check for overlap with Dependabot automatic security PRs before switching those off.
3. Check or install the Mend Renovate app for this repository after both release lines have the migration and `master` has the configuration. The hosted app supports the JSONata custom manager, as shown by [a JSON version update from the hosted app](https://github.com/immich-app/immich-charts/pull/418). Check extraction in this repository when the shared tool-version file lands. Review outstanding Dependabot and scheduled update PRs for overlap, then verify the Renovate dashboard and first proposals. The only bot PR bases should be `master`, `stable` and `develop`. Check the first stable Cargo lockfile batch, a lockfile-only batch and a Cargo manifest update on `develop`, the Actions SHA updates, and any tool updates against the table before merging them.

Before activation, validate the proposed configuration with `renovate-config-validator --strict .github/renovate.json`. With the Renovate CLI installed, run `just renovate-dry-run` to test the proposed config against the current GitHub base branches. The recipe uses `RENOVATE_TOKEN` if set and otherwise uses the token from `gh auth login`. Set `LOG_LEVEL=debug` when you need extraction or routing details. The recipe uses the local config even after `master` has its own copy. For a pin that has yet to land on a base branch, also test the proposed version against the relevant package rules.

Inspect the proposed branch and PR bases in the output. Run `renovate --platform=local --dry-run=extract` from a checkout of each branch with the candidate config in place to check new or modified pins before that branch is published.
