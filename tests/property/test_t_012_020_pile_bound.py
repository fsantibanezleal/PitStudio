"""T-012-020 - P-012-12, FR-012-10: the PSD bound holds at every class boundary for every valid parameter set.

Oracle: the closed-form truncated Swebrec passing function written out in this file, and the bound v_max / V_real
(spec 012 FR-012-10, plan 012 test strategy). The generator is exercised on x_max 0.2-3 m, x50 / x_max 0.05-0.8,
b 0.5-5 and a volume giving 2,000-50,000 fragments (P-012-12). Example count: `property_tests.ci_examples_per_test`
of specs/000-foundation/thresholds.yaml (capped at 40 here: a pile of 50,000 fragments is a large example).
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest
import yaml
from hypothesis import given, settings
from hypothesis import strategies as st

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))

from pitstudio_pipeline.fragmentation import pile  # noqa: E402

EXAMPLES = min(
    40,
    yaml.safe_load((ROOT / "specs" / "000-foundation" / "thresholds.yaml").read_text(encoding="utf-8"))[
        "property_tests"
    ]["ci_examples_per_test"],
)


def _truncated(x, x50, x_max, x_min, b):
    s = lambda t: 1.0 / (1.0 + (np.log(x_max / t) / math.log(x_max / x50)) ** b)  # noqa: E731
    return (s(x) - s(x_min)) / (s(x_max) - s(x_min))


@pytest.mark.req("P-012-12")
@settings(max_examples=EXAMPLES, deadline=None)
@given(
    x_max=st.floats(0.2, 3.0),
    ratio=st.floats(0.05, 0.8),
    min_ratio=st.floats(0.1, 0.9),
    b=st.floats(0.5, 5.0),
    n_target=st.integers(2_000, 50_000),
    seed=st.integers(0, 2**32 - 1),
)
def test_bound_holds_at_every_class_boundary(x_max, ratio, min_ratio, b, n_target, seed) -> None:
    x50 = ratio * x_max
    x_min = min_ratio * x50
    volume = n_target / pile.expected_fragment_count(x50=x50, x_max=x_max, x_min=x_min, b=b, volume=1.0)
    t = pile.generate_pile(x50=x50, x_max=x_max, x_min=x_min, b=b, volume=volume, seed=seed)
    edges = pile.class_edges(x_min, x_max)
    target = _truncated(edges[1:], x50, x_max, x_min, b)
    realised = pile.realised_passing(t)
    bound = t.v_max / t.v_real
    assert np.all(np.abs(realised - target) <= bound), (np.abs(realised - target).max(), bound)
    assert t.v_real >= volume
