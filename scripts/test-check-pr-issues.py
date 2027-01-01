#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Check issue declarations and follow-up items in Markdown PR descriptions.

Run with `just tooling::test-check-pr-issues` so the test uses the validator's dependency metadata.
"""

import json
import runpy
from pathlib import Path

script = runpy.run_path(str(Path(__file__).with_name("check-pr-issues.py")))
validate = script["validate"]
revisions = script["revisions"]
PAIRS = json.loads(script["PAIRS"].read_text(encoding="utf-8"))


def pull_request(base: str, head: str) -> dict[str, object]:
    """Describe a pull request event with fixed commits."""
    return {"base": {"ref": base, "sha": "b" * 40}, "head": {"ref": head, "sha": "h" * 40}}


def check(body: str, trailers: list[str], expected: list[str]) -> None:
    """Check the validation errors for one PR description."""
    actual = validate(body, trailers)
    if actual != expected:
        msg = f"Expected {expected!r}, got {actual!r} for {body!r}"
        raise AssertionError(msg)


def test_standalone_pr_can_show_a_closing_declaration() -> None:
    """An example can contain both kinds of declaration."""
    body = "Issue: none\n\n```text\nCloses: #123\nIssue: #456\n```"
    check(body, [], [])


def test_fenced_task_does_not_count() -> None:
    """Require an unchecked action outside the fence."""
    body = "Issue: #123\n\n  ~~~ markdown\n- [ ] #123: Example action\n  ~~~"
    trailers = ["Refs: #123"]
    check(
        body,
        trailers,
        ["Add an unchecked follow-up item for #123 using '- [ ] #123: action'."],
    )
    check(body + "\n\n- [ ] #123: Real action", trailers, [])


def test_fence_requires_matching_marker_and_length() -> None:
    """Shorter fences, other markers and trailing text cannot close the example."""
    body = "````\n```\n~~~\n````text\nIssue: #456\n ````` \t\nCloses: #123"
    check(body, ["Closes: #123"], [])


def test_unclosed_fence_extends_to_end() -> None:
    """Declarations after an unclosed opener are still examples."""
    check("Issue: none\n~~~\nCloses: #123", [], [])


def test_invalid_backtick_opener_does_not_hide_declaration() -> None:
    """Backticks in a backtick fence's info string invalidate the opener."""
    check("``` `example`\nIssue: none", [], [])


def test_fenced_task_in_a_list_does_not_count() -> None:
    """A fence nested in a list can have more than three leading spaces."""
    body = "Issue: #123\n\n- Example\n\n    ~~~\n    - [ ] #123: Example action\n    ~~~"
    check(body, ["Refs: #123"], ["Add an unchecked follow-up item for #123 using '- [ ] #123: action'."])


def test_fence_marker_inside_html_comment_does_not_hide_declaration() -> None:
    """A Markdown fence cannot start inside an HTML comment."""
    check("<!--\n```\n-->\nIssue: none", [], [])


def test_manual_forward_merge_leaves_out_the_source_line() -> None:
    """A maintainer's forward merge declares no issues of the commits it brings from the source line."""
    for base, head, excluded in (
        ("develop", "merge/manual-stable-into-develop/fix", ["^refs/remotes/origin/stable"]),
        ("stable", "merge/manual-master-into-stable/fix", ["^refs/remotes/origin/master"]),
        ("stable", "merge/manual-stable-into-develop/fix", []),
        ("develop", "feature", []),
        ("release/0.1", "merge/manual-stable-into-develop/fix", []),
    ):
        expected = [f"{'b' * 40}..{'h' * 40}", f"^refs/remotes/origin/{base}", *excluded]
        actual = revisions(pull_request(base, head), PAIRS, landed=False)
        if actual != expected:
            msg = f"Expected {expected!r}, got {actual!r} for {head} into {base}"
            raise AssertionError(msg)


def test_target_does_not_count() -> None:
    """Commits that an update brought from the target are not of the pull request, unless it has landed itself."""
    pr = pull_request("stable", "fix")
    for landed, expected in ((False, ["^refs/remotes/origin/stable"]), (True, [])):
        actual = revisions(pr, PAIRS, landed=landed)[1:]
        if actual != expected:
            msg = f"Expected {expected!r}, got {actual!r} with landed {landed}"
            raise AssertionError(msg)


if __name__ == "__main__":
    test_standalone_pr_can_show_a_closing_declaration()
    test_fenced_task_does_not_count()
    test_fence_requires_matching_marker_and_length()
    test_unclosed_fence_extends_to_end()
    test_invalid_backtick_opener_does_not_hide_declaration()
    test_fenced_task_in_a_list_does_not_count()
    test_fence_marker_inside_html_comment_does_not_hide_declaration()
    test_manual_forward_merge_leaves_out_the_source_line()
    test_target_does_not_count()
