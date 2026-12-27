# Handle a new test failure or an unrelated issue

[Back to contributing](../../CONTRIBUTING.md)

## Bugs Found by New Tests

When a test your change adds fails, first check its expectation against the [product specifications](../../specs/) as your change leaves them. If your change adds or updates the requirement the test checks, the test checks the new behavior, so the failure is in your change: fix it in the same pull request. If the check shows that the behavior follows a sound spec, or is otherwise not a bug, fix the test. Otherwise, when the bug the test shows may be older than your change, check whether the bug is already on the branch your pull request targets: apply only the test on top of the commit your branch is based on, and run it there. If the test uses code that your change adds, rewrite it without that code for the check; if that is not possible, treat the bug as introduced by your change.

- If the test passes there, your change introduces the bug, so fix it in the same pull request.
- If the test fails there as well, the bug is pre-existing. Search the existing issues for it and, if it is not reported yet, [report it](../../CONTRIBUTING.md#reporting-bugs) with the test as the steps to reproduce it. Mention the issue in your pull request, and mark the test as expected to fail, with a comment that links the issue, so that it does not block your pull request (see below).

A test marked as expected to fail passes while it panics, and fails once it stops panicking, so the change that fixes the bug has to remove the mark, whether or not it refers to the issue:

```rust
#[test]
// Fails because of https://github.com/pamburus/hl/issues/N.
#[should_panic(expected = "the message of the failing assertion")]
fn test_name() {
    // ...
}
```

- Narrow `expected` down to the message of the failing assertion, so that an unrelated panic does not count as the expected failure. If another assertion of the test could fail with the same message, give the failing one a message of its own.
- A test that returns `Result` cannot have `#[should_panic]`; make it panic on the error instead, for example with `unwrap`.
- For a bug on some platforms only, apply the mark on those platforms, for example `#[cfg_attr(windows, should_panic(expected = "..."))]`.
- A bug that shows only at times, depending on timing, would make such a test flaky, and a bug that aborts the test process instead of panicking cannot be caught at all. Mark such a test with `#[ignore = "https://github.com/pamburus/hl/issues/N"]` instead, and remove the mark with the fix.

## Unrelated Issues

If you find an issue that is unrelated to the current change (a bug, a flaky test, outdated documentation, a missing check), file it as a GitHub issue instead of fixing it in the current change:

1. For a possible bug, [check the expected behavior](../../CONTRIBUTING.md#checking-the-expected-behavior) before filing.
2. Search the existing issues and comment on a matching issue instead of opening a duplicate.
3. Otherwise, open a new issue. Describe what you observed, how to reproduce it, and where in the code it happens (file and line), so it can be picked up without the context of the current change.

The unrelated issue gets its own branch and pull request.
