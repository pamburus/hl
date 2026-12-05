"""Recognizes the issues of a repository that a commit message or a pull request closes, for the issue scripts.

All patterns ignore case, as GitHub does.
"""

import re
from collections.abc import Iterator

# The start of a line, also of one listed in the message of a squashed pull request.
LINE_START = r"(?:^|\n)[\s*-]*"
# A full or abbreviated commit hash.
HASH = r"[0-9a-f]{7,40}"
# Lines written by `git revert`, which quote the reverted subject, closing keywords included: the subject, also when
# listed in the message of a squashed pull request, and the references to the reverted commit and, for a merge, to its
# parent made with `--reference`.
REVERT_SUBJECT = re.compile(
    rf"{LINE_START}(?:(?:Revert|Reapply) \"|This reverts commit |changes made to {HASH} \()", re.IGNORECASE
)


def closing_pattern(repo: str) -> re.Pattern[str]:
    """Return the pattern of GitHub closing keywords referring to an issue of a repository, optionally with a colon.

    The `number` group holds the issue number. The pattern consumes the characters around the reference, so that it
    does not match within a word.
    """
    name = re.escape(repo)
    return re.compile(
        rf"(?:^|\W)(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+"
        rf"(?:#|{name}#|https://github\.com/{name}/issues/)(?P<number>[0-9]+)(?:\W|\Z)",
        re.IGNORECASE,
    )


def matches(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    """Yield the matches of a pattern in a text.

    The search goes on after the first occurrence of the text of each match, where the pattern sees the start of the
    text again, so that `^` matches there and a match can start with the character that ended the one before.
    """
    while match := pattern.search(text):
        yield match
        found = match.group()
        text = text[text.find(found) + len(found) :]


def collect_closed(pattern: re.Pattern[str], text: str) -> set[str]:
    """Return the numbers of the issues that a commit message or description closes, as written.

    The lines that `git revert` writes are skipped, because they quote the reverted subject.
    """
    return {
        match["number"]
        for line in text.split("\n")
        if not REVERT_SUBJECT.search(line)
        for match in matches(pattern, line)
    }
