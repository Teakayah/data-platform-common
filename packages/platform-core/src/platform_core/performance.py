"""Low-cardinality performance events for the platform log collector."""
from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from enum import StrEnum
from time import perf_counter


class Operation(StrEnum):
    PORTAL_SEARCH = "portal.search"
    WORKSPACE_ACCESS = "portal.workspace_access"
    DICTIONARY_ACCESS = "dictionary.workspace_access"
    DICTIONARY_SEARCH = "dictionary.search"
    SUGGEST = "dictionary.suggest"
    RANK = "dictionary.rank"


@dataclass(slots=True)
class Measurement:
    items: int = 0
    response_bytes: int = 0
    failed: bool = False


@contextmanager
def measure(operation: Operation) -> Iterator[Measurement]:
    """Emit one JSON line per operation. Never include exception text or user data."""
    sample = Measurement()
    start = perf_counter()
    try:
        yield sample
    except BaseException:
        sample.failed = True
        raise
    finally:
        try:
            event = dict(event="platform.performance.v1", operation=operation.value,
                         duration_ms=round((perf_counter() - start) * 1000, 3), **asdict(sample))
            print(json.dumps(event, separators=(",", ":")), flush=True)
        except (OSError, ValueError):
            pass  # A closed log sink must not break a request.
