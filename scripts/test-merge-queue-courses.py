#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.5", "types-pyyaml==6.0.12.20261226"]
# ///
"""Play all ways of pull requests through the merge queue, in a model of GitHub, CodeRabbit and time."""

import runpy
from itertools import product
from pathlib import Path
from unittest import main

tests = runpy.run_path(str(Path(__file__).resolve().with_name("test-merge-queue.py")))
Course, CourseTest, NEVER_ENDS = (tests[name] for name in ("Course", "CourseTest", "NEVER_ENDS"))


# mypy cannot follow the base class, which is loaded at run time.
class EveryCourseTest(CourseTest):  # type: ignore[misc, valid-type]
    """Check every combination of what can happen to a pull request."""

    def test_every_course(self) -> None:
        """Each pull request merges only when it may, leaves for a reason, or waits for a review that is late."""
        for answers in self.answers(2):
            for moves, skip, removal, mergeable in product((0, 1, 3), (None, 20, 100), (None, 0.1, 5), (True, False)):
                course = Course("success", answers, moves, skip, removal, mergeable=mergeable)
                with self.subTest(course):
                    self.check(course)

    def test_check_that_runs_again(self) -> None:
        """A check that somebody starts again, however late, does not take a pull request out."""
        for answers, rerun in product(self.answers(1), (35, 45, 100, 300, 450, 700)):
            course = Course(answers=answers, rerun=rerun)
            with self.subTest(course):
                self.check(course, hours=16)

    def test_first_attempt_that_still_runs(self) -> None:
        """The turn of a pull request can come before its first attempt has ended, which must not lose the checks."""
        for first, moves in product((0.05, 1, 20, 40, NEVER_ENDS), (0, 1)):
            self.check(Course(first=first, moves=moves))
            self.check(Course(first=first, moves=moves), Course(first=first))

    def test_checks_of_every_kind(self) -> None:
        """Failed, cancelled and missing checks take a pull request out, and replaced ones do not."""
        for checks, moves in product(("failure", "timed_out", "cancelled", "replaced", "missing"), (0, 1, 3)):
            course = Course(checks, moves=moves)
            with self.subTest(course):
                self.check(course)

    def test_pull_requests_together(self) -> None:
        """Pull requests of any kind do not keep each other from merging."""
        kinds = [Course(answers=answers) for answers in self.answers(1)]
        kinds += [Course(checks) for checks in ("failure", "cancelled", "missing")]
        for first, second in product(kinds, repeat=2):
            with self.subTest(first=first, second=second):
                self.check(first, second)


if __name__ == "__main__":
    main()
