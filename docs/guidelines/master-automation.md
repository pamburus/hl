# Default-branch automation

Product changes reach `master` through tagged releases. After the maintainer
activates the rules below, a reviewed PR may change default-branch automation
between releases. Start a single commit directly on current
`master`, push it to `automation/master/<topic>` in this repository and open
the PR against `master`. Squash-merge after approval and the required check.
Rebase and request fresh review if the base advances. Maintainers own the
automation path and its release-line sync.

## Ownership

[`workflow-owners.json`](../../build/ci/workflow-owners.json) gives every
workflow one owner branch. It also lists the scripts and other files that
`master` owns. Change a file on its owner branch, and the forward merges carry
it on, from `master` through `stable` to `develop`.

| Owner | Files |
| --- | --- |
| `master` | Repository automation that does not depend on the code of hl, and the configuration, forms and agent files that GitHub and hosted services read from the default branch |
| `stable` | Workflows that build, test or release the code of hl |
| `develop` | Workflows for code that exists only there |

- The list MUST name every workflow, and each file under one owner.
- Add the entry of a new file in a PR of its own. The sync into `stable` uses
  the list of `stable`, so `master` can have the file only once the entry has
  reached `stable`.
- `master` may add, change and delete the files that it owns. When it deletes a
  file or stops owning it, keep the entry until the next release has moved
  `latest`. The sync checks all changes since `latest`, so it would refuse to
  run without the entry.
- `until-next-release` lists the files of `stable` that `master` needs to run
  the current automation before the next release. Change them on `stable`, and
  copy them to `master` unchanged. A sync that would change one of them on
  `stable` goes to a maintainer. The next release brings all of them to
  `master`. Remove the exception then.

Once `stable` has [`check-file-owners.py`](../../scripts/check-file-owners.py),
the `PR / Policy` check runs it from there, with the list of `stable`. It
rejects a PR to `stable` or `develop` that changes a file of another owner, and
names the branch to change it on:

- Only the commits of the PR itself count, not what they merge from `master`,
  `stable`, `develop` or a release line.
- A PR may change the versions of dependencies on any branch, because a forward
  merge resolves them. An action MUST stay pinned to a commit.
- The files under `until-next-release` alone have no owner to check.
- Do not merge several branches at once in a PR that changes such a file. Git
  does not show what such a merge changes, so the check rejects it.

If a new file reaches `master` before its entry has reached `stable`, every
sync fails. Remove the file from `master` in a PR and keep its entry. Once the
sync has carried the entry into `stable`, add the file again.

## Changes on master

[`check-master-paths.sh`](../../build/ci/check-master-paths.sh) enforces the
list for changes on `master`, both in their PRs and in the sync into `stable`.

A workflow can run scripts from another branch than its own. For example, the
security update is scheduled from `master` but runs its Cargo audit helper from
`stable`, so a change of the helper on `master` takes effect with the sync.

The router uses the branch prefix to keep intentional PRs on `master`. The
required check applies to any PR against `master`, including one retargeted
after opening. It accepts only regular files, and rejects empty diffs, mode
changes and PRs that include any path that the list does not allow. Cargo
manifests, lockfiles, versions, product code and release workflows remain on the
release lines.

The trusted base workflow reads the proposed commit and tree metadata through the
GitHub API. It checks exact SHAs, the parent commit and both complete trees.
It runs only the version of the check already on the base branch. Changes to the
gate are evaluated by the version already on `master`. An independent
maintainer must review the new policy before it can govern future PRs. Review
the workflow's credentials, actions and script dependencies as part of that
approval. Keep the required status context and publisher stable. Coordinate
any migration of either with the maintainer who owns the ruleset so a
required check always covers the branch. Release publishing stays on the
release path.

## Maintainer activation

1. Install the gate and router through an ordinary release or a separately
   reviewed bootstrap PR. Deliver the release check and reusable sync workflow
   to `stable` before activating the direct automation path. Inspect ruleset
   `Main` (2968819) and any overlapping rulesets on `master`. Keep deletion
   and force-push protections and preserve release publication privileges.
2. Use the existing Missionis App and its `APP_CLIENT_ID` and `APP_PRIVATE_KEY`
   credentials, which the `automation` environment holds. The path-check
   workflow requests a token limited to commit status writes in a job that only
   reports the result. The same App already publishes release updates and
   forward merge attestations, so its existing credentials remain trusted.
   GitHub blocks `pull_request_target` by default for affected public
   repositories. Set up the two [Actions event policies][events] that
   [the rules of the trigger](tooling.md#the-pull_request_target-trigger)
   describe, and verify that the router and the gate start. Verify the blocking
   policy too: while it also covers the gate, an edit of a PR to `master` must
   not start the gate.
3. Before opening the general path, exercise both an eligible head and a
   product head under the reserved prefix. Confirm the status is attached to
   the current PR head and GitHub recognizes Missionis as its publisher.
   Configure strict up-to-date checks, require `PR / Master Automation`
   from Missionis, require at least one independent approval and dismiss
   stale approvals. Keep Missionis's bypass scoped to the release rules that
   need it. A missing check, a failed run or a check from another publisher
   must block ordinary merges. Audit the effective rules on `master`,
   including any release-line ruleset that also targets the branch.
4. If Missionis cannot publish the status, keep release-only updates until
   the required check has a trusted publisher. If the maintainer is the only
   eligible reviewer, grant a second trusted reviewer access or keep
   release-only updates. A PR-only ruleset bypass skips checks and review.
5. Seed the first eligible PR with the lockfile-first Renovate change from
   #2397 if master still needs it at bootstrap. If the bootstrap release already
   contains it, verify the hosted scan then and use the next genuine eligible
   edit for the merge rehearsal. Confirm the eligible PR can merge while
   product, mixed and unreviewed PRs remain blocked. Record the before and
   after `latest` ref and GitHub Release, and verify both stay fixed during
   the automation merge. Trigger a hosted Renovate scan and inspect a
   compatible Cargo proposal on `develop` for a lockfile-only diff.

See GitHub's [ruleset documentation][rules] for expected status sources and
required approvals. If rehearsal exposes a gap, restore the update restriction.

[rules]: https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets
[events]: https://docs.github.com/en/actions/how-tos/administer/control-workflow-execution

## Release-line sync

A push to `master` calls the existing forward-merge workflow from `stable`.
A push to `stable` refreshes both forward-merge routes. Dispatch **Merge / Forward** on `stable` to catch up after bootstrap. The workflow validates
the changes between `latest` and `master`, merges the exact master tip into
a branch from `stable`, and checks that the merged tree changes only approved
paths. Its publishing App attests that head and stable base, and the PR uses
the existing stable checks and auto-merge as a merge commit. The ordinary
forward merge carries the ancestry onward into `develop`.

Before enabling this route, add the deploy key described in
[Fixes for released lines](branches-and-versioning.md#fixes-for-released-lines),
which the workflow pushes with, and protect `merge/master-into-stable` so only
deploy keys can update it. Verify that `PR / Policy` accepts the attested
head and rejects a missing or stale attestation. A conflicting merge opens a
conflict draft, as for `stable` into `develop`. Push a resolution to the
draft and land it as
[an app-created conflict PR](branches-and-versioning.md#landing-an-app-created-conflict-pr),
or land a maintainer PR from `merge/manual-master-into-stable/<name>`.
`PR / Policy` checks that the resolution is a merge commit with one parent from
each line and changes only approved paths. Check ancestry and inspect the
resulting automation files before releasing. An older release that cannot
advance `latest` stays on its own line.

Pause direct automation merges during a release. Before updating release refs,
the workflow checks that a candidate promoting `latest` contains `master`.
Promotion checks again and advances both refs with leases. If a concurrent
automation merge prevents promotion after publication, follow
[release recovery](branches-and-versioning.md#recovering-after-the-release-refs-change)
and coordinate a new release with the sync included. Never reset `master`
over the automation merge. Rehearse a normal release before rollout completion
and verify that its tag and `master` contain the automation merge and settings.
