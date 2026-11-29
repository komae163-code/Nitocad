"""
The whole study: (poses, mass) -> crate sizes, gauge verdicts, costs and lead times.

Pure and testable, no CAD. It only receives triplets: once the oriented footprints exist, everything else is arithmetic.

Behaviours worth knowing (all AutoCrate's, with its reasons):
  * The naive CAD-frame box is a reference, never a candidate: it is the "before". Recommending it as "best" would defeat the point.
  * "Nothing to arbitrate": if the best pose lands in the same gauge and the same lead time as the CAD frame, the gap is only plywood,
    and the study says so instead of recommending to lay a machine down to save a few tens of euros.
  * A forbidden pose (oil bath, preloaded axes, manufacturer instruction) is still computed and shown struck out, never erased.
  * If nothing fits, BOTH ways out are priced (out-of-gauge, and a break-down into two crates). The tool does not choose.
  * If everything is refused on payload only, no pose and no flat rack can help: it is a mass problem, and it says so.

Not ported: AutoCrate's multi-body break-down proposal (decoupe), which needs the machine's separate bodies placed in each pose.
The two-crate fallback here uses its simple assumption (halve the largest dimension, share the mass).

Ported from AutoCrate's src/moteur/etude.ts (MIT, (c) 2026 Yacine Ourtanane).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import gauges as G
from .assumptions import ASSUMPTIONS
from .crate import Crate, build_crate, is_stackable
from .footprint import PoseInput, Triplet


@dataclass
class PoseResult:
    pose: str
    label: str
    footprint: Triplet
    crate: Crate
    checks: list[G.GaugeCheck]
    retained: G.GaugeCheck | None
    costing: G.Costing
    other_mode: dict[str, Any] | None
    stackable: bool
    forbidden: str | None


@dataclass
class Study:
    mass_kg: float
    mode: str
    currency: str
    poses: list[PoseResult]
    best: PoseResult | None
    faster: dict[str, Any] | None
    arbitrage: str                                  # "none" (nothing to arbitrate) | "gauge"
    assumptions: list[dict[str, str]]
    notices: list[str]
    overloaded: dict[str, Any] | None = None
    other_mode: dict[str, Any] | None = None
    fallbacks: dict[str, G.Costing] | None = None
    grid_note: str = ""


def _other(mode: str) -> str:
    return "route" if mode == "maritime" else "maritime"


def evaluate_pose(inp: PoseInput, mass_kg: float, forbid_lying: bool, mode: str, grid: G.Grid) -> PoseResult:
    crate = build_crate(inp.footprint, mass_kg)
    checks = G.check_all(crate, grid)
    forbidden = "Lying down forbidden: oil bath, preloaded axes or manufacturer instruction." if forbid_lying and inp.lying else None
    # a forbidden pose is still computed and shown: hiding the row would deprive the user of what lets them argue the constraint
    retained = None if forbidden else G.cheapest_fit(crate, checks, mode, grid)
    costing = G.cost_for_gauge(crate, retained, grid) if retained else G.cost_oversize(crate, grid)
    other = None
    if not forbidden and not retained:
        alt = G.cheapest_fit(crate, checks, _other(mode), grid)
        if alt:
            other = {"gauge": alt, "costing": G.cost_for_gauge(crate, alt, grid)}
    return PoseResult(inp.pose, inp.label, inp.footprint, crate, checks, retained, costing, other,
                      is_stackable(crate) and (retained.gauge.stackable if retained else False), forbidden)


def notices(any_solid_wood: bool) -> list[str]:
    out = [
        "Preliminary crate study. Not a fabrication drawing, and not a lifting plan.",
        "Blocking is a principle: where the blocks sit and how much room they take. It does not say where the machine accepts being pushed, "
        "which would need the material and the assembly tree, and the tool has neither.",
        "Gauge dimensions and the price grid are indicative and listed in the assumptions. A forwarder quote is still a forwarder quote.",
    ]
    if any_solid_wood:
        out.append("Solid wood in skids, floor and studs: ISPM-15 treatment is required for export. Panel products are exempt.")
    return out


def study(poses: list[PoseInput], mass_kg: float, *, forbid_lying: bool = False, mode: str = "maritime", grid: G.Grid = G.DEFAULT_GRID) -> Study:
    if not poses:
        raise ValueError("No pose to evaluate.")
    if mode not in G.MODES:
        raise ValueError("mode must be 'maritime' or 'route'.")
    results = [evaluate_pose(p, mass_kg, forbid_lying, mode, grid) for p in poses]

    candidates = sorted((p for p in results if p.pose != "reference" and p.retained and not p.forbidden), key=lambda p: p.costing.total_eur)
    best = candidates[0] if candidates else None
    reference = next((p for p in results if p.pose == "reference"), None)
    arbitrage = "gauge"
    if best and reference and reference.retained and reference.retained.gauge.id == best.retained.gauge.id \
            and reference.costing.lead_time_days == best.costing.lead_time_days:
        arbitrage = "none"

    faster = None
    if best:
        options = []
        for p in results:
            if p.pose == "reference" or p.forbidden:
                continue
            for c in p.checks:
                if c.fits and c.gauge.mode == mode:
                    options.append((p, c, G.cost_for_gauge(p.crate, c, grid)))
        options.sort(key=lambda o: (o[2].lead_time_days, o[2].total_eur))
        if options and options[0][2].lead_time_days < best.costing.lead_time_days:
            p, c, cost = options[0]
            faster = {"pose": p.pose, "label": p.label, "gauge_label": c.gauge.label, "costing": cost}

    out = Study(mass_kg, mode, grid.currency, results, best, faster, arbitrage, [dict(a) for a in ASSUMPTIONS],
                notices(any(p.crate.has_solid_wood for p in results)))

    non_ref = [p for p in results if p.pose != "reference"]
    if not best and results and all(p.checks and all("payload" in c.reasons for c in p.checks) for p in results):
        most = max(results[0].checks, key=lambda c: c.gauge.max_payload_kg)
        out.overloaded = {"gross_kg": results[0].crate.gross_kg, "max_payload_kg": most.gauge.max_payload_kg, "gauge_label": most.gauge.label}

    if not best and not out.overloaded:
        # before concluding out-of-gauge, look at the other mode: a trailer sometimes passes by a few millimetres where no container does
        alts = sorted((p for p in non_ref if p.other_mode), key=lambda p: p.other_mode["costing"].total_eur)
        if alts:
            a = alts[0]
            out.other_mode = {"mode": _other(mode), "pose": a.pose, "label": a.label, "gauge_label": a.other_mode["gauge"].gauge.label,
                              "margin_mm": a.other_mode["gauge"].tightest_margin_mm, "costing": a.other_mode["costing"]}
        eligible = [p for p in non_ref if not p.forbidden] or non_ref        # a forbidden pose cannot be the basis of the fallback
        tightest = min(eligible, key=lambda p: p.crate.outer.length_mm * p.crate.outer.width_mm * p.crate.outer.height_mm)
        out.fallbacks = {"oversize": G.cost_oversize(tightest.crate, grid), "split": G.cost_split(tightest.footprint, mass_kg, grid)}
    return out


def savings(s: Study) -> dict[str, float] | None:
    """The delta is the product: 'it does not fit' is worth zero, 'laid down it fits, and here is what it saves' is worth the trip."""
    ref = next((p for p in s.poses if p.pose == "reference"), None)
    if not ref or not s.best or s.arbitrage == "none":      # nothing to announce when there is nothing to arbitrate
        return None
    return {"eur": ref.costing.total_eur - s.best.costing.total_eur, "days": ref.costing.lead_time_days - s.best.costing.lead_time_days}


# ------------------------------------------------------------------ JSON view

def _triplet(t: Triplet) -> dict[str, float]:
    return {"lengthMm": round(t.length_mm, 1), "widthMm": round(t.width_mm, 1), "heightMm": round(t.height_mm, 1)}


def _cost(c: G.Costing) -> dict[str, Any]:
    d = {"crateCost": c.crate_eur, "gaugeFee": c.threshold_eur, "volumeCost": c.volume_eur, "total": c.total_eur, "leadTimeDays": c.lead_time_days}
    if c.label:
        d["label"] = c.label
    if c.assumed_halves:
        d["assumedHalves"] = _triplet(c.assumed_halves)
    return d


def _check(c: G.GaugeCheck) -> dict[str, Any]:
    return {"gaugeId": c.gauge.id, "gauge": c.gauge.label, "mode": c.gauge.mode, "fits": c.fits, "confidence": c.confidence,
            "reasons": list(c.reasons), "tightestMarginMm": c.tightest_margin_mm, "tightestOn": c.tightest_on, "explanation": G.explain(c)}


def to_dict(s: Study) -> dict[str, Any]:
    poses = []
    for p in s.poses:
        c = p.crate
        poses.append({
            "pose": p.pose, "label": p.label, "machine": _triplet(p.footprint), "crateOuter": _triplet(c.outer), "crateInner": _triplet(c.inner),
            "skidHeightMm": c.skid_height_mm, "skids": c.skid_count, "tareKg": c.tare_kg, "grossKg": c.gross_kg, "stackable": p.stackable,
            "retainedGauge": p.retained.gauge.label if p.retained else None, "retainedGaugeId": p.retained.gauge.id if p.retained else None,
            "costing": _cost(p.costing), "checks": [_check(x) for x in p.checks], "forbidden": p.forbidden,
            "otherMode": None if not p.other_mode else {"gauge": p.other_mode["gauge"].gauge.label, "costing": _cost(p.other_mode["costing"])},
        })
    sv = savings(s)
    return {
        "kind": "shippingStudy", "massKg": s.mass_kg, "mode": s.mode, "currency": s.currency, "poses": poses,
        "best": s.best.pose if s.best else None, "arbitrage": s.arbitrage, "savings": sv,
        "faster": None if not s.faster else {**{k: v for k, v in s.faster.items() if k != "costing"}, "costing": _cost(s.faster["costing"])},
        "overloaded": s.overloaded,
        "otherMode": None if not s.other_mode else {**{k: v for k, v in s.other_mode.items() if k != "costing"}, "costing": _cost(s.other_mode["costing"])},
        "fallbacks": None if not s.fallbacks else {k: _cost(v) for k, v in s.fallbacks.items()},
        "assumptions": s.assumptions, "notices": s.notices,
        "headline": headline(s),
    }


def headline(s: Study) -> str:
    """One honest sentence: what the study found."""
    if s.overloaded:
        return (f"Overloaded: the crate weighs {s.overloaded['gross_kg']} kg gross and the strongest gauge ({s.overloaded['gauge_label']}) "
                f"takes {s.overloaded['max_payload_kg']:g} kg. No orientation can fix a mass problem.")
    if not s.best:
        if s.other_mode:
            return (f"Nothing fits by {s.mode}, but {s.other_mode['gauge_label']} takes it ({s.other_mode['label']}, {s.other_mode['margin_mm']} mm margin), "
                    f"at {s.other_mode['costing'].total_eur:g} {s.currency}.")
        f = s.fallbacks
        return (f"No orientation fits a standard gauge. Out-of-gauge is about {f['oversize'].total_eur:g} {s.currency} and {f['oversize'].lead_time_days:g} days; "
                f"breaking down into two crates about {f['split'].total_eur:g} {s.currency} and {f['split'].lead_time_days:g} days. The study does not choose for you.")
    b = s.best
    if s.arbitrage == "none":
        return (f"All orientations fall in the same gauge ({b.retained.gauge.label}, {b.costing.lead_time_days:g} days). The gap between them is plywood: "
                "keep the CAD frame, there is nothing to arbitrate.")
    sv = savings(s)
    base = f"{b.label} fits {b.retained.gauge.label}, {b.costing.total_eur:g} {s.currency} and {b.costing.lead_time_days:g} days"
    if sv is None:                                   # no CAD-frame reference to compare with (a study from dimensions, or a single pose)
        return base + "."
    return base + f": {sv['eur']:g} {s.currency} and {sv['days']:g} days better than the CAD frame."
