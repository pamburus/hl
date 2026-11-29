#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["orjson>=3.10"]
# ///
"""Writes random JSON log records, pretty-printed or one per line, to measure and check hl on large inputs.

Usage:
  generate-logs.py [--pretty PATH] [--jsonl PATH] [--size SIZE] [--seed N]

Both outputs hold the same records, so a comparison of the two shows only the effect of the layout. The records
differ in size and depth, and some string values hold braces, quotes and escaped line breaks. The same seed gives the
same output.
"""

import argparse
import random
import string
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import accumulate
from pathlib import Path
from typing import IO

import orjson
from lib.size import parse_size

START = datetime(2026, 1, 1, tzinfo=UTC)
# The longest time between two records, in microseconds.
MAX_STEP = 50_000

LOGGERS = ["http.server", "db.pool", "auth", "scheduler", "cache", "billing.worker", "grpc.client"]
WORDS = [
    "request",
    "response",
    "user",
    "session",
    "token",
    "retry",
    "timeout",
    "connect",
    "query",
    "cache",
    "miss",
    "hit",
    "order",
    "payment",
    "queue",
    "job",
]
# String values with braces, quotes and line breaks, which JSON writes escaped within the string.
TRICKY = [
    '{"nested": "json"}',
    "a } b { c",
    "}{",
    "  {",
    "line1\nline2\n  indented",
    "{\n  \n}",
    'quote " and \\ backslash',
    "tab\there",
]
TRICKY_SHARE = 0.08


class Weighted[T]:
    """Items to draw at random, each as often as its weight tells."""

    def __init__(self, weights: dict[T, int]) -> None:
        """Take the items with their weights."""
        self.items = list(weights)
        # Accumulated once, rather than by every draw.
        self.cum_weights = list(accumulate(weights.values()))

    def pick(self, rnd: random.Random) -> T:
        """Return an item drawn at random."""
        return rnd.choices(self.items, cum_weights=self.cum_weights)[0]


@dataclass(frozen=True)
class Shape:
    """A kind of record: how many fields it has after the common ones, and how deep they nest."""

    fields: tuple[int, int]
    depth: int


LEVELS = Weighted({"debug": 2, "info": 6, "warn": 1, "error": 1})
# Kinds of values; objects and arrays nest, the rest are scalars.
SCALAR_KINDS = {"string": 27, "int": 20, "float": 10, "bool": 8, "null": 7}
SCALARS = Weighted(SCALAR_KINDS)
VALUES = Weighted({"object": 18, "array": 10} | SCALAR_KINDS)
# Mostly small records of a few hundred bytes, and a few large ones of tens of KiB.
SHAPES = Weighted(
    {
        Shape((0, 4), 1): 55,
        Shape((4, 14), 3): 35,
        Shape((14, 40), 4): 9,
        Shape((60, 200), 5): 1,
    }
)


class Generator:
    """Makes random records from a seed."""

    def __init__(self, seed: int) -> None:
        """Start the records with `seed`."""
        self.rnd = random.Random(seed)  # noqa: S311 # Test data, not for security.
        self.ts = START

    def text(self, lo: int, hi: int) -> str:
        """Return a few words, or one of the tricky strings."""
        if self.rnd.random() < TRICKY_SHARE:
            return self.rnd.choice(TRICKY)
        return " ".join(self.rnd.choices(WORDS, k=self.rnd.randint(lo, hi)))

    def key(self) -> str:
        """Return a field name."""
        suffix = "".join(self.rnd.choices(string.ascii_lowercase, k=self.rnd.randint(1, 6)))
        return f"{self.rnd.choice(WORDS)}_{suffix}"

    def value(self, depth: int) -> object:
        """Return a random value, which nests objects and arrays down to `depth` levels."""
        kind = (VALUES if depth > 0 else SCALARS).pick(self.rnd)
        match kind:
            case "object":
                return self.make_object(depth, self.rnd.randint(1, 6))
            case "array":
                return self.make_array(depth)
            case _:
                return self.scalar(kind)

    def scalar(self, kind: str) -> object:
        """Return a random value of a kind of `SCALARS`."""
        match kind:
            case "string":
                return self.text(1, 8)
            case "int":
                return self.rnd.randint(-(10**6), 10**9)
            case "float":
                return round(self.rnd.uniform(-1e4, 1e4), 4)
            case "bool":
                return self.rnd.choice((True, False))
            case "null":
                return None
            case _:
                msg = f"unknown kind of value: {kind}"
                raise ValueError(msg)

    def make_object(self, depth: int, fields: int) -> dict[str, object]:
        """Return an object of `fields` random fields, which nest down to `depth` - 1 levels."""
        obj: dict[str, object] = {}
        # Draw again on a repeated key, so that the object has all its fields.
        while len(obj) < fields:
            obj[self.key()] = self.value(depth - 1)
        return obj

    def make_array(self, depth: int) -> list[object]:
        """Return an array of random values, which nest down to `depth` - 1 levels."""
        return [self.value(depth - 1) for _ in range(self.rnd.randint(0, 6))]

    def record(self) -> dict[str, object]:
        """Return the next record, with a timestamp after that of the one before."""
        shape = SHAPES.pick(self.rnd)
        record: dict[str, object] = {
            "ts": self.ts.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "level": LEVELS.pick(self.rnd),
            "logger": self.rnd.choice(LOGGERS),
            "msg": self.text(2, 14),
        }
        record.update(self.make_object(shape.depth + 1, self.rnd.randint(*shape.fields)))
        self.ts += timedelta(microseconds=self.rnd.randint(1, MAX_STEP))
        return record


def size(s: str) -> int:
    """Return a size given on the command line, in bytes."""
    try:
        return parse_size(s)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def same_file(a: Path, b: Path) -> bool:
    """Return whether two paths name the same file, also through a hard link."""
    return a.resolve() == b.resolve() or (a.exists() and b.exists() and a.samefile(b))


def parse_args() -> argparse.Namespace:
    """Parse the command line."""
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--pretty", type=Path, help="file for the records pretty-printed with an indent of 2")
    p.add_argument("--jsonl", type=Path, help="file for the records one per line")
    p.add_argument(
        "--size",
        type=size,
        default="64MiB",
        help="stop once an output reaches this size, in bytes, KiB, MiB or GiB (default: 64MiB)",
    )
    p.add_argument("--seed", type=int, default=1, help="seed of the records (default: 1)")
    opts = p.parse_args()
    if opts.pretty is None and opts.jsonl is None:
        p.error("give --pretty, --jsonl or both")
    if opts.pretty and opts.jsonl and same_file(opts.pretty, opts.jsonl):
        p.error("give --pretty and --jsonl different files")
    return opts


def main() -> None:
    """Write the records."""
    opts = parse_args()
    # The pretty-printed output comes first, as it is the larger one, which `--size` limits.
    outputs: list[tuple[IO[bytes], int]] = []
    with ExitStack() as stack:
        if opts.pretty:
            outputs.append(
                (stack.enter_context(opts.pretty.open("wb")), orjson.OPT_INDENT_2 | orjson.OPT_APPEND_NEWLINE)
            )
        if opts.jsonl:
            outputs.append((stack.enter_context(opts.jsonl.open("wb")), orjson.OPT_APPEND_NEWLINE))
        gen = Generator(opts.seed)
        written = 0
        count = 0
        while written < opts.size:
            record = gen.record()
            sizes = [out.write(orjson.dumps(record, option=opt)) for out, opt in outputs]
            written += sizes[0]
            count += 1
    print(f"{count} records", file=sys.stderr)


if __name__ == "__main__":
    main()
