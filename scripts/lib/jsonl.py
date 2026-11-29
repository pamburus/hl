"""Reading JSON records, one per line, as printed by cargo and by jq."""

import json
from typing import Any


def records(text: str) -> list[Any]:
    """Return the JSON records of a text, one per line.

    Only LF ends a record: splitlines() would also split at U+2028 and others, which JSON strings may hold unescaped.
    """
    return [json.loads(line) for line in text.split("\n") if line]
