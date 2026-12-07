"""Exact-PSD muck-pile generator (spec 012, FR-012-09, FR-012-10, FR-012-11, DC-012-01).

Fragment sizes are volume-equivalent sphere diameters (m). The target total solid volume V is spread over K = 20
log-spaced size classes on [x_min, x_max] that are processed in ascending order: fragments are added to class j, sizes
drawn inside the class by inverse-CDF sampling from a seeded counter-based generator (Philox, key = seed and class),
until the cumulative realised volume first reaches V F(x_j). F is the Swebrec passing function of `minephys.blasting`
truncated and renormalised to [x_min, x_max]. The cumulative fill overshoots every class target by less than one
fragment, so the realised volume-passing fraction at every class boundary lies strictly within v_max / V_real of F
(FR-012-10): the table is the exact PSD of the pile, and "exact" is checkable.

All arithmetic runs in units of x_max (sizes u = x / x_max, volumes in units of pi x_max^3 / 6), so scaling every length
by k and V by k^3 scales every size by k and leaves every class fraction unchanged (P-012-09).
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from minephys import blasting

CLASSES = 20
SUB_BINS = 48  # sub-bins per class for the inverse-CDF table of the sizes inside a class
MAX_FRAGMENTS = 10**6  # FR-012-11, DC-012-01 rows maximum
MAX_LENGTH_M, MAX_VOLUME_M3, MAX_B = 10.0, 1.0e6, 50.0  # DC-012-01 bounds
DENSITY_RANGE = (500.0, 10000.0)
SEED_MAX = 2**32 - 1
MESH_SEED_STRIDE = 1_000_003


def _number(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float | np.integer | np.floating):
        raise ValueError(f"{name} must be a number, got {value!r}")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return value


def _check(x50: Any, x_max: Any, x_min: Any, b: Any, volume: Any) -> tuple[float, float, float, float, float]:
    x50 = _number("x50", x50)
    x_max = _number("x_max", x_max)
    x_min = _number("x_min", x_min)
    b = _number("b", b)
    volume = _number("volume", volume)
    if x_min <= 0:
        raise ValueError(f"x_min must be positive, got {x_min!r}")
    if not x_min < x50 < x_max:
        which = "x_min" if x50 <= x_min else "x50"
        raise ValueError(f"{which}: the order x_min < x50 < x_max fails ({x_min!r}, {x50!r}, {x_max!r})")
    if x_max > MAX_LENGTH_M:
        raise ValueError(f"x_max must be at most {MAX_LENGTH_M} m, got {x_max!r}")
    if b <= 0 or b > MAX_B:
        raise ValueError(f"b must lie in (0, {MAX_B}], got {b!r}")
    if volume <= 0 or volume > MAX_VOLUME_M3:
        raise ValueError(f"volume must lie in (0, {MAX_VOLUME_M3}] m3, got {volume!r}")
    return x50, x_max, x_min, b, volume


def class_edges(x_min: float, x_max: float) -> np.ndarray:
    """The 21 log-spaced boundaries of the 20 size classes, exactly x_min and x_max at the ends."""
    return np.geomspace(x_min, x_max, CLASSES + 1)


def _passing(x: np.ndarray, x50: float, x_max: float, b: float) -> np.ndarray:
    return np.asarray(blasting.swebrec_passing(x, x50, x_max, b), dtype=np.float64)


def target_passing(x: Any, *, x50: float, x_max: float, x_min: float, b: float) -> np.ndarray:
    """The Swebrec passing function of `minephys.blasting` truncated and renormalised to [x_min, x_max]."""
    x = np.asarray(x, dtype=np.float64)
    lo, hi = _passing(np.asarray(x_min), x50, x_max, b), _passing(np.asarray(x_max), x50, x_max, b)
    return (_passing(x, x50, x_max, b) - lo) / (hi - lo)


def _units(x50: float, x_max: float, x_min: float, b: float, volume: float) -> tuple[np.ndarray, np.ndarray, float]:
    """Dimensionless class edges, target passing at the edges and the volume in units of pi x_max^3 / 6."""
    edges = class_edges(x_min / x_max, 1.0)
    f = target_passing(edges, x50=x50 / x_max, x_max=1.0, x_min=x_min / x_max, b=b)
    return edges, f, volume / (math.pi / 6.0 * x_max**3)


def expected_fragment_count(*, x50: float, x_max: float, x_min: float, b: float, volume: float) -> float:
    """Expected number of fragments of a pile: per class the target volume over the volume of its geometric-mid size."""
    x50, x_max, x_min, b, volume = _check(x50, x_max, x_min, b, volume)
    edges, f, vol = _units(x50, x_max, x_min, b, volume)
    mid = np.sqrt(edges[:-1] * edges[1:])
    return float(np.sum(vol * np.diff(f) / mid**3))


@dataclass(frozen=True)
class PileTable:
    """One row per fragment, ids 1 ... N in generation order (DC-012-01); `params` are the generator parameters."""

    fragment_id: np.ndarray
    size_m: np.ndarray
    volume_m3: np.ndarray
    mass_kg: np.ndarray
    class_index: np.ndarray
    mesh_seed: np.ndarray
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return int(self.fragment_id.size)

    @property
    def v_max(self) -> float:
        return float(self.volume_m3.max())

    @property
    def v_real(self) -> float:
        return float(self.volume_m3.sum())


def _class_sampler(lo: float, hi: float, x50: float, x_min: float, b: float) -> tuple[np.ndarray, np.ndarray]:
    """Inverse-CDF table of the sizes inside a class: the number density is the volume density over u^3."""
    t = np.geomspace(lo, hi, SUB_BINS + 1)
    f = target_passing(t, x50=x50, x_max=1.0, x_min=x_min, b=b)
    weight = np.maximum(np.diff(f), 0.0) / np.sqrt(t[:-1] * t[1:]) ** 3
    cdf = np.concatenate([[0.0], np.cumsum(weight)])
    if cdf[-1] <= 0.0:
        return np.linspace(0.0, 1.0, SUB_BINS + 1), np.log(t)
    return cdf / cdf[-1], np.log(t)


def generate_pile(
    *, x50: float, x_max: float, x_min: float, b: float, volume: float, seed: int, density: float = 2650.0
) -> PileTable:
    """FR-012-09: the fragment table of a pile; ValueError (FR-012-11) names the offending parameter, nothing is written."""
    x50, x_max, x_min, b, volume = _check(x50, x_max, x_min, b, volume)
    density = _number("density", density)
    if not DENSITY_RANGE[0] <= density <= DENSITY_RANGE[1]:
        raise ValueError(f"density must lie in {DENSITY_RANGE} kg/m3, got {density!r}")
    if isinstance(seed, bool) or not isinstance(seed, int | np.integer) or not 0 <= int(seed) <= SEED_MAX:
        raise ValueError(f"seed must be an integer in 0 ... {SEED_MAX}, got {seed!r}")
    seed = int(seed)
    if expected_fragment_count(x50=x50, x_max=x_max, x_min=x_min, b=b, volume=volume) > MAX_FRAGMENTS:
        raise ValueError(f"volume {volume!r} m3 gives an expected fragment count above {MAX_FRAGMENTS}")
    edges, f, vol = _units(x50, x_max, x_min, b, volume)
    sizes: list[np.ndarray] = []
    classes: list[np.ndarray] = []
    cumulative = 0.0
    for j in range(CLASSES):
        target = vol * f[j + 1]
        if cumulative >= target:
            continue
        rng = np.random.Generator(np.random.Philox(key=(j << 64) | seed))
        cdf, logx = _class_sampler(edges[j], edges[j + 1], x50 / x_max, x_min / x_max, b)
        mean_v = float(np.sqrt(edges[j] * edges[j + 1])) ** 3
        while cumulative < target:
            block = int(max(8, 1.25 * (target - cumulative) / mean_v + 8))
            u = np.exp(np.interp(rng.random(block), cdf, logx))
            cum = cumulative + np.cumsum(u**3)
            hit = int(np.searchsorted(cum, target, side="left"))
            take = min(hit + 1, block)
            sizes.append(u[:take])
            classes.append(np.full(take, j, dtype=np.int64))
            cumulative = float(cum[take - 1])
    size_m = np.concatenate(sizes) * x_max
    n = size_m.size
    if n > MAX_FRAGMENTS:
        raise ValueError(f"the pile holds {n} fragments, above {MAX_FRAGMENTS}")
    ids = np.arange(1, n + 1, dtype=np.int64)
    volume_m3 = math.pi * size_m**3 / 6.0
    params = {"x50": x50, "x_max": x_max, "x_min": x_min, "b": b, "volume": volume, "density": density, "seed": seed}
    return PileTable(
        fragment_id=ids,
        size_m=size_m,
        volume_m3=volume_m3,
        mass_kg=density * volume_m3,
        class_index=np.concatenate(classes),
        mesh_seed=((seed * MESH_SEED_STRIDE + ids) % (SEED_MAX + 1)).astype(np.uint32),
        params=params,
    )


def realised_passing(table: PileTable) -> np.ndarray:
    """Realised volume-passing fraction at the 20 class boundaries x_1 ... x_20 (the last one is 1)."""
    per_class = np.bincount(table.class_index, weights=table.volume_m3, minlength=CLASSES)
    return np.cumsum(per_class) / table.v_real


def passing_bound(table: PileTable) -> float:
    """v_max / V_real, the bound of FR-012-10."""
    return table.v_max / table.v_real


def volume_quantile(sizes: Any, q: float) -> float:
    """Q-1 (spec 012 section 7) over fragment sizes with the volume weights pi x^3 / 6; equal sizes merge."""
    x = np.asarray(sizes, dtype=np.float64)
    if x.ndim != 1 or x.size == 0 or not np.all(np.isfinite(x)) or np.any(x <= 0):
        raise ValueError("sizes must be a non-empty 1-D array of finite positive values")
    if not 0.0 < q < 1.0:
        raise ValueError(f"q must lie in (0, 1), got {q!r}")
    distinct, inverse = np.unique(x, return_inverse=True)
    weight = np.bincount(inverse, weights=x**3)
    cum = np.cumsum(weight) / weight.sum()
    cum[-1] = 1.0
    j = int(np.argmax(cum >= q))
    if j == 0:
        return float(distinct[0])
    return float(distinct[j - 1] + (q - cum[j - 1]) / (cum[j] - cum[j - 1]) * (distinct[j] - distinct[j - 1]))


def table_columns(table: PileTable, visible_px: list[list[int]] | None = None) -> dict[str, Any]:
    """The Arrow columns of the Parquet table; `visible_px` holds one list of per-view pixel counts per fragment."""
    import pyarrow as pa

    return {
        "fragment_id": pa.array(table.fragment_id, pa.int32()),
        "size_m": pa.array(table.size_m, pa.float64()),
        "volume_m3": pa.array(table.volume_m3, pa.float64()),
        "mass_kg": pa.array(table.mass_kg, pa.float64()),
        "class_index": pa.array(table.class_index, pa.int8()),
        "seed": pa.array(table.mesh_seed, pa.uint32()),
        "visible_px": pa.array(visible_px if visible_px is not None else [[] for _ in range(table.count)], pa.list_(pa.int32())),
    }


def sidecar(table: PileTable, rel: str, digest: str, view_count: int = 0) -> dict[str, Any]:
    """The DC-012-01 JSON sidecar of a written table."""
    p = table.params
    return {
        "synthetic": True,
        "pile_seed": p["seed"],
        "generator": {
            "passing_function": "swebrec-truncated",
            "x50_m": p["x50"],
            "x_max_m": p["x_max"],
            "x_min_m": p["x_min"],
            "b": p["b"],
            "target_volume_m3": p["volume"],
            "size_classes": CLASSES,
            "density_kg_per_m3": p["density"],
            "minephys_version": importlib.metadata.version("minephys"),
        },
        "realised": {
            "fragment_count": table.count,
            "total_volume_m3": table.v_real,
            "max_fragment_volume_m3": table.v_max,
            "x50_m": volume_quantile(table.size_m, 0.5),
            "x80_m": volume_quantile(table.size_m, 0.8),
        },
        "view_count": view_count,
        "table": {"format": "parquet", "path": rel, "sha256": digest, "rows": table.count},
    }


def write_pile(table: PileTable, root: Path, rel_dir: str) -> dict[str, Any]:
    """Write `<root>/<rel_dir>/fragments.parquet` and return the DC-012-01 sidecar (no view rendered yet)."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    rel = f"{rel_dir.strip('/')}/fragments.parquet"
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(table_columns(table)), path)
    return sidecar(table, rel, hashlib.sha256(path.read_bytes()).hexdigest())
