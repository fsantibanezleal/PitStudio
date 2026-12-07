"""Queue entry of the D1 pile render step: `python -m pitstudio_isaac.muck.run_job --root R --seeds A:B [--dry-run]`.

The prepared piles (`pitstudio_pipeline.fragmentation.d1_dataset prepare`) are rendered one pile at a time, four views
each, under the machine lock `gpu0.compute` and the temperature guard of the B2 job (`driver.gpu_session_factory`): the
guard's `check()` runs after every pile, a block over (`cooldown`) ends the process with status 75 and the job script
runs it again after the cool-down, so a kill or a block resumes at the first pile without `render.done`. The status of
the render step is never trusted from the process exit (the Isaac fast shutdown ends it with 0 whatever happened): the
result file is written before the renderer closes and `--check-result` turns it into the status, as in the B2 job.

`--dry-run` asserts CUDA, then renders the prepared piles of a scratch root with the CPU reference renderer through
exactly the same loop, so the resume logic, the file layout and the result file are exercised without the GPU render.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from pitstudio_isaac.sdg import driver

SIZE_PER_PILE_BYTES = 4 * 6_000_000  # four views, full size (the tiles of the finalize step double it): a planning figure
FREE_MARGIN_BYTES = 20 * 1024**3


SATURATED_PIXEL = 250
SATURATED_FRACTION = 0.40  # more blown-out pixels than this is an exposure failure (block 1 of the first render: 102 piles at 0.48 to 0.77)


def saturated_fraction(rgb: np.ndarray) -> float:
    """Fraction of pixels with a grey level of at least 250 (same rule as `d1_dataset.saturated_fraction`)."""
    grey = np.asarray(rgb, dtype=np.float64) @ np.array([0.299, 0.587, 0.114])
    return float((grey >= SATURATED_PIXEL).mean())


def parse_seeds(text: str) -> list[int]:
    """`A:B` is the seeds A ... B - 1; `A,B,C` lists them."""
    if ":" in text:
        a, b = text.split(":", 1)
        return list(range(int(a), int(b)))
    return [int(s) for s in text.split(",") if s]


def is_rendered(root: Path, seed: int, views: int = 4) -> bool:
    """A pile is rendered when its marker exists and the three full-size files of every view are there."""
    base = Path(root) / "renders" / str(seed)
    if not (base / "render.done").is_file():
        return False
    return all((base / f"v{k:02d}" / name).is_file() for k in range(views) for name in ("rgb.png", "instance.png", "depth.npy"))


def is_prepared(root: Path, seed: int) -> bool:
    folder = Path(root) / "piles" / str(seed)
    return all((folder / n).is_file() for n in ("fragments.npz", "placements.npy", "cameras.json"))


def write_views(root: Path, seed: int, views: list[tuple[np.ndarray, np.ndarray, np.ndarray]], renderer: str) -> None:
    """The three full-size files of every view (the layout of `pitstudio_pipeline.fragmentation.pileio`), then the marker."""
    from PIL import Image

    base = Path(root) / "renders" / str(seed)
    for k, (rgb, ids, depth) in enumerate(views):
        folder = base / f"v{k:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        Image.fromarray(rgb).save(folder / "rgb.png")
        Image.fromarray(ids.astype(np.uint16)).save(folder / "instance.png")
        np.save(folder / "depth.npy", np.asarray(depth, dtype=np.float32))
    marker = base / "render.done"
    tmp = marker.with_name("render.done.tmp")
    tmp.write_text(json.dumps({"views": len(views), "renderer": renderer, "finished_utc": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")}), encoding="utf-8")
    os.replace(tmp, marker)


class ReferenceRenderer:
    """The CPU reference of the dry run: spheres of the fragments' sizes (`pilecam.render_spheres`), z-buffered."""

    def render_pile(self, pile_folder: Path) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
        from pitstudio_pipeline.fragmentation import pilecam

        folder = Path(pile_folder)
        z = np.load(folder / "fragments.npz")
        placements = np.load(folder / "placements.npy")
        seed = int(folder.name)
        cams = json.loads((folder / "cameras.json").read_text(encoding="utf-8"))
        return [pilecam.render_spheres(z["size_m"], z["fragment_id"], seed, placements, cam) for cam in cams]

    def close(self) -> None:
        return None


def run(
    root: Path,
    seeds: list[int],
    renderer_factory: Callable[[], Any],
    session: Callable[[], Any],
    *,
    limit: int | None = None,
    renderer_name: str = "isaac-sim",
    log: Callable[[str], None] = print,
) -> tuple[str, int, int]:
    """Render the pending piles; returns (status, rendered, remaining) with status complete, partial or failed."""
    root = Path(root)
    missing = [s for s in seeds if not is_prepared(root, s)]
    if missing:
        raise FileNotFoundError(f"piles not prepared: {missing[:5]} ...; run `d1_dataset prepare` first")
    pending = [s for s in seeds if not is_rendered(root, s)]
    driver.preflight(root, 0)
    free = __import__("shutil").disk_usage(root).free
    if free < len(pending) * SIZE_PER_PILE_BYTES * 2 + FREE_MARGIN_BYTES:
        raise OSError(f"{free / 1e9:.0f} GB free below {root}, need more for {len(pending)} piles")
    rendered, status, error = 0, "complete", None
    with session() as guard:
        renderer = renderer_factory()
        try:
            for seed in list(pending):
                t0 = time.perf_counter()
                views = renderer.render_pile(root / "piles" / str(seed))
                blown = [k for k, (rgb, _, _) in enumerate(views) if saturated_fraction(rgb) > SATURATED_FRACTION]
                if blown:
                    raise RuntimeError(f"pile {seed}: views {blown} are blown out (more than {SATURATED_FRACTION:.0%} of the pixels at 250 or above): exposure failure, nothing written")
                write_views(root, seed, views, renderer_name)
                pending.remove(seed)
                rendered += 1
                log(f"[muck] pile {seed} rendered in {time.perf_counter() - t0:.1f} s ({rendered} this run, {len(pending)} left)")
                if limit is not None and rendered >= limit:
                    status = "limited" if pending else "complete"
                    break
                if guard is not None and guard.check() == "cooldown" and pending:
                    status = "partial"
                    break
        except Exception:
            status, error = "failed", traceback.format_exc()
            log(f"[muck] render failed\n{error}")
        finally:
            driver.write_result(root, status, rendered, len(pending), error)  # before the renderer closes (fast shutdown)
            renderer.close()
    return status, rendered, len(pending)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--seeds", type=parse_seeds, help="A:B or A,B,C")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--check-result", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--lock", default=os.environ.get("PITSTUDIO_GPU_LOCK", ""))
    args = parser.parse_args(argv)
    if args.check_result:
        return driver.result_exit_code(args.root)
    if not args.seeds:
        parser.error("--seeds is required")
    import torch

    if not torch.cuda.is_available():
        print("torch.cuda.is_available() is False", file=sys.stderr)
        return 3
    print("[muck] CUDA available")
    if args.dry_run:
        status, rendered, remaining = run(args.root, args.seeds, ReferenceRenderer, driver.no_gpu_session, limit=args.limit, renderer_name="reference")
    else:
        if not args.lock:
            print("PITSTUDIO_GPU_LOCK or --lock is required for the GPU render", file=sys.stderr)
            return 3
        from pitstudio_isaac.muck.render import MuckRenderer

        status, rendered, remaining = run(
            args.root, args.seeds, MuckRenderer, driver.gpu_session_factory(args.lock), limit=args.limit
        )
    print(f"[muck] {status}: {rendered} rendered, {remaining} left")
    return 0 if status in ("complete", "limited") else (driver.EXIT_BLOCK_OVER if status == "partial" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
