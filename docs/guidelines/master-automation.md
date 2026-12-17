# Default-branch automation

Product changes reach `master` through tagged releases. After the maintainer
activates the rules below, a reviewed PR may update an existing default-branch
automation file between releases. Start a single commit directly on current
`master`, push it to `automation/master/<topic>` in this repository and open
the PR against `master`. Squash-merge after approval and the required check.
Rebase and request fresh review if the base advances. Maintainers own the
automation path and its release-line sync.

## Inventory

| Default-branch consumer | Eligible files |
| --- | --- |
| Hosted dependency automation | Renovate and Dependabot configuration, scheduled Nix and security update workflows, manual Cargo update workflow |
| Repository UI and Copilot | Funding configuration, issue forms, Copilot repository instructions and agent profiles |
| Issue automation | Issue labeler configuration, issue labeling and reconciliation workflows, scripts and imports read from `master` |
| CI automation | Scheduled CodeQL, approval-retarget and performance-report consumers |
| PRs based on master | Auto-retarget and path check workflows and their scripts, and the workflow that starts the sync into stable |

The exact paths are defined in
[`check-master-paths.sh`](../../build/ci/check-master-paths.sh). Add an exact
entry when another non-release automation file needs to take effect on
`master`. Deploy the new entry on `stable` before admitting PRs that use it
on `master`. Both branches enforce the allowlist. Follow the workflow's checkout and event conditions when deciding
which helpers need entries. For example, the security update workflow is
scheduled from `master` but runs its Cargo audit helper from `stable`. The
CodeQL workflow runs its change classifier only for PRs, and the classifier
comes from the PR checkout. The signal workflows and forward-merge procedure
run on the branches that produce their events.

The router uses the branch prefix to keep intentional PRs on `master`. The
required check applies to any PR against `master`, including one retargeted
after opening. It accepts modifications to existing regular files with the
same mode. It rejects empty diffs, additions, deletions, renames, mode changes
and PRs that include any unlisted path. Cargo manifests, lockfiles, versions,
product code and release workflows remain on the release lines.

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
   to `stable` before activating the direct automation path. Keep ruleset `Main` (2968819) active through bootstrap. It currently restricts
   updates, requires legacy CI contexts and exempts the release App (2030540).
   The repository also has separate deletion and force-push protections.
2. Install a dedicated policy App with commit-status write access. Store its
   credentials only in the `master-policy` Actions environment as
   `MASTER_POLICY_APP_CLIENT_ID` and `MASTER_POLICY_APP_PRIVATE_KEY`. Restrict
   the environment to the exact `master` branch and exclude tags. Confirm
   the PR head cannot use the key. GitHub blocks `pull_request_target` by
   default for affected public repositories. If the maintainer selects this
   implementation, scope an [Actions event policy][events] to the router and
   gate workflow paths and verify both start. The existing policy for
   `ci-pr-approval-retarget.yml` has a different path scope.
3. While the update restriction still blocks merges, exercise both an eligible
   head and a product head under the reserved prefix. Confirm the status is
   attached to the current PR head and GitHub recognizes the policy App as its
   publisher. Then configure strict up-to-date checks, require
   `master-automation-paths` from that App, require at least one independent
   approval and dismiss stale approvals. Keep the release App as the only
   bypass for the applicable PR and status rules. Never give the policy App
   bypass. Replace the legacy contexts and remove the update restriction only
   after the replacement protections are active. Keep deletion and force-push
   protection. A missing check, a failed run or a check from another publisher
   must block merging.
4. If the dedicated App cannot be installed, keep release-only updates. An
   externally hosted policy App could publish the same status after validating
   the same head and base. If the maintainer is the only eligible reviewer,
   grant a second trusted reviewer access or keep release-only updates. A
   PR-only ruleset bypass still bypasses checks and review.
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

Before enabling this route, protect `merge/master-into-stable` so only the
publishing App can update it. Verify that `PR / Policy` accepts the attested
head and rejects a missing or stale attestation. A conflicting merge stops
automatic publication. Resolve on a branch from current `stable`, review the
diff and land a maintainer PR as a merge commit. Check ancestry and inspect
the resulting automation files before releasing. An older release that
cannot advance `latest` stays on its own line.

Pause direct automation merges during a release. Before updating release refs,
the workflow checks that a candidate promoting `latest` contains `master`.
Promotion checks again and advances both refs with leases. If a concurrent
automation merge prevents promotion after publication, follow
[release recovery](branches-and-versioning.md#recovering-after-the-release-refs-change)
and coordinate a new release with the sync included. Never reset `master`
over the automation merge. Rehearse a normal release before rollout completion
and verify that its tag and `master` contain the automation merge and settings.
