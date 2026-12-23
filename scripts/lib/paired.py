"""Classifying a change in elapsed time from paired measurements of a base and a candidate.

Each pair measures the base and the candidate back to back. Pairs come in rounds of two, the base first in one and the
candidate first in the other, so that a drift of the machine that is linear in time adds as much to the base as to the
candidate in each round.

The change of a pair is the logarithm of the ratio of the candidate's time to the base's. Their mean, with a Student's
t confidence interval, estimates the change. A case is slower or faster when the interval lies beyond the threshold,
within noise when it lies inside it, and inconclusive when the pairs or the time run out first. The interval is checked
after every round, and the confidence level of each check is raised so that, by the Bonferroni inequality, the checks
that the limit of pairs allows are wrong together with at most the error of the overall confidence level.
"""

import math
import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

# Iterations of the continued fraction of the incomplete beta function, and its precision.
MAX_ITERATIONS = 300
EPSILON = 1e-15
# Bisections of the quantile of the t distribution, enough for the precision of a float.
BISECTIONS = 200
# The fewest pairs that give a variance, and the size of a round.
ROUND = 2


class Verdict(StrEnum):
    """The classification of a case."""

    SLOWER = "slower"
    FASTER = "faster"
    NOISE = "within noise"
    INCONCLUSIVE = "inconclusive"


class Revision(StrEnum):
    """A revision measured in a pair."""

    BASE = "base"
    CANDIDATE = "candidate"


@dataclass(frozen=True)
class Policy:
    """When the pairs of a case are enough to classify it."""

    # The practical noise threshold, as a fraction of the base time.
    threshold: float = 0.02
    # The confidence level of a classification over all the checks of a case.
    confidence: float = 0.95
    # The pairs before the first check, and the most pairs of a case, both even.
    min_pairs: int = 4
    max_pairs: int = 12
    # The most seconds to spend on a case, after which it stops at the end of the current round.
    max_seconds: float = 600.0

    def __post_init__(self) -> None:
        """Check the policy."""
        if not 0 < self.threshold < 1:
            msg = f"threshold must be between 0 and 1, not {self.threshold}"
            raise ValueError(msg)
        if not 0 < self.confidence < 1:
            msg = f"confidence must be between 0 and 1, not {self.confidence}"
            raise ValueError(msg)
        if self.min_pairs < ROUND or self.min_pairs % ROUND or self.max_pairs % ROUND:
            msg = f"pairs must be even and at least {ROUND}, not {self.min_pairs} and {self.max_pairs}"
            raise ValueError(msg)
        if self.max_pairs < self.min_pairs:
            msg = f"min pairs {self.min_pairs} must not exceed max pairs {self.max_pairs}"
            raise ValueError(msg)
        if not 0 < self.max_seconds < math.inf:
            msg = f"max seconds must be positive and finite, not {self.max_seconds}"
            raise ValueError(msg)

    @property
    def checks(self) -> int:
        """Return the most checks of a case: one after each round from the minimum pairs to the maximum."""
        return (self.max_pairs - self.min_pairs) // ROUND + 1


@dataclass(frozen=True)
class Pair:
    """The times of a base and a candidate measured back to back, in the order given by which went first."""

    first: Revision
    base: float
    candidate: float

    @property
    def ratio(self) -> float:
        """Return the ratio of the candidate's time to the base's."""
        return self.candidate / self.base


@dataclass(frozen=True)
class Estimate:
    """The estimated change of a case, as fractions of the base time, and its classification, if any yet."""

    change: float
    low: float
    high: float
    confidence: float
    verdict: Verdict | None


@dataclass(frozen=True)
class Case:
    """The pairs of a case and their estimate."""

    name: str
    pairs: tuple[Pair, ...]
    estimate: Estimate


def betainc(a: float, b: float, x: float) -> float:
    """Return the regularized incomplete beta function I_x(a, b), by its continued fraction (modified Lentz)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    if x > (a + 1) / (a + b + 2):
        return 1.0 - betainc(b, a, 1.0 - x)
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x)) / a
    tiny = 1e-300
    c, d = 1.0, 1.0 - (a + b) * x / (a + 1)
    d = 1.0 / (d if abs(d) > tiny else tiny)
    result = d
    for m in range(1, MAX_ITERATIONS + 1):
        for numerator in (
            m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
            -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1)),
        ):
            d = 1.0 + numerator * d
            d = 1.0 / (d if abs(d) > tiny else tiny)
            c = 1.0 + numerator / c
            c = c if abs(c) > tiny else tiny
            result *= c * d
        if abs(c * d - 1.0) < EPSILON:
            break
    return front * result


def t_cdf(t: float, df: float) -> float:
    """Return the cumulative distribution function of Student's t distribution."""
    tail = 0.5 * betainc(df / 2, 0.5, df / (df + t * t))
    return 1.0 - tail if t > 0 else tail


def t_quantile(p: float, df: float) -> float:
    """Return the quantile of Student's t distribution for a probability above one half."""
    low, high = 0.0, 1.0
    while t_cdf(high, df) < p:
        low, high = high, high * 2
    for _ in range(BISECTIONS):
        mid = (low + high) / 2
        if mid in {low, high}:
            break
        low, high = (mid, high) if t_cdf(mid, df) < p else (low, mid)
    return (low + high) / 2


def estimate(pairs: Sequence[Pair], policy: Policy, *, final: bool = False) -> Estimate:
    """Estimate the change of a case from at least one round of pairs, and classify it, if its pairs are enough.

    Before the minimum pairs, and when the interval is neither beyond the threshold nor inside it, the verdict is None,
    unless the case is final or has the most pairs, and then it is inconclusive.
    """
    n = len(pairs)
    if n < ROUND:
        msg = f"an estimate needs at least {ROUND} pairs, not {n}"
        raise ValueError(msg)
    logs = [math.log(pair.ratio) for pair in pairs]
    mean = statistics.fmean(logs)
    level = 1 - (1 - policy.confidence) / policy.checks
    half = t_quantile(1 - (1 - level) / 2, n - 1) * statistics.stdev(logs) / math.sqrt(n)
    low, high = mean - half, mean + half
    # The threshold is a fraction of the base time either way, as the changes are reported.
    upper, lower = math.log1p(policy.threshold), math.log1p(-policy.threshold)
    verdict: Verdict | None = None
    if n >= policy.min_pairs:
        if low > upper:
            verdict = Verdict.SLOWER
        elif high < lower:
            verdict = Verdict.FASTER
        elif lower < low and high < upper:
            verdict = Verdict.NOISE
    if verdict is None and (final or n >= policy.max_pairs):
        verdict = Verdict.INCONCLUSIVE
    return Estimate(growth(mean), growth(low), growth(high), level, verdict)


def growth(log: float) -> float:
    """Return the change that the logarithm of a time ratio stands for, infinite beyond the range of floats."""
    try:
        return math.expm1(log)
    except OverflowError:
        return math.inf


def compare(
    name: str,
    measure: Callable[[Revision], float],
    policy: Policy,
    *,
    clock: Callable[[], float] = time.monotonic,
    report: Callable[[Case], None] = lambda _: None,
) -> Case:
    """Measure a case in rounds of two pairs until it is classified, and return it.

    The measure function runs one revision of the case and returns its time. The report function is called after each
    round, with the case so far.
    """
    pairs: list[Pair] = []
    start = clock()
    while True:
        for first, second in ((Revision.BASE, Revision.CANDIDATE), (Revision.CANDIDATE, Revision.BASE)):
            times = {first: measure(first)}
            times[second] = measure(second)
            pairs.append(Pair(first, times[Revision.BASE], times[Revision.CANDIDATE]))
        case = Case(name, tuple(pairs), estimate(pairs, policy, final=clock() - start >= policy.max_seconds))
        report(case)
        if case.estimate.verdict is not None:
            return case
