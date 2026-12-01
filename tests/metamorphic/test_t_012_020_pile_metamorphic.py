"""T-012-020 - P-012-09, P-012-10, P-012-11, P-017 (P-012-17): metamorphic relations of the pile generator.

Oracles: the invariants themselves (scaling, density invariance, monotonicity in x50, the quantile Q-1 of spec 012
section 7 under a smaller fragment and under a permutation of the table). Example count:
`property_tests.ci_examples_per_test` of specs/000-foundation/thresholds.yaml (capped at 30).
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
    30,
    yaml.safe_load((ROOT / "specs" / "000-foundation" / "thresholds.yaml").read_text(encoding="utf-8"))[
        "property_tests"
    ]["ci_examples_per_test"],
)


def _params(ratio: float, min_ratio: float, b: float, n_target: int, x_max: float = 0.4):
    x50 = ratio * x_max
    x_min = min_ratio * x50
    volume = n_target / pile.expected_fragment_count(x50=x50, x_max=x_max, x_min=x_min, b=b, volume=1.0)
    return {"x50": x50, "x_max": x_max, "x_min": x_min, "b": b, "volume": volume}


valid = {
    "ratio": st.floats(0.1, 0.7),
    "min_ratio": st.floats(0.2, 0.8),
    "b": st.floats(0.7, 4.0),
    "n_target": st.integers(300, 3000),
    "seed": st.integers(0, 2**32 - 1),
}


@pytest.mark.req("P-012-09")
@settings(max_examples=EXAMPLES, deadline=None)
@given(**valid, k=st.floats(1e-2, 1e2))
def test_scaling_multiplies_every_size_and_keeps_the_volume_fractions(ratio, min_ratio, b, n_target, seed, k) -> None:
    p = _params(ratio, min_ratio, b, n_target, x_max=0.1)  # k up to 100 keeps x_max within the contract's 10 m
    base = pile.generate_pile(**p, seed=seed)
    scaled = pile.generate_pile(
        x50=p["x50"] * k, x_max=p["x_max"] * k, x_min=p["x_min"] * k, b=b, volume=p["volume"] * k**3, seed=seed
    )
    assert scaled.count == base.count
    assert np.allclose(scaled.size_m, base.size_m * k, rtol=1e-12, atol=0.0)
    assert np.array_equal(scaled.class_index, base.class_index)
    assert np.allclose(pile.realised_passing(scaled), pile.realised_passing(base), rtol=1e-12, atol=1e-13)


@pytest.mark.req("P-012-10")
@settings(max_examples=EXAMPLES, deadline=None)
@given(**valid, density=st.floats(1500.0, 4000.0))
def test_density_scales_masses_only(ratio, min_ratio, b, n_target, seed, density) -> None:
    p = _params(ratio, min_ratio, b, n_target)
    a = pile.generate_pile(**p, seed=seed, density=2650.0)
    c = pile.generate_pile(**p, seed=seed, density=density)
    assert np.array_equal(a.size_m, c.size_m) and np.array_equal(a.class_index, c.class_index)
    assert np.allclose(c.mass_kg / a.mass_kg, density / 2650.0, rtol=1e-12)
    assert np.array_equal(pile.realised_passing(a), pile.realised_passing(c))


@pytest.mark.req("P-012-11")
@settings(max_examples=EXAMPLES, deadline=None)
@given(
    r1=st.floats(0.1, 0.4),
    gap=st.floats(0.05, 0.3),
    min_ratio=st.floats(0.2, 0.8),
    b=st.floats(0.7, 4.0),
    n_target=st.integers(300, 3000),
    seed=st.integers(0, 2**32 - 1),
)
def test_a_larger_x50_never_raises_the_passing_beyond_the_two_bounds(r1, gap, min_ratio, b, n_target, seed) -> None:
    x_max, x_min = 0.4, 0.4 * 0.1 * min_ratio  # the same classes for both piles (x_min below both x50)
    vol = lambda x50: n_target / pile.expected_fragment_count(  # noqa: E731
        x50=x50, x_max=x_max, x_min=x_min, b=b, volume=1.0
    )
    x1, x2 = r1 * x_max, (r1 + gap) * x_max
    t1 = pile.generate_pile(x50=x1, x_max=x_max, x_min=x_min, b=b, volume=vol(x1), seed=seed)
    t2 = pile.generate_pile(x50=x2, x_max=x_max, x_min=x_min, b=b, volume=vol(x2), seed=(seed + 1) % 2**32)
    slack = t1.v_max / t1.v_real + t2.v_max / t2.v_real
    assert np.all(pile.realised_passing(t2) - pile.realised_passing(t1) <= slack + 1e-12)


@pytest.mark.req("P-012-17")
@settings(max_examples=EXAMPLES, deadline=None)
@given(
    sizes=st.lists(st.floats(0.01, 2.0), min_size=3, max_size=300),
    extra=st.floats(0.001, 0.0099),  # strictly smaller than every other fragment
    seed=st.integers(0, 2**32 - 1),
)
def test_a_smaller_fragment_never_raises_x50_and_the_order_does_not_matter(sizes, extra, seed) -> None:
    base = pile.volume_quantile(sizes, 0.5)
    assert pile.volume_quantile([*sizes, extra], 0.5) <= base * (1 + 1e-12)
    shuffled = list(sizes)
    np.random.default_rng(seed).shuffle(shuffled)
    assert pile.volume_quantile(shuffled, 0.5) == pytest.approx(base, rel=1e-12)
    assert math.isfinite(base)
