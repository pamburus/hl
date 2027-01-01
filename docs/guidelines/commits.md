# Commits

## Validation

Before every commit, run `just ci`. The checks it runs are the recipes that its recipe in the [justfile](../../justfile) depends on, and `just --list` describes each of them. It leaves out `just test-forward-merge`, which takes minutes and which CI runs for every pull request to a release line, so run it also before a commit that changes the forward merges, such as [`scripts/forward-merge.py`](../../scripts/forward-merge.py), its tests or its workflow. It also leaves out the tests of code that runs only in hosted workflows, so run `just tooling::test` also before a commit that changes such code, as [Development Tools](tooling.md) describes. It also leaves out `just test-setup-worktree`, which makes a new git repository, so run it also before a commit that changes how [`contrib/bin/setup.py`](../../contrib/bin/setup.py) finds or fills the store of the pinned tools, or that test.

All reported issues MUST be resolved before committing.

## Commits in the speckit workflow

After completing each speckit step, create a commit using the conventional commit format:

* After `/speckit-specify`: `docs(spec): add [feature-name] specification`
* After `/speckit-clarify`: `docs(spec): clarify [aspect] in [feature-name]`
* After `/speckit-tasks`: `docs(tasks): generate task breakdown for [feature-name]`
* After `/speckit-implement`, choose the commit type based on what the completed work delivers. Use `feat` for a new capability users receive and `fix` for a problem they experience. For standalone internal work, follow [Commit types](#commit-types).

## Commit types

Follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/). Apply the same type rules to commit subjects, pull request titles, and squash-merge subjects.

Reserve `feat`, `fix`, and `perf` for effects users experience in the shipped program or its distributed packages. Before choosing one, identify the new capability, corrected behavior, or performance gain a user will experience. When the effect is confined to development, builds, testing, CI, or release automation, choose the type for that workflow.

| Type | Use it for | Example | Usual release-note group |
| --- | --- | --- | --- |
| `feat` | A new capability for hl users. | `feat(output): add JSON output` | Added or Changed |
| `fix` | A problem corrected for users of hl or its distributed packages. | `fix(nix): restore the v0.36.5 binary downloads` | Fixed |
| `perf` | An improvement in runtime or resource use that users experience. | `perf(follow): reduce memory use for oversized records` | Performance |
| `docs` | Documentation, specifications, or contributor guidance. | `docs: clarify commit type selection` | Documentation |
| `build` | Dependencies, local development tooling, compilation, packaging, or release machinery. | `build(release): verify draft assets before advancing release refs` | Other or Dependencies |
| `ci` | Hosted checks, runners, or workflow orchestration. | `ci: reuse CI tool setup for forward merge rehearsal` | Other |
| `test` | Standalone changes to coverage, assertions, or how tests exercise existing behavior. | `test(config): cover discovery and explicit overrides` | Other |
| `refactor` | Restructuring code while preserving behavior. | `refactor(parser): centralize timestamp validation` | Changed |
| `style` | Changes limited to source formatting or layout. | `style: format the parser tests` | Other |
| `chore` | Repository maintenance outside the more specific types. | `chore: make the pull request watcher resume reliably` | Other or Dependencies |
| `revert` | Undoing a previous commit. Keep the Git-generated lines described under [Issue references](#issue-references). | `revert(formatting): roll back nested level field tracking` | Other |

### Choosing between types

* Use `build(deps)` for routine dependency upgrades, pins, and lockfile-only maintenance, including updates to hosted CI action versions. If the update corrects a specific problem users experience, use `fix` and name that problem.
* Use `build` when changing how a local command builds or packages hl. Use `ci` when changing when or how a hosted job runs that command. Fixing an internal build command is `build`, and restoring a failed hosted check is `ci`.
* Use `build(release)` for changes to release preparation or publishing machinery and `ci(release)` for hosted release rehearsals or orchestration. A repair that restores broken binary downloads is `fix` even when it changes release automation.
* Use `perf` when the intended result is a user-visible performance gain, such as lower memory use while following a log. Use `refactor` when the intended result is simpler code with the same behavior. Use `ci` for a faster hosted check.
* Reformatting source files is `style`. Correcting column alignment in hl's output is `fix`.

Use the type of the primary effect when a change includes supporting work. A regression test, documentation update, or small refactor needed to deliver a fix belongs with that `fix`. Split independently useful changes with distinct effects into separate commits. Use separate pull requests when those effects need separate release-note entries, since an ordinary pull request lands as one squash commit.

### Release notes and automated subjects

* Use `feat: add …` or `feat(scope): add …` for an **Added** entry. The classifier matches the prefix `add` after the colon and space, so a subject starting with `address` also matches. Other `feat` subjects, including those marked with `!`, go under **Changed**.
* Renovate uses `build(deps)` for dependency and lockfile updates. The release notes group `build(deps)`, `chore(deps)`, and `build(nix): update flake …` under **Dependencies**.
* Release automation uses `chore(release)` for version bumps and for starting the next version. The release notes skip those commits. It uses `build(nix): update binary hashes for …` for binary hash updates, which go under **Other**.
* Forward merges can use generated subjects such as `build: merge stable into develop`. The release notes skip the merge commit and list the commits it brought in.
* Historical patterns in the [release notes configuration](../../cliff.toml) also match new subjects. For example, `test: add examples of malformed logs` goes under **Documentation** because the normalized subject matches the rule for added examples.

## Breaking changes

Mark a change that breaks compatibility for hl users with `!` before the colon, as in `feat(config)!`. Explain what breaks and how to migrate in the `BREAKING CHANGE` footer.

## Commit message content

See [Commit types](#commit-types) for how to choose a type.

The generated release notes derive entry text from commit subjects. Make the subject stand on its own. For a user-facing change, say exactly what users can do, what now works, or what improved. Name the relevant command-line flag, configuration option, input, or output when it helps the reader recognize the change. For an internal change, describe the concrete effect on the workflow or component.

A `fix` subject names the problem users saw, so that its entry under **Fixed** reads as a problem that is gone rather than as a new capability. A subject that only describes the corrected behavior, such as `fix(formatting): hide nested level fields of every level variant`, reads like a new feature in the release notes. Choose a verb that carries the symptom instead of repeating "fix" after the type:

* `stop` or `prevent` for something hl did wrongly: `fix(follow): stop dropping log lines with identical timestamps`
* `keep` for something hl lost or broke: `fix(input): keep large JSON entries whole after an inner brace`
* `restore`, or the action followed by `again`, for a regression: `fix: build with Rust 1.86 again`
* `report` or `show` for something hl left out: `fix(output): report failed writes to output files`

Keep implementation details such as function names and line numbers out of the subject. A separate body paragraph can give technical context when it helps explain the change. Keep the body focused on the observable behavior or workflow effect. Leave out verification steps and statistics such as the number of commits, files, lines, or tests. Measurements that a performance change is about, such as timings and input sizes, belong in the message. Format lists and references as [Lists and references](#lists-and-references) describes.

## Lists and references

These rules apply to commit messages, pull request descriptions, issues and comments:

* In the body of a message, description, issue or comment, write several items as a bullet list with one item per line, and nest the parts of an item under it. Do not list them inline in a sentence, in parentheses or as a run of comma-separated references. A subject or title is one line and may name a few items inline.
* In text that GitHub renders, such as pull request descriptions, issues and comments, list pull requests and issues as bare references, one per line. GitHub shows the title of each, so a title written next to the reference appears twice:

  ```markdown
  * #N
  * #M
  ```

  Commit messages are read in `git log` and in the release notes, where a reference shows no title, so describe each item there in words.

The lines that [Issue references](#issue-references) defines keep their own format, because CI reads them as they are written there:

* commit footers
* the `Closes:` and `Issue:` lines of a pull request description
* its checklist of remaining actions

## Pull request descriptions

Describe the problem the pull request addresses, what it changes, and how it was verified, such as the checks that were run. Leave out statistics about the change, such as the number of commits, files, lines, tests or checks, CI status, which GitHub shows next to the description, and code quality metrics. The same holds for comments on pull requests and issues. The only numbers that belong in the verification are results a check is about, such as timings from a benchmark comparison.

## How pull requests land

A pull request lands squashed, so that its line gets one commit with one message for the release notes, including the commits pushed during review.

Three kinds of pull requests land as merge commits instead, because squashing them would lose what each of their commits records:

* A forward merge, see [Fixes for released lines](branches-and-versioning.md#fixes-for-released-lines).
* A [default-branch automation sync](master-automation.md#release-line-sync), which keeps the master tip in the release ancestry.
* A backport of several commits, each made with `git cherry-pick -x` as described in [Issue references](#issue-references), so that each keeps its record of the original commit and its own footers.

## Issue references

A commit that resolves an issue MUST end with a `Closes: #N` footer, one per resolved issue:

```text
fix(parser): handle timestamps with microsecond precision correctly

Closes: #N
```

This is a valid Conventional Commits footer and a GitHub closing keyword. Pull requests target the branches described in [Branches](branches-and-versioning.md#branches), so a closing keyword in a pull request description has no effect on GitHub's issue closure. The footer closes the issue when the release workflow fast-forwards `master` to a release that contains the commit, which is when the change becomes available to users.

Use `Closes: #N` when the pull request delivers the complete change that resolves issue N, even if verification has to wait until after merge or deployment. Keep that verification in the pull request checklist. For example, a pull request that completes a workflow migration can use `Closes: #N` and leave a checkbox for verifying the first run after merge.

Use `Refs: #N` in a commit footer when the pull request advances issue N and resolving it requires a separate change tracked in a follow-up issue. List multiple issues on separate footer lines or separate them with commas in a `Refs:` footer.

The following pull request requirements apply to human authors. CI skips issue-reference and follow-up validation for pull requests authored by GitHub bot accounts.

In the pull request description, add a standalone `Closes: #N` line for each issue resolved by a commit and an `Issue: #N` line for each issue left open. Each declared issue needs a corresponding footer in at least one commit. For standalone work, add `Issue: none`.

For every issue with a `Refs:` footer and no `Closes:` footer in the pull request, describe the remaining work in an unchecked Markdown checklist and link the follow-up issue that tracks each action. Prefix each action with the issue number so CI can match it to the right issue.

```markdown
Issue: #123

- [ ] #123: Add support for Windows (#456)
```

For human-authored pull requests, CI checks the description and commit footers when either changes. Reviewers check that the listed actions cover the work that remains. When squash merging, preserve the issue footers in the final commit message.

A `fix` commit for an unreleased regression SHOULD have a `Regressed-by: #N` footer when the cause is known, where N is the number of the pull request that landed the commit introducing the regression, not the hash of that commit. The pull request description links that pull request as well:

```text
fix(parser): handle empty keys in dotted paths again

Regressed-by: #N
Closes: #M
```

The release notes start with lines for commits other than fixes whose `Regressed-by` footers all name pull requests in the current release. This gives a fix its own line if any named cause is outside the release. Starting from those lines, the notes link each regression fix through its in-release causes, following chains of fixes as needed. A fix with only in-release causes gets its own line if it cannot be linked this way, as when a fix names only itself or two fixes only name each other.

When the introducing commit came through nested pull requests, such as a pull request merged into a feature branch that another pull request then landed, N is the innermost one: the pull request the commit was first merged or squashed into. The release notes give the commit that number, so the outer pull request matches only if it has commits of its own.

Because the fix can be folded into another line, a commit with `Regressed-by` footers MUST contain only fixes for the named regressions. Other changes go to their own pull requests. An internal regression repair MAY include the footer with its appropriate commit type, such as `build`. It keeps its own line in the release notes and is also linked from pull request N when both appear in the same release. So does every other commit of a pull request landed as a merge commit, which the release notes list one by one.

Until the release, the `resolved` label marks open issues that commits on a release line close. To keep it accurate:

* A revert MUST keep the lines that `git revert` writes about the reverted commit unchanged, also when the message is rewritten or squashed: `This reverts commit <hash>.`, or for a merge `This reverts commit <hash>, reversing changes made to <parent>.` Otherwise the reverted commit still counts as closing its issues.
* A backport MUST be made with `git cherry-pick -x` of the commit as it landed on the newer line, such as the squashed commit on `develop`, not a commit of the pull request branch, so that the original commit is recorded. Otherwise a backported revert of the original does not undo the backport, and the backport keeps the label on an issue that was reopened after the original was released.

## Rationale

This workflow ensures:

* Clean, atomic commits representing logical completion points
* All code passing quality gates before entering version control
* Clear commit history enabling easy navigation and rollback
* Prevention of broken commits that fail CI pipelines
* Release notes that are immediately useful to end users
