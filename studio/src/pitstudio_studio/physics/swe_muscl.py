"""Second-order kernels of the shallow-water solver (spec 005, FR-005-23): MUSCL reconstruction and SSP Runge-Kutta 2.

The scheme is the second-order well-balanced, positivity-preserving scheme of Audusse, Bouchut, Bristeau, Klein and
Perthame (2004, "A fast and stable well-balanced scheme with hydrostatic reconstruction for shallow water flows",
SIAM J. Sci. Comput. 25(6):2050-2065, DOI 10.1137/S1064827503431090, section 4): the free surface eta = h + z,
the bed z and
the velocity are reconstructed linearly in every cell with a slope limiter; at each face the hydrostatic
reconstruction of the
paper (face bed max(z_L, z_R), depths max(0, h + z - z_face)) is applied to the reconstructed face values, and
the centred
source -g (h_E + h_W) / 2 (z_E - z_W) / dx of the cell balances the pressure of the reconstructed depths, so a
lake at rest
(constant eta) is an exact steady state. Because the bed is reconstructed too, a planar slope has no cliff at its
faces and a
thin film on a steep slope feels the full bed force g S (the first-order scheme loses it).

Slopes of the depth are clamped so that the face depths stay non-negative (the free-surface slope is kept and the
bed slope
of that cell is flattened accordingly, which keeps the lake at rest balanced at the shore). Limiters: minmod and
the monotonised
central (MC) limiter of van Leer (1977, J. Comput. Phys. 23:276-299, DOI 10.1016/0021-9991(77)90095-X). Time
stepping is the
two-stage strong-stability-preserving Runge-Kutta scheme (Heun) of Shu and Osher (1988, J. Comput. Phys. 77:439-471,
DOI 10.1016/0021-9991(88)90177-5); the breach source, the Bingham friction and the maps are applied once per step
after it.
The edge cells use first-order faces.
"""

from __future__ import annotations

import warp as wp

from pitstudio_studio.physics.swe import (
    HALF,
    ONE,
    ZERO,
    bingham_scale,
    face_flux,
    ghost_state,
    released_volume,
    velocity,
    velocity_ds,
)

A2 = wp.array2d(dtype=wp.float64)


@wp.func
def limited(a: wp.float64, b: wp.float64, kind: int) -> wp.float64:
    """Limited change over a cell from the two neighbour differences a (behind) and b (ahead): minmod (kind 0) or
    MC (1)."""
    out = ZERO
    if a * b > ZERO:
        aa = wp.abs(a)
        bb = wp.abs(b)
        m = wp.min(aa, bb)
        if kind == 1:
            m = wp.min(wp.float64(2.0) * m, HALF * (aa + bb))
        if a < ZERO:  # noqa: SIM108 (no conditional expression in a Warp function)
            out = -m
        else:
            out = m
    return out


@wp.func
def clamp_depth_slope(seta: wp.float64, sz: wp.float64, hc: wp.float64) -> wp.vec2d:
    """(depth change, bed change) over the cell: the depth change seta - sz limited to +-2 h so both face depths
    are >= 0."""
    sh = seta - sz
    lim = wp.float64(2.0) * hc
    if sh > lim:
        sh = lim
    if sh < -lim:
        sh = -lim
    return wp.vec2d(sh, seta - sh)


@wp.func
def face_flux2(
    h_l: wp.float64, qn_l: wp.float64, qt_l: wp.float64, z_l: wp.float64,
    h_r: wp.float64, qn_r: wp.float64, qt_r: wp.float64, z_r: wp.float64,
    g: wp.float64, h_dry: wp.float64,
) -> wp.vec4d:  # fmt: skip
    """`face_flux`, except at a face with a wet and a dry side (after the hydrostatic reconstruction): the flux
    is that of
    the exact wet-dry Riemann solution, a rarefaction fan (Toro 2001, "Shock-capturing methods for free-surface shallow
    flows", section 3.4.1). The Rusanov flux gives the newly wetted cell half the velocity of its wet neighbour, so a
    dry-bed front lags; the fan flux does not. Mass and momentum stay conservative: one flux per face."""
    zf = wp.max(z_l, z_r)
    hs_l = wp.max(ZERO, h_l + z_l - zf)
    hs_r = wp.max(ZERO, h_r + z_r - zf)
    out = face_flux(h_l, qn_l, qt_l, z_l, h_r, qn_r, qt_r, z_r, g, h_dry)
    if (hs_l <= h_dry) != (hs_r <= h_dry):
        hh = ZERO
        uu = ZERO
        ut = ZERO
        if hs_r <= h_dry:  # dry on the right: a rarefaction to the left of the face
            u_l = velocity(h_l, qn_l, h_dry)
            c_l = wp.sqrt(g * hs_l)
            ut = velocity(h_l, qt_l, h_dry)
            if u_l - c_l >= ZERO:
                hh = hs_l
                uu = u_l
            elif u_l + wp.float64(2.0) * c_l > ZERO:
                c = (u_l + wp.float64(2.0) * c_l) / wp.float64(3.0)
                hh = c * c / g
                uu = c
        else:  # dry on the left: the mirror image
            u_r = velocity(h_r, qn_r, h_dry)
            c_r = wp.sqrt(g * hs_r)
            ut = velocity(h_r, qt_r, h_dry)
            if u_r + c_r <= ZERO:
                hh = hs_r
                uu = u_r
            elif wp.float64(2.0) * c_r - u_r > ZERO:
                c = (wp.float64(2.0) * c_r - u_r) / wp.float64(3.0)
                hh = c * c / g
                uu = -c
        f1 = hh * uu
        f2 = hh * uu * uu + HALF * g * hh * hh
        out = wp.vec4d(
            f1, f2 + HALF * g * (h_l * h_l - hs_l * hs_l), f2 + HALF * g * (h_r * h_r - hs_r * hs_r), f1 * ut
        )
    return out


@wp.func
def one_side(uc: wp.float64, u_behind: wp.float64, u_ahead: wp.float64, h_behind: wp.float64, h_ahead: wp.float64,
             h_dry: wp.float64, kind: int) -> wp.float64:  # fmt: skip
    """Limited velocity change over a cell when both neighbours are wet, zero next to a dry cell (first order there)."""
    out = ZERO
    if h_behind > h_dry and h_ahead > h_dry:
        out = limited(uc - u_behind, u_ahead - uc, kind)
    return out


@wp.kernel
def slope_kernel(
    h: A2, qx: A2, qy: A2, z: A2,
    shx: A2, szx: A2, sux: A2, svx: A2, shy: A2, szy: A2, suy: A2, svy: A2,
    h_dry: wp.float64, eps: wp.float64, kind: int,
):  # fmt: skip
    """Limited changes over the cell of the depth, the bed and the velocity, along x and along y.

    An edge cell borrows the stencil of its interior neighbour (the bed and free-surface slopes continue to the
    edge), and its
    depth change is clamped by its own depth. A dry cell has no depth change and a flat bed: its bed does not
    enter its own
    update (its depth is zero) and a bed face below the surface of a wet neighbour would pour water into it,
    which breaks
    the lake at rest."""
    j, i = wp.tid()
    ny = h.shape[0]
    nx = h.shape[1]
    hc = h[j, i]
    shx[j, i] = ZERO
    szx[j, i] = ZERO
    sux[j, i] = ZERO
    svx[j, i] = ZERO
    shy[j, i] = ZERO
    szy[j, i] = ZERO
    suy[j, i] = ZERO
    svy[j, i] = ZERO
    if hc > h_dry:
        if nx > 2:
            ii = wp.min(wp.max(i, 1), nx - 2)
            hw = h[j, ii - 1]
            hm = h[j, ii]
            he = h[j, ii + 1]
            sz = limited(z[j, ii] - z[j, ii - 1], z[j, ii + 1] - z[j, ii], kind)
            seta = limited(hm + z[j, ii] - hw - z[j, ii - 1], he + z[j, ii + 1] - hm - z[j, ii], kind)
            cs = clamp_depth_slope(seta, sz, hc)
            shx[j, i] = cs[0]
            szx[j, i] = cs[1]
            um = velocity_ds(hm, qx[j, ii], h_dry, eps)
            vm = velocity_ds(hm, qy[j, ii], h_dry, eps)
            uw = velocity_ds(hw, qx[j, ii - 1], h_dry, eps)
            ue = velocity_ds(he, qx[j, ii + 1], h_dry, eps)
            sux[j, i] = one_side(um, uw, ue, hw, he, h_dry, kind)
            svx[j, i] = one_side(
                vm,
                velocity_ds(hw, qy[j, ii - 1], h_dry, eps),
                velocity_ds(he, qy[j, ii + 1], h_dry, eps),
                hw,
                he,
                h_dry,
                kind,
            )
            if hm <= h_dry:
                sux[j, i] = ZERO
                svx[j, i] = ZERO
        if ny > 2:
            jj = wp.min(wp.max(j, 1), ny - 2)
            hs = h[jj - 1, i]
            hm = h[jj, i]
            hn = h[jj + 1, i]
            sz = limited(z[jj, i] - z[jj - 1, i], z[jj + 1, i] - z[jj, i], kind)
            seta = limited(hm + z[jj, i] - hs - z[jj - 1, i], hn + z[jj + 1, i] - hm - z[jj, i], kind)
            cs = clamp_depth_slope(seta, sz, hc)
            shy[j, i] = cs[0]
            szy[j, i] = cs[1]
            um = velocity_ds(hm, qx[jj, i], h_dry, eps)
            vm = velocity_ds(hm, qy[jj, i], h_dry, eps)
            suy[j, i] = one_side(
                um,
                velocity_ds(hs, qx[jj - 1, i], h_dry, eps),
                velocity_ds(hn, qx[jj + 1, i], h_dry, eps),
                hs,
                hn,
                h_dry,
                kind,
            )
            svy[j, i] = one_side(
                vm,
                velocity_ds(hs, qy[jj - 1, i], h_dry, eps),
                velocity_ds(hn, qy[jj + 1, i], h_dry, eps),
                hs,
                hn,
                h_dry,
                kind,
            )
            if hm <= h_dry:
                suy[j, i] = ZERO
                svy[j, i] = ZERO


@wp.func
def fstate(
    h: A2, qx: A2, qy: A2, z: A2, sh: A2, sz: A2, su: A2, sv: A2, j: int, i: int,
    sgn: wp.float64, h_dry: wp.float64, eps: wp.float64,
) -> wp.vec4d:  # fmt: skip
    """Reconstructed (depth, u, v, bed) of cell (j, i) at its east or north face (sgn = +1) or west or south face
    (-1)."""
    hc = h[j, i]
    return wp.vec4d(
        hc + sgn * HALF * sh[j, i],
        velocity_ds(hc, qx[j, i], h_dry, eps) + sgn * HALF * su[j, i],
        velocity_ds(hc, qy[j, i], h_dry, eps) + sgn * HALF * sv[j, i],
        z[j, i] + sgn * HALF * sz[j, i],
    )


@wp.func
def ghost_face(
    gs: wp.vec3d, n_sign: wp.float64, axis_sign: wp.float64, z_face: wp.float64, h_dry: wp.float64
) -> wp.vec4d:
    """(depth, u, v, bed) of the ghost beyond a boundary face from `ghost_state` (depth, outward-normal and tangential
    momentum). The ghost bed is the edge cell's own face bed: the bed is continuous through the boundary, so a
    boundary adds
    no cliff and no head (an open edge cannot pour water in). `n_sign` is the sign of the outward normal along
    its axis and
    `axis_sign` is 1 for an x boundary and -1 for a y boundary (whose normal momentum is v)."""
    hg = gs[0]
    out = wp.vec4d(hg, ZERO, ZERO, z_face)
    if hg > h_dry:
        qn = n_sign * gs[1]
        if axis_sign > ZERO:
            out = wp.vec4d(hg, qn / hg, gs[2] / hg, z_face)
        else:
            out = wp.vec4d(hg, gs[2] / hg, qn / hg, z_face)
    return out


@wp.kernel
def stage_kernel(
    h: A2, qx: A2, qy: A2, z: A2,
    shx: A2, szx: A2, sux: A2, svx: A2, shy: A2, szy: A2, suy: A2, svy: A2,
    h_out: A2, qx_out: A2, qy_out: A2, out_vol: A2, clipped: A2,
    bc: wp.array(dtype=wp.int32), inflow: wp.array2d(dtype=wp.float64), dt_arr: wp.array(dtype=wp.float64),
    dx: wp.float64, dy: wp.float64, g: wp.float64, h_dry: wp.float64, w: wp.float64,
    rho: wp.float64, tau_y: wp.float64, mu: wp.float64, n_td: wp.float64, eps: wp.float64,
    flag: wp.array(dtype=wp.int32),
):  # fmt: skip
    """One forward-Euler stage S + dt L(S) of the flux and bed terms (L is the second-order spatial operator),
    followed by
    the implicit Bingham friction of the stage: the friction relaxes in a time far shorter than the step, so a
    stage left
    without it would be pushed far from the balance the friction keeps, and every boundary would see that error."""
    j, i = wp.tid()
    ny = h.shape[0]
    nx = h.shape[1]
    dt = dt_arr[0]
    hc = h[j, i]
    qxc = qx[j, i]
    qyc = qy[j, i]
    cw = fstate(h, qx, qy, z, shx, szx, sux, svx, j, i, -ONE, h_dry, eps)
    ce = fstate(h, qx, qy, z, shx, szx, sux, svx, j, i, ONE, h_dry, eps)
    cs = fstate(h, qx, qy, z, shy, szy, suy, svy, j, i, -ONE, h_dry, eps)
    cn = fstate(h, qx, qy, z, shy, szy, suy, svy, j, i, ONE, h_dry, eps)

    lw = cw
    if i > 0:
        lw = fstate(h, qx, qy, z, shx, szx, sux, svx, j, i - 1, ONE, h_dry, eps)
    else:
        gs = ghost_state(
            bc[0],
            cw[0],
            -cw[0] * cw[1],
            cw[0] * cw[2],
            inflow[0, 0],
            -inflow[0, 0] * inflow[0, 1],
            inflow[0, 0] * inflow[0, 2],
        )
        lw = ghost_face(gs, -ONE, ONE, cw[3], h_dry)
    fw = face_flux2(lw[0], lw[0] * lw[1], lw[0] * lw[2], lw[3], cw[0], cw[0] * cw[1], cw[0] * cw[2], cw[3], g, h_dry)

    re = ce
    if i < nx - 1:
        re = fstate(h, qx, qy, z, shx, szx, sux, svx, j, i + 1, -ONE, h_dry, eps)
    else:
        gs = ghost_state(
            bc[1],
            ce[0],
            ce[0] * ce[1],
            ce[0] * ce[2],
            inflow[1, 0],
            inflow[1, 0] * inflow[1, 1],
            inflow[1, 0] * inflow[1, 2],
        )
        re = ghost_face(gs, ONE, ONE, ce[3], h_dry)
    fe = face_flux2(ce[0], ce[0] * ce[1], ce[0] * ce[2], ce[3], re[0], re[0] * re[1], re[0] * re[2], re[3], g, h_dry)

    ls = cs
    if j > 0:
        ls = fstate(h, qx, qy, z, shy, szy, suy, svy, j - 1, i, ONE, h_dry, eps)
    else:
        gs = ghost_state(
            bc[2],
            cs[0],
            -cs[0] * cs[2],
            cs[0] * cs[1],
            inflow[2, 0],
            -inflow[2, 0] * inflow[2, 2],
            inflow[2, 0] * inflow[2, 1],
        )
        ls = ghost_face(gs, -ONE, -ONE, cs[3], h_dry)
    gsf = face_flux2(ls[0], ls[0] * ls[2], ls[0] * ls[1], ls[3], cs[0], cs[0] * cs[2], cs[0] * cs[1], cs[3], g, h_dry)

    rn = cn
    if j < ny - 1:
        rn = fstate(h, qx, qy, z, shy, szy, suy, svy, j + 1, i, -ONE, h_dry, eps)
    else:
        gs = ghost_state(
            bc[3],
            cn[0],
            cn[0] * cn[2],
            cn[0] * cn[1],
            inflow[3, 0],
            inflow[3, 0] * inflow[3, 2],
            inflow[3, 0] * inflow[3, 1],
        )
        rn = ghost_face(gs, ONE, -ONE, cn[3], h_dry)
    gnf = face_flux2(cn[0], cn[0] * cn[2], cn[0] * cn[1], cn[3], rn[0], rn[0] * rn[2], rn[0] * rn[1], rn[3], g, h_dry)

    leaving = ZERO
    if i == 0:
        leaving -= fw[0] * dy
    if i == nx - 1:
        leaving += fe[0] * dy
    if j == 0:
        leaving -= gsf[0] * dx
    if j == ny - 1:
        leaving += gnf[0] * dx
    out_vol[j, i] = out_vol[j, i] + w * leaving * dt

    # centred bed source of the cell: -g (h_E + h_W) / 2 (z_E - z_W) / dx, balancing the pressure of the
    # reconstructed depths
    sx = -g * HALF * (ce[0] + cw[0]) * (ce[3] - cw[3]) / dx
    sy = -g * HALF * (cn[0] + cs[0]) * (cn[3] - cs[3]) / dy
    hn_ = hc - dt / dx * (fe[0] - fw[0]) - dt / dy * (gnf[0] - gsf[0])
    mx = qxc - dt / dx * (fe[1] - fw[2]) - dt / dy * (gnf[3] - gsf[3]) + dt * sx
    my = qyc - dt / dx * (fe[3] - fw[3]) - dt / dy * (gnf[1] - gsf[2]) + dt * sy
    if not wp.isfinite(hn_) or not wp.isfinite(mx) or not wp.isfinite(my):
        flag[0] = 1
    if hn_ < ZERO:
        clipped[j, i] = clipped[j, i] - w * hn_ * dx * dy
        hn_ = ZERO
    if hn_ < h_dry:
        mx = ZERO
        my = ZERO
    else:
        s_fric = bingham_scale(wp.sqrt(mx * mx + my * my), hn_, dt, rho, tau_y, mu, g, n_td)
        mx = mx * s_fric
        my = my * s_fric
    h_out[j, i] = hn_
    qx_out[j, i] = mx
    qy_out[j, i] = my


@wp.kernel
def finish_kernel(
    h: A2, qx: A2, qy: A2, hb: A2, qxb: A2, qyb: A2, h_new: A2, qx_new: A2, qy_new: A2, clipped: A2,
    arrival: A2, h_max: A2, v_max: A2, breach: wp.array2d(dtype=wp.int32), bparams: wp.array(dtype=wp.float64),
    clock: wp.array(dtype=wp.float64), dt_arr: wp.array(dtype=wp.float64),
    dx: wp.float64, dy: wp.float64, h_dry: wp.float64, h_thr: wp.float64,
    flag: wp.array(dtype=wp.int32),
):  # fmt: skip
    """U^{n+1} = (U + U2) / 2 of the SSP-RK2 step (the stages carry the friction), then the breach source and the
    maps."""
    j, i = wp.tid()
    dt = dt_arr[0]
    t = clock[0]
    hc = h[j, i]
    hn_ = HALF * (hc + hb[j, i])
    mx = HALF * (qx[j, i] + qxb[j, i])
    my = HALF * (qy[j, i] + qyb[j, i])
    if breach[j, i] != 0:
        n_cells = bparams[5]
        dv = released_volume(t + dt - bparams[3], bparams[0], bparams[1], bparams[2]) - released_volume(
            t - bparams[3], bparams[0], bparams[1], bparams[2]
        )
        hn_ = hn_ + dv / (n_cells * dx * dy)
    if not wp.isfinite(hn_) or not wp.isfinite(mx) or not wp.isfinite(my):
        flag[0] = 1
    if hn_ < ZERO:
        clipped[j, i] = clipped[j, i] - hn_ * dx * dy
        hn_ = ZERO
    if hn_ < h_dry:
        mx = ZERO
        my = ZERO
    h_new[j, i] = hn_
    qx_new[j, i] = mx
    qy_new[j, i] = my
    if hn_ > h_max[j, i]:
        h_max[j, i] = hn_
    if hn_ > h_dry:
        speed = wp.sqrt(mx * mx + my * my) / hn_
        if speed > v_max[j, i]:
            v_max[j, i] = speed
    if arrival[j, i] < ZERO and hn_ > h_thr:
        t_hit = t + dt
        if hc < h_thr and hn_ > hc:
            t_hit = t + dt * (h_thr - hc) / (hn_ - hc)
        arrival[j, i] = t_hit
