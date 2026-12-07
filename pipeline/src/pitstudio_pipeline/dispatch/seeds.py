# ruff: noqa: E501
"""The pre-registered test seeds and the seed-leak guard (FR-007-28).

Test seed i is the first 8 bytes of SHA-256("pitstudio/a1/test/" + i) read big-endian and shifted right by one bit, so it lies in
[0, 2^63). The spec does not state the byte order; big-endian is the reading the test of T-007-053 recomputes. The seeds are committed
in the evaluation recipe before any training run.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence

from ..haulage.errors import SeedLeak

MIN_TEST_SEEDS = 30


def test_seeds(n: int = 30) -> list[int]:  # noqa: PT028
    """The first n pre-registered test seeds (n >= 30)."""
    if isinstance(n, bool) or not isinstance(n, int):
        raise TypeError(f"the number of test seeds must be an integer, got {n!r}")
    if n < MIN_TEST_SEEDS:
        raise ValueError(f"at least {MIN_TEST_SEEDS} test seeds are pre-registered, got {n}")
    return [
        int.from_bytes(hashlib.sha256(f"pitstudio/a1/test/{i}".encode()).digest()[:8], "big") >> 1 for i in range(n)
    ]


test_seeds.__test__ = False  # not a pytest test: the name is the spec's


def check_seed_leak(train_seeds: Iterable[int], val_seeds: Iterable[int], tests: Sequence[int]) -> None:
    """Raise SeedLeak naming every training or validation seed that is a test seed."""
    held = set(tests)
    hits = [("training", s) for s in train_seeds if s in held] + [("validation", s) for s in val_seeds if s in held]
    if hits:
        raise SeedLeak(hits)
