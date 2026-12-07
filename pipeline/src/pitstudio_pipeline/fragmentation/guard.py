"""Metrics-only guard of the Mendeley data (spec 012, FR-012-38).

The repository and the web build hold only metrics derived from the Mendeley images, never an image, mask, crop or
thumbnail of them. `scan_tree` hashes every file below a folder and lists those whose SHA-256 is one of the 1,920
archive member hashes (the image and the label of each of the 960 files; the committed blocklist holds hashes only, no
image). `python -m pitstudio_pipeline.fragmentation.guard ROOT...` exits 1 when a listed file is found.
"""

from __future__ import annotations

import hashlib
import re
import sys
from collections.abc import Collection, Sequence
from pathlib import Path

from pitstudio_pipeline.paths import find_repo_root

BLOCKLIST = find_repo_root() / "data" / "blocklists" / "mendeley-78ht3pjsr4-member-hashes.txt"
EXPECTED_HASHES = 1920
ATTRIBUTION = (
    "Si, Zhu, Di, Wang (2019). Rock fragment image segmentation combining CNN and watershed algorithm. "
    "Mendeley Data, V1. https://doi.org/10.17632/78ht3pjsr4.1. Licensed under CC BY 4.0."
)
_SHA = re.compile(r"^[0-9a-f]{64}$")


class GuardFailure(Exception):
    """A committed or built file is a Mendeley archive member (FR-012-38)."""


def load_blocklist(path: Path | None = None) -> frozenset[str]:
    lines = [ln.strip() for ln in Path(path or BLOCKLIST).read_text(encoding="utf-8").splitlines() if ln.strip()]
    bad = [ln for ln in lines if not _SHA.match(ln)]
    if bad:
        raise ValueError(f"blocklist line is not a lowercase SHA-256: {bad[0]!r}")
    if len(set(lines)) != len(lines):
        raise ValueError("blocklist holds a duplicated hash")
    if len(lines) != EXPECTED_HASHES:
        raise ValueError(f"blocklist must hold {EXPECTED_HASHES} member hashes, got {len(lines)}")
    return frozenset(lines)


def scan_tree(root: Path, blocklist: Collection[str]) -> list[str]:
    base = Path(root)
    hits = []
    for path in sorted(p for p in base.rglob("*") if p.is_file()):
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() in blocklist:
            hits.append(path.relative_to(base).as_posix())
    return hits


def check_tree(root: Path, blocklist: Collection[str]) -> None:
    hits = scan_tree(root, blocklist)
    if hits:
        raise GuardFailure(f"{len(hits)} file(s) below {Path(root).name} are Mendeley archive members: {', '.join(hits)}")


def main(argv: Sequence[str] | None = None) -> int:
    roots = list(sys.argv[1:] if argv is None else argv)
    if not roots:
        print("usage: python -m pitstudio_pipeline.fragmentation.guard ROOT...", file=sys.stderr)
        return 2
    blocklist = load_blocklist(BLOCKLIST)
    failed = False
    for root in roots:
        try:
            check_tree(Path(root), blocklist)
        except GuardFailure as exc:
            print(f"GUARD FAIL: {exc}")
            failed = True
    if not failed:
        print(f"GUARD OK: no Mendeley archive member below {', '.join(roots)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
