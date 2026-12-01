"""`studio publish`: a finished run as static web files, and published telemetry (FR-002-48..50)."""

from __future__ import annotations

import json
import math
import re
import shutil
from pathlib import Path

from pitstudio.contracts.lane import lane_of
from pitstudio.contracts.licence import licence_class_of, rank_of
from pitstudio.contracts.privacy import iter_strings
from pitstudio.runner import importer
from pitstudio.runner.cache import Store, file_sha, sha, write_atomic
from pitstudio.runner.recipe import RUN_ID, Usage, first_errors, kstr, load_yaml, one_line

LOCAL_ONLY = "measured locally, not published (licence)"
STILL_KINDS = ("image", "figure", "table", "text", "model-card", "usd", "shard")
TAG = re.compile(r"assets-v[0-9]+\.[0-9]{2}\.[0-9]{3}")
PRIVATE = [
    re.compile(p)
    for p in (
        r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]",
        r"\\\\[A-Za-z0-9._$-]+\\",
        r"(^|[\s\"'=(,:])/(home|Users|root|tmp|var|mnt|media|opt|srv|private|run)/",
    )
]


def _bucket(rows: list[dict], start: float) -> dict:
    """One point: mean utilisation, power and clock; maximum temperature and memory; OR of the clock-event masks."""

    def col(f: str) -> list:
        return [r[f] for r in rows if r.get(f) is not None]

    mean = {
        f: round(math.fsum(col(f)) / len(col(f)), 3) if col(f) else None
        for f in ("util_pct", "power_w", "sm_clock_mhz")
    }
    mask = None
    for m in col("clocks_event_mask"):
        mask = (mask or 0) | m
    return {
        "t_s": start,
        **mean,
        "temp_c": max(col("temp_c"), default=None),
        "mem_used_bytes": max(col("mem_used_bytes"), default=None),
        "clocks_event_mask": mask,
    }


def downsample(samples: list[dict], *, max_points: int = 2000) -> dict:
    """Equal-time buckets over the run (a series that fits is kept sample by sample)."""
    rows = sorted(samples, key=lambda s: s["t_s"])
    if len(rows) <= max_points:
        return {
            "bucket_s": (rows[-1]["t_s"] - rows[0]["t_s"]) / (len(rows) - 1) or 1.0 if len(rows) > 1 else 1.0,
            "points": [_bucket([r], r["t_s"]) for r in rows],
        }
    t0, width = rows[0]["t_s"], (rows[-1]["t_s"] - rows[0]["t_s"]) / max_points or 1.0
    groups: dict[int, list[dict]] = {}
    for r in rows:
        groups.setdefault(min(max_points - 1, int((r["t_s"] - t0) / width)), []).append(r)
    return {"bucket_s": width, "points": [_bucket(g, t0 + k * width) for k, g in sorted(groups.items())]}


def published_telemetry(run_id: str, stages: list[dict], *, max_points: int = 2000, max_bytes: int = 204800) -> dict:
    """At most `max_points` per stage; the bucket count is halved until the JSON text fits `max_bytes`."""
    while True:
        doc = {
            "run_id": run_id,
            "stages": [
                {"key": s["key"], "performance": "public", **downsample(s["samples"], max_points=max_points)}
                for s in stages
            ],
        }
        if len(json.dumps(doc, separators=(",", ":")).encode()) <= max_bytes or max_points <= 1:
            return doc
        max_points //= 2


def _licence(kind: str, inputs: list[dict], sources: dict[str, dict]) -> dict:
    """Licence class (the lattice maximum), SPDX id and attribution of an artefact (plan.md D3)."""
    srcs = [sources[i["id"]] for i in inputs if i["kind"] == "source" and i["id"] in sources]
    cls = licence_class_of(s["licence_class"] for s in srcs)
    texts = list(dict.fromkeys(s["attribution"] for s in srcs if s.get("attribution")))
    if cls == "reference-only" or len("; ".join(texts)) > 1000:
        raise Usage("an input is reference-only, or the attribution text exceeds 1,000 characters (licence)")
    if cls == "display-only":
        texts.insert(0, "Built on NVIDIA Cosmos")
    cc = any(s["spdx"] == "LicenseRef-Copernicus-CLMS" for s in srcs)
    spdx = {
        "share-alike": next((s["spdx"] for s in srcs if s["licence_class"] == cls), ""),
        "display-only": "LicenseRef-NVIDIA-Open-Model",
    }.get(cls)
    spdx = spdx or (
        "Apache-2.0" if kind == "onnx" else "LicenseRef-Copernicus-CLMS" if cls == "attribution" and cc else "CC-BY-4.0"
    )
    return {
        "licence_class": cls if rank_of(cls) > rank_of("own") else "own",
        "spdx": spdx,
        **({"attribution": "; ".join(texts)} if texts else {}),
    }


def _lane(kind: str, lm: dict | None) -> str:
    """Stills are `static`; the rest is `live` or `replay` by the measured lane gate of spec 001."""
    try:
        return "static" if kind in STILL_KINDS else lane_of(lm) if lm else "replay"
    except ValueError as e:
        raise Usage(f"lane measurements are invalid: {one_line(e)}") from None


def _refuse_unfit(m: dict, events: list[dict]) -> None:
    if not events or events[-1]["type"] != "run-finished":
        raise Usage("run is not finished (no run-finished event)")
    why = {
        "a dirty tree (uncommitted changes)": m["git_dirty"],
        "the test launcher": m["launcher"] != "uv",
        "the fake GPU backend": (m["gpu"] or {}).get("backend") == "fake",
        "profiling": any("profiled" in n for n in m.get("notes", [])),
    }
    if bad := [t for t, hit in why.items() if hit]:
        raise Usage(f"run was made with {' and '.join(bad)}: it cannot be published")


def _recipe_artefacts(
    store_dir: Path, repo: Path, run: Path, run_id: str, m: dict, tag: str | None, by: dict[str, dict]
) -> tuple[list[dict], list[tuple[Path, Path]]]:
    """Artefact records and file copies of a run the worker made: the published outputs of its recipe."""
    store = Store(store_dir)
    rpath = repo / "studio" / "recipes" / m["recipe"]["path"]
    if not rpath.is_file() or file_sha(rpath) != m["recipe"]["sha256"]:
        raise Usage("the recipe changed since the run (sha256 differs)")
    recipe, sf = load_yaml(rpath, "recipe"), repo / "data" / "sources.yaml"
    sources = {s["id"]: s for s in (load_yaml(sf, "sources") or {}).get("sources", [])} if sf.is_file() else {}
    arts, copies = [], []
    for st in recipe["stages"]:
        wanted, rec = [o for o in st["outputs"] if o.get("publish")], by.get(kstr(st))
        if not wanted:
            continue
        if rec is None or rec["status"] != "succeeded":
            raise Usage(f"stage {kstr(st)} did not succeed: its output cannot be published")
        if bad := next(
            (
                i["id"]
                for i in rec["inputs"]
                if i["kind"] == "source"
                and any(f.get("sha256") is None for f in sources.get(i["id"], {}).get("files", []))
            ),
            None,
        ):
            raise Usage(f"source {bad} is not pinned (no sha256 digest for every file)")
        try:
            facts = {
                o["path"]: o.get("artefact") or {}
                for o in json.loads((run / "tmp" / kstr(st) / "0" / "result.json").read_text(encoding="utf-8"))[
                    "outputs"
                ]
            }
        except OSError, ValueError, KeyError:
            facts = {}
        for o in wanted:
            done, f = {x["name"]: x for x in rec["outputs"]}[o["path"]], facts.get(o["path"])
            if not f:
                raise Usage(f"no artefact facts reported for {kstr(st)}/{o['path']}")
            host = "release" if done["bytes"] >= 10 * 2**20 else "git"
            path = f"assets/{run_id}/{o['path']}" if host == "git" else f"{run_id}-{o['path'].replace('/', '-')}"
            a = {
                "id": re.sub(r"[^a-z0-9_-]+", "-", f"{recipe['id']}-{kstr(st)}-{o['path']}".lower())[:96],
                "run_id": run_id,
                "git_sha": m["git_sha"],
                "path": path,
                "bytes": done["bytes"],
                "sha256": done["sha256"],
                "kind": f["kind"],
                "producer": {"tool": rec["tool"], "stage": rec["key"]},
                "inputs": rec["inputs"],
                "lane": _lane(f["kind"], f.get("lane_measurements")),
                "asset_host": host,
                "budget_class": f["budget_class"],
                **{k: f[k] for k in ("media_type", "cases", "encoder", "lane_measurements") if k in f},
                **_licence(f["kind"], rec["inputs"], sources),
            }
            if a["lane"] == "static":
                a.pop("lane_measurements", None)
            if host == "release" and not (tag and TAG.fullmatch(tag)):
                raise Usage("a release asset needs a well-formed --release-tag (assets-vN.NN.NNN)")
            a |= {"release_tag": tag} if host == "release" else {}
            arts.append(a)
            copies.append(
                (
                    store.obj(done["sha256"]),
                    repo / "web" / "public" / path if host == "git" else store_dir / "publish" / str(tag) / path,
                )
            )
    return arts, copies


PUBLISHABLE_KINDS = ("image", "figure", "table", "text", "model-card", "usd", "video", "tiles", "chart-series", "shard")
# kinds scanned for a machine path: media is binary and a scan of it would only misfire
TEXT_KINDS = ("figure", "table", "text", "model-card", "chart-series")


def _imported_artefacts(
    store_dir: Path, repo: Path, run_id: str, m: dict, imp: dict
) -> tuple[list[dict], list[tuple[Path, Path]]]:
    """Artefact records of an imported run: its outputs marked `publish` and not `local_only` (never anything else)."""
    store, arts, copies = Store(store_dir), [], []
    for o in imp["outputs"]:
        if not o.get("publish") or o.get("local_only"):
            continue
        if o["kind"] not in PUBLISHABLE_KINDS or o["bytes"] >= 10 * 2**20:
            raise Usage(f"imported output {o['name']} cannot be published as a small static file (kind or size)")
        src = store.obj(o["sha256"])
        if not src.is_file() or file_sha(src) != o["sha256"]:
            raise Usage(f"imported output {o['name']}: the stored object does not match its digest")
        scanned = o["kind"] in TEXT_KINDS or (o["kind"] == "tiles" and o.get("media_type") == "application/json")
        text = src.read_text(encoding="utf-8", errors="ignore") if scanned else ""
        if any(p.search(text) for p in PRIVATE):
            raise Usage(f"imported output {o['name']} holds an absolute path (privacy rule)")
        key = {"id": o["stage"], **({"variant": o["variant"]} if o.get("variant") else {})}
        tool = next(s["tool"] for s in m["stages"] if s["key"] == key)
        a = {
            "id": o.get("id")
            or re.sub(r"[^a-z0-9_-]+", "-", f"{m['recipe']['id']}-{o['stage']}-{o['name']}".lower())[:96],
            "run_id": run_id,
            "git_sha": m["git_sha"],
            "path": f"assets/{run_id}/{o['name']}",
            "bytes": o["bytes"],
            "sha256": o["sha256"],
            "kind": o["kind"],
            "producer": {"tool": tool, "stage": key},
            "inputs": o.get("inputs", []),
            "lane": "replay" if o["kind"] == "video" else "static",
            "budget_class": o["budget_class"],
            "licence_class": o["licence_class"],
            "spdx": o["spdx"],
            "asset_host": "git",
            **({} if imp.get("all_cases") else {"cases": [imp["case"]]}),
            **{k: o[k] for k in ("media_type", "attribution") if k in o},
        }
        if o["kind"] == "video" and "encoder" not in o:
            raise Usage(f"imported video {o['name']} has no encoder record")
        if (
            o["kind"] == "video"
        ):  # a pre-rendered clip, never drivable from the page; its encoder record is its provenance
            a["encoder"] = o["encoder"]
            a["lane_measurements"] = {
                "web_drivable": False,
                "max_asset_bytes": o["bytes"],
                "interaction_ms": None,
                "run_ms_t2": None,
                "trace_bytes": None,
                "measured": {"tier": "T2", "date": m["created"][:10], "browser": "none: pre-rendered video"},
            }
        arts.append(a)
        copies.append((src, repo / "web" / "public" / a["path"]))
    return arts, copies


def publish(store_dir: Path, repo: Path, run_id: str, tag: str | None) -> list[str]:
    """Write the published files of a run; every refusal is a `Usage` raised before the first write."""
    if not RUN_ID.fullmatch(run_id):
        raise Usage(f"{one_line(run_id, 60)!r} is not a run id")
    run = store_dir / "runs" / run_id
    try:
        m = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
        events = [json.loads(x) for x in (run / "events.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    except OSError, ValueError:
        raise Usage(f"unknown run {run_id}") from None
    _refuse_unfit(m, events)
    superseded = (importer.imported(run) or {}).get("supersedes")
    if superseded == run_id:
        raise Usage("a run cannot supersede itself")
    by = {kstr(s["key"]): s for s in m["stages"]}
    imp = importer.imported(run)
    arts, copies = (
        _recipe_artefacts(store_dir, repo, run, run_id, m, tag, by)
        if imp is None
        else _imported_artefacts(store_dir, repo, run_id, m, imp)
    )
    pub = {**m, "published": True, "artefacts": arts, "stages": []}
    for s in m["stages"]:
        s = {k: v for k, v in s.items() if k != "log_tail"}
        if s["performance"] == "local-only":
            s["telemetry"], s["attempts"] = (
                LOCAL_ONLY,
                [{k: v for k, v in a.items() if k != "duration_s"} for a in s["attempts"]],
            )
            s.pop("wall_s", None), s.pop("throughput", None)
        pub["stages"].append(s)
    if errs := first_errors("manifest", pub, "#/$defs/run", n=2):
        raise Usage(f"published manifest is invalid: {'; '.join(errs)}")
    if any(p.search(t) for _, t in iter_strings(pub) for p in PRIVATE):
        raise Usage("the published manifest holds an absolute path (privacy rule)")
    idx_path = repo / "web" / "public" / "assets" / "manifest.json"
    start = {
        "kind": "web-index",
        "schema_version": "1.0",
        "generated": m["created"][:10],
        "git_sha": m["git_sha"],
        "runs": [],
        "artefacts": [],
    }  # the first publish of a repository starts the index
    idx = json.loads(idx_path.read_text(encoding="utf-8")) if idx_path.is_file() else start
    body = json.dumps(pub, indent=1) + "\n"
    idx["runs"] = [r for r in idx["runs"] if r["run_id"] != run_id] + [
        {"run_id": run_id, "manifest": f"{run_id}/manifest.json", "sha256": sha(body.encode())}
    ]
    idx["artefacts"] = [a for a in idx["artefacts"] if a["run_id"] != run_id] + arts
    if superseded:  # FR-002-73: a republished result never appears twice
        idx["runs"] = [r for r in idx["runs"] if r["run_id"] != superseded]
        idx["artefacts"] = [a for a in idx["artefacts"] if a["run_id"] != superseded]
    samples: dict[str, list[dict]] = {}
    for line in (
        (run / "telemetry.jsonl").read_text(encoding="utf-8").splitlines()
        if (run / "telemetry.jsonl").is_file()
        else []
    ):
        samples.setdefault(kstr((r := json.loads(line))["stage"]), []).append(r)
    stages = [
        {"key": by[k]["key"], "samples": v} for k, v in samples.items() if k in by and by[k]["performance"] == "public"
    ]
    tele = published_telemetry(run_id, stages)
    if errs := first_errors("manifest", idx, "#/$defs/web_index", n=1) or first_errors(
        "events", tele, "#/$defs/published_telemetry", n=1
    ):
        raise Usage(f"a published file would be invalid: {errs[0]}")
    bundles = (imp or {}).get("bundles", {})
    if any(p.search(json.dumps(b)) for b in bundles.values() for p in PRIVATE):
        raise Usage("a results bundle holds an absolute path (privacy rule)")
    for bid, doc in bundles.items():
        (repo / "web" / "public" / "results").mkdir(parents=True, exist_ok=True)
        write_atomic(repo / "web" / "public" / "results" / f"{bid}.json", json.dumps(doc, indent=1) + "\n")
    for src, dst in copies:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    out = repo / "web" / "public" / "assets" / "runs" / run_id
    out.mkdir(parents=True, exist_ok=True)
    write_atomic(out / "manifest.json", body)
    write_atomic(out / "telemetry.json", json.dumps(tele, separators=(",", ":")))
    write_atomic(idx_path, json.dumps(idx, indent=1) + "\n")
    if superseded:
        for gone in (repo / "web" / "public" / "assets" / superseded, out.parent / superseded):
            shutil.rmtree(gone, ignore_errors=True)
    (run / "PINNED").write_text("pinned by studio publish\n", encoding="utf-8")
    return [f"published {run_id}: {len(arts)} artefact(s)"]
