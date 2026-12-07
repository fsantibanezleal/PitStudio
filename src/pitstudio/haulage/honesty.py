# ruff: noqa: E501
"""The honesty stamp of every A1 and A2 artefact (FR-007-41, FR-000-09): the exact label and the known DES cycle-time bias note.

The two strings are the constants pinned by `contracts/des-trace.schema.json`, `dispatch-eval.schema.json` and `haul-energy.schema.json`
(`$defs/honesty`). `stamp` writes them, `check` verifies them, and both refuse any key or string value that names C2ST or TSTR.
"""

from __future__ import annotations

import copy
import re
from typing import Any

from .errors import HonestyViolation

LABEL = "calibrated synthetic \u2014 not validated against real data"
BIAS_NOTE = (
    "Known DES bias: simulated truck cycle times tend to underestimate short hauls and overestimate long hauls; "
    "no real haul telemetry exists to correct it."
)

KINDS = ("trace", "evaluation", "energy", "kpi")
_TERM = re.compile(r"(?<![a-z0-9])(c2st|tstr)(?![a-z0-9])", re.IGNORECASE)
_SHA = re.compile(r"[0-9a-f]{64}")
_MAX_BYTES = 2**53


def _kind(kind: object) -> str:
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError(f"unknown artefact kind {kind!r}; expected one of {', '.join(KINDS)}")
    return kind


def _dict(artefact: object) -> dict:
    if not isinstance(artefact, dict):
        raise TypeError(f"an artefact is a dict, got {type(artefact).__name__}")
    return artefact


def _scan_terms(artefact: dict) -> None:
    """Raise on the first key or string value that names C2ST or TSTR (iterative: nesting depth is not bounded)."""
    stack: list[tuple[str, Any]] = [("$", artefact)]
    while stack:
        path, obj = stack.pop()
        if isinstance(obj, dict):
            for k, v in obj.items():
                if _TERM.search(str(k)):
                    raise HonestyViolation(f"{path}.{k}", f"the key {str(k)!r} names C2ST or TSTR (FR-000-09)")
                stack.append((f"{path}.{k}", v))
        elif isinstance(obj, list):
            stack.extend((f"{path}[{i}]", v) for i, v in enumerate(obj))
        elif isinstance(obj, str) and _TERM.search(obj):
            raise HonestyViolation(path, "a value names C2ST or TSTR (FR-000-09)")


def _where(kind: str) -> tuple[str, ...]:
    """Keys leading to the dict that holds `label` and `bias_note`."""
    return {"trace": ("header", "honesty"), "kpi": ()}.get(kind, ("honesty",))


def _holder(artefact: dict, kind: str, *, create: bool) -> tuple[dict | None, str]:
    path, cur = "$", artefact
    for key in _where(kind):
        path += f".{key}"
        nxt = cur.get(key)
        if nxt is None and key not in cur:
            if not create:
                raise HonestyViolation(path, "the honesty block is missing")
            nxt = cur[key] = {}
        if not isinstance(nxt, dict):
            raise HonestyViolation(path, f"the honesty block is not an object ({type(nxt).__name__})")
        cur = nxt
    return cur, path


def _verify(holder: dict, path: str, kind: str, *, missing_ok: bool) -> None:
    for key, want in (("label", LABEL), ("bias_note", BIAS_NOTE)):
        if key not in holder:
            if missing_ok:
                continue
            raise HonestyViolation(f"{path}.{key}", f"the {key} is missing")
        if holder[key] != want:
            raise HonestyViolation(f"{path}.{key}", f"the {key} is not the exact contract text")
    if kind != "kpi":
        extra = sorted(set(holder) - {"label", "bias_note"})
        if extra:
            raise HonestyViolation(f"{path}.{extra[0]}", "the honesty block holds only label and bias_note")


def stamp(artefact: dict, kind: str) -> dict:
    """A deep copy of `artefact` carrying the label and the bias note. Idempotent; never overwrites another label or note."""
    _dict(artefact)
    kind = _kind(kind)
    _scan_terms(artefact)
    out = copy.deepcopy(artefact)
    holder, path = _holder(out, kind, create=True)
    assert holder is not None
    _verify(holder, path, kind, missing_ok=True)
    holder["label"], holder["bias_note"] = LABEL, BIAS_NOTE
    return out


def check(artefact: dict, kind: str) -> None:
    """Raise HonestyViolation unless the label and the note are present and exact and nothing names C2ST or TSTR."""
    _dict(artefact)
    kind = _kind(kind)
    _scan_terms(artefact)
    holder, path = _holder(artefact, kind, create=False)
    assert holder is not None
    _verify(holder, path, kind, missing_ok=False)


def manifest_entry(kind: str, *, name: str, sha256: str, size_bytes: int) -> dict:
    """The manifest entry of an artefact file, with the label and the note."""
    kind = _kind(kind)
    parts = name.replace("\\", "/").split("/") if isinstance(name, str) else []
    if (
        not isinstance(name, str)
        or not name
        or "\\" in name
        or name.startswith("/")
        or ":" in name
        or ".." in parts
        or "" in parts
    ):
        raise ValueError(f"name must be a relative path without '..', got {name!r}")
    if not isinstance(sha256, str) or not _SHA.fullmatch(sha256):
        raise ValueError("sha256 must be 64 lower-case hex digits")
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or not 0 <= size_bytes < _MAX_BYTES:
        raise ValueError("size_bytes must be an int in [0, 2^53)")
    return {
        "name": name,
        "sha256": sha256,
        "bytes": size_bytes,
        "artefact_kind": "trace" if kind == "trace" else "table",
        "label": LABEL,
        "bias_note": BIAS_NOTE,
    }
