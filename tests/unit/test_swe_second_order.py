"""The second-order shallow-water scheme (spec 005, FR-005-23 to FR-005-29): MUSCL with SSP-RK2 and hydrostatic
reconstruction.

Scheme: Audusse, Bouchut, Bristeau, Klein and Perthame (2004, SIAM J. Sci. Comput. 25(6):2050-2065, DOI
10.1137/S1064827503431090) with limited linear reconstruction of the free surface, the bed and the velocity; Shu
and Osher
(1988, DOI 10.1016/0021-9991(88)90177-5) for the two-stage time step. The first-order scheme stays the default
(`SweParams.order == 1`) and its locked tests are unchanged; these tests hold the second-order scheme (`order=2`)
to the
same oracles, and to the two failures of the first-order one found by the first C2 runs: the Ritter front at 1e-3
h_l and the
bed force on steep thin flows.

Oracles (never the solver): the Ritter and Stoker closed forms (SWASHES, Delestre et al. 2013, DOI
10.1002/fld.3741), the
exact volume balance, the lake at rest, and the Buckingham-Reiner and Newtonian sheet-flow velocities.
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest
from scipy.optimize import brentq

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "studio" / "src"))

from pitstudio_studio.physics.errors import PhysicsError  # noqa: E402
from pitstudio_studio.physics.swe import Breach, SweParams, SweSimulation  # noqa: E402

G, HL, X0, LEN, T = 9.81, 0.005, 5.0, 10.0, 6.0
CELLS = (400, 800, 1600)


def p2(**kw):
    return SweParams(order=2, cfl=0.25, **kw)


def channel(n, hr, order, **kw):
    dx = LEN / n
    x = (np.arange(n) + 0.5) * dx
    h0 = np.where(x < X0, HL, hr)[None, :].repeat(4, axis=0)
    params = p2(**kw) if order == 2 else SweParams(**kw)
    s = SweSimulation(np.zeros((4, n)), h0, dx=dx, params=params, device="cpu")
    s.advance(T)
    return x, dx, s.h[1], s


def ritter(x):
    c0 = math.sqrt(G * HL)
    xi = (x - X0) / T
    return np.where(xi < -c0, HL, np.where(xi < 2 * c0, (2 * c0 - xi) ** 2 / (9 * G), 0.0))


def front_error(x, h, level):
    c0 = math.sqrt(G * HL)
    travel = (2.0 - 3.0 * math.sqrt(level)) * c0 * T
    return ((x[np.where(h > level * HL)[0][-1]] - X0) - travel) / travel


def l1(h, ref):
    return float(np.abs(h - ref).sum() / np.abs(ref).sum())


@pytest.fixture(scope="module")
def ritter2():
    return {n: channel(n, 0.0, 2, h_dry=1e-8) for n in CELLS}


@pytest.fixture(scope="module")
def ritter1():
    return {n: channel(n, 0.0, 1, h_dry=1e-8) for n in CELLS}


def test_the_first_order_scheme_stays_the_default():
    assert SweParams().order == 1


def test_ritter_error_is_small_and_converges_at_first_order_or_better(ritter2):
    e = [l1(ritter2[n][2], ritter(ritter2[n][0])) for n in CELLS]
    assert e[0] <= 0.05
    assert e[0] > e[1] > e[2]
    assert all(math.log2(e[k] / e[k + 1]) >= 0.9 for k in (0, 1))  # the first-order scheme gives 0.70 and 0.75


def test_ritter_error_is_well_below_the_first_order_error(ritter2, ritter1):
    for n in CELLS:
        assert l1(ritter2[n][2], ritter(ritter2[n][0])) < 0.5 * l1(ritter1[n][2], ritter(ritter1[n][0]))


def test_ritter_front_at_a_tenth_of_the_left_depth_is_within_two_percent(ritter2):
    for n in CELLS:
        x, _, h, _ = ritter2[n]
        assert abs(front_error(x, h, 0.1)) <= 0.02, n


def test_ritter_front_at_the_spec_threshold_is_within_five_percent_on_the_finest_grid_and_improves(ritter2, ritter1):
    """FR-005-24 asks 5 % at 1e-3 h_l. First order: -20.5, -17.3, -13.9 %. Second order: about -9.6, -5.4, -2.4 %."""
    e2 = [front_error(ritter2[n][0], ritter2[n][2], 1e-3) for n in CELLS]
    e1 = [front_error(ritter1[n][0], ritter1[n][2], 1e-3) for n in CELLS]
    assert abs(e2[2]) <= 0.05
    assert all(abs(a) < 0.6 * abs(b) for a, b in zip(e2, e1, strict=True))
    assert abs(e2[0]) > abs(e2[1]) > abs(e2[2])


def stoker_state(hr):
    cl = math.sqrt(G * HL)
    f = lambda cm: -8 * G * hr * cm**2 * (cl - cm) ** 2 + (cm**2 - G * hr) ** 2 * (cm**2 + G * hr)  # noqa: E731
    cm = brentq(f, math.sqrt(G * hr) * (1 + 1e-9), cl)
    return cl, cm**2 / G, X0 + T * 2 * cm**2 * (cl - cm) / (cm**2 - G * hr), X0 + T * (2 * cl - 3 * cm)


def test_stoker_middle_state_bore_and_error_at_second_order():
    cl, hm, bore, fan_end = stoker_state(0.001)
    errs = []
    for n in CELLS:
        x, dx, h, _ = channel(n, 0.001, 2)
        fan = 4 / (9 * G) * (cl - ((x - X0) / T) / 2) ** 2
        ref = np.where(x < X0 - cl * T, HL, np.where(x < fan_end, fan, np.where(x < bore, hm, 0.001)))
        errs.append(l1(h, ref))
        plateau = h[(x > fan_end + 0.2) & (x < bore - 0.2)].mean()
        assert abs(plateau - hm) <= 0.02 * hm, n
        level = 0.5 * (hm + 0.001)
        k = np.where((h[:-1] > level) & (h[1:] <= level) & (x[:-1] > fan_end))[0][-1]
        xb = x[k] + (h[k] - level) / (h[k] - h[k + 1]) * dx
        assert abs(xb - bore) <= 0.02 * (bore - X0), n
    assert errs[0] <= 0.05
    assert errs[0] > errs[1] > errs[2]


def benched(n=128):
    j, i = np.mgrid[0:n, 0:n]
    z = 0.5 * (i // 16) + 0.3 * np.sin(j / 9.0)
    z[40:60, 60:90] -= 1.2
    z[100:110, :] += 4.0
    return z


@pytest.mark.parametrize("limiter", ["mc", "minmod"])
def test_lake_at_rest_over_benched_terrain_stays_at_rest(limiter):
    z = benched()
    h0 = np.maximum(0.0, 2.6 - z)
    s = SweSimulation(z, h0, dx=2.0, params=p2(limiter=limiter), device="cpu")
    s.advance(1100 * 0.25 * 2.0 / math.sqrt(G * h0.max()))
    assert s.steps >= 1000
    speed = np.where(s.h > 0, np.hypot(s.qx, s.qy) / np.maximum(s.h, 1e-300), 0.0)
    assert speed.max() <= 1e-3
    assert np.abs(s.h - h0).max() <= 1e-9
    assert s.h.min() >= 0.0
    assert math.isclose(s.volume(), s.initial_volume(), rel_tol=1e-12)


def test_lake_at_rest_over_a_smooth_sloping_shore_stays_at_rest():
    n = 60
    x = np.arange(n) * 1.0
    z = (0.35 * np.maximum(x - 10, 0.0) + 0.4 * np.sin(x / 6.0))[None, :].repeat(6, axis=0)
    h0 = np.maximum(0.0, 3.0 - z)
    s = SweSimulation(z, h0, dx=1.0, params=p2(), device="cpu")
    s.advance(30.0)
    assert np.abs(s.qx).max() <= 1e-9
    assert np.abs(s.h - h0).max() <= 1e-9


def test_closed_domain_keeps_depth_non_negative_and_the_volume_exactly():
    rng = np.random.default_rng(5)
    z = rng.uniform(0.0, 0.6, (20, 20))
    h0 = np.where(rng.uniform(size=z.shape) < 0.3, rng.uniform(0.0, 2.0, z.shape), 0.0)
    s = SweSimulation(z, h0, dx=1.0, params=p2(), device="cpu")
    low = [np.inf]
    t = 0.0
    while s.steps < 3000:
        t += 4.0
        s.advance(t, between=lambda sm: low.__setitem__(0, min(low[0], float(sm.h.min()))))
    assert low[0] >= 0.0
    assert s.clipped_volume() <= 1e-12 * s.initial_volume()
    assert abs(s.balance_residual()) <= 1e-12
    assert abs(s.volume() - s.initial_volume()) <= 1e-12 * s.initial_volume()


def test_open_boundary_and_breach_balance_at_second_order():
    z = np.linspace(0.0, 2.0, 50)[None, :].repeat(12, axis=0)[:, ::-1].copy()
    br = Breach(cells=[(5, 3), (6, 3)], volume=800.0, peak_discharge=20.0)
    s = SweSimulation(
        z, np.zeros_like(z), dx=1.0, boundaries={"x-max": "open"}, breach=br, params=p2(max_dt=0.1), device="cpu"
    )
    s.advance(120.0)
    assert math.isclose(s.injected_volume(), 800.0, rel_tol=1e-12)
    assert s.boundary_outflow() > 0.0
    assert abs(s.balance_residual()) <= 1e-12
    assert s.h.min() >= 0.0


def test_a_pond_in_a_bowl_with_open_edges_never_gains_water_at_second_order():
    n = 24
    j, i = np.mgrid[0:n, 0:n]
    z = 0.6 * np.hypot(i - (n - 1) / 2, j - (n - 1) / 2)
    h0 = np.maximum(0.0, 8.0 - z)
    edges = {"x-min": "open", "x-max": "open", "y-min": "open", "y-max": "open"}
    s = SweSimulation(z, h0, dx=2.0, boundaries=edges, params=p2(), device="cpu")
    s.advance(40.0)
    assert s.volume() <= s.initial_volume() * (1 + 1e-12)
    assert s.boundary_outflow() >= -1e-12 * s.initial_volume()


def buckingham_reiner_u(tau_b, h, tau_y, mu):
    r = tau_y / tau_b
    return tau_b * h / (3.0 * mu) * (1.0 - 1.5 * r + 0.5 * r**3)


def slope_channel(n, dx, s_bed):
    return (s_bed * dx * np.arange(n)[::-1])[None, :].repeat(3, axis=0)


def sheet(n, dx, s_bed, h_feed, u_ref, params, t_end, order):
    s = SweSimulation(
        slope_channel(n, dx, s_bed), np.full((3, n), h_feed), dx=dx, device="cpu",
        boundaries={"x-min": "inflow", "x-max": "open"}, inflow={"x-min": (h_feed, u_ref, 0.0)}, params=params,
    )  # fmt: skip
    s.advance(t_end)
    return s


def test_the_spec_worked_example_sheet_flow_holds_on_one_metre_cells():
    """Spec 005 section 7: rho 1800, S 0.0875, tau_y 100 Pa, mu_B 10 Pa s, h 0.2 m gives U = 1.095 m/s. On 1 m cells
    S dx / 2h = 0.22: the first-order scheme loses 22 % of the bed force, the second-order scheme keeps it."""
    rho, s_bed, ty, mu, hf = 1800.0, 0.0875, 100.0, 10.0, 0.2
    u_ref = buckingham_reiner_u(rho * G * hf * s_bed, hf, ty, mu)
    assert u_ref == pytest.approx(1.095, abs=2e-3)
    s = sheet(300, 1.0, s_bed, hf, u_ref, p2(rho=rho, tau_y=ty, mu_b=mu), 400.0, 2)
    mid = slice(60, 240)
    assert np.abs(s.h[1, mid] / hf - 1).max() <= 0.02
    assert np.abs(s.qx[1, mid] / s.h[1, mid] / u_ref - 1).max() <= 0.02


def test_a_thin_newtonian_film_on_a_steep_slope_moves_at_the_exact_speed_on_coarse_cells():
    """S = 0.3, h = 0.2 m, dx = 10 m: S dx / 2h = 7.5, so the first-order bed force is about 5 % of the exact one. The
    exact steady speed is U = rho g h^2 S / (3 mu)."""
    rho, s_bed, mu, hf, dx = 1800.0, 0.3, 40.0, 0.2, 10.0
    u_ref = rho * G * hf**2 * s_bed / (3.0 * mu)
    s = sheet(120, dx, s_bed, hf, u_ref, p2(rho=rho, mu_b=mu), 600.0, 2)
    mid = slice(30, 90)
    assert np.abs(s.qx[1, mid] / s.h[1, mid] / u_ref - 1).max() <= 0.05
    assert np.abs(s.h[1, mid] / hf - 1).max() <= 0.05
    first = sheet(120, dx, s_bed, hf, u_ref, SweParams(rho=rho, mu_b=mu), 600.0, 1)
    assert np.abs(first.qx[1, mid] / first.h[1, mid] / u_ref - 1).max() > 0.5  # the first-order scheme fails here


def test_a_bingham_breach_on_a_steep_plane_runs_out_and_a_higher_yield_stress_stops_it_sooner():
    run_out = []
    for ty in (10.0, 100.0):
        z = (0.3 * 10.0 * np.arange(80)[::-1])[None, :].repeat(9, axis=0)
        br = Breach(cells=[(4, 4)], volume=20000.0, peak_discharge=11.0)
        s = SweSimulation(
            z, np.zeros_like(z), dx=10.0, device="cpu", breach=br, boundaries={"x-max": "open"},
            params=p2(rho=1800.0, tau_y=ty, mu_b=0.5, max_dt=1.0),
        )  # fmt: skip
        s.advance(3600.0)
        assert (
            s.maps()["max_speed_m_s"].max() > 0.5
        )  # it moves, with the momentum of the equations, not by diffusion only
        wet = (s.maps()["max_depth_m"] > 0.05).any(axis=0)
        run_out.append(int(np.where(wet)[0].max()))
        assert abs(s.balance_residual()) <= 1e-12
    assert run_out[1] <= run_out[0]


def test_the_layer_below_h_stop_stays_at_rest_at_second_order_too():
    n, dx, s_bed, ty, mu, rho = 400, 0.25, 0.02, 100.0, 10.0, 1800.0
    h_stop = ty / (rho * G * s_bed)
    h0 = np.zeros((3, n))
    h0[:, 100:300] = 0.8 * h_stop
    s = SweSimulation(slope_channel(n, dx, s_bed), h0, dx=dx, params=p2(rho=rho, tau_y=ty, mu_b=mu), device="cpu")
    s.advance(3.0)
    inner = slice(121, 279)
    assert np.all(s.qx[:, inner] == 0.0)
    assert np.abs(s.h[:, inner] - 0.8 * h_stop).max() <= 1e-3 * h_stop


def test_mirroring_terrain_and_state_mirrors_the_second_order_solution():
    rng = np.random.default_rng(9)
    z = rng.uniform(0.0, 0.5, (20, 20))
    h0 = np.where(rng.uniform(size=z.shape) < 0.4, rng.uniform(0.0, 1.5, z.shape), 0.0)
    a = SweSimulation(z, h0, dx=1.0, params=p2(), device="cpu")
    b = SweSimulation(z[:, ::-1].copy(), h0[:, ::-1].copy(), dx=1.0, params=p2(), device="cpu")
    a.advance(4.0)
    b.advance(4.0)
    tol = 1e-6 * h0.max()
    assert np.abs(b.h - a.h[:, ::-1]).max() <= tol
    assert np.abs(b.qx + a.qx[:, ::-1]).max() <= tol


@pytest.mark.parametrize("kw", [{"order": 3}, {"order": 0}, {"order": 2, "limiter": "superbee"}])
def test_an_unknown_order_or_limiter_is_rejected_before_any_kernel_launch(kw):
    with pytest.raises(PhysicsError, match="swe-input-invalid"):
        SweSimulation(np.zeros((3, 3)), np.ones((3, 3)), dx=1.0, params=SweParams(**kw), device="cpu")


# -- desingularised velocity in thin layers (Kurganov and Petrova 2007) ------------------------------------------------
def desingularised(h, q, eps):
    """u = sqrt(2) h q / sqrt(h^4 + max(h^4, eps)): the formula as the central-upwind papers quote it (Kurganov and
    Petrova 2007, Commun. Math. Sci. 5(1):133-160; the constant eps is UNVERIFIED against the paper, see the report)."""
    return math.sqrt(2.0) * h * q / math.sqrt(h**4 + max(h**4, eps))


def test_the_time_step_of_a_thin_layer_uses_the_desingularised_velocity():
    """h = 0.2 mm carrying q = 1 m2/s would have u = 5000 m/s and a step of 0.0025 s on 50 m cells; with
    eps = (10 h_dry)^4 and h_dry = 0.1 mm the velocity is about 283 m/s and the step is set by that."""
    dx, h, q, h_dry = 50.0, 2.0e-4, 1.0, 1.0e-4
    s = SweSimulation(
        np.zeros((5, 5)), np.full((5, 5), h), dx=dx, device="cpu", momentum=(np.full((5, 5), q), np.zeros((5, 5))),
        params=p2(h_dry=h_dry),
    )  # fmt: skip
    s.advance(1.0e-3)
    u = desingularised(h, q, (10.0 * h_dry) ** 4)
    assert u == pytest.approx(283.0, rel=1e-2)
    expected = 0.25 * dx / (u + math.sqrt(G * h))
    s2 = SweSimulation(
        np.zeros((5, 5)), np.full((5, 5), h), dx=dx, device="cpu", momentum=(np.full((5, 5), q), np.zeros((5, 5))),
        params=p2(h_dry=h_dry, max_dt=1.0),
    )  # fmt: skip
    s2.advance(expected)  # one step of exactly the CFL length
    assert s2.steps == 1
    assert s2.last_dt == pytest.approx(expected, rel=1e-12)
    first = SweSimulation(
        np.zeros((5, 5)), np.full((5, 5), h), dx=dx, device="cpu", momentum=(np.full((5, 5), q), np.zeros((5, 5))),
        params=SweParams(h_dry=h_dry),
    )  # fmt: skip
    first.advance(1.0e-3)
    assert first.last_dt == pytest.approx(
        1.0e-3, rel=1e-12
    )  # first order: 0.45 dx / 5000 m/s = 0.0045 s, clamped to the end


def test_a_deep_cell_keeps_its_plain_velocity_under_the_desingularisation():
    dx, h, q = 10.0, 3.0, 6.0  # h^4 = 81 is below eps = 1e4, so the guard acts
    u = desingularised(h, q, dx**4)
    assert u == pytest.approx(math.sqrt(2.0) * h * q / math.sqrt(h**4 + 1e4), rel=1e-14)
    deep = desingularised(30.0, 60.0, dx**4)  # h^4 = 810000 > eps: the plain u = q / h
    assert deep == pytest.approx(60.0 / 30.0, rel=1e-14)


def test_a_front_on_a_steep_plane_keeps_the_time_step_above_the_free_fall_floor():
    """No cell can move faster than free fall over the drop of the whole domain, sqrt(2 g H); with the wave speed that
    bounds the CFL step from below. The step collapsed to 0.02 s (a speed of 500 m/s) in the first C2 CPU run."""
    n, dx, slope = 80, 10.0, 0.3
    z = (slope * dx * np.arange(n)[::-1])[None, :].repeat(9, axis=0)
    drop = slope * dx * n
    br = Breach(cells=[(4, 4)], volume=20000.0, peak_discharge=11.0)
    s = SweSimulation(
        z, np.zeros_like(z), dx=dx, device="cpu", breach=br, boundaries={"x-max": "open"},
        params=p2(rho=1800.0, tau_y=10.0, mu_b=0.5, max_dt=1.0),
    )  # fmt: skip
    dts, deepest = [], [0.0]

    def watch(sm):
        if sm.last_dt > 0.0:
            dts.append(sm.last_dt)
        deepest[0] = max(deepest[0], float(sm.h.max()))

    s.advance(3600.0, between=watch)
    floor = 0.25 * dx / (math.sqrt(2 * G * drop) + math.sqrt(G * deepest[0]))
    assert min(dts) >= floor
    assert abs(s.balance_residual()) <= 1e-12
