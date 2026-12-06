# Branches and Versioning

## Branches

| Branch | Contents | Updated by |
| --- | --- | --- |
| `develop` | The next minor or major release, as `X.Y.Z-alpha.N` | Pull requests, and forward merges from `stable` |
| `stable` | The next patch release of the latest release | Pull requests with patch-level changes only |
| `release/X.Y` | Patch releases of an older line, made from its last release when one is needed | Pull requests with patch-level changes only |
| feature branches | Larger work that lands in several pull requests | Pull requests |
| `master` | Exactly the latest stable release | The release workflow only |

A release line is `develop`, `stable` or a `release/*` branch.

Choose the target branch by the kind of change.

* **Product changes.** Make fixes for released behavior on the oldest supported line that needs them, usually `stable`, so that they reach users in the next patch release. Target `develop` with other product changes.
* **Tooling and development guidelines.** Target `develop` when the change brings no value to `stable` or depends on product changes in `develop`. Examples include the performance gate, stress tests, benchmark comparison, and per-platform coverage, which relies on integration tests in `develop`. Target `stable` with all other tooling and development guideline changes. The forward merge carries them to `develop`.
* **Dependency updates.** Use these rules for product and tooling dependencies. An update confined to tooling that belongs on `develop` goes to `develop`.
  * Target `stable` with routine lockfile updates within existing version requirements, GitHub Actions updates, and Nix flake updates. Security updates that fit a patch release and preserve its minimum supported Rust version also go to `stable`, even when they require raising a dependency version requirement in `Cargo.toml`.
  * Target `develop` with other upgrades to dependency version requirements in `Cargo.toml`, increases to the minimum supported Rust version, and similar requirements bumps. This includes a non-security requirement bump that fixes tooling used on `stable`.

The `master` branch stays the default branch on GitHub, so that tools reading the default branch, such as `cargo binstall --git`, see the latest release. It does not accept pull requests. The release workflow fast-forwards it to each stable release that is newer than the current one. Pull requests opened against it are moved to `develop` automatically.

GitHub reads some files only from the default branch: `.github/dependabot.yml`, scheduled workflows, workflows triggered by `workflow_run`, and workflows triggered by `pull_request_target` for pull requests based on `master`. Changes to them take effect when the next release reaches `master`.

## Releases

Run the release workflow on `stable` for a patch release, on `develop` for a minor or major release, or on a `release/*` branch for a patch release of an older line. The release type applies to the current version: `patch` releases the version a pre-release leads to (`0.37.0-alpha.4` → `0.37.0`), while `minor` and `major` go past it (`0.38.0`, `1.0.0`). So release the minor that `develop` holds with `patch`, and use `minor` or `major` only to skip to a higher one. The workflow refuses `minor` and `major` on any branch other than `develop`. It sets the release version, builds and uploads the binaries, and merges the release commit into the branch it ran on. For a stable release that is newer than the current latest one, it also moves the `latest` tag and fast-forwards `master` to the release commit.

A release from `develop` replaces the latest release, so it MUST include every change on `stable`: the workflow refuses to run until `stable` is merged into `develop`, and checks it again before it publishes anything. It then fast-forwards `stable` to the release, which becomes the base of the next patch releases, and sets the version of `develop` to the next minor, as `X.(Y+1).0-alpha.0`, so that `stable` stays an older line that forward merges accept.

## Fixes for released lines

Choose the source line using [Branches](#branches), then merge the change forward into each newer line, in the order `release/*` branches, `stable`, `develop`. Cherry-picks are only for backports, where a change made on a newer line is needed on an older one. Make them as described in [Issue references](commits.md#issue-references).

A forward merge:

* MUST land as a merge commit, never squashed or rebased. Otherwise the target loses the ancestry, the same conflicts come back on the next forward merge, and `master` can no longer be fast-forwarded.
* MUST be resolved on a separate branch made from the target, for example `git switch -c merge/release-0.36-into-develop origin/develop && git merge origin/release/0.36`. Do not use the "Resolve conflicts" button on a pull request whose head is the source branch, because it merges the target into the source.
* MUST bump the target's version as described in [Forward merges](#forward-merges) below, unless the version of the source is the same as at the merge base. Every change that can affect the built program bumps the version of its line, so such a merge brings none, and keeps the target's version, as a pull request with such changes would.
* For `nix/binary-hashes.nix`, keeps the target's side on conflict. The file changes only in releases, so a conflict means an older line was released after the target's release.

The [forward-merge workflow](../../.github/workflows/forward-merge.yml) merges `stable` into `develop` whenever either of them moves: it makes the merge on the branch `merge/stable-into-develop` and keeps a pull request from it open, with auto-merge as a merge commit. When Git reports a conflict that needs a person, the workflow finishes successfully with a notice and lists the conflicts in the run summary. It skips the push and pull request steps. Other errors still fail the job. To resolve a conflict, make the merge as below, on the branch made anew from `develop`, and replace the branch with it, since the merge it has may come from an older `stable`:

```bash
git fetch origin
git switch -C merge/stable-into-develop origin/develop
./scripts/forward-merge.py origin/stable --into develop
# After resolving the files it listed
git add <files>
./scripts/forward-merge.py origin/stable --into develop --continue
git push --force-with-lease=merge/stable-into-develop origin HEAD:merge/stable-into-develop
```

If the script reports a conflict without starting a merge, start it with `git merge --no-commit --no-ff origin/stable` on the same branch. Resolve the conflicts Git reports, stage the resolved files, and run the script with `--continue` as above so it sets the versions, rebuilds the lock file and writes the merge commit before you push.

The workflow keeps the work of a person, a merge or a fix on top of one, while the merge branch contains the current `develop`, and opens the pull request for it, or updates the open one, with auto-merge, as for its own merges. Until that pull request lands, the workflow doesn't merge newer changes of `stable`, so if its checks fail, fix the merge on the branch: amend it, push a fix on top of it, or make it again the same way, and push it. Once `develop` moves, the workflow stops with an error if rebuilding would discard a person’s commit unique to the merge branch. Keep the old head locally, rebuild the merge on the new `develop`, reapply any manual resolutions and fixes, and push with `--force-with-lease`.

[`scripts/forward-merge.py`](../../scripts/forward-merge.py) makes such a merge on that branch: it resolves the versions of the crates and `Cargo.lock`, and leaves every other conflict, including one in `nix/binary-hashes.nix`, for a person. See the [scripts](../../scripts/README.md#forward-mergepy-and-test-forward-mergepy).

## Versioning of pull requests

The version identifies a state of a release line, not a working branch.

* Every pull request targeting a release line MUST bump the version according to the SemVer impact of its change, unless it cannot affect the built program (see below). The impact is measured against the last release tag on that line.
* Pull requests targeting a feature branch MUST NOT change the version. Feature branches keep the version of the line they were branched from, and pick up its bumps by rebasing or merging as usual. The pull request that merges a feature branch into a release line follows the steps below like any other.
* `stable` and `release/*` branches MUST accept only patch-level changes: fixes and changes with no SemVer impact.
* Pull requests that cannot affect the built program, such as changes to CI workflows, repository configuration under `.github/` and development guidelines, MUST NOT change the version.

Every other pull request targeting a release line MUST set the version as follows, after rebasing onto the latest target branch:

1. Run `git fetch -t && just previous-tag` to get the last release tag on the line (e.g., `v0.36.4`). Run `just version` to get the current version (e.g., `0.36.5-alpha.3`).
2. Determine the next release the line now requires, from the highest-impact change since that tag, including this pull request:
   * breaking change → next major (`(major+1).0.0`). While on 0.x, a breaking change bumps the minor version instead (`0.(minor+1).0`).
   * new feature → next minor (`major.(minor+1).0`)
   * fixes only → next patch (`major.minor.(patch+1)`)
3. If the current version is already a pre-release of that release, or of a higher one, run `just bump` to increment its alpha (e.g., `0.37.0-alpha.1` → `0.37.0-alpha.2`). Otherwise run `cargo set-version -p hl <next release>-alpha.1` (e.g., `cargo set-version -p hl 0.37.0-alpha.1`).
4. Changes with no SemVer impact that still affect the built program (refactoring, dependency updates without behavior changes, built-in help and other embedded text) MUST still run `just bump`, so every state of the line that can produce a different program has a unique version.

Example: after `v0.36.4`, the first fix sets `0.36.5-alpha.1`, a later feature sets `0.37.0-alpha.1`, and a fix after that sets `0.37.0-alpha.2`.

### Forward merges

A forward merge brings only patch-level changes, so the target's version follows from its current state:

| Target version | New target version | Example |
| --- | --- | --- |
| A pre-release (`X.Y.Z-alpha.N`) | `X.Y.Z-alpha.(N+1)` (`just bump`) | `develop` at `0.37.0-alpha.3` → `0.37.0-alpha.4` |
| A release (`X.Y.Z`) | `X.Y.(Z+1)-alpha.1` | `release/0.36` at `0.36.4` → `0.36.5-alpha.1` |

The conflict on the version line is resolved this way, not by taking either side. In addition:

* The source MUST be an older line than the target: the major or minor version of the target is higher. A merge between two lines of the same minor, such as into `develop` at a release of the minor that `release/X.Y` has moved on from, gives the target a version that the source may already have used for other contents. Bump the target to the next minor first. The release workflow does so for `develop` after each release from it.
* Each other crate of the workspace whose version the source changed since the merge base MUST get the next pre-release of the higher of the target's and the source's versions of that crate, as in the table, so that it is not lower than a version it contains, and every other crate keeps the target's version. A crate that inherits the version of the workspace changes with it, and is not bumped on its own.

### Rationale

Versions identify releases of a single line. Deriving the bump from the change's SemVer impact keeps the pre-release version an accurate preview of the next release. Assigning it only on the release line keeps every version unique and in order. If parallel feature branches each claimed the next minor alpha, they would produce identical pre-release versions with different contents, which violates SemVer's rule that a released version's contents never change, and early bumps would conflict with every bump on the line.
