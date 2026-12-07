"""T-012-020 - FR-012-09, FR-012-10, FR-012-11, FR-012-15 (Q-1): the exact-PSD pile generator.

Oracles (independent of the code under test):
- the truncated Swebrec passing function written out here from its closed form
  P(x) = 1 / (1 + (ln(x_max / x) / ln(x_max / x50))^b), renormalised to [x_min, x_max], with
  `minephys.blasting.swebrec_passing` as the reference implementation of S;
- the bound v_max / V_real of FR-012-10, proved from the cumulative fill (the overshoot of each class target is less
  than one fragment);
- hand calculation of the weighted quantile Q-1 on a four-fragment table (sizes 0.1, 0.2, 0.3, 0.4 m);
- hand-written hostile parameter sets (one invalid parameter per case).

Expected public API (module `pitstudio_pipeline.fragmentation.pile`):

    CLASSES = 20
    class_edges(x_min, x_max) -> ndarray[21]                 log-spaced boundaries, edges[0] = x_min, edges[-1] = x_max
    target_passing(x, *, x50, x_max, x_min, b) -> ndarray     truncated and renormalised Swebrec of `minephys.blasting`
    expected_fragment_count(*, x50, x_max, x_min, b, volume) -> float
    generate_pile(*, x50, x_max, x_min, b, volume, seed, density=2650.0) -> PileTable
    PileTable: .fragment_id .size_m .volume_m3 .mass_kg .class_index .mesh_seed (arrays, one row per fragment),
               .params (dict), .v_max, .v_real, .count
    realised_passing(table) -> ndarray[20]                    realised volume-passing fraction at every class boundary
    passing_bound(table) -> float                             v_max / V_real
    volume_quantile(sizes, q) -> float                        Q-1 of spec 012 section 7 with volume weights pi x^3 / 6
    write_pile(table, root, rel_dir) -> dict                  Parquet + DC-012-01 sidecar (validates against the schema)
ValueError (FR-012-11) names the offending parameter and writes nothing.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pipeline" / "src"))  # pipeline lane package (uv `package = false`)

from minephys import blasting  # noqa: E402

from pitstudio_pipeline.fragmentation import pile  # noqa: E402

BASE = {"x50": 0.1, "x_max": 0.4, "x_min": 0.025, "b": 2.0, "volume": 1.5}


def _swebrec(x, x50, x_max, b):
    """Closed form, written here (not taken from the code under test)."""
    x = np.asarray(x, dtype=np.float64)
    return 1.0 / (1.0 + (np.log(x_max / x) / math.log(x_max / x50)) ** b)


def _truncated(x, x50, x_max, x_min, b):
    s = lambda t: _swebrec(t, x50, x_max, b)  # noqa: E731
    return (s(x) - s(x_min)) / (s(x_max) - s(x_min))


def _make(seed: int = 7, **over):
    return pile.generate_pile(**{**BASE, **over}, seed=seed)


# ---------------------------------------------------------------- FR-012-09 the target curve and the classes


@pytest.mark.req("FR-012-09")
def test_class_edges_are_20_log_spaced_classes() -> None:
    e = pile.class_edges(0.025, 0.4)
    assert pile.CLASSES == 20 and e.shape == (21,)
    assert e[0] == pytest.approx(0.025, rel=1e-14) and e[-1] == pytest.approx(0.4, rel=1e-14)
    ratios = e[1:] / e[:-1]
    assert np.allclose(ratios, ratios[0], rtol=1e-12) and ratios[0] == pytest.approx((0.4 / 0.025) ** (1 / 20), rel=1e-12)


@pytest.mark.req("FR-012-09")
def test_target_passing_is_the_truncated_swebrec_of_minephys() -> None:
    x = np.geomspace(0.025, 0.4, 37)
    got = pile.target_passing(x, x50=0.1, x_max=0.4, x_min=0.025, b=2.0)
    assert np.allclose(got, _truncated(x, 0.1, 0.4, 0.025, 2.0), rtol=1e-12, atol=1e-14)
    s = lambda t: np.asarray(blasting.swebrec_passing(t, 0.1, 0.4, 2.0))  # noqa: E731  reference implementation
    assert np.allclose(got, (s(x) - s(0.025)) / (s(0.4) - s(0.025)), rtol=1e-12, atol=1e-14)
    assert got[0] == pytest.approx(0.0, abs=1e-14) and got[-1] == pytest.approx(1.0, rel=1e-14)


@pytest.mark.req("FR-012-09")
def test_table_rows_are_consistent() -> None:
    t = _make()
    n = t.count
    assert n > 100 and t.fragment_id.tolist() == list(range(1, n + 1))  # ids 1 .. N, 0 is the background
    assert np.allclose(t.volume_m3, math.pi * t.size_m**3 / 6.0, rtol=1e-14)
    assert np.allclose(t.mass_kg, 2650.0 * t.volume_m3, rtol=1e-14)
    edges = pile.class_edges(0.025, 0.4)
    assert t.size_m.min() >= edges[0] * (1 - 1e-12) and t.size_m.max() <= edges[-1] * (1 + 1e-12)
    lo, hi = edges[t.class_index], edges[t.class_index + 1]
    assert np.all(t.size_m >= lo * (1 - 1e-12)) and np.all(t.size_m <= hi * (1 + 1e-12))  # each size inside its class
    assert np.all(np.diff(t.class_index) >= 0)  # classes are processed in ascending order
    assert len(set(t.mesh_seed.tolist())) == n  # one rock-mesh seed per fragment
    assert t.v_real == pytest.approx(t.volume_m3.sum(), rel=1e-12) and t.v_max == t.volume_m3.max()
    assert t.v_real >= BASE["volume"]  # the cumulative fill overshoots, never undershoots, the target volume


@pytest.mark.req("FR-012-09")
def test_same_seed_same_pile_other_seed_other_pile() -> None:
    a, b, c = _make(seed=3), _make(seed=3), _make(seed=4)
    assert np.array_equal(a.size_m, b.size_m) and np.array_equal(a.mesh_seed, b.mesh_seed)
    assert a.count != c.count or not np.array_equal(a.size_m, c.size_m)


# ---------------------------------------------------------------- FR-012-10 the bound (examples; Hypothesis in the property file)


@pytest.mark.req("FR-012-10")
def test_realised_passing_is_within_the_bound_at_every_boundary() -> None:
    t = _make()
    edges = pile.class_edges(0.025, 0.4)
    target = _truncated(edges[1:], 0.1, 0.4, 0.025, 2.0)
    realised = pile.realised_passing(t)
    bound = pile.passing_bound(t)
    assert realised.shape == (20,) and bound == pytest.approx(t.v_max / t.v_real, rel=1e-14)
    assert np.all(np.abs(realised - target) < bound)
    # independent recomputation of the realised passing from the rows
    for j in range(20):
        cum = t.volume_m3[t.size_m <= edges[j + 1] * (1 + 1e-12)].sum() / t.v_real
        assert realised[j] == pytest.approx(cum, rel=1e-9, abs=1e-12)
    assert realised[-1] == pytest.approx(1.0, rel=1e-12)


# ---------------------------------------------------------------- Q-1 and the realised x50 (FR-012-15 oracle for the table)


@pytest.mark.req("FR-012-15")
def test_volume_quantile_on_the_four_fragment_table() -> None:
    sizes = [0.1, 0.2, 0.3, 0.4]
    # volumes proportional to x^3: 0.001, 0.008, 0.027, 0.064 (sum 0.1); F = 0.01, 0.09, 0.36, 1.0
    assert pile.volume_quantile(sizes, 0.5) == pytest.approx(0.3 + (0.5 - 0.36) / 0.64 * 0.1, rel=1e-12)  # 0.321875
    assert pile.volume_quantile(sizes, 0.8) == pytest.approx(0.3 + (0.8 - 0.36) / 0.64 * 0.1, rel=1e-12)  # 0.36875
    assert pile.volume_quantile(sizes, 0.005) == 0.1  # F_1 >= q gives x_1
    assert pile.volume_quantile([0.2, 0.1, 0.4, 0.3], 0.5) == pile.volume_quantile(sizes, 0.5)  # order does not matter
    assert pile.volume_quantile([0.2, 0.2, 0.2], 0.5) == 0.2  # equal sizes merge into one point


@pytest.mark.req("FR-012-15")
def test_volume_quantile_rejects_bad_input() -> None:
    for bad in ([], [0.1, -0.2], [0.1, float("nan")], [0.1, 0.0]):
        with pytest.raises(ValueError, match="sizes"):
            pile.volume_quantile(bad, 0.5)
    with pytest.raises(ValueError, match="q"):
        pile.volume_quantile([0.1, 0.2], 1.5)


# ---------------------------------------------------------------- FR-012-11 hostile parameters


HOSTILE = [
    ("x50", {"x50": float("nan")}),
    ("x50", {"x50": float("inf")}),
    ("x_max", {"x_max": float("inf")}),
    ("x_min", {"x_min": float("nan")}),
    ("b", {"b": 0.0}),
    ("b", {"b": -1.0}),
    ("b", {"b": float("nan")}),
    ("x_min", {"x_min": 0.0}),
    ("x_min", {"x_min": -0.01}),
    ("x_min", {"x_min": 0.1}),  # x_min == x50 breaks x_min < x50
    ("x50", {"x50": 0.4}),  # x50 == x_max breaks x50 < x_max
    ("x50", {"x50": 0.5}),
    ("volume", {"volume": 0.0}),
    ("volume", {"volume": -3.0}),
    ("volume", {"volume": float("nan")}),
    ("volume", {"volume": 5.0e5}),  # expected fragment count above 10^6
    ("density", {"density": 0.0}),
    ("seed", {"seed": -1}),
    ("seed", {"seed": 2**32}),
    ("x50", {"x50": True}),
    ("x50", {"x50": "0.1"}),
]


@pytest.mark.req("FR-012-11")
@pytest.mark.parametrize(("name", "over"), HOSTILE, ids=[f"{n}-{list(o.values())[0]!r}" for n, o in HOSTILE])
def test_hostile_parameters_raise_value_error_naming_the_parameter(name: str, over: dict) -> None:
    args = {**BASE, "seed": 1, **over}
    with pytest.raises(ValueError, match=name):
        pile.generate_pile(**args)


@pytest.mark.req("FR-012-11")
def test_a_rejected_pile_writes_nothing(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        pile.generate_pile(**{**BASE, "volume": -1.0}, seed=1)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.req("FR-012-11")
def test_expected_count_is_proportional_to_the_volume_and_checks_inputs() -> None:
    n1 = pile.expected_fragment_count(**BASE)
    n2 = pile.expected_fragment_count(**{**BASE, "volume": BASE["volume"] * 3})
    assert n2 == pytest.approx(3 * n1, rel=1e-12)
    assert 0.5 < _make().count / n1 < 2.0  # the estimate is the right order of magnitude
    with pytest.raises(ValueError, match="b"):
        pile.expected_fragment_count(**{**BASE, "b": 0.0})


# ---------------------------------------------------------------- DC-012-01 sidecar and Parquet


@pytest.mark.req("FR-012-09")
def test_write_pile_gives_a_valid_sidecar_and_a_parquet_table(tmp_path: Path) -> None:
    import hashlib

    import jsonschema
    import pyarrow.parquet as pq

    t = _make(seed=11)
    sidecar = pile.write_pile(t, tmp_path, "piles/11")
    schema = json.loads((ROOT / "contracts" / "fragment-table.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(sidecar)
    path = tmp_path / sidecar["table"]["path"]
    assert path.name == "fragments.parquet" and sidecar["table"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    table = pq.read_table(path)
    assert table.num_rows == sidecar["table"]["rows"] == t.count == sidecar["realised"]["fragment_count"]
    assert sidecar["realised"]["x50_m"] == pytest.approx(pile.volume_quantile(t.size_m, 0.5), rel=1e-12)
    assert sidecar["realised"]["x80_m"] == pytest.approx(pile.volume_quantile(t.size_m, 0.8), rel=1e-12)
    assert sidecar["pile_seed"] == 11 and sidecar["synthetic"] is True and sidecar["view_count"] == 0
    assert table.column("fragment_id").to_pylist()[:3] == [1, 2, 3]
    assert table.column("visible_px").to_pylist()[0] == []  # no view rendered yet
    again = pile.write_pile(t, tmp_path, "piles/11")
    assert again["table"]["sha256"] == sidecar["table"]["sha256"]  # byte-identical table for the same pile
