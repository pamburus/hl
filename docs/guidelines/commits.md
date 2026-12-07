# Commits

## Validation

Before every commit, run `just ci`. The checks it runs are the recipes that its recipe in the [justfile](../../justfile) depends on, and `just --list` describes each of them. It leaves out `just test-forward-merge`, which takes minutes and which CI runs for every pull request to a release line, so run it also before a commit that changes the forward merges, such as [`scripts/forward-merge.py`](../../scripts/forward-merge.py), its tests or its workflow. It also leaves out `just test-setup-worktree`, which makes a new git repository, so run it also before a commit that changes how [`contrib/bin/setup.py`](../../contrib/bin/setup.py) finds or fills the store of the pinned tools, or that test.

All reported issues MUST be resolved before committing.

## Commits in the speckit workflow

After completing each speckit step, create a commit using the conventional commit format:

* After `/speckit-specify`: `docs(spec): add [feature-name] specification`
* After `/speckit-clarify`: `docs(spec): clarify [aspect] in [feature-name]`
* After `/speckit-tasks`: `docs(tasks): generate task breakdown for [feature-name]`
* After `/speckit-implement`, choose the commit type based on what the completed work delivers. Use `feat` for a new capability users receive and `fix` for a problem they experience. For standalone internal work, follow [Commit types](#commit-types).

## Commit types

Follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/). Commit types determine how changes are grouped in the generated release notes. Before choosing `feat` or `fix`, name the new capability or corrected problem that a user of hl will see in the release. If the effect is limited to developing, building, testing, or releasing hl, use the corresponding internal type.

* Use `feat` only when the change gives hl users a new capability. Adding a CI job is `ci`.
* Use `fix` only when the change corrects a problem users experience with hl or its distributed packages. Repairing an internal build script is `build`, restoring a CI job is `ci`, and correcting a test is `test`.
* Use `docs` for documentation, `perf` for performance improvements, `refactor` for restructuring that preserves behavior, `style` for source formatting, and `chore` for other maintenance.
* Use `revert` to undo an earlier commit. Preserve the Git-generated lines described under [Issue references](#issue-references).

Release notes intentionally split `feat` entries between **Added** and **Changed**. Subjects in the form `feat: add …` or `feat(scope): add …` go under **Added**. Other `feat` subjects, including those marked with `!`, go under **Changed**. See the [release notes configuration](../../cliff.toml).

## Breaking changes

Mark a change that breaks compatibility for hl users with `!` before the colon, as in `feat(config)!`. Explain what breaks and how to migrate in the `BREAKING CHANGE` footer.

## Commit message content

See [Commit types](#commit-types) for how to choose a type.

Describe the effect of the change in terms readers can recognize, such as a command-line flag, configuration option, or output format. For internal changes, briefly describe the effect on the workflow or component. Omit implementation details such as function names and line numbers. Leave out how the change was tested or verified, and statistics about it, such as the number of commits, files, lines or tests. Measurements that a performance change is about, such as timings and input sizes, belong in it. Format lists and references as [Lists and references](#lists-and-references) describes.

For example, `fix(parser): accept timestamps with microsecond precision` tells readers which input now works.

## Lists and references

These rules apply to commit messages, pull request descriptions, issues and comments:

* In the body of a message, description, issue or comment, write several items as a bullet list with one item per line, and nest the parts of an item under it. Do not list them inline in a sentence, in parentheses or as a run of comma-separated references. A subject or title is one line, and may name a few items inline, since the release notes show only the subject of a commit.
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

Two kinds of pull requests land as merge commits instead, because squashing them would lose what each of their commits records:

* A forward merge, see [Fixes for released lines](branches-and-versioning.md#fixes-for-released-lines).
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
