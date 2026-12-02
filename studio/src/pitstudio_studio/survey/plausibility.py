# ruff: noqa: E501
"""Plausibility of a measured pit cut against the material movement an operator reports (FR-017-55).

Inputs are all stated in the recipe with their document: the annual rock mined (tonnes of ore plus waste excavated from the
open pit, as the operator's annual filing defines it), the rock density, and for each survey pair the calendar years that
lie between the two epochs. A figure without a source is refused. The implied volume is mass over density, so it is the
volume of solid rock: the in-situ bulk density is lower than the grain density and the implied volume is a lower bound.

Per pair the table gives the sum over the years that have a cited figure and its implied volume, and, labelled as an
assumption, the same for all years of the pair at the mean of the cited years; the measured cut over the outline and the
ratio of the measured cut to each implied volume. It never says "validated": the ratios are context for the reader, and the
reasons the two volumes differ are listed with the table.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


class PlausibilityError(ValueError):
    """A plausibility input without its document, or an input that cannot be combined."""


def _need_source(item: Mapping[str, Any], what: str) -> str:
    src = item.get("source")
    if not isinstance(src, str) or not src.strip():
        raise PlausibilityError(f"{what} has no source document")
    return src


def build_plausibility(spec: Mapping[str, Any], measured: Mapping[str, Mapping[str, float]]) -> dict[str, Any]:
    """Rows (item, value, unit, basis, source) and the per-pair results; `measured[pair_id]` holds `cut_m3` values."""
    density = spec["density"]
    rho = density["value_t_m3"]
    if isinstance(rho, bool) or not isinstance(rho, (int, float)) or not rho > 0:
        raise PlausibilityError("the density must be a positive number")
    density_source = _need_source(density, "the density")
    cited: dict[int, tuple[float, str]] = {}
    for item in spec["rock_mined_kt"]:
        year = int(item["year"])
        kt = item["value_kt"]
        if isinstance(kt, bool) or not isinstance(kt, (int, float)) or not kt > 0:
            raise PlausibilityError(f"rock mined of {year} must be a positive number")
        if year in cited:
            raise PlausibilityError(f"rock mined of {year} is given twice")
        cited[year] = (float(kt), _need_source(item, f"rock mined of {year}"))
    rows: list[dict[str, Any]] = [
        {
            "item": f"Rock mined {y}",
            "value": cited[y][0] / 1000.0,
            "unit": "Mt",
            "basis": "cited",
            "source": cited[y][1],
        }
        for y in sorted(cited)
    ]
    rows.append(
        {"item": "Rock density", "value": float(rho), "unit": "t/m3", "basis": "cited", "source": density_source}
    )
    pairs: list[dict[str, Any]] = []
    for pair in spec["pairs"]:
        pid = pair["id"]
        years: Sequence[int] = [int(y) for y in pair["years"]]
        if not years or len(set(years)) != len(years):
            raise PlausibilityError(f"pair {pid} needs distinct years")
        if pid not in measured or "cut_m3" not in measured[pid]:
            raise PlausibilityError(f"pair {pid} has no measured cut")
        have = [y for y in years if y in cited]
        if not have:
            raise PlausibilityError(f"pair {pid} has no year with a cited figure")
        cited_mt = sum(cited[y][0] for y in have) / 1000.0
        mean_mt = cited_mt / len(have)
        extrap_mt = mean_mt * len(years)
        implied_cited = cited_mt / rho
        implied_extrap = extrap_mt / rho
        cut = float(measured[pid]["cut_m3"]) / 1e6
        res = {
            "id": pid,
            "label": pair.get("label", pid),
            "years": years,
            "years_cited": have,
            "cited_rock_mined_mt": cited_mt,
            "implied_volume_cited_mm3": implied_cited,
            "assumed_rock_mined_mt": extrap_mt,
            "implied_volume_assumed_mm3": implied_extrap,
            "measured_cut_mm3": cut,
            "ratio_measured_to_cited": cut / implied_cited,
            "ratio_measured_to_assumed": cut / implied_extrap,
        }
        if "cut_all_m3" in measured[pid]:
            res["measured_cut_all_cells_mm3"] = float(measured[pid]["cut_all_m3"]) / 1e6
        pairs.append(res)
        tag = pair.get("label", pid)
        rows += [
            {"item": f"{tag}: years between the epochs", "value": float(len(years)), "unit": "1", "basis": "stated", "source": pair.get("years_note", "calendar years between the two epochs")},
            {"item": f"{tag}: years with a cited figure", "value": float(len(have)), "unit": "1", "basis": "cited", "source": "the rock mined rows above"},
            {"item": f"{tag}: cited rock mined", "value": cited_mt, "unit": "Mt", "basis": "cited", "source": "sum of the cited years"},
            {"item": f"{tag}: implied volume of the cited years", "value": implied_cited, "unit": "Mm3", "basis": "derived", "source": "cited rock mined over the density"},
            {"item": f"{tag}: rock mined if every year equals the mean of the cited years", "value": extrap_mt, "unit": "Mt", "basis": "assumption", "source": "mean of the cited years times the years of the pair"},
            {"item": f"{tag}: implied volume under that assumption", "value": implied_extrap, "unit": "Mm3", "basis": "assumption", "source": "assumed rock mined over the density"},
            {"item": f"{tag}: measured cut over the outline", "value": cut, "unit": "Mm3", "basis": "measured", "source": measured[pid].get("source", "this run")},
            {"item": f"{tag}: measured cut over implied volume of the cited years", "value": res["ratio_measured_to_cited"], "unit": "1", "basis": "derived", "source": "ratio"},
            {"item": f"{tag}: measured cut over implied volume under the assumption", "value": res["ratio_measured_to_assumed"], "unit": "1", "basis": "assumption", "source": "ratio"},
        ]  # fmt: skip
    return {
        "rows": rows,
        "pairs": pairs,
        "density_t_m3": float(rho),
        "reasons": dict(spec.get("reasons", {"en": [], "es": []})),
    }
