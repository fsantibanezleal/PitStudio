# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""T-014-068: the per-seed IL-2 table: soil sample and initial face profile.

Requirements: FR-014-19, FR-014-32.

Spec: FR-014-19 (per episode: bulk density U[1500, 2100], cohesion U[0, 20] kPa, adhesion U[0, 0.5 c], friction angle U[25, 40] degrees,
soil-tool friction U[10, min(25, phi)] degrees, surcharge 0, initial face profile from the A3 bench geometry with +-0.3 m height noise)
and FR-014-32 (the paired arms use the same seeds, so the table is a pure function of the seed). The spec names the A3 bench geometry but
does not give it; this task fixes it (declared in `il2_seed_table`): a floor at z = 0 up to the toe x = 10 m, a face rising at 55 degrees
to a crest 3.5 m high, a level top beyond, on a 0.1 m grid over 15 m, plus a height noise that is a piecewise-linear function of
uniform draws in [-0.3, 0.3] m at knots every 1 m.

Oracle: the reference sampler `sample_soil` called seed by seed; the arithmetic of the face geometry by hand (the profile of a noise-free
face at x = 11 m is (11 - 10) tan 55 degrees = 1.4281 m).

Expected API of the implementation (module `pitstudio.robots.scenario`):
    Il2SeedTable: frozen dataclass of numpy arrays: seeds (S,), rho, c, c_a, phi, delta, q (S,), heights (S, 151) float64 on x = 0, 0.1 .. 15 m
    il2_seed_table(seeds, randomisation, *, noise_amplitude_m=0.3) -> Il2SeedTable
    face_profile(x) -> noise-free initial profile at the abscissae x (m)
    ValueError for an empty or duplicated seed list or a negative noise amplitude
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from pitstudio.robots.randomise import sample_soil
from pitstudio.robots.scenario import Il2SeedTable, face_profile, il2_seed_table

BLOCK = {"bulk_density_kg_m3": [1500, 2100], "cohesion_kpa": [0, 20], "adhesion_ratio": [0, 0.5], "friction_angle_deg": [25, 40], "soil_tool_friction_deg": [10, 25], "surcharge_kpa": 0, "face_height_noise_m": 0.3}


def test_the_soil_columns_equal_the_reference_sampler_seed_by_seed() -> None:
    seeds = [3, 4, 5, 2_000_000]
    t = il2_seed_table(seeds, BLOCK)
    assert isinstance(t, Il2SeedTable)
    for i, seed in enumerate(seeds):
        ref = sample_soil(seed, 0, BLOCK)
        assert (t.rho[i], t.c[i], t.c_a[i], t.phi[i], t.delta[i], t.q[i]) == (ref.rho, ref.c, ref.c_a, ref.phi, ref.delta, ref.q)


def test_the_noise_free_face_has_the_declared_geometry() -> None:
    x = np.array([0.0, 5.0, 10.0, 11.0, 12.0, 14.0, 15.0])
    h = face_profile(x)
    crest_x = 10.0 + 3.5 / math.tan(math.radians(55.0))
    assert h[0] == h[1] == h[2] == 0.0
    assert h[3] == pytest.approx(math.tan(math.radians(55.0)), rel=1e-12)
    assert h[5] == pytest.approx(3.5) == h[6]
    assert crest_x == pytest.approx(12.4508, abs=1e-3)
    assert h[4] == pytest.approx(2.0 * math.tan(math.radians(55.0)), rel=1e-12)


def test_the_profile_is_the_face_plus_a_noise_within_the_amplitude_and_is_a_pure_function_of_the_seed() -> None:
    t = il2_seed_table(list(range(50)), BLOCK)
    x = 0.1 * np.arange(151)
    assert t.heights.shape == (50, 151)
    dev = t.heights - face_profile(x)[None, :]
    assert np.abs(dev).max() <= 0.3 + 1e-12
    assert np.abs(dev).max() > 0.2  # the noise is really there
    again = il2_seed_table(list(range(50)), BLOCK)
    assert np.array_equal(t.heights, again.heights)
    assert not np.array_equal(t.heights[0], t.heights[1])


def test_a_zero_amplitude_gives_the_bare_face() -> None:
    t = il2_seed_table([1, 2], BLOCK, noise_amplitude_m=0.0)
    assert np.allclose(t.heights, face_profile(0.1 * np.arange(151))[None, :])


@pytest.mark.parametrize(("seeds", "amp"), [([], 0.3), ([1, 1], 0.3), ([1], -0.1), ([1], float("nan"))])
def test_hostile_arguments_are_refused(seeds: list[int], amp: float) -> None:
    with pytest.raises(ValueError):
        il2_seed_table(seeds, BLOCK, noise_amplitude_m=amp)
