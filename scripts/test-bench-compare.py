#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Test how bench-compare classifies paired timings and what it reports."""

import argparse
import json
import math
import random
import re
import runpy
import sys
import tempfile
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lib.paired import Case, Estimate, Pair, Policy, Revision, Verdict, compare, estimate, t_quantile

SCRIPT = runpy.run_path(str(Path(__file__).with_name("bench-compare.py")))
# Spelled out, so that the tests do not depend on the defaults.
POLICY = Policy(threshold=0.02, confidence=0.95, min_pairs=4, max_pairs=12, max_seconds=1e9)
BASE_TIME = 100.0
SEED = 2518
COUNT = 1_000_000
# The criterion options of every run in the comparisons of fake builds.
CRITERION = ("--warm-up-time=1",)


def expect(actual: object, expected: object, what: str = "value") -> None:
    """Fail with both values when they differ."""
    if actual != expected:
        msg = f"Expected {what} {expected!r}, got {actual!r}"
        raise AssertionError(msg)


def expect_near(actual: float, expected: float, tolerance: float, what: str = "value") -> None:
    """Fail with both values when they differ by more than a tolerance."""
    if not abs(actual - expected) <= tolerance:
        msg = f"Expected {what} {expected!r} within {tolerance}, got {actual!r}"
        raise AssertionError(msg)


def expect_true(condition: object, what: str) -> None:
    """Fail when a condition does not hold."""
    if not condition:
        msg = f"Expected {what}"
        raise AssertionError(msg)


def noisy(factor: float, noise: float, seed: int = SEED) -> Callable[[Revision], float]:
    """Return a measure function: the base takes BASE_TIME, the candidate factor times that, with relative noise."""
    rng = random.Random(seed)  # noqa: S311 # Test data, not for security.

    def measure(revision: Revision) -> float:
        time = BASE_TIME * (factor if revision is Revision.CANDIDATE else 1.0)
        return time * (1 + rng.gauss(0, noise))

    return measure


def drifting(step: float) -> Callable[[Revision], float]:
    """Return a measure function of identical revisions, each measurement slower than the last by a step."""
    count = iter(range(COUNT))

    def measure(_: Revision) -> float:
        return BASE_TIME * (1 + step * next(count))

    return measure


def clock(step: float) -> Callable[[], float]:
    """Return a fake clock that advances by a step at each reading."""
    ticks = iter(range(COUNT))
    return lambda: step * next(ticks)


def classify(measure: Callable[[Revision], float], policy: Policy = POLICY, ticks: float = 0.0) -> Case:
    """Compare a case with a clock that advances by ticks at each reading, and return it."""
    return compare("case", measure, policy, clock=clock(ticks))


class StopRunError(Exception):
    """A benchmark run that stops the comparison."""


def run_compare(
    listing: dict[str, list[str]],
    measure: Callable[[SimpleNamespace, list[str], str], float],
    out: Path,
    selected: str | None = "x",
    **patches: object,
) -> list[str | None]:
    """Compare fake builds that list the given benchmarks into an output directory, and return the listing filters.

    Each run has the criterion options of CRITERION, and the patches replace more functions.
    """
    selections: list[str | None] = []

    def cases(build: SimpleNamespace, selection: str | None) -> list[str]:
        selections.append(selection)
        return listing[build.rev]

    compare_all = SCRIPT["compare"]
    opts = SimpleNamespace(filter=selected, criterion=list(CRITERION), output=out)
    fakes = {"cases": cases, "measure": measure, **patches}
    with patch.dict(compare_all.__globals__, fakes), redirect_stdout(StringIO()):
        compare_all(SimpleNamespace(rev="base"), SimpleNamespace(rev="candidate"), "abc", opts, POLICY)
    return selections


def test_t_quantile() -> None:
    """The quantiles match the published tables of Student's t distribution."""
    for p, df, expected in (
        (0.975, 1, 12.7062),
        (0.975, 4, 2.7764),
        (0.995, 10, 3.1693),
        (0.9995, 3, 12.9240),
        (0.975, 1000, 1.9623),
    ):
        expect_near(t_quantile(p, df), expected, 5e-4, f"t quantile {p} with {df} degrees of freedom")


def test_policy_rejects_invalid_limits() -> None:
    """Rounds give an even number of pairs, so the limits are even, the threshold a fraction, and the time finite."""
    invalid = (
        {"min_pairs": 3},
        {"max_pairs": 11},
        {"min_pairs": 6, "max_pairs": 4},
        {"threshold": 0.0},
        {"max_seconds": math.inf},
        {"max_seconds": math.nan},
    )
    for kwargs in invalid:
        try:
            Policy(**kwargs)
        except ValueError:
            continue
        msg = f"Policy accepted {kwargs}"
        raise AssertionError(msg)


def test_known_slowdown() -> None:
    """A candidate 10% slower is classified as slower, with its change and interval around it."""
    case = classify(noisy(1.10, 0.01))
    expect(case.estimate.verdict, Verdict.SLOWER, "verdict")
    expect_near(case.estimate.change, 0.10, 0.01, "change")
    est = case.estimate
    expect_true(est.low < est.change < est.high, "the change inside its interval")


def test_known_speedup() -> None:
    """A candidate 10% faster is classified as faster, with a negative change."""
    case = classify(noisy(0.90, 0.01))
    expect(case.estimate.verdict, Verdict.FASTER, "verdict")
    expect_near(case.estimate.change, -0.10, 0.01, "change")


def test_small_change_beyond_threshold() -> None:
    """A change of 4% with little noise is beyond a threshold of 2%."""
    expect(classify(noisy(1.04, 0.002)).estimate.verdict, Verdict.SLOWER, "verdict")


def test_unchanged() -> None:
    """Identical revisions with little noise are within noise, before the most pairs."""
    case = classify(noisy(1.0, 0.003))
    expect(case.estimate.verdict, Verdict.NOISE, "verdict")
    expect_true(len(case.pairs) < POLICY.max_pairs, "an early stop")


def test_noisy() -> None:
    """Measurements too noisy to classify are inconclusive at the most pairs."""
    case = classify(noisy(1.0, 0.2))
    expect(case.estimate.verdict, Verdict.INCONCLUSIVE, "verdict")
    expect(len(case.pairs), POLICY.max_pairs, "pairs")


def test_change_near_threshold() -> None:
    """A change at the threshold is neither beyond it nor within it, so it is inconclusive."""
    expect(classify(noisy(1.02, 0.01)).estimate.verdict, Verdict.INCONCLUSIVE, "verdict")


def test_threshold_is_a_fraction_of_the_base() -> None:
    """The threshold is a fraction of the base time for both slower and faster cases, as the changes are reported."""

    def steady(ratio: float) -> Verdict | None:
        pairs = [Pair(Revision.BASE, BASE_TIME, BASE_TIME * ratio)] * POLICY.min_pairs
        return estimate(pairs, POLICY).verdict

    expect(steady(0.9803), Verdict.NOISE, "verdict of a steady change of -1.97%")
    expect(steady(0.9797), Verdict.FASTER, "verdict of a steady change of -2.03%")
    expect(steady(1.0197), Verdict.NOISE, "verdict of a steady change of +1.97%")
    expect(steady(1.0203), Verdict.SLOWER, "verdict of a steady change of +2.03%")


def test_wide_interval_is_infinite() -> None:
    """An interval too wide for floats, possible with many checks, is infinite, and the comparison goes on."""
    policy = Policy(threshold=0.02, confidence=0.95, min_pairs=4, max_pairs=1000, max_seconds=1e9)
    pairs = [Pair(Revision.BASE, BASE_TIME, BASE_TIME * 0.7), Pair(Revision.CANDIDATE, BASE_TIME, BASE_TIME * 1.3)]
    est = estimate(pairs, policy)
    expect(est.high, math.inf, "upper end of the interval")
    expect(est.verdict, None, "verdict before the minimum pairs")


def test_drift_is_not_a_change() -> None:
    """Timings that grow steadily with each run do not make identical revisions look slower."""
    case = classify(drifting(0.01))
    expect(case.estimate.verdict, Verdict.NOISE, "verdict")
    expect_near(case.estimate.change, 0.0, 0.002, "change")


def test_drift_between_suites() -> None:
    """The same drift would look like a slowdown with all the base runs before all the candidate runs."""
    measure = drifting(0.01)
    base = [measure(Revision.BASE) for _ in range(POLICY.max_pairs)]
    pairs = [Pair(Revision.BASE, time, measure(Revision.CANDIDATE)) for time in base]
    expect(estimate(pairs, POLICY).verdict, Verdict.SLOWER, "verdict")


def test_order_alternates() -> None:
    """Each round measures the base first in one pair and the candidate first in the other."""
    order: list[Revision] = []

    def measure(revision: Revision) -> float:
        order.append(revision)
        return BASE_TIME

    case = classify(measure)
    rounds = len(case.pairs) // 2
    b, c = Revision.BASE, Revision.CANDIDATE
    expect(order, [b, c, c, b] * rounds, "order of the runs")
    expect([p.first for p in case.pairs], [b, c] * rounds, "first revisions")


def test_time_limit() -> None:
    """A case that runs out of time is inconclusive before the most pairs."""
    policy = Policy(min_pairs=4, max_pairs=40, max_seconds=10)
    case = classify(noisy(1.0, 0.2), policy, ticks=4)
    expect(case.estimate.verdict, Verdict.INCONCLUSIVE, "verdict")
    expect(len(case.pairs), 6, "pairs")


def test_level_covers_checks() -> None:
    """Each check runs at a level that keeps the overall error within the confidence level."""
    case = classify(noisy(1.0, 0.003))
    expect_near(case.estimate.confidence, 1 - 0.05 / POLICY.checks, 1e-12, "level")


def kinds() -> dict[str, Case]:
    """Return one classified case of each kind, by name."""
    cases = {
        "slow": noisy(1.10, 0.01),
        "same": noisy(1.0, 0.003),
        "fast": noisy(0.90, 0.01),
        "noisy": noisy(1.0, 0.2),
    }
    return {name: compare(name, measure, POLICY) for name, measure in cases.items()}


def test_report_lists_only_changes() -> None:
    """The report has one signed percentage with two decimals for each change beyond the threshold."""
    text = SCRIPT["report"]("abc", POLICY, list(kinds().values()), 4)
    rows = dict(re.findall(r"^\| (\S+) \| `([^`]+)` \|$", text, re.MULTILINE))
    changes = {name: value for value, name in rows.items()}
    expect(sorted(changes), ["fast", "slow"], "reported cases")
    expect_true(re.fullmatch(r"\+\d+\.\d\d%", changes["slow"]), f"a positive percentage, not {changes['slow']}")
    expect_true(re.fullmatch(r"-\d+\.\d\d%", changes["fast"]), f"a negative percentage, not {changes['fast']}")
    expect_true("2.00%" in text, "the threshold in the report")
    expect_true(
        "Classified: 1 slower, 1 faster, 1 within noise, 1 inconclusive." in text, f"the classifications in {text!r}"
    )


def test_report_without_changes() -> None:
    """A report without changes says so, and still counts the inconclusive benchmarks."""
    noise = noisy(1.0, 0.2)

    def measure(build: SimpleNamespace, _args: list[str], _name: str) -> float:
        return noise(Revision(build.rev))

    with tempfile.TemporaryDirectory() as out:
        run_compare({"base": ["a"], "candidate": ["a"]}, measure, Path(out))
        text = (Path(out) / "report.md").read_text(encoding="utf-8")
    expect_true("No changes." in text, f"no changes reported in {text!r}")
    expect_true("0 within noise, 1 inconclusive." in text, f"the inconclusive benchmark counted in {text!r}")


def test_summary_lists_omitted() -> None:
    """The summary lists the cases the report leaves out, with their classification."""
    text = SCRIPT["summary"](list(kinds().values()))
    expect(
        re.findall(r"^(within noise|inconclusive): (\d+)$", text, re.MULTILINE),
        [("within noise", "1"), ("inconclusive", "1")],
        "counts",
    )
    names = re.findall(r"^  [+-]\d+\.\d\d% \[\S+, \S+\] (\S+)$", text, re.MULTILINE)
    expect(names, ["same", "noisy"], "omitted cases")


def test_details_keep_everything() -> None:
    """The details keep every case with its classification, estimate and timings."""
    cases = kinds()
    only = {"base": ["gone"], "candidate": ["new"]}
    data = json.loads(json.dumps(SCRIPT["details"]("abc", POLICY, list(cases.values()), len(cases), only)))
    expect(data["only_in_base"], ["gone"], "cases only in the base")
    expect(data["only_in_candidate"], ["new"], "cases only in the candidate")
    entries = {entry["name"]: entry for entry in data["cases"]}
    expect(entries["noisy"]["verdict"], "inconclusive", "verdict of the noisy case")
    expect(entries["same"]["verdict"], "within noise", "verdict of the unchanged case")
    for name, case in cases.items():
        entry = entries[name]
        expect(entry["pairs"], len(case.pairs), f"pairs of {name}")
        expect_true(entry["low"] <= entry["high"], f"an interval of {name}")
        expect([t["first"] for t in entry["timings"]], [p.first for p in case.pairs], f"order of {name}")
        ratios = [t["ratio"] for t in entry["timings"]]
        expect_true(all(map(math.isclose, ratios, [p.ratio for p in case.pairs])), f"ratios of {name}")


def test_details_are_json_without_infinity() -> None:
    """An infinite end of an interval is null in the details, which stay valid JSON."""
    pairs = (Pair(Revision.BASE, BASE_TIME, BASE_TIME), Pair(Revision.CANDIDATE, BASE_TIME, BASE_TIME))
    wide = Case("wide", pairs, Estimate(0.0, -1.0, math.inf, 0.99, Verdict.INCONCLUSIVE))
    data = SCRIPT["details"]("abc", POLICY, [wide], 1, {"base": [], "candidate": []})
    entry = json.loads(json.dumps(data, allow_nan=False))["cases"][0]
    expect(entry["high"], None, "upper end of the interval")
    expect(entry["low"], -1.0, "lower end of the interval")


def test_matches_by_name() -> None:
    """Only benchmarks both builds list are measured, and the others are reported apart."""
    measured: list[str] = []

    def measure(_build: SimpleNamespace, args: list[str], name: str) -> float:
        expect(args, list(CRITERION), "options of a run")
        measured.append(name)
        return BASE_TIME

    with tempfile.TemporaryDirectory() as out:
        listing = {"base": ["a", "gone", "b"], "candidate": ["b", "new", "a"]}
        selections = run_compare(listing, measure, Path(out))
        data = json.loads((Path(out) / "details.json").read_text(encoding="utf-8"))
        text = (Path(out) / "report.md").read_text(encoding="utf-8")
    expect(selections, ["x"] * 2, "listing filters")
    expect(measured[: POLICY.min_pairs * 2], ["b"] * POLICY.min_pairs * 2, "one case at a time")
    expect(set(measured), {"a", "b"}, "measured cases")
    expect(data["only_in_base"], ["gone"], "cases only in the base")
    expect(data["only_in_candidate"], ["new"], "cases only in the candidate")
    expect([c["name"] for c in data["cases"]], ["b", "a"], "compared cases")
    expect(data["planned"], 2, "planned cases")
    expect_true(data["complete"] is True, "a complete comparison")
    expect_true("Compared 2 of 2 benchmarks." in text, f"the count of compared benchmarks in {text!r}")
    expect_true("incomplete" not in text.lower(), "a complete report")


def test_listing() -> None:
    """The listing is in the terse format, with the filter after --, and only its benchmark lines are names."""
    calls: list[tuple[str, ...]] = []
    output = "x/a: benchmark\nnot a benchmark\nx/b: benchmark\n"

    def run(_build: SimpleNamespace, *args: str) -> str:
        calls.append(args)
        return output

    cases = SCRIPT["cases"]
    with patch.dict(cases.__globals__, {"run": run}):
        expect(cases(SimpleNamespace(), "-x"), ["x/a", "x/b"], "names")
        cases(SimpleNamespace(), "")
    expect(calls, [("--list", "--format=terse", "--", "-x"), ("--list", "--format=terse", "--")], "listing arguments")


def parse(*args: str) -> argparse.Namespace:
    """Parse a command line of the script, and return its options."""
    with patch.object(sys, "argv", ["bench-compare.py", *args]):
        opts: argparse.Namespace
        opts, _ = SCRIPT["parse"]()
    return opts


def test_filter_and_run_options() -> None:
    """The filter is positional, and the run options, with criterion's names, go to criterion only when given."""
    opts = parse()
    expect((opts.filter, opts.criterion), (SCRIPT["PIPELINE"], []), "filter and run options by default")
    expect(parse("--all").filter, "", "filter of every benchmark")
    opts = parse("x", "--warm-up-time", "1", "--measurement-time", "2.5", "--sample-size", "10")
    expect(opts.filter, "x", "filter")
    expect(opts.criterion, ["--warm-up-time=1.0", "--measurement-time=2.5", "--sample-size=10"], "options of a run")
    opts = parse("--warm-up-time", "0.1234567", "--sample-size", "1000000")
    expect(opts.criterion, ["--warm-up-time=0.1234567", "--sample-size=1000000"], "options of a run in full")
    opts = parse("--warm-up-time", "1e-9", "--sample-size", str(2 * sys.maxsize + 1))
    expect(
        opts.criterion,
        ["--warm-up-time=1e-09", f"--sample-size={2 * sys.maxsize + 1}"],
        "options at criterion's limits",
    )
    expect(parse("--", "-x").filter, "-x", "filter after --")


def test_other_arguments_fail() -> None:
    """Other criterion arguments, a second filter and values criterion does not take fail before anything runs."""
    invalid = (
        ["x", "y"],
        ["--all", "x"],
        ["--exact", "x"],
        ["--noise-threshold", "0.05"],
        ["--warm-up-time", "0"],
        ["--measurement-time", "inf"],
        ["--sample-size", "9"],
        # Criterion keeps times as whole nanoseconds that fit 64 bits of seconds, and sample sizes in a usize.
        ["--warm-up-time", "1e-10"],
        ["--measurement-time", "1e20"],
        ["--sample-size", str(2 * sys.maxsize + 2)],
    )
    for args in invalid:
        try:
            with redirect_stderr(StringIO()):
                parse(*args)
        except SystemExit as error:
            expect(error.code, 2, f"exit code with {args}")
        else:
            msg = f"The command line {args} was accepted"
            raise AssertionError(msg)


def test_earlier_report_is_removed() -> None:
    """A run stopped before its first report leaves no report of an earlier run beside its own details."""
    write = SCRIPT["write"]

    def failing(out: Path, name: str, text: str) -> None:
        if name == "report.md":
            raise StopRunError
        write(out, name, text)

    def measure(_build: SimpleNamespace, _args: list[str], _name: str) -> float:
        return BASE_TIME

    with tempfile.TemporaryDirectory() as out:
        (Path(out) / "report.md").write_text("# Complete report of an earlier run\n", encoding="utf-8")
        (Path(out) / "details.json").write_text("{}\n", encoding="utf-8")
        try:
            run_compare({"base": ["a"], "candidate": ["a"]}, measure, Path(out), write=failing)
        except StopRunError:
            pass
        else:
            msg = "The comparison did not stop"
            raise AssertionError(msg)
        expect_true(not (Path(out) / "report.md").exists(), "no report of the earlier run")


def test_interrupted_report_is_incomplete() -> None:
    """A comparison stopped partway leaves a report and details that say so."""
    calls = iter(range(COUNT))

    def measure(_build: SimpleNamespace, _args: list[str], _name: str) -> float:
        if next(calls) == POLICY.min_pairs * 2:
            raise StopRunError
        return BASE_TIME

    with tempfile.TemporaryDirectory() as out:
        try:
            run_compare({"base": ["a", "b"], "candidate": ["a", "b"]}, measure, Path(out))
        except StopRunError:
            pass
        else:
            msg = "The comparison did not stop"
            raise AssertionError(msg)
        data = json.loads((Path(out) / "details.json").read_text(encoding="utf-8"))
        text = (Path(out) / "report.md").read_text(encoding="utf-8")
    expect_true(data.get("complete") is False, "an incomplete comparison")
    expect([c["name"] for c in data["cases"]], ["a"], "compared cases")
    expect_true("incomplete" in text.lower(), f"an incomplete report, not {text!r}")
    expect_true("Compared 1 of 2 benchmarks." in text, f"the count of compared benchmarks in {text!r}")


def test_loads_without_fcntl() -> None:
    """The script and its modules load where fcntl does not exist, as on Windows, so that its tests run there too."""
    with (
        patch.dict(sys.modules, {"fcntl": None, "msvcrt": SimpleNamespace()}),
        patch.object(sys, "platform", "win32"),
    ):
        # The modules are loaded already, and would not be imported again.
        for name in [name for name in sys.modules if name.partition(".")[0] == "lib"]:
            del sys.modules[name]
        runpy.run_path(str(Path(__file__).with_name("bench-compare.py")))


def test_second_run_in_the_clone_fails() -> None:
    """A comparison fails right away while another one holds the lock of the clone, through the portable lock."""
    run = SCRIPT["main"]
    worktree = run.__globals__["worktree"]
    with tempfile.TemporaryDirectory() as common:
        lock = Path(common) / run.__globals__["LOCK"]
        fakes = {"parse": lambda: (SimpleNamespace(base="x"), POLICY)}
        with (
            worktree.locked(lock),
            patch.dict(run.__globals__, fakes),
            patch.object(worktree, "common_dir", lambda: Path(common)),
        ):
            try:
                run()
            except SystemExit as error:
                expect(error.code, "another bench-compare is running in this clone", "exit")
            else:
                msg = "The second comparison ran"
                raise AssertionError(msg)


def test_nothing_to_compare_fails() -> None:
    """A comparison without benchmarks both builds have fails, and leaves no report."""

    def measure(_build: SimpleNamespace, _args: list[str], _name: str) -> float:
        return BASE_TIME

    with tempfile.TemporaryDirectory() as out:
        try:
            run_compare({"base": ["gone"], "candidate": ["new"]}, measure, Path(out))
        except SystemExit as error:
            expect_true(error.code not in {0, None}, f"a failure, not exit code {error.code!r}")
        else:
            msg = "The comparison succeeded without benchmarks"
            raise AssertionError(msg)
        expect(sorted(p.name for p in Path(out).iterdir()), [], "files in the output directory")


def main() -> None:
    """Run the tests named on the command line, or all of them."""
    tests = {key: test for key, test in globals().items() if key.startswith("test_") and callable(test)}
    for name in sys.argv[1:] or tests:
        tests[name]()
    print("ok")


if __name__ == "__main__":
    main()
