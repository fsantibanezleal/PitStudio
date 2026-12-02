# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501
"""Shared runtime of the Isaac Lab lane entry points: lock versions, GPU lock and guard, Kit-module scan, JSON output.

Every entry point of this package prints one JSON object as the last line of stdout. A GPU run takes the machine lock
``gpu0.compute`` (a file under ``$GPU_LOCK_DIR``), refuses to start above 80 C, and calls ``Guard.check()`` between PPO
iterations (at most every few seconds of GPU work). Nothing here imports Isaac Sim or a Kit module.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import tomllib
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parents[2]  # studio/isaaclab
LOCK_FILE = PROJECT / "uv.lock"
BENCH = PROJECT.parent / "bench"
KIT_PREFIXES = ("isaacsim", "omni", "carb", "ovrtx", "ovstage", "ovphysx")
LOCK_NAME = "gpu0.compute"
VERSION_DISTS = {
    "isaaclab": "isaaclab",
    "isaaclab_newton": "isaaclab-newton",
    "isaaclab_tasks": "isaaclab-tasks",
    "isaaclab_rl": "isaaclab-rl",
    "torch": "torch",
    "torchvision": "torchvision",
    "warp_lang": "warp-lang",
    "newton": "newton",
    "mujoco": "mujoco",
    "mujoco_warp": "mujoco-warp",
    "rsl_rl_lib": "rsl-rl-lib",
}


def ensure_repo_src() -> Path:
    """Put the repository's ``src`` (the NumPy reference cores, package ``pitstudio``) on ``sys.path`` and return it."""
    src = PROJECT.parents[1] / "src"
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    return src


def lock_versions() -> dict[str, str]:
    """Versions of the pinned packages, read from studio/isaaclab/uv.lock (never from what is installed)."""
    packages: dict[str, str] = {}
    for entry in tomllib.loads(LOCK_FILE.read_text(encoding="utf-8"))["package"]:
        packages.setdefault(entry["name"], entry["version"])
    return {key: packages[dist] for key, dist in VERSION_DISTS.items()}


def performance_marker() -> str:
    """FR-014-04: ``public`` unless the lock holds a package covered by NVIDIA SLA 8.9 (isaacsim*, omni*, ovrtx, ovstage, ovphysx), then ``local-only``."""
    names = [entry["name"].lower() for entry in tomllib.loads(LOCK_FILE.read_text(encoding="utf-8"))["package"]]
    restricted = [n for n in names if n.startswith(("isaacsim", "omni", "ovrtx", "ovstage", "ovphysx"))]
    return "local-only" if restricted else "public"


def kit_modules(names: Any = None) -> list[str]:
    """Sorted Isaac Sim and Kit modules among ``names`` (default: the imported modules)."""
    return sorted(m for m in (sys.modules if names is None else names) if m.split(".")[0] in KIT_PREFIXES)


def require_cuda() -> str:
    """The CUDA device name; raises when torch sees none (a dry run asserts this before any GPU work)."""
    import torch

    if not torch.cuda.is_available():
        raise SystemExit("torch sees no CUDA device: refusing to stage or start a GPU job")
    return torch.cuda.get_device_name(0)


def emit(result: dict[str, Any]) -> None:
    print(json.dumps(result, default=str), flush=True)


def _guard_module() -> Any:
    if str(BENCH) not in sys.path:
        sys.path.insert(0, str(BENCH))
    import gpu_guard

    return gpu_guard


def check_guard_import() -> str:
    """Import gpu_guard with this interpreter (a dry run catches syntax newer than the lane's Python) and return its limit."""
    return f"start<={_guard_module().START_MAX_C}C"


@contextmanager
def gpu_session(wait_cool_s: float = 1800.0) -> Iterator[Any]:
    """Wait until the GPU is at most 80 C, take the machine lock, yield a ``Guard``; release the lock on exit."""
    from filelock import FileLock

    gpu_guard = _guard_module()
    lock_dir = os.environ.get("GPU_LOCK_DIR")
    if not lock_dir:
        raise SystemExit("GPU_LOCK_DIR is not set: the GPU lock folder is required for a GPU run")
    Path(lock_dir).mkdir(parents=True, exist_ok=True)
    guard = gpu_guard.Guard()
    deadline = time.monotonic() + wait_cool_s
    while guard.read_temp() > gpu_guard.START_MAX_C:
        if time.monotonic() > deadline:
            raise SystemExit(f"GPU stayed above {gpu_guard.START_MAX_C} C: not starting")
        time.sleep(30)
    lock = FileLock(str(Path(lock_dir) / LOCK_NAME))
    lock.acquire()
    try:
        yield gpu_guard.Guard()
    finally:
        lock.release()


def _asset_root_of_kit() -> str:
    kit = Path(sys.prefix) / "apps" / "isaaclab.python.kit"
    m = re.search(r'persistent\.isaac\.asset_root\.default\s*=\s*"([^"]+)"', kit.read_text(encoding="utf-8"))
    if not m:
        raise RuntimeError("no persistent.isaac.asset_root.default in isaaclab.python.kit (run fetch_kit_app.py)")
    return m.group(1).rstrip("/")


def _fetch(remote: str, rel: str, root: Path) -> Path:
    dest = root / rel
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(f"{remote}/{rel}", timeout=120) as resp:
            dest.write_bytes(resp.read())
    return dest


def local_asset_root(work: Path, task: str = "Isaac-Cartpole-Direct") -> Path:
    """Mirror the files of the stock Cartpole smoke locally and return the asset root (ISAACSIM_ASSET_ROOT).

    Isaac Lab's remote-asset check imports a Kit module, so a kit-less run must find its assets as local files. The remote root is the
    one the environment's ``apps/isaaclab.python.kit`` configures (written by ``fetch_kit_app.py``). The file names are never written
    in this package (NFR-014-05): they are read at run time from the Isaac Lab task configuration (the spawn path of the stock task's
    articulation and of the ground plane) and from the dependencies of the downloaded USD files. The files are fetched into ``work``
    and never committed or published.
    """
    import gymnasium

    import isaaclab_tasks  # noqa: F401  (registers the stock tasks)

    from isaaclab.sim.spawners.from_files import GroundPlaneCfg
    from isaaclab.utils.string import string_to_callable

    remote = _asset_root_of_kit()
    root = work / "assets"
    task_cfg = string_to_callable(gymnasium.spec(task).kwargs["env_cfg_entry_point"])()
    urls = [str(task_cfg.robot_cfg.spawn.usd_path), str(GroundPlaneCfg().usd_path)]
    pending = [u.removeprefix(remote + "/") for u in urls if u.startswith(remote + "/")]
    if len(pending) != len(urls):
        raise RuntimeError(f"a stock task asset is not under the configured asset root {remote}: {urls}")
    seen: set[str] = set()
    while pending:
        rel = pending.pop()
        if rel in seen:
            continue
        seen.add(rel)
        local = _fetch(remote, rel, root)
        if local.suffix in (".usd", ".usda", ".usdc"):
            from pxr import UsdUtils

            _layers, _assets, unresolved = UsdUtils.ComputeAllDependencies(str(local))
            for dep in unresolved:
                if Path(dep).suffix not in (".usd", ".usda", ".usdc"):
                    continue  # materials and textures are not needed by the kit-less run
                dep_path = Path(dep)
                pending.append((dep_path.relative_to(root) if dep_path.is_absolute() else Path(rel).parent / dep_path).as_posix())
    return root


def empty_asset_root(work: Path) -> Path:
    """A local asset root without files: the IL tasks spawn only their own procedural USD files (no network, no stock asset)."""
    root = work / "assets"
    root.mkdir(parents=True, exist_ok=True)
    return root
