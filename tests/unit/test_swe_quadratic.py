"""The quadratic rheology of the shallow-water solver (spec 005, FR-005-29 amended): yield, viscous and
turbulent-dispersive
bed stress after O'Brien, Julien and Fullerton (1993, "Two-dimensional water flood and mudflow simulation", J.
Hydraul. Eng.
119(2):244-261, DOI 10.1061/(ASCE)0733-9429(1993)119:2(244)). The friction slope there is S_f = S_y + S_v + S_td with
S_y = tau_y / (gamma h), S_v = K eta u / (8 gamma h^2) and S_td = n_td^2 u^2 / h^(4/3); the equation as written
here is taken
from the FLO-2D descriptions of that paper and is UNVERIFIED against the paper's text (the PDF was not readable).
The solver
keeps the exact Buckingham-Reiner relation of FR-005-29 for the yield and viscous part (its Newtonian limit is
the K = 24
term) and adds the turbulent-dispersive stress rho g n_td^2 u |u| / h^(1/3), applied implicitly like the rest of
the friction.

Oracles (never the solver): the root of m + dt tau(m / h) / rho = m* found with SciPy `brentq` on the Buckingham-Reiner
relation plus the quadratic term; the terminal speed of a steep plane from the balance tau(u) = rho g h S.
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

G, RHO = 9.81, 1800.0
ALL_OPEN = {"x-min": "open", "x-max": "open", "y-min": "open", "y-max": "open"}


def stress_of_speed(u, h, tau_y, mu, n_td):
    """Total bed stress at mean speed u: Buckingham-Reiner (yield and viscous) plus the quadratic term."""
    if u <= 0:
        return 0.0
    if mu <= 0:
        tau_br = tau_y
    else:

        def speed_of_tau(tau):
            r = tau_y / tau
            return tau * h / (3.0 * mu) * (1.0 - 1.5 * r + 0.5 * r**3)

        if tau_y <= 0:
            tau_br = 3.0 * mu * u / h
        else:
            tau_br = brentq(lambda t: speed_of_tau(t) - u, tau_y * (1 + 1e-12), tau_y + 1e9, xtol=1e-12, rtol=1e-14)
    return tau_br + RHO * G * n_td**2 * u * u / h ** (1.0 / 3.0)


def friction_oracle(m_star, h, dt, tau_y, mu, n_td):
    """Root m of m + dt tau(m / h) / rho = m*, 0 when the yield impulse holds the cell at rest."""
    if m_star <= dt * tau_y / RHO:
        return 0.0
    f = lambda m: m + dt * stress_of_speed(m / h, h, tau_y, mu, n_td) / RHO - m_star  # noqa: E731
    return brentq(f, 0.0, m_star, xtol=1e-15, rtol=1e-14)


def one_step(h, m_star, dt, tau_y, mu, n_td, order=1):
    """Momentum of the centre cell of a 9 x 9 uniform sheet after one step (the edge cells are two cells away: the
    two stages of the second-order step let an edge disturbance travel one cell each)."""
    s = SweSimulation(
        np.zeros((9, 9)), np.full((9, 9), h), dx=10.0, boundaries=ALL_OPEN, device="cpu",
        momentum=(np.full((9, 9), m_star), np.zeros((9, 9))),
        params=SweParams(rho=RHO, tau_y=tau_y, mu_b=mu, n_td=n_td, max_dt=dt, cfl=0.5, order=order),
    )  # fmt: skip
    s.advance(dt)
    assert s.steps == 1
    return s.qx[4, 4]


@pytest.mark.parametrize(
    ("h", "m_star", "tau_y", "mu", "n_td"),
    [
        (0.3, 12.0, 100.0, 0.5, 0.07),  # a fast thin sheet: the quadratic term dominates
        (1.5, 40.0, 100.0, 10.0, 0.04),
        (3.0, 90.0, 25.0, 0.5, 0.15),
        (0.8, 2.0, 200.0, 1.0, 0.07),
        (0.5, 30.0, 0.0, 0.5, 0.07),  # no yield stress: the closed form of the quadratic
        (0.5, 30.0, 80.0, 0.0, 0.07),  # no viscosity: yield plus quadratic
        (0.5, 30.0, 0.0, 0.0, 0.07),  # water-like: the quadratic term alone
    ],
)
def test_implicit_quadratic_friction_matches_the_root_of_the_stress_balance(h, m_star, tau_y, mu, n_td):
    dt = 0.05
    expected = friction_oracle(m_star, h, dt, tau_y, mu, n_td)
    assert expected > 0.0
    assert one_step(h, m_star, dt, tau_y, mu, n_td) == pytest.approx(expected, rel=1e-7)
    # second order: friction in each of the two SSP-RK2 stages, then the average of the old and the second stage
    stage2 = friction_oracle(expected, h, dt, tau_y, mu, n_td)
    assert one_step(h, m_star, dt, tau_y, mu, n_td, order=2) == pytest.approx(0.5 * (m_star + stage2), rel=1e-7)


def test_a_cell_below_the_yield_impulse_still_stops_exactly_with_the_quadratic_term():
    h, tau_y, dt = 0.5, 100.0, 0.05
    below = 0.99 * dt * tau_y / RHO
    assert one_step(h, below, dt, tau_y, 10.0, 0.07) == 0.0


def test_the_quadratic_term_only_slows_the_flow():
    base = one_step(0.5, 30.0, 0.05, 100.0, 0.5, 0.0)
    for n_td in (0.03, 0.07, 0.15):
        assert one_step(0.5, 30.0, 0.05, 100.0, 0.5, n_td) < base


def test_a_zero_coefficient_is_the_unchanged_solver_bit_for_bit():
    rng = np.random.default_rng(4)
    z = rng.uniform(0.0, 0.4, (12, 14))
    h0 = np.where(rng.uniform(size=z.shape) < 0.5, rng.uniform(0.0, 1.0, z.shape), 0.0)
    for order in (1, 2):
        kw = {"rho": RHO, "tau_y": 50.0, "mu_b": 2.0, "order": order, "cfl": 0.25}
        a = SweSimulation(z, h0, dx=1.0, params=SweParams(**kw), device="cpu")
        b = SweSimulation(z, h0, dx=1.0, params=SweParams(n_td=0.0, **kw), device="cpu")
        a.advance(4.0)
        b.advance(4.0)
        assert np.array_equal(a.h, b.h)
        assert np.array_equal(a.qx, b.qx)


def terminal_speed(h, slope, tau_y, mu, n_td):
    """Speed at which the total bed stress balances the driving stress rho g h S on a plane."""
    drive = RHO * G * h * slope
    return brentq(lambda u: stress_of_speed(u, h, tau_y, mu, n_td) - drive, 1e-9, 2000.0, xtol=1e-12, rtol=1e-14)


def test_a_sheet_on_a_steep_plane_reaches_the_terminal_speed_of_the_quadratic_relation():
    """S = 0.3, h = 0.3 m, 10 m cells, mu_B 0.5 Pa s (inside the FNO envelope): the laminar closure gives about
    400 m/s, the
    quadratic relation about 6 m/s. Steady state of an inflow sheet started at rest, within 2 % in speed and depth."""
    n, dx, slope, hf = 120, 10.0, 0.3, 0.3
    tau_y, mu, n_td = 100.0, 0.5, 0.07
    u_ref = terminal_speed(hf, slope, tau_y, mu, n_td)
    assert 3.0 < u_ref < 15.0
    z = (slope * dx * np.arange(n)[::-1])[None, :].repeat(3, axis=0)
    s = SweSimulation(
        z, np.full((3, n), hf), dx=dx, device="cpu",
        boundaries={"x-min": "inflow", "x-max": "open"}, inflow={"x-min": (hf, u_ref, 0.0)},
        params=SweParams(rho=RHO, tau_y=tau_y, mu_b=mu, n_td=n_td, order=2, cfl=0.25),
    )  # fmt: skip
    s.advance(900.0)
    mid = slice(30, 90)
    assert np.abs(s.h[1, mid] / hf - 1).max() <= 0.02
    assert np.abs(s.qx[1, mid] / s.h[1, mid] / u_ref - 1).max() <= 0.02


def test_a_breach_on_a_steep_plane_never_exceeds_the_terminal_speed_of_its_deepest_cell_and_keeps_its_step():
    n, dx, slope = 80, 10.0, 0.3
    tau_y, mu, n_td = 10.0, 0.5, 0.07
    z = (slope * dx * np.arange(n)[::-1])[None, :].repeat(9, axis=0)
    br = Breach(cells=[(4, 4)], volume=20000.0, peak_discharge=11.0)
    s = SweSimulation(
        z, np.zeros_like(z), dx=dx, device="cpu", breach=br, boundaries={"x-max": "open"},
        params=SweParams(rho=RHO, tau_y=tau_y, mu_b=mu, n_td=n_td, order=2, cfl=0.25, max_dt=1.0),
    )  # fmt: skip
    s.advance(3600.0)
    hmax = float(s.maps()["max_depth_m"].max())
    bound = 1.05 * terminal_speed(hmax, slope, tau_y, mu, n_td)
    assert float(s.maps()["max_speed_m_s"].max()) <= bound
    assert (
        s.steps < 3600.0 / (0.25 * dx / (bound + math.sqrt(G * hmax))) * 1.5
    )  # steps follow the bounded speed, no collapse
    assert abs(s.balance_residual()) <= 1e-12


def test_a_negative_coefficient_is_rejected_before_any_kernel_launch():
    with pytest.raises(PhysicsError, match="swe-input-invalid"):
        SweSimulation(np.zeros((3, 3)), np.ones((3, 3)), dx=1.0, params=SweParams(n_td=-0.01), device="cpu")
    with pytest.raises(PhysicsError, match="swe-input-invalid"):
        SweSimulation(np.zeros((3, 3)), np.ones((3, 3)), dx=1.0, params=SweParams(n_td=float("nan")), device="cpu")
