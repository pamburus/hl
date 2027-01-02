# Branches and Versioning

## Branches

| Branch | Contents | Updated by |
| --- | --- | --- |
| `develop` | The next minor or major release, as `X.Y.Z-alpha.N` | Pull requests, and forward merges from `stable` |
| `stable` | The next patch release of the latest release | Pull requests with patch-level changes only |
| `release/X.Y` | Patch releases of an older line, made from its last release when one is needed | Pull requests with patch-level changes only |
| feature branches | Larger work that lands in several pull requests | Pull requests |
| `master` | Latest stable release plus approved default-branch automation | Release workflow and [reviewed automation PRs](master-automation.md) after activation |

A release line is `develop`, `stable` or a `release/*` branch.

Choose the target branch by patch-release scope and the functionality the change needs.

* **Files with an owner branch.** Change a file that [`workflow-owners.json`](../../build/ci/workflow-owners.json) gives to a branch on that branch, whatever the rules below say. See [Ownership](master-automation.md#ownership).
* **Stable.** Target `stable` with patch-level fixes for bugs present there, tooling and test improvements that leave production code untouched, performance improvements to existing behavior, and development guideline changes. The change must fit a patch release and land without adding a new feature. The forward merge carries these changes to `develop`. For a fix also needed on an older supported release line, start on the oldest supported line that needs it.
* **Develop.** Target `develop` with new features and changes that substantially depend on functionality available only on `develop`. Assess that dependency for each performance improvement, benchmark, stress test, and integration test.
* **Small prerequisites.** If a change otherwise fits `stable` and needs only a small prerequisite from `develop`, pause before choosing a target. Identify the prerequisite, assess whether a focused backport would make the change viable on `stable`, and recommend an option. Ask the requester or maintainer to choose between backporting the prerequisite and targeting `develop`.
* **Performance gate.** The `Performance / Gate` check compares the tested merge commit with its base on pull requests to `stable` and `develop`, once they have their turn in the merge queue. The Stable ruleset requires this check.
* **Dependency updates.** Use these rules for product and tooling dependencies. An update confined to tooling that belongs on `develop` goes to `develop`.
  * Target `stable` with Cargo updates that keep hl changes within patch release scope and preserve its minimum supported Rust version. Automated updates fit the existing manifest requirements and pins. Routine lockfile maintenance accepts patch updates to direct crates and can include compatible transitive minors. Targeted automatic security fixes stay within the affected crate’s patch line. A maintainer can open a pull request to move a dependency outside its current requirement or pin. Explain why the change belongs in the patch release and verify it with the normal CI checks.
  * Target `stable` with GitHub Actions and Nix flake updates that apply to that branch.
  * Target `develop` with routine Cargo manifest bumps and updates that require a higher minimum supported Rust version or go beyond hl’s patch release scope.

The `master` branch stays the default branch on GitHub so tools such as
`cargo binstall --git` see the latest released product. Ordinary pull requests
opened against it move to `develop`. See [Default-branch automation](master-automation.md)
for eligible paths, rollout and release-line synchronization.

## Releases

Run the release workflow on `stable` for a patch release, on `develop` for a minor or major release, or on a `release/*` branch for a patch release of an older line. The release type applies to the current version: `patch` releases the version a pre-release leads to (`0.37.0-alpha.4` → `0.37.0`), while `minor` and `major` go past it (`0.38.0`, `1.0.0`). So release the minor that `develop` holds with `patch`, and use `minor` or `major` only to skip to a higher one. The workflow refuses `minor` and `major` on any branch other than `develop`. It sets the release version, builds and uploads the binaries, and merges the release commit into the branch it ran on. For a stable release that is newer than the current latest one, it also moves the `latest` tag and fast-forwards `master` to the release commit.

A release from `develop` replaces the latest release, so it MUST include every change on `stable`: the workflow refuses to run until `stable` is merged into `develop`, and checks it again before it publishes anything. It then fast-forwards `stable` to the release, which becomes the base of the next patch releases, and sets the version of `develop` to the next minor, as `X.(Y+1).0-alpha.0`, so that `stable` stays an older line that forward merges accept. Before starting the release, review the [Renovate branch exceptions](dependency-updates.md) against the versions and tools it will promote.

The CI and coverage badges of the README show the branch it is on. The release commit becomes the tip of `master`, so it points them at `master`. The workflow adds a commit on `stable` that points them back at `stable`, and after a release from `develop`, the commit that starts the next version points them back at `develop`. Releases from `release/*` branches leave them as they are.

The job that publishes the release runs in the `automation` environment, which allows only the branches it lists. Before the first release from a new `release/*` branch, add that branch to the deployment branches of the environment, and remove it when the line is no longer maintained. Otherwise the job fails before it changes anything, and can be rerun once the branch is allowed. That job sets up no tools: it runs scripts of the repository with the Python of the runner, so these scripts MUST NOT have dependencies. It first checks that the prepared commit follows the released one and changes only versions, schema references, the record of the released schemas and badges, so a step that makes the preparation change anything else needs a change of that check too.

### Retrying a release run

Rerun the original workflow run. A full rerun reuses the preparation branch and staged notes. Before a
tag exists, it can regenerate missing notes from the original revision after verifying that preparation
produces the same tracked files. Once the run stages the final release commit on
`release-stage-<run-id>`, it reuses the staged archives and verifies their digests before continuing.
Later attempts skip package distribution if an earlier attempt recorded a successful dispatch. After
finalization succeeds, a retry only needs to finish preparation branch cleanup.

If the dispatch might have reached `action-hub` without the source step recording success, check the
`Publish Package Updates` runs there before retrying. This includes failures without a clear response,
cancellations, and interrupted runs. Match the downstream run to the dispatch attempt and verify its
package input in the run details. If you confirm that `action-hub` accepted it, follow that run to
completion and rerun any failed jobs there. Then verify that the release is public and the expected refs advanced. Once the original
release run has stopped, remove its preparation branch with a lease against the prepared SHA. Rerun
the original release workflow only after confirming that `action-hub` did not accept its dispatch.

A fresh release run can remove stale preparation branches for completed runs outside GitHub's rerun
window when their artifacts have expired and the version tag is absent. It can also remove empty,
untagged drafts with a marker that ties them to that exact run and preparation commit, along with
their corresponding staging branches.

Older runs used timestamp-based branch names and created drafts without recording the run. If a legacy
draft blocks a new release for the same version, find the original run and confirm that it has stopped
and needs no further recovery. Verify that the draft belongs to the failed run and has no uploaded assets.
If the version tag is absent, delete the verified legacy draft by release ID. Delete the preparation
branch only if its tip is still the failed run's preparation commit, then rerun the new run. If the
tag already exists, preserve it and follow the original run's recovery procedure. When that procedure
cannot continue, escalate as described under [Recovering after the release refs change](#recovering-after-the-release-refs-change).
Preserve any state whose ownership you cannot confirm.

### Recovering after the release refs change

The workflow uploads and verifies the archives on a draft, then pushes the version tag and applicable
release-line branches in one atomic update. It verifies the remote refs before publishing the draft by
release ID. For releases that qualify as Latest, it moves `master` and the `latest` tag together after
publication, then marks the release as Latest. It removes the staging branch with a lease before starting
package distribution for a stable release.

If the atomic push is rejected, rerun finalization once the candidate can advance the target refs.
If the push succeeded and publication failed, rerun finalization to verify the tag, branch ancestry,
draft and archive digests before publishing. Versioned download URLs on the updated release lines remain
unavailable until publication succeeds. Retry any binary installs or checks that tried to use those URLs
during the gap. Later fast-forwards of the release lines are allowed.
If a tag points elsewhere or a required release branch no longer contains the tagged commit, investigate
the ref change before continuing.

A staged release needs the original archives because a rebuild can produce different bytes. If an
original archive is unavailable, recover it before rerunning finalization. For an untagged release whose
archives cannot be recovered, reset the preparation and start a fresh release for the same version.

If the version tag already exists and Actions has lost an archive, rerunning Finalize alone cannot
recover it. Keep the tag, release-line refs, staging and draft in place and escalate to a release
maintainer. Use trusted copies or verified SHA-256 records from the original run to check every
archive. Download intact draft assets by release ID when those records allow their bytes to be
verified. If the original set can be recovered, the maintainer can complete finalization by checking
the release ID, run and commit markers, uploaded asset digests, and remote refs before publishing
the draft. Then complete any pending Latest promotion and package distribution. If the original
bytes cannot be verified, leave the tagged release intact while maintainers arrange a replacement
release from the affected line at a new version.

Reset the untagged preparation if a release from `develop` is missing changes that reached `stable` before the
atomic push. Merge those changes into `develop` before starting the new run.

To reset, confirm that the run has stopped and its version tag is absent on the remote. Verify that
`release-prep-<run-id>-1` points to the expected preparation commit and that any
`release-stage-<run-id>` points to its release commit. If a draft exists, check its tag, draft status,
run marker and target commit against those refs, then delete the matching draft by release ID.
Delete the verified temporary branches with leases against their observed tips before starting the
new run.

## Fixes for released lines

Choose the source line using [Branches](#branches), then follow the release route in [Rehearsing forward merges](#rehearsing-forward-merges).
Use `uv run --script scripts/check-forward-merge.py <source-branch> --route` to list the hops
from fresh refs. Use the remote for the upstream repository throughout. In a fork checkout
with an `upstream` remote, add `--remote upstream` when listing the route.
Before preparing an actual merge, run `git fetch --prune origin`, or `git fetch --prune upstream`
in that fork checkout. Start from the destination ref on that remote and pass the source ref
from the same remote, such as `origin/release/X.Y` or `upstream/release/X.Y`, to
`scripts/forward-merge.py`. The helper uses that remote's tracking refs to check the next hop.
If an older checkout predates this routing support, use the current scripts from a separate
checkout. Run the route command with the absolute path to its driver. Run the merge helper
by absolute path from the worktree based on the destination.
Cherry-picks are only for backports, where a change made on a newer line is needed on an older one.
Make them as described in [Issue references](commits.md#issue-references).

A forward merge:

* MUST land as a merge commit, never squashed or rebased. Otherwise the target loses the ancestry, the same conflicts come back on the next forward merge, and `master` can no longer be fast-forwarded.
* MUST be resolved on a separate branch made from the target. When `stable` is the next hop, run `git switch -c merge/release-0.36-into-stable origin/stable` and then `uv run --script /path/to/current-checkout/scripts/forward-merge.py origin/release/0.36 --into stable`. Do not use the "Resolve conflicts" button on a pull request whose head is the source branch, because it merges the target into the source.
* MUST bump the target's version as described in [Forward merges](#forward-merges) below, unless the version of the source is the same as at the merge base. Every change that can affect the built program bumps the version of its line, so such a merge brings none, and keeps the target's version, as a pull request with such changes would.
* For `nix/binary-hashes.nix`, keeps the target's side on conflict. The file changes only in releases, so a conflict means an older line was released after the target's release.
* For `schema/released.toml`, which records the schemas of the latest release, keeps the target's side on conflict, as a whole file. Then a build updates the `#:schema` lines that differ from it.
* For the golden file of the sort index, `src/testing/assets/index/golden.txt`, MUST take neither side of a conflict. Resolve the other conflicts, then run `just generate` and review the result. Do so without a conflict too when the merge changes the file or how records are parsed or indexed, because the two sides can merge cleanly into a file that does not match the merged code. See [The Sort Index](index-and-performance.md#the-sort-index).

The [forward-merge workflow](../../.github/workflows/forward-merge.yml) merges each pair of [`forward-merge-pairs.json`](../../build/ci/forward-merge-pairs.json) whenever either line moves: `stable` into `develop`, and `master` into `stable` as the [release-line sync](master-automation.md#release-line-sync) describes. That file names the branches of each pair, which the workflow and the policy checks read from it. Both pairs behave the same, except that a merge of `master` into `stable`, including a resolution of its conflicts, may change only the paths that [`check-master-paths.sh`](../../build/ci/check-master-paths.sh) allows. The workflow uses the reserved branch `merge/<source>-into-<target>` of the pair, such as `merge/stable-into-develop`, and opens an app-authored pull request with auto-merge as a merge commit. CI runs on this pull request. The `PR / Policy` check verifies the attestation of the head of a reserved branch, requires a merge commit with one parent from each line at the head of a conflict draft or a `merge/manual-<source>-into-<target>/<name>` branch, and checks for `master` into `stable` that a merge, including one in a conflict draft or a maintainer PR, changes only the paths that `master` may change. For each pair, the [first job](../../.github/workflows/forward-merge-pair.yml) makes the merge without credentials, and the second one publishes it from the `automation` environment. Before it attests the merge, the second job has git merge the two lines again and runs [`check-merge-result.py`](../../scripts/check-merge-result.py), which accepts a difference only in dependency versions that one of the lines has and in the versions of the workspace crates. If the check refuses the merge, the run fails and opens a conflict draft with the reason, to land as [below](#landing-an-app-created-conflict-pr). If a line has moved since the merge, the second job publishes nothing and starts a new run, which merges the current lines. The second job pushes its branches with a deploy key that has write access, `FORWARD_MERGE_DEPLOY_KEY`, because GitHub refuses a push of the app when the merge makes a new version of a workflow file. The publishing app needs **Commit statuses: Read and write** to attest the exact head and base before publication. The four required CodeQL jobs report success without scanning an attested automatic PR. Scans of pushes still run. CodeRabbit skips reviews of PRs opened by the publishing app.

### Landing an app-created conflict PR

Use the original conflict PR to review and land the resolution. A maintainer pushes the resolution to that PR, reviews it, and merges it. The publishing app issues automatic attestations only for fully automated forward merges.

When Git reports a conflict that needs a person, the workflow opens or updates a tracking draft from `merge/conflict-<source>-into-<target>-<run>-<attempt>`, such as `merge/conflict-master-into-stable-<run>-<attempt>`. Each draft has its own branch. When opening a replacement draft, the workflow links it to the most recently closed unmerged draft that was opened after the latest merge of a draft, or of a maintainer pull request from `merge/manual-<source>-into-<target>/<name>`, for the branch pair. It compares times rather than pull request numbers, because a maintainer can reopen and merge an older draft, and a draft opened before that merge belongs to the resolved incident even when it is closed later. A draft that stays open across such a merge and is then updated for a later conflict therefore gets no successor link. It skips drafts withdrawn because their branch changed during publication. When no such draft remains, the new draft has no predecessor. A closed draft branch can be deleted after checking that its tip is reachable from the source or target, using a lease for the checked tip. The draft branch points to the attempted source commit so GitHub can show the incoming changes and any conflicts it detects. The workflow updates the branch as the source advances. If a maintainer pushes commits that are absent from the source, the workflow leaves the draft branch at that tip to preserve their work. The workflow never turns on auto-merge for a draft. The draft description records the initial attempt, and workflow run summaries report later attempts.

An older draft on `merge/conflict-stable-into-develop` can still point to an empty report commit based on `develop`. If it does, run the Forward Merge workflow from `stable` while the PR is still a draft. The publisher can move an empty app report to the source commit in place and preserves commits that contain maintainer work. Fetch again and check that the draft head is reachable from `origin/stable` before using the push below.

Fetch and inspect the open draft's tip. If it already holds a resolution merge, continue with review of that commit. Otherwise, make the merge on a local branch from the current target. For `stable` into `develop`:

```bash
git fetch origin
git switch -c resolve-forward-merge origin/develop
./scripts/forward-merge.py origin/stable --into develop
# After resolving the files it listed
git add <files>
./scripts/forward-merge.py origin/stable --into develop --continue
```

If the script reports a conflict without starting a merge, start it with `git merge --no-commit --no-ff origin/stable`, then resolve, stage and continue as above.

For `master` into `stable`, merge with Git, and check that the resolution changes only the paths that `master` may change:

```bash
git fetch origin
git switch -c resolve-forward-merge origin/stable
git merge --no-ff origin/master
# After resolving the conflicts
git add <files>
git commit
policy=$(mktemp -d)
git archive origin/stable build/ci | tar -x -C "$policy"
bash "$policy/build/ci/check-master-paths.sh" origin/stable HEAD --sync
```

The check runs from `stable`, as in CI, because the merge can bring another list of these paths. It can also refuse a merge without conflicts, and stops at the first path that `master` may not change. Restore each such file with `git checkout origin/stable -- <file>`, or remove it with `git rm <file>` if `stable` does not have it. Then run `git commit --amend --no-edit` and the check again.

Do not restore a file that the list on `master` gives to `master` and only the list on `stable` does not yet. The merge would count the change as merged, and no later sync would bring it again. Undo the change on `master` first, and make it again once the entry has reached `stable`, as [Ownership](master-automation.md#ownership) describes for a new file.

Replace `<conflict-draft-branch>` with the exact head branch of the open draft. If its fetched tip is an ancestor of the new merge, run `git push origin HEAD:refs/heads/<conflict-draft-branch>`.

If the draft tip contains commits outside the new merge's history, the ordinary push will fail. Coordinate with the maintainers who pushed to the draft and first publish the exact fetched tip to a separate backup branch. Reapply their changes while the new merge is in progress. Its two parents come directly from the two lines, so that the merge brings only their history, rather than the draft branch merged into the resolution. After verifying the backup and the reapplied changes, update the same draft using an explicit lease:

```bash
git push --force-with-lease=refs/heads/<conflict-draft-branch>:<saved-draft-tip-sha> origin HEAD:refs/heads/<conflict-draft-branch>
```

If the lease fails, fetch and inspect the new tip before trying again. Preserve any new maintainer work before updating the draft.

1. Mark the original draft ready for review. In the description, list the resolved files and explain which behavior the resolutions preserve or change. Include the applicable [issue declaration](commits.md#issue-references) for the resolution itself. Use `Issue: none` for a pure forward merge.
2. Review the resolution. CodeRabbit skips app-authored PRs.
3. Merge the original PR with **Create a merge commit**, or enable auto-merge with that method so that it lands once CodeQL and CI pass.

### Rehearsing forward merges

Before landing a patch on `stable` or a maintained `release/*` branch, run
`just check-forward-merge <pr-base>` from its worktree. Pass the upstream PR base and commit
the patch first. The recipe fetches fresh upstream refs from `origin`, simulates landing the committed patch,
then runs the destination's `just ci` after each clean merge. The **Forward merge / Compatibility**
PR check runs the compilation, lint, Rust formatting and schema recipes from each simulated destination.
The current tooling checkout's `check-forward-merge-step` recipe selects those checks.
In a fork checkout with an `upstream` remote, run `just check-forward-merge <pr-base> upstream`
to fetch the PR base and destinations from that remote.

For a release branch that predates the recipe, run
`uv run --script /path/to/current-stable/scripts/check-forward-merge.py <pr-base>`
from the older patch's worktree, with `just` and `cargo-edit` on PATH. Pass `--remote upstream`
if needed. To clean up from the older checkout, run
`uv run --script /path/to/current-stable/scripts/check-forward-merge.py --cleanup`
from the same worktree. The hosted job becomes available on a release line when that line receives the workflow.

Older releases below `stable` visit each successively newer maintained release below `stable`,
then `stable` and `develop`. Compare the major and minor versions numerically. A release newer
than `stable` and older than `develop` goes directly to `develop`. The publisher currently
automates the `stable` to `develop` hop and the `master` to `stable` sync. Each pair is an entry in
[`forward-merge-pairs.json`](../../build/ci/forward-merge-pairs.json), and a target can have several.
Use the same routing policy when extending it to releases in [#2100](https://github.com/pamburus/hl/issues/2100).

A failed check names the command and tested revision. If the failure's cause is unclear, compare
the same check on the pinned destination revision printed by the recipe. Rework the patch to pass
on both lines.

A conflict with the fresh PR base stops the rehearsal before any destination checks run. Update
the patch against its PR base and rerun the rehearsal. A conflict with a forward-merge destination
prints a warning and skips checks on that destination and the remaining ones. Adjust the patch
to avoid the destination conflict when practical, or plan to resolve it in the corresponding
forward-merge PR.

The rehearsal keeps a detached worktree under the main checkout's `.worktrees` directory and
reuses its build artifacts. Rerunning discards changes in that worktree and starts from fresh refs.
Run `just cleanup-forward-merge-check` from the original checkout to remove it.

### Other manual forward merges

A maintainer can also land a forward merge from a branch of their own, such as `merge/manual-<source>-into-<target>/<name>`. Push a merge commit with one parent from each line, which `PR / Policy` requires on such a branch, and land the PR with **Create a merge commit**. Into `stable`, `PR / Policy` checks that such a PR changes only the paths that `master` may change, whatever its branch name.

If a person pushes to the reserved branch, the required `PR / Policy` check blocks the updated bot PR without an attestation for that head. The push starts the forward-merge workflow on `stable` through [`forward-merge-restart.yml`](../../.github/workflows/forward-merge-restart.yml), because the environment does not allow the reserved branches. The workflow disarms and closes the bot PR when it detects an unattested head with work missing from the two lines, preserving the branch. The restart recognizes the pushes of the forward merge by the committer of the pushed head, because GitHub names the person who added the deploy key as the actor. A pushed commit that has the app as its committer therefore starts no run of its own, and the next run for the pair checks it. Recover the work on a manual branch. If there is no conflict draft, open a maintainer-authored PR from `merge/manual-<source>-into-<target>/<name>`, such as `merge/manual-stable-into-develop/<name>`. If the target has moved, rebuild from its current head and reapply the resolutions. Once the work is safely on the manual branch, remove the reserved branch with a lease so automation can resume.

When deploying the attestation policy for the first time, check that the publishing app can write commit statuses before merging the tooling to `stable`. Pause updates to `develop` until the first attested forward merge installs the new workflow there. Wait for any old forward-merge runs to finish, and resolve or close any remaining app PR before the cutover. Save the reserved head before removing it and move any manual work to a maintainer branch. The push to `stable` starts the new workflow. Retry a failed run from its Actions page. If an update to `develop` starts the old workflow during cutover, let it finish. If it left an unattested reserved head, save that head, move any manual work to a maintainer branch, and remove the reserved branch with a lease. Then rerun the new workflow from `stable`. Watch the first automatic PR for its attestation, required CodeQL checks and regular CI. The PR checks load policy from protected `stable`, so this first merge can install the workflow on `develop`.

[`scripts/forward-merge.py`](../../scripts/forward-merge.py) makes such a merge on that branch: it resolves workspace versions, compatible dependency requirement and pin updates, and `Cargo.lock`. Other conflicts, including ones in `nix/binary-hashes.nix`, need manual resolution. See the [scripts](../../scripts/README.md#forward-mergepy-and-test-forward-mergepy).

## Versioning of pull requests

The version identifies a state of a release line, not a working branch.

* Every pull request that lands on a release line MUST bump the version according to the SemVer impact of its change, unless it cannot affect the built program (see below). The impact is measured against the last release tag on that line. Who sets the version depends on where the branch is:
  * **From a fork, as external contributors do, the pull request MUST set it itself**, because the [merge queue](automation-policy.md#the-merge-queue) cannot push to a fork. Set it again when the target has moved on.
  * From a branch of this repository, the merge queue adds the next pre-release of the target, so the pull request SHOULD leave the version alone. It MUST set the version itself only when the change requires a higher release than the target is heading for, such as the first breaking change on `develop` from 1.0 on. The release workflow already moves `develop` to the next minor version after each release from it, which covers new features.
* Pull requests targeting a feature branch MUST NOT change the version. Feature branches keep the version of the line they were branched from, and pick up its bumps by rebasing or merging as usual. The pull request that merges a feature branch into a release line follows the rule above like any other.
* `stable` and `release/*` branches MUST accept only patch-level changes: fixes and changes with no SemVer impact.
* Pull requests that cannot affect the built program, such as changes to CI workflows, repository configuration under `.github/` and development guidelines, MUST NOT change the version.

A pull request that has to set the version itself MUST do it as follows, after rebasing onto the latest target branch:

1. Run `git fetch -t && just previous-tag` to get the last release tag on the line (e.g., `v0.36.4`). Run `just version` to get the current version (e.g., `0.36.5-alpha.3`).
2. Determine the next release the line now requires, from the highest-impact change since that tag, including this pull request:
   * breaking change → next major (`(major+1).0.0`). While on 0.x, a breaking change bumps the minor version instead (`0.(minor+1).0`).
   * new feature → next minor (`major.(minor+1).0`)
   * fixes only → next patch (`major.minor.(patch+1)`)
3. If the current version is already a pre-release of that release, or of a higher one, run `just bump` to increment its alpha (e.g., `0.37.0-alpha.1` → `0.37.0-alpha.2`). Otherwise run `cargo set-version -p hl <next release>-alpha.1` (e.g., `cargo set-version -p hl 0.37.0-alpha.1`).
4. Changes with no SemVer impact that still affect the built program (refactoring, dependency updates without behavior changes, built-in help and other embedded text) still need the next pre-release, which `just bump` sets, so every state of the line that can produce a different program has a unique version.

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
