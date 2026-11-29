#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Coverage Diff Analysis Tool.

This script compares two Git commits to find:
1. All changed line ranges across the entire workspace
2. All uncovered line ranges from coverage analysis
3. The intersection (changed but uncovered lines)

Usage:
    ./coverage-diff-analysis.py <base>
    ./coverage-diff-analysis.py <base> --quiet
    ./coverage-diff-analysis.py bcce60036a98e08987669d0339c362dc893cae75

Note: Analyzes changes from base to current working directory (including staged/unstaged changes)

Requirements:
- Git repository with the commits
- Coverage tool that generates target/lcov.info (e.g., 'just coverage')
"""

import argparse
import contextlib
import re
import subprocess
import sys
import textwrap
from pathlib import Path

# The project root, the parent directory of the directory of this script.
PROJECT_ROOT = str(Path(__file__).absolute().parent.parent)
LCOV = Path("target/lcov.info")
# Coverage gaps under these percentages are excellent and good.
EXCELLENT_GAP = 5
GOOD_GAP = 15


class CoverageDiffError(Exception):
    """Base exception for coverage diff analysis errors."""


def horizontal_rule() -> str:
    """Return a horizontal rule string."""
    return "─" * 72


def thick_horizontal_rule() -> str:
    """Return a horizontal rule string."""
    return "━" * 80


def run_command(
    cmd: list[str], *, capture_output: bool = True, quiet: bool = False
) -> subprocess.CompletedProcess[str]:
    """Run a command and return the result.

    Args:
        cmd: Command and arguments as a list.
        capture_output: Whether to capture stdout/stderr.
        quiet: Whether to suppress error output.

    Returns:
        CompletedProcess with the command results.

    Raises:
        subprocess.CalledProcessError: If the command fails.
    """
    try:
        return subprocess.run(
            cmd, capture_output=capture_output, encoding="utf-8", errors="surrogateescape", check=True
        )
    except subprocess.CalledProcessError as e:
        if not quiet:
            print(f"Error running command {' '.join(cmd)}: {e}", file=sys.stderr)
            if e.stdout:
                print(f"stdout: {e.stdout}", file=sys.stderr)
            if e.stderr:
                print(f"stderr: {e.stderr}", file=sys.stderr)
        raise


def parse_ranges(range_str: str) -> set[int]:
    """Parse range string like '25-27 30 35-40' into set of line numbers.

    Invalid ranges and line numbers are skipped.

    Args:
        range_str: String containing space-separated ranges and individual line numbers.

    Returns:
        Set of line numbers.
    """
    lines: set[int] = set()
    for part in range_str.split():
        with contextlib.suppress(ValueError):
            if "-" in part:
                start, end = map(int, part.split("-"))
                lines.update(range(start, end + 1))
            else:
                lines.add(int(part))
    return lines


def ranges_to_string(lines: set[int]) -> str:
    """Convert set of line numbers back to range string.

    Args:
        lines: Set of line numbers.

    Returns:
        Space-separated range string (e.g., "1-3 5 7-9").
    """
    if not lines:
        return ""

    sorted_lines = sorted(lines)
    ranges: list[str] = []
    start = end = sorted_lines[0]
    for line in sorted_lines[1:]:
        if line == end + 1:
            end = line
        else:
            ranges.append(str(start) if start == end else f"{start}-{end}")
            start = end = line
    ranges.append(str(start) if start == end else f"{start}-{end}")
    return " ".join(ranges)


def get_changed_lines(base: str, *, quiet: bool = False) -> dict[str, str]:
    """Get all changed line ranges between old commit and working directory.

    Args:
        base: Git commit reference to compare against.
        quiet: Whether to suppress output.

    Returns:
        Dictionary mapping file paths to range strings.

    Raises:
        subprocess.CalledProcessError: If git diff command fails.
    """
    if not quiet:
        print(f"📝 Analyzing changes between {base[:8]}..working directory")

    # Get unified diff with no context lines (includes staged and unstaged changes)
    result = run_command(["git", "diff", "--unified=0", base], quiet=quiet)

    changed_ranges: dict[str, str] = {}
    current_file: str | None = None

    for line in result.stdout.split("\n"):
        # Match file headers like "+++ b/src/app.rs"
        if line.startswith("+++ b/"):
            current_file = line.removeprefix("+++ b/")
            continue

        # Match hunk headers like "@@ -142 +143 @@" or "@@ -321,10 +322,10 @@", taking the new side (+ part).
        if not line.startswith("@@") or not current_file:
            continue
        match = re.search(r"\+(\d+)(?:,(\d+))?", line)
        if not match:
            continue
        start = int(match.group(1))
        count = int(match.group(2)) if match.group(2) else 1
        if count == 0:
            continue
        range_str = str(start) if count == 1 else f"{start}-{start + count - 1}"
        if current_file in changed_ranges:
            changed_ranges[current_file] += f" {range_str}"
        else:
            changed_ranges[current_file] = range_str

    return changed_ranges


def _run_coverage_analysis(*, quiet: bool) -> None:
    """Run the coverage analysis command.

    Args:
        quiet: Whether to suppress output.

    Raises:
        CoverageDiffError: If no build tool is found or coverage command fails.
    """
    if Path("justfile").exists():
        cmd = ["just", "coverage"]
    elif Path("Makefile").exists():
        cmd = ["make", "coverage"]
    else:
        msg = "No justfile or Makefile found. Cannot run coverage."
        raise CoverageDiffError(msg)
    try:
        run_command(cmd, capture_output=quiet, quiet=quiet)
    except subprocess.CalledProcessError as e:
        msg = f"Coverage analysis failed: {e}"
        raise CoverageDiffError(msg) from e


def _is_project_file(file_path: str) -> bool:
    """Check if a file path is part of the project (not an external library).

    Args:
        file_path: File path to check.

    Returns:
        True if the file is part of the project, False if it's external.
    """
    return PROJECT_ROOT in file_path


def _clean_file_path(file_path: str) -> str:
    """Clean the file path by removing project root prefix.

    Args:
        file_path: Absolute or relative file path.

    Returns:
        Cleaned file path relative to project root.
    """
    if file_path.startswith("/") and PROJECT_ROOT in file_path:
        parts = file_path.split(PROJECT_ROOT + "/")
        if len(parts) > 1:
            return parts[-1]
    return file_path


def _uncovered_line(line: str) -> int | None:
    """Return the line number of an LCOV line coverage record with no hits, or None for another or a malformed line.

    Args:
        line: LCOV line to parse, without surrounding whitespace.
    """
    if not line.startswith("DA:"):
        return None
    number, comma, rest = line.removeprefix("DA:").partition(",")
    if not comma:
        return None
    try:
        line_num = int(number)
        hit_count = int(rest.partition(",")[0])
    except ValueError:
        return None
    return line_num if hit_count == 0 else None


def parse_lcov(lcov_path: Path) -> dict[str, str]:
    """Return the uncovered line ranges of the project files in an LCOV file.

    Args:
        lcov_path: The LCOV file.

    Returns:
        Dictionary mapping file paths to range strings.

    Raises:
        OSError: If the file cannot be read.
    """
    uncovered_ranges: dict[str, str] = {}
    current_file: str | None = None
    uncovered_lines: set[int] = set()

    def flush() -> None:
        if current_file and uncovered_lines and _is_project_file(current_file):
            uncovered_ranges[_clean_file_path(current_file)] = ranges_to_string(uncovered_lines)

    with lcov_path.open(encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if line.startswith("SF:"):
                flush()
                current_file, uncovered_lines = line.removeprefix("SF:"), set()
            elif (line_num := _uncovered_line(line)) is not None:
                uncovered_lines.add(line_num)
    flush()
    return uncovered_ranges


def get_uncovered_lines(*, quiet: bool = False) -> dict[str, str]:
    """Get all uncovered line ranges from coverage report.

    Args:
        quiet: Whether to suppress output.

    Returns:
        Dictionary mapping file paths to range strings.

    Raises:
        CoverageDiffError: If coverage analysis fails or lcov file is not found.
    """
    if not quiet:
        print("🔍 Running coverage analysis...")

    try:
        _run_coverage_analysis(quiet=quiet)
    except CoverageDiffError as e:
        msg = f"Coverage analysis failed: {e}"
        raise CoverageDiffError(msg) from e

    if not LCOV.exists():
        msg = "target/lcov.info not found. Coverage analysis may have failed."
        raise CoverageDiffError(msg)

    try:
        return parse_lcov(LCOV)
    except OSError as e:
        msg = f"Failed to read coverage file {LCOV}: {e}"
        raise CoverageDiffError(msg) from e


def find_intersections(changed: dict[str, str], uncovered: dict[str, str]) -> dict[str, str]:
    """Find intersection of changed and uncovered lines.

    Args:
        changed: Dictionary of changed line ranges by file.
        uncovered: Dictionary of uncovered line ranges by file.

    Returns:
        Dictionary of intersections (changed but uncovered lines) by file.
    """
    intersections: dict[str, str] = {}
    for file_path in changed.keys() | uncovered.keys():
        intersection = parse_ranges(changed.get(file_path, "")) & parse_ranges(uncovered.get(file_path, ""))
        if intersection:
            intersections[file_path] = ranges_to_string(intersection)
    return intersections


def _print_ide_links(ranges_dict: dict[str, str]) -> None:
    """Print ranges in IDE-friendly clickable format.

    Args:
        ranges_dict: Dictionary of file paths to range strings.
    """
    for file_path in sorted(ranges_dict):
        # Parse each range and print as separate clickable links
        for range_part in ranges_dict[file_path].split():
            if "-" in range_part:
                start, end = range_part.split("-")
                print(f"{file_path}:{start} – {file_path}:{end}")
            else:
                print(f"{file_path}:{range_part}")


def _print_ranges(ranges_dict: dict[str, str]) -> int:
    """Print the ranges of each file with their number of lines, and return the total number of lines.

    Args:
        ranges_dict: Dictionary of file paths to range strings.
    """
    total = 0
    for file_path in sorted(ranges_dict):
        lines = parse_ranges(ranges_dict[file_path])
        total += len(lines)
        print(f"{file_path}: {ranges_dict[file_path]} ({len(lines)} lines)")
    return total


def _print_summary(
    changed: dict[str, str],
    uncovered: dict[str, str],
    intersections: dict[str, str],
    total_changed_lines: int,
    total_intersection_lines: int,
) -> None:
    """Print the summary of the report.

    Args:
        changed: Dictionary of changed line ranges by file.
        uncovered: Dictionary of uncovered line ranges by file.
        intersections: Dictionary of changed-but-uncovered lines by file.
        total_changed_lines: The total number of changed lines.
        total_intersection_lines: The total number of changed-but-uncovered lines.
    """
    print("📋 SUMMARY")
    print(horizontal_rule())
    print(f"Files with changes: {len(changed)}")
    print(f"Files with uncovered lines: {len(uncovered)}")
    print(f"Files with changed-but-uncovered lines: {len(intersections)}")

    if total_changed_lines > 0:
        coverage_gap_pct = (total_intersection_lines / total_changed_lines) * 100
        print(
            f"Coverage gap in changed code: {total_intersection_lines}/{total_changed_lines} lines "
            f"({coverage_gap_pct:.1f}%)"
        )
        if coverage_gap_pct < EXCELLENT_GAP:
            print("✅ Excellent coverage! Less than 5% gap.")
        elif coverage_gap_pct < GOOD_GAP:
            print("👍 Good coverage. Consider adding tests for critical uncovered lines.")
        else:
            print("⚠️  Significant coverage gap. Testing recommended for important code paths.")


def print_analysis(  # noqa: PLR0913 # The data of the report, and how to print it.
    changed: dict[str, str],
    uncovered: dict[str, str],
    intersections: dict[str, str],
    base: str,
    *,
    quiet: bool = False,
    ide_links: bool = False,
) -> None:
    """Print the comprehensive analysis report.

    Args:
        changed: Dictionary of changed line ranges by file.
        uncovered: Dictionary of uncovered line ranges by file.
        intersections: Dictionary of changed-but-uncovered lines by file.
        base: Original commit that was compared.
        quiet: Whether to suppress verbose output.
        ide_links: Whether to use IDE-friendly format.
    """
    if quiet:
        # Only print intersection results in quiet mode
        if ide_links:
            _print_ide_links(intersections)
        else:
            _print_ranges(intersections)
        return

    print("\n" + thick_horizontal_rule())
    print("COMPREHENSIVE COVERAGE ANALYSIS REPORT")
    print(thick_horizontal_rule())
    print(f"Comparing commits: {base[:8]} → working directory")
    print()

    print("📝 CHANGED RANGES (by file)")
    print(horizontal_rule())
    total_changed_lines = _print_ranges(changed)
    print(f"\n📊 TOTAL CHANGED LINES: {total_changed_lines}")
    print()

    print("🔍 UNCOVERED RANGES (by file)")
    print(horizontal_rule())
    total_uncovered_lines = _print_ranges(uncovered)
    print(f"\n📊 TOTAL UNCOVERED LINES: {total_uncovered_lines}")
    print()

    print("🎯 INTERSECTION: CHANGED BUT UNCOVERED")
    print(horizontal_rule())
    total_intersection_lines = 0
    if intersections:
        total_intersection_lines = _print_ranges(intersections)
        print(f"\n📊 TOTAL INTERSECTION LINES: {total_intersection_lines}")
    else:
        print("✅ No intersection found - all changed lines are covered!")
    print()

    _print_summary(changed, uncovered, intersections, total_changed_lines, total_intersection_lines)
    print("\n" + thick_horizontal_rule())


def main() -> None:
    """Run the coverage diff analysis."""
    parser = argparse.ArgumentParser(
        description="Coverage Diff Analysis Tool - Compare Git commits to find changed but uncovered lines",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent(
            """
            Examples:
              coverage-diff-analysis.py master
              coverage-diff-analysis.py bcce60036a98e08987669d0339c362dc893cae75 --quiet
              coverage-diff-analysis.py HEAD~5 -q
              coverage-diff-analysis.py master -q --ide-links

            Note: Analyzes changes from base to current working directory
                  (including staged/unstaged changes)
            """
        ),
    )
    parser.add_argument("base", help="Git commit to compare against (e.g., master, HEAD~1, commit hash)")
    parser.add_argument(
        "-q", "--quiet", action="store_true", help="Suppress verbose output and show only intersection results"
    )
    parser.add_argument(
        "--ide-links",
        action="store_true",
        help="Output in IDE-friendly clickable format (filename:line or filename:line-line)",
    )
    args = parser.parse_args()
    base: str = args.base
    quiet: bool = args.quiet

    # Verify we're in a git repository
    try:
        run_command(["git", "rev-parse", "--git-dir"], quiet=quiet)
    except subprocess.CalledProcessError:
        print("Error: Not in a Git repository.", file=sys.stderr)
        sys.exit(1)

    # Verify old commit exists
    try:
        run_command(["git", "rev-parse", "--verify", base], quiet=quiet)
    except subprocess.CalledProcessError:
        if not quiet:
            print(f"Error: Commit doesn't exist: {base}", file=sys.stderr)
        sys.exit(1)

    if not quiet:
        print("🚀 Starting coverage diff analysis...")

    # Get coverage data from current HEAD
    try:
        uncovered = get_uncovered_lines(quiet=quiet)
    except CoverageDiffError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    # Get changed lines between old commit and HEAD
    try:
        changed = get_changed_lines(base, quiet=quiet)
    except subprocess.CalledProcessError as e:
        print(f"Error: Failed to get changed lines: {e}", file=sys.stderr)
        sys.exit(1)

    intersections = find_intersections(changed, uncovered)
    print_analysis(changed, uncovered, intersections, base, quiet=quiet, ide_links=args.ide_links)

    if not quiet:
        print("✅ Analysis complete!")


if __name__ == "__main__":
    main()
