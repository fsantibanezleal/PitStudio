# ruff: noqa: E501
"""A learned policy as the dispatcher of the reference DES (FR-007-31, FR-007-33, FR-007-44; A1 evaluation, `s50_evaluate`).

The reference engine shows a dispatcher only its loaders (queue, inbound trucks, time to free, mean loading time) and the free-flow ETA of
the deciding truck. The policy also reads one token per truck, so this dispatcher follows every truck through the engine's own callbacks
(departure for a loader, arrival at a loader, departure loaded, arrival at a dump, end of dumping) and builds the DC-007-04 tensors at each
decision. What the engine does not expose is estimated, and labelled so: the remaining travel time of a truck is its free-flow ETA taken at
departure (traffic can only make it longer), a loading truck's time left is the loader's `est_free_s`, a dumping truck's time left is the
nominal dump time minus the time since it reached the dump. The decision rule is the masked argmax of the ONNX logits, ties to the lowest
target index; a decision with every target masked raises `NoServiceableLoader`, which the engine answers by parking the truck.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

from ..haulage.errors import InvalidPolicyInput, PolicyPinMismatch
from .export import PolicyDispatcher

MAX_TRUCKS, MAX_TARGETS = 40, 16
INF = float("inf")


class DesPolicyDispatcher:
    """The `ppo` or `attention` dispatcher of a run; `name` is the dispatcher id the trace records."""

    def __init__(
        self,
        name: str,
        onnx_path: Path,
        io_path: Path,
        bundle: Mapping[str, Any],
        destinations: Mapping[int, int | None],
    ) -> None:
        fleet = sorted(bundle["fleet"], key=lambda t: t["id"])
        loaders = sorted(bundle["loaders"], key=lambda ld: ld["node"])
        if not 1 <= len(fleet) <= MAX_TRUCKS or not 1 <= len(loaders) <= MAX_TARGETS:
            raise InvalidPolicyInput(
                f"the policy layout supports 1 to {MAX_TRUCKS} trucks and 1 to {MAX_TARGETS} loaders"
            )
        ref = (bundle["dispatcher"] or {}).get("policy") or {}
        self.policy = PolicyDispatcher(onnx_path, io_path)
        if ref.get("onnx_sha256") not in (None, self.policy.sha256):
            raise PolicyPinMismatch(
                f"the bundle pins {ref.get('onnx_sha256')}, the policy file has {self.policy.sha256}"
            )
        self.name = name
        self._slot_of_truck = {t["id"]: k for k, t in enumerate(fleet)}
        self._loader_nodes = [ld["node"] for ld in loaders]
        self._spots = {ld["node"]: int(ld["n_spots"]) for ld in loaders}
        self._destinations = dict(destinations)
        consts = bundle["engine_constants"]
        self._dump_mean = float(consts["dump_mean_s"])
        classes = {c["name"]: c for c in bundle["equipment"]["truck_classes"]}
        self._payload_mean = {t["id"]: float(classes[t["truck_class"]]["payload_mean_t"]) for t in fleet}
        self._sim: Any = None
        self.phase: dict[int, dict[str, Any]] = {
            t["id"]: {"phase": "to_loader", "loader": t["start_loader"], "t0": 0.0, "eta": 0.0, "payload": 0.0}
            for t in fleet
        }

    # ---- the engine's callbacks (installed by the adapter) ----------------------------------------------------------
    def bind(self, sim: Any) -> None:
        self._sim = sim

    def on_arrive_loader(self, now: float, tid: int, loader: int) -> None:
        self.phase[tid] = {"phase": "at_loader", "loader": loader, "t0": now, "eta": 0.0, "payload": 0.0}

    def on_depart_loaded(self, now: float, tid: int, loader: int, payload: float) -> None:
        dump = self._destinations.get(loader) or self._sim.dumps[0]
        eta = self._sim._travel_s(self._sim.trucks[tid], loader, dump, loaded=True)
        self.phase[tid] = {
            "phase": "to_dump",
            "loader": loader,
            "dump": dump,
            "t0": now,
            "eta": INF if eta is None else float(eta),
            "payload": payload,
        }

    def on_arrive_dump(self, now: float, tid: int, dump: int) -> None:
        self.phase[tid] = {**self.phase[tid], "phase": "at_dump", "dump": dump, "t0": now}

    def on_dumped(self, tid: int) -> None:
        self.phase[tid] = {"phase": "idle", "t0": 0.0, "eta": 0.0, "payload": 0.0}

    # ---- the observation ----------------------------------------------------------------------------------------------
    def _obs(self, truck: Any, mine: Any) -> tuple[np.ndarray, ...]:
        now = mine.now
        h = 3600.0
        t_f = np.zeros((1, MAX_TRUCKS, 12), np.float32)
        t_m = np.zeros((1, MAX_TRUCKS), bool)
        at_loader: dict[int, list[tuple[float, int]]] = {}
        at_dump: dict[int, list[tuple[float, int]]] = {}
        for tid, ph in self.phase.items():
            if ph["phase"] == "at_loader":
                at_loader.setdefault(ph["loader"], []).append((ph["t0"], tid))
            elif ph["phase"] == "at_dump":
                at_dump.setdefault(ph["dump"], []).append((ph["t0"], tid))
        rank_l = {tid: (self._spots[ld], k) for ld, lst in at_loader.items() for k, (_, tid) in enumerate(sorted(lst))}
        rank_d = {tid: k for lst in at_dump.values() for k, (_, tid) in enumerate(sorted(lst))}
        est_free = {lv.node_id: lv.est_free_s for lv in mine.loaders}
        for tid, k in self._slot_of_truck.items():
            ph = self.phase[tid]
            kind = ph["phase"]
            row = t_f[0, k]
            row[11] = 1.0
            t_m[0, k] = True
            if tid == truck.truck_id or kind == "idle":
                row[6] = 1.0
                row[10] = float(tid == truck.truck_id)
                continue
            left = 0.0
            if kind == "to_loader":
                row[0], left = 1.0, max(0.0, ph["t0"] + ph["eta"] - now)
                row[9] = left / h
            elif kind == "at_loader":
                spots, r = rank_l[tid]
                if r < spots:
                    row[2], left = 1.0, max(0.0, est_free.get(ph["loader"], 0.0))
                else:
                    row[1] = 1.0
            elif kind == "to_dump":
                row[3], left = 1.0, max(0.0, ph["t0"] + ph["eta"] - now) if math.isfinite(ph["eta"]) else 0.0
                row[9] = left / h
                row[7] = ph["payload"] / self._payload_mean[tid]
            else:  # at_dump
                row[7] = ph["payload"] / self._payload_mean[tid]
                if rank_d[tid] == 0:
                    row[5], left = 1.0, max(0.0, ph["t0"] + self._dump_mean - now)
                else:
                    row[4] = 1.0
            row[8] = left / h
        g_f = np.zeros((1, MAX_TARGETS, 9), np.float32)
        g_m = np.zeros((1, MAX_TARGETS), bool)
        views = {lv.node_id: lv for lv in mine.loaders}
        for j, node in enumerate(self._loader_nodes):
            lv = views[node]
            eta = mine.eta_s.get((truck.truck_id, node), INF)
            ok = bool(lv.diggable) and math.isfinite(eta)
            g_m[0, j] = ok
            until_free = lv.est_free_s if lv.in_service and (self._spots[node] == 1 or lv.queue_len > 0) else 0.0
            backlog = until_free + (lv.queue_len + lv.inbound) * lv.load_mean_s
            g_f[0, j] = (
                1.0,
                lv.queue_len / 40.0,
                lv.inbound / 40.0,
                until_free / h,
                backlog / h,
                lv.load_mean_s / h,
                (eta / h) if ok else 0.0,
                self._spots[node] / 4.0,
                float(ok),
            )
        return t_f, g_f, t_m, g_m

    def next_loader(self, truck: Any, mine: Any) -> int:
        t_f, g_f, t_m, g_m = self._obs(truck, mine)
        slot = self.policy.decide(t_f, g_f, t_m, g_m)  # NoServiceableLoader when every target is masked
        node = self._loader_nodes[slot]
        self.phase[truck.truck_id] = {
            "phase": "to_loader",
            "loader": node,
            "t0": mine.now,
            "eta": float(mine.eta_s[(truck.truck_id, node)]),
            "payload": 0.0,
        }
        return node

    def next_dump(self, truck: Any, mine: Any, *, from_loader: int | None = None) -> int:
        dest = self._destinations.get(from_loader) if from_loader is not None else None
        return dest if dest is not None else mine.dumps[0]
