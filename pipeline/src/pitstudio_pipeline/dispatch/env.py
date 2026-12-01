# ruff: noqa: E501
"""The vectorised haul-cycle environment of learned dispatch (FR-007-23, FR-007-24, FR-007-43, P-007-13, P-007-08).

B independent copies of a scenario's haul cycle are simulated as PyTorch tensors on the CPU or a CUDA device. The environment is
event-stepped: each `step` takes one dispatch decision per copy (the deciding truck chooses a loader), then every copy advances through
its loader and dump queues (FCFS, loader capacity n_spots, one dump spot per dump) until its next decision. A truck that completes a dump
is decided at the next multiple of the tick `dt_s` at or after the completion. Leg times are the free-flow times of the reference
router, service times and payloads follow the bundle's variate profile (deterministic, exponential or engine families), and the reward
of a decision is the tonnes dumped in (t_k, t_{k+1}] divided by 1,000. There is no traffic layer (the traffic-mode gap is reported by
`dispatch.fidelity`, SC-007-04).

Randomness is counter based: draw j of copy b is a hash of (seed_b, j), so the trajectory of a copy does not depend on the batch.
Padding: fleets to 40 trucks and targets to 16, with masks (DC-007-04).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import torch

from ..haulage.errors import InvalidEnvConfig

MAX_TRUCKS, MAX_TARGETS = 40, 16
TRUCK_DIM, TARGET_DIM = 12, 9
MAX_DT_S = 10.0
INF = float("inf")
S_TRAVEL_EMPTY, S_QUEUE_LOADER, S_LOADING, S_TRAVEL_LOADED, S_QUEUE_DUMP, S_DUMPING, S_AWAIT = range(7)
_TIE_EPS = 1e-9

_MASK64 = (1 << 64) - 1


def _signed(x: int) -> int:
    x &= _MASK64
    return x - (1 << 64) if x >> 63 else x


_GOLDEN, _C1, _C2 = (_signed(c) for c in (0x9E3779B97F4A7C15, 0xBF58476D1CE4E5B9, 0x94D049BB133111EB))
_KEY_SALT = _signed(0x2545F4914F6CDD1D)


def _srl(z: torch.Tensor, k: int) -> torch.Tensor:
    """Logical shift right of an int64 tensor."""
    return (z >> k) & ((1 << (64 - k)) - 1)


def splitmix64(z: torch.Tensor) -> torch.Tensor:
    """The SplitMix64 finaliser on an int64 tensor (two's-complement wrap-around multiplication)."""
    z = (z ^ _srl(z, 30)) * _C1
    z = (z ^ _srl(z, 27)) * _C2
    return z ^ _srl(z, 31)


def _positive(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


@dataclass(frozen=True)
class EnvConfig:
    """Everything the environment needs from a scenario bundle, validated (FR-007-43). Times are seconds."""

    horizon_s: float
    dt_s: float
    profile: str
    truck_ids: tuple[int, ...]
    loader_nodes: tuple[int, ...]
    dump_nodes: tuple[int, ...]
    start_slot: tuple[int, ...]  # per truck: the target slot of its start loader
    spots: tuple[int, ...]  # per target
    dest: tuple[int, ...]  # per target: index of its declared dump
    time_cv: tuple[float, ...]  # per target
    load_mean_s: tuple[tuple[float, ...], ...]  # [truck][target]
    loaded_leg_s: tuple[tuple[float, ...], ...]  # [truck][target]: loader to its dump
    empty_leg_s: tuple[tuple[tuple[float, ...], ...], ...]  # [truck][dump][target]
    payload_mean_t: tuple[float, ...]
    payload_sd_t: tuple[float, ...]
    dump_mean_s: float
    dump_cv: float
    fixture: bool = False
    meta: Mapping[str, Any] = field(default_factory=dict)

    @property
    def n_trucks(self) -> int:
        return len(self.truck_ids)

    @property
    def n_targets(self) -> int:
        return len(self.loader_nodes)

    @classmethod
    def from_bundle(cls, bundle: dict, *, dt_s: float = 10.0, dilation: float = 1.0) -> EnvConfig:
        if (
            isinstance(dt_s, bool)
            or not isinstance(dt_s, (int, float))
            or not math.isfinite(dt_s)
            or not 0.0 < dt_s <= MAX_DT_S
        ):
            raise InvalidEnvConfig(f"dt_s must be a finite number in (0, {MAX_DT_S:g}] seconds, got {dt_s!r}")
        if not _positive(dilation):
            raise InvalidEnvConfig(f"dilation must be a finite number > 0, got {dilation!r}")
        try:
            return cls._build(bundle, float(dt_s), float(dilation))
        except InvalidEnvConfig:
            raise
        except (KeyError, TypeError, IndexError) as exc:
            raise InvalidEnvConfig(f"the bundle lacks or mistypes a field the environment needs: {exc!r}") from exc

    @classmethod
    def _build(cls, bundle: dict, dt_s: float, dilation: float) -> EnvConfig:
        fleet, loaders = (
            sorted(bundle["fleet"], key=lambda t: t["id"]),
            sorted(bundle["loaders"], key=lambda ld: ld["node"]),
        )
        if not 1 <= len(fleet) <= MAX_TRUCKS:
            raise InvalidEnvConfig(f"1 to {MAX_TRUCKS} trucks are supported, got {len(fleet)}")
        if not 1 <= len(loaders) <= MAX_TARGETS:
            raise InvalidEnvConfig(f"1 to {MAX_TARGETS} targets (loaders) are supported, got {len(loaders)}")
        for s in bundle["network"]["segments"]:
            if not _positive(s["length_m"]) or not _positive(s["speed_limit_kmh"]):
                raise InvalidEnvConfig(f"segment {s.get('id')}: length_m and speed_limit_kmh must be finite and > 0")
        consts = bundle["engine_constants"]
        dump_mean, dump_cv = consts["dump_mean_s"], consts.get("dump_cv", 0.15)
        if (
            not _positive(dump_mean)
            or not isinstance(dump_cv, (int, float))
            or not math.isfinite(dump_cv)
            or dump_cv < 0
        ):
            raise InvalidEnvConfig("dump_mean_s must be finite and > 0 and dump_cv finite and >= 0")
        eq = bundle["equipment"]
        lclass = {c["name"]: c for c in eq["loader_classes"]}
        tclass = {c["name"]: c for c in eq["truck_classes"]}
        for c in lclass.values():
            if not _positive(c["pass_time_s"]) or not _positive(c["spot_time_s"]) or not _positive(c["pass_t"]):
                raise InvalidEnvConfig(
                    f"loader class {c['name']}: pass_t, pass_time_s and spot_time_s must be finite and > 0"
                )
        from ..haulage.adapter import (
            _network,  # the reference router over the bundle's network, as the adapter builds it
        )

        try:
            net, _zones, junctions = _network(bundle)
        except Exception as exc:  # the engine's own validation of a malformed network
            raise InvalidEnvConfig(f"the network cannot be built: {exc}") from exc
        from minehaulsim.equipment.catalog import TRUCKS
        from minehaulsim.network.routing import Router

        router = Router(net, junctions=junctions)
        slot = {ld["node"]: k for k, ld in enumerate(loaders)}
        dump_nodes = tuple(bundle["dumps"])
        dump_index = {d: k for k, d in enumerate(dump_nodes)}
        dest = tuple(dump_index[ld.get("destination_dump") or dump_nodes[0]] for ld in loaders)
        time_cv = tuple(float(lclass[ld["loader_class"]]["time_cv"]) for ld in loaders)

        def route(a: int, b: int, unit: Any, loaded: bool) -> float:
            try:
                return float(router.route(a, b, unit, loaded=loaded).time_s)
            except Exception:  # unreachable: the engine raises a typed no-route error
                return INF

        cache: dict[str, tuple[Any, Any]] = {}
        load_mean, loaded_leg, empty_leg, pay_mean, pay_sd, start = [], [], [], [], [], []
        for t in fleet:
            tname = t["truck_class"]
            tc = tclass[tname]
            if tname not in cache:
                unit = TRUCKS[tname]
                loaded = [route(ld["node"], dump_nodes[dest[k]], unit, True) for k, ld in enumerate(loaders)]
                empty = [[route(dn, ld["node"], unit, False) for ld in loaders] for dn in dump_nodes]
                cache[tname] = (loaded, empty)
            loaded, empty = cache[tname]
            loaded_leg.append(tuple(loaded))
            empty_leg.append(tuple(tuple(row) for row in empty))
            row = []
            for ld in loaders:
                lc = lclass[ld["loader_class"]]
                row.append(
                    float(
                        math.ceil(tc["payload_mean_t"] / lc["pass_t"]) * lc["pass_time_s"] * dilation
                        + lc["spot_time_s"] * dilation
                    )
                )
            load_mean.append(tuple(row))
            pay_mean.append(float(tc["payload_mean_t"]))
            pay_sd.append(float(tc["payload_sd_t"]))
            start.append(slot[t["start_loader"]])
        if not all(math.isfinite(x) and x > 0 for row in load_mean for x in row):
            raise InvalidEnvConfig("a loading time is not finite and positive")
        return cls(
            horizon_s=float(bundle["horizon_s"]),
            dt_s=dt_s,
            profile=str(bundle["variate_profile"]),
            truck_ids=tuple(t["id"] for t in fleet),
            loader_nodes=tuple(ld["node"] for ld in loaders),
            dump_nodes=dump_nodes,
            start_slot=tuple(start),
            spots=tuple(int(ld["n_spots"]) for ld in loaders),
            dest=dest,
            time_cv=time_cv,
            load_mean_s=tuple(load_mean),
            loaded_leg_s=tuple(loaded_leg),
            empty_leg_s=tuple(empty_leg),
            payload_mean_t=tuple(pay_mean),
            payload_sd_t=tuple(pay_sd),
            dump_mean_s=float(dump_mean),
            dump_cv=float(dump_cv),
            fixture=bundle.get("fixture") is True,
        )


@dataclass
class StepResult:
    obs: dict[str, torch.Tensor]
    reward: torch.Tensor
    done: torch.Tensor
    info: dict[str, torch.Tensor]


class VectorEnv:
    """B independent copies of the haul cycle; see the module docstring."""

    def __init__(self, config: EnvConfig, *, batch: int, seeds: Sequence[int], device: str = "cpu") -> None:
        if isinstance(batch, bool) or not isinstance(batch, int) or batch < 1:
            raise InvalidEnvConfig(f"batch must be an integer >= 1, got {batch!r}")
        if len(seeds) != batch or any(
            isinstance(s, bool) or not isinstance(s, int) or not 0 <= s < 2**63 for s in seeds
        ):
            raise InvalidEnvConfig("seeds needs one integer in [0, 2^63) per copy")
        self.config, self.batch, self.device = config, batch, torch.device(device)
        c, dev = config, self.device
        f64 = dict(dtype=torch.float64, device=dev)
        self.N, self.L, self.D = c.n_trucks, c.n_targets, len(c.dump_nodes)
        self._seeds = torch.tensor(list(seeds), dtype=torch.int64, device=dev)
        self._ar = torch.arange(batch, device=dev)
        self._slots = torch.arange(self.N, device=dev)
        self._lslots = torch.arange(self.L, device=dev)
        self._spots = torch.tensor(c.spots, dtype=torch.int64, device=dev)
        self._dest = torch.tensor(c.dest, dtype=torch.int64, device=dev)
        self._cv = torch.tensor(c.time_cv, **f64)
        self._load_mean = torch.tensor(c.load_mean_s, **f64)  # [N, L]
        self._loaded_leg = torch.tensor(c.loaded_leg_s, **f64)  # [N, L]
        self._empty_leg = torch.tensor(c.empty_leg_s, **f64)  # [N, D, L]
        self._pay_mean = torch.tensor(c.payload_mean_t, **f64)
        self._pay_sd = torch.tensor(c.payload_sd_t, **f64)
        self._start = torch.tensor(c.start_slot, dtype=torch.int64, device=dev)
        # a target is usable by truck n deciding at dump d when the truck can drive there empty and bring its load back to the declared dump
        self._usable = torch.isfinite(self._empty_leg) & torch.isfinite(self._loaded_leg).unsqueeze(1)  # [N, D, L]
        self._any_usable = self._usable.any(dim=2)  # [N, D]
        self.start_slot = self._start
        self.reset()

    # ------------------------------------------------------------------------------------------------------------------
    # randomness: draw j of copy b is splitmix64(key_b + (j + 1) * golden)
    # ------------------------------------------------------------------------------------------------------------------
    def _draw(self, mask: torch.Tensor) -> torch.Tensor:
        """A uniform in (0, 1) per copy; the counter of a copy advances only where `mask` is true."""
        z = splitmix64(self._key + (self._ctr + 1) * _GOLDEN)
        self._ctr = self._ctr + mask.to(torch.int64)
        return (_srl(z, 11).to(torch.float64) + 0.5) * (1.0 / (1 << 53))

    @staticmethod
    def _unit_lognormal(u: torch.Tensor, sigma: torch.Tensor) -> torch.Tensor:
        return torch.exp(sigma * torch.special.ndtri(u) - 0.5 * sigma * sigma)

    def _service(self, u: torch.Tensor, mean: torch.Tensor, cv: torch.Tensor) -> torch.Tensor:
        p = self.config.profile
        if p == "exponential":
            return mean * (-torch.log(u))
        if p == "deterministic":
            return mean
        return mean * self._unit_lognormal(u, cv)

    def _payload(self, u: torch.Tensor, n: torch.Tensor) -> torch.Tensor:
        mean = self._pay_mean[n]
        if self.config.profile != "engine":
            return mean
        draw = mean + self._pay_sd[n] * torch.special.ndtri(u)
        return torch.minimum(torch.maximum(draw, 0.5 * mean), torch.full_like(mean, 400.0))

    # ------------------------------------------------------------------------------------------------------------------
    # state
    # ------------------------------------------------------------------------------------------------------------------
    def reset(self) -> StepResult:
        B, N, L, D, dev = self.batch, self.N, self.L, self.D, self.device
        f64 = dict(dtype=torch.float64, device=dev)
        self._key = splitmix64(self._seeds ^ _KEY_SALT)
        self._ctr = torch.zeros(B, dtype=torch.int64, device=dev)
        self.state = torch.zeros(
            B, N, dtype=torch.int64, device=dev
        )  # all trucks arrive at their start loader at t = 0
        self.target = self._start.unsqueeze(0).expand(B, N).clone()
        self.t_ev = torch.zeros(B, N, **f64)
        self.t_q = torch.zeros(B, N, **f64)
        self.t_dec = torch.full((B, N), INF, **f64)
        self.dump_at = torch.zeros(B, N, dtype=torch.int64, device=dev)
        self.payload = torch.zeros(B, N, **f64)
        self.l_busy = torch.zeros(B, L, dtype=torch.int64, device=dev)
        self.d_busy = torch.zeros(B, D, dtype=torch.int64, device=dev)
        self.tonnes = torch.zeros(B, **f64)
        self.done = torch.zeros(B, dtype=torch.bool, device=dev)
        self.cur_time = torch.zeros(B, **f64)
        self.deciding = torch.zeros(B, dtype=torch.int64, device=dev)
        self._advance(~self.done)
        return StepResult(self._obs(), torch.zeros(B, dtype=torch.float32, device=dev), self.done.clone(), self._info())

    def _info(self) -> dict[str, torch.Tensor]:
        time = torch.where(self.done, torch.full_like(self.cur_time, self.config.horizon_s), self.cur_time)
        return {"time_s": time.clone(), "deciding": self.deciding.clone(), "tonnes": self.tonnes.clone()}

    def _first(self, cand: torch.Tensor) -> torch.Tensor:
        """The lowest slot among the true entries of a [B, N] mask (argmax returns the first maximum)."""
        return torch.argmax(cand.to(torch.int8), dim=1)

    def _head(self, qmask: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """The queued truck that entered first (ties by the lowest slot) among the trucks of `qmask` [B, N], and whether one exists."""
        keys = torch.where(qmask, self.t_q, torch.full_like(self.t_q, INF))
        m = keys.min(dim=1).values
        return self._first(qmask & (keys == m.unsqueeze(1))), qmask.any(dim=1)

    def _set(self, tensor: torch.Tensor, sel: torch.Tensor, value: torch.Tensor | float | int) -> torch.Tensor:
        v = value.unsqueeze(1) if isinstance(value, torch.Tensor) else value
        return torch.where(sel, v, tensor)

    def _advance(self, work: torch.Tensor) -> None:
        """Process events in time order for the copies of `work` until each one has its next decision or reaches the horizon."""
        H, dt = self.config.horizon_s, self.config.dt_s
        ar, slots = self._ar, self._slots
        while True:
            ev_min = self.t_ev.min(dim=1).values
            dec_min = self.t_dec.min(dim=1).values
            has_dec = dec_min < H
            limit = torch.where(has_dec, dec_min, torch.full_like(dec_min, H))
            active = work & (ev_min <= limit) & torch.isfinite(ev_min)
            if not bool(active.any()):
                # a pending decision with no usable target parks its truck (as the engine parks a truck with no serviceable loader)
                dec_idx = self._first((self.t_dec == dec_min.unsqueeze(1)) & torch.isfinite(self.t_dec))
                nothing = work & has_dec & ~self._any_usable[dec_idx, self.dump_at[ar, dec_idx]]
                if bool(nothing.any()):
                    sel = (slots.unsqueeze(0) == dec_idx.unsqueeze(1)) & nothing.unsqueeze(1)
                    self.t_dec = self._set(self.t_dec, sel, INF)
                    continue
                self.deciding = torch.where(work & has_dec, dec_idx, self.deciding)
                self.cur_time = torch.where(work & has_dec, dec_min, self.cur_time)
                self.done = self.done | (work & ~has_dec)
                return
            n = self._first(self.t_ev == ev_min.unsqueeze(1))
            t = ev_min
            s, ld = self.state[ar, n], self.target[ar, n]
            d = self._dest[ld]
            m_arr_l, m_end_l = active & (s == S_TRAVEL_EMPTY), active & (s == S_LOADING)
            m_arr_d, m_end_d = active & (s == S_TRAVEL_LOADED), active & (s == S_DUMPING)
            sel_n = slots.unsqueeze(0) == n.unsqueeze(1)
            spots_l = self._spots[ld]
            start0 = m_arr_l & (self.l_busy[ar, ld] < spots_l)
            queue0 = m_arr_l & ~start0
            start3 = m_arr_d & (self.d_busy[ar, d] == 0)
            queue3 = m_arr_d & ~start3
            # queue heads for the loader just freed and the dump just freed
            qmask_l = (self.state == S_QUEUE_LOADER) & (self.target == ld.unsqueeze(1))
            head_l, has_head_l = self._head(qmask_l)
            qmask_d = (self.state == S_QUEUE_DUMP) & (self._dest[self.target] == d.unsqueeze(1))
            head_d, has_head_d = self._head(qmask_d)
            take_l = m_end_l & has_head_l
            take_d = m_end_d & has_head_d
            u_a = self._draw(start0 | m_end_l | start3 | take_d)
            u_b = self._draw(take_l)
            cv = self._cv[ld]
            load_t = self._service(u_a, self._load_mean[n, ld], cv)
            dump_t = self._service(
                u_a, torch.full_like(t, self.config.dump_mean_s), torch.full_like(t, self.config.dump_cv)
            )
            pay = self._payload(u_a, n)
            load_t_head = self._service(u_b, self._load_mean[head_l, ld], cv)
            sel_hl = (slots.unsqueeze(0) == head_l.unsqueeze(1)) & take_l.unsqueeze(1)
            sel_hd = (slots.unsqueeze(0) == head_d.unsqueeze(1)) & take_d.unsqueeze(1)
            st, tev, tq, pl, dat = self.state, self.t_ev, self.t_q, self.payload, self.dump_at
            # a truck arrives at its loader: it starts loading when a spot is free, else it queues
            sel = sel_n & start0.unsqueeze(1)
            st, tev = self._set(st, sel, S_LOADING), self._set(tev, sel, t + load_t)
            sel = sel_n & queue0.unsqueeze(1)
            st, tev, tq = self._set(st, sel, S_QUEUE_LOADER), self._set(tev, sel, INF), self._set(tq, sel, t)
            # a truck finishes loading: it leaves loaded; the next queued truck of the loader starts
            sel = sel_n & m_end_l.unsqueeze(1)
            st, tev, pl = (
                self._set(st, sel, S_TRAVEL_LOADED),
                self._set(tev, sel, t + self._loaded_leg[n, ld]),
                self._set(pl, sel, pay),
            )
            st, tev = self._set(st, sel_hl, S_LOADING), self._set(tev, sel_hl, t + load_t_head)
            # a truck arrives at its dump
            sel = sel_n & start3.unsqueeze(1)
            st, tev = self._set(st, sel, S_DUMPING), self._set(tev, sel, t + dump_t)
            sel = sel_n & queue3.unsqueeze(1)
            st, tev, tq = self._set(st, sel, S_QUEUE_DUMP), self._set(tev, sel, INF), self._set(tq, sel, t)
            # a truck finishes dumping: its tonnes count, it awaits its decision at the next tick, the next queued truck dumps
            sel = sel_n & m_end_d.unsqueeze(1)
            tick = torch.ceil(t / dt - _TIE_EPS) * dt
            st, tev, dat = self._set(st, sel, S_AWAIT), self._set(tev, sel, INF), self._set(dat, sel, d)
            self.t_dec = self._set(self.t_dec, sel, tick)
            st, tev = self._set(st, sel_hd, S_DUMPING), self._set(tev, sel_hd, t + dump_t)
            self.state, self.t_ev, self.t_q, self.payload, self.dump_at = st, tev, tq, pl, dat
            self.tonnes = self.tonnes + torch.where(m_end_d, self.payload[ar, n], torch.zeros_like(t))
            l_busy, d_busy = self.l_busy, self.d_busy
            one_l = (self._lslots.unsqueeze(0) == ld.unsqueeze(1)).to(torch.int64)
            one_d = (torch.arange(self.D, device=self.device).unsqueeze(0) == d.unsqueeze(1)).to(torch.int64)
            # spots: +1 for a start at arrival, for a queued truck that takes the freed spot the count is unchanged, -1 when nobody takes it
            self.l_busy = l_busy + one_l * (start0.to(torch.int64) - (m_end_l & ~has_head_l).to(torch.int64)).unsqueeze(
                1
            )
            self.d_busy = d_busy + one_d * (start3.to(torch.int64) - (m_end_d & ~has_head_d).to(torch.int64)).unsqueeze(
                1
            )

    # ------------------------------------------------------------------------------------------------------------------
    # observations
    # ------------------------------------------------------------------------------------------------------------------
    def _target_mask(self) -> torch.Tensor:
        ar = self._ar
        usable = self._usable[self.deciding, self.dump_at[ar, self.deciding]]  # [B, L]
        return usable & ~self.done.unsqueeze(1)

    def _obs(self) -> dict[str, torch.Tensor]:
        B, N, L, dev = self.batch, self.N, self.L, self.device
        ar, now = self._ar, self.cur_time
        h = 3600.0
        state = self.state
        sel_dec = (self._slots.unsqueeze(0) == self.deciding.unsqueeze(1)) & ~self.done.unsqueeze(1)
        one_hot = torch.nn.functional.one_hot(state, 7).to(torch.float32)
        left = torch.where(
            torch.isfinite(self.t_ev), (self.t_ev - now.unsqueeze(1)).clamp_min(0.0), torch.zeros_like(self.t_ev)
        )
        travelling = (state == S_TRAVEL_EMPTY) | (state == S_TRAVEL_LOADED)
        timed = travelling | (state == S_LOADING) | (state == S_DUMPING)
        loaded = (state == S_TRAVEL_LOADED) | (state == S_QUEUE_DUMP) | (state == S_DUMPING)
        truck = torch.zeros(B, MAX_TRUCKS, TRUCK_DIM, dtype=torch.float32, device=dev)
        truck[:, :N, :7] = one_hot
        truck[:, :N, 7] = torch.where(
            loaded, self.payload / self._pay_mean.unsqueeze(0), torch.zeros_like(self.payload)
        ).to(torch.float32)
        truck[:, :N, 8] = torch.where(timed, left / h, torch.zeros_like(left)).to(torch.float32)
        truck[:, :N, 9] = torch.where(travelling, left / h, torch.zeros_like(left)).to(torch.float32)
        truck[:, :N, 10] = sel_dec.to(torch.float32)
        truck[:, :N, 11] = 1.0
        truck_mask = torch.zeros(B, MAX_TRUCKS, dtype=torch.bool, device=dev)
        truck_mask[:, :N] = True
        # targets
        mask = self._target_mask()
        tgt_eq = self.target.unsqueeze(2) == self._lslots.view(1, 1, L)  # [B, N, L]
        queued = ((state == S_QUEUE_LOADER).unsqueeze(2) & tgt_eq).sum(dim=1)
        inbound = ((state == S_TRAVEL_EMPTY).unsqueeze(2) & tgt_eq).sum(dim=1)
        loading = (state == S_LOADING).unsqueeze(2) & tgt_eq
        end_in_service = (
            torch.where(loading, self.t_ev.unsqueeze(2), torch.full((B, N, L), INF, dtype=torch.float64, device=dev))
            .min(dim=1)
            .values
        )
        until_free = torch.where(
            self.l_busy < self._spots.unsqueeze(0),
            torch.zeros_like(end_in_service),
            (end_in_service - now.unsqueeze(1)).clamp_min(0.0),
        )
        n_dec = self.deciding
        mean_s = self._load_mean[n_dec]  # [B, L]
        backlog = until_free + (queued + inbound).to(torch.float64) * mean_s
        eta = self._empty_leg[n_dec, self.dump_at[ar, n_dec]]  # [B, L]
        eta = torch.where(mask, eta, torch.zeros_like(eta))
        target = torch.zeros(B, MAX_TARGETS, TARGET_DIM, dtype=torch.float32, device=dev)
        valid = torch.ones(B, L, dtype=torch.float32, device=dev)
        cols = (
            valid,
            queued / 40.0,
            inbound / 40.0,
            until_free / h,
            backlog / h,
            mean_s / h,
            eta / h,
            (self._spots.to(torch.float32) / 4.0).unsqueeze(0).expand(B, L),
            mask.to(torch.float32),
        )
        for k, col in enumerate(cols):
            target[:, :L, k] = col.to(torch.float32)
        target_mask = torch.zeros(B, MAX_TARGETS, dtype=torch.bool, device=dev)
        target_mask[:, :L] = mask
        return {"truck": truck, "target": target, "truck_mask": truck_mask, "target_mask": target_mask}

    # ------------------------------------------------------------------------------------------------------------------
    # stepping
    # ------------------------------------------------------------------------------------------------------------------
    def step(self, actions: torch.Tensor) -> StepResult:
        if not isinstance(actions, torch.Tensor) or actions.dtype != torch.int64:
            raise TypeError("actions must be a torch.LongTensor")
        if actions.shape != (self.batch,):
            raise ValueError(f"actions must have shape ({self.batch},), got {tuple(actions.shape)}")
        actions = actions.to(self.device)
        live = ~self.done
        in_range = (actions >= 0) & (actions < MAX_TARGETS)
        if bool((live & ~in_range).any()):
            raise ValueError(f"an action is outside [0, {MAX_TARGETS})")
        ar = self._ar
        allowed = self._target_mask()[ar, actions.clamp(0, self.L - 1)] & (actions < self.L)
        if bool((live & ~allowed).any()):
            raise ValueError(
                "an action names a target that is masked (not serviceable or not reachable) for the deciding truck"
            )
        before = self.tonnes.clone()
        n, sel = self.deciding, (self._slots.unsqueeze(0) == self.deciding.unsqueeze(1)) & live.unsqueeze(1)
        leg = self._empty_leg[n, self.dump_at[ar, n], actions.clamp(0, self.L - 1)]
        self.state = self._set(self.state, sel, S_TRAVEL_EMPTY)
        self.target = self._set(self.target, sel, actions)
        self.t_ev = self._set(self.t_ev, sel, self.cur_time + leg)
        self.t_dec = self._set(self.t_dec, sel, INF)
        self._advance(live)
        reward = ((self.tonnes - before) / 1000.0).to(torch.float32)
        return StepResult(self._obs(), reward, self.done.clone(), self._info())
