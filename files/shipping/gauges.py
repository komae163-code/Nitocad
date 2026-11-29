"""
Transport gauges, the indicative price grid, gauge verdicts and costs.

Two rules that are not negotiable (AutoCrate's): (1) the CRATE is checked against the gauge, never the machine; (2) door and
inner volume are checked separately, since a load can fit the inside and still not pass the doors.

The price grid is INDICATIVE (French road and sea freight, euros) and is printed with its values. Replace it with your own
quotes through `grid_with_overrides`. Two regimes are kept apart on purpose: the continuous one (the cubic metres of air shipped,
a weak line) and the discrete one (crossing a gauge threshold costs a factor, not a percentage).

Ported from AutoCrate's src/domain/gabarits.ts, tariffs.ts and src/moteur/verdict.ts, chiffrage.ts
(MIT, (c) 2026 Yacine Ourtanane).
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field, replace
from typing import Any

from .crate import Crate, crate_quantities, build_crate, js_round
from .footprint import Triplet

TIGHT_MARGIN_MM = 50           # a fit with less margin than this is announced as tight
MODES = ("maritime", "route")


@dataclass(frozen=True)
class Gauge:
    id: str
    label: str
    mode: str
    max_length_mm: float
    max_width_mm: float
    max_height_mm: float
    max_payload_kg: float
    stackable: bool
    door_width_mm: float | None = None
    door_height_mm: float | None = None


@dataclass(frozen=True)
class Tariff:
    threshold_eur: float
    lead_time_days: float
    volume_eur_per_m3: float | None = None


@dataclass(frozen=True)
class Grid:
    gauges: tuple[Gauge, ...]
    tariffs: dict[str, Tariff]
    oversize: Tariff
    convoy: Tariff
    convoy_width_threshold_mm: float
    oversize_label: str
    volume_eur_per_m3: float
    crate_panel_eur_per_m2: float
    crate_wood_eur_per_m3: float
    crate_fixed_eur: float
    split_engineering_eur: float
    split_extra_days: float
    currency: str = "EUR"


DEFAULT_GRID = Grid(
    gauges=(
        # Ocean groupage (LCL) is a price regime, not a container: you pay per cubic metre. Its dimensions are what a consolidator
        # accepts to handle: through a container door and onto a forklift.
        Gauge("lcl", "Ocean groupage (LCL)", "maritime", 5_800, 2_300, 2_200, 3_000, True, 2_300, 2_200),
        Gauge("20-std", "20' standard container", "maritime", 5_890, 2_350, 2_390, 28_200, True, 2_340, 2_280),
        Gauge("40-std", "40' standard container", "maritime", 12_030, 2_350, 2_390, 26_700, True, 2_340, 2_280),
        Gauge("40-hc", "40' high cube container", "maritime", 12_030, 2_350, 2_690, 26_500, True, 2_340, 2_580),
        Gauge("semi", "Road trailer", "route", 13_600, 2_450, 2_750, 24_000, False),
    ),
    tariffs={
        "lcl": Tariff(280, 12, 95),            # almost no flat fee, everything by volume, and a longer wait for the consolidator's box to fill
        "20-std": Tariff(2_900, 5), "40-std": Tariff(4_300, 5), "40-hc": Tariff(4_900, 5), "semi": Tariff(2_400, 3),
    },
    oversize=Tariff(11_000, 21),               # flat rack or out-of-gauge: rare booking, lead time is endured
    convoy=Tariff(18_000, 42),                 # abnormal road convoy: no longer freight, an authorisation
    convoy_width_threshold_mm=2_550,           # width above which road transport becomes an abnormal convoy (France)
    oversize_label="Flat rack / OOG or abnormal road convoy",
    volume_eur_per_m3=38,
    crate_panel_eur_per_m2=42, crate_wood_eur_per_m3=620, crate_fixed_eur=350,
    split_engineering_eur=2_800, split_extra_days=7,
)

_GAUGE_FIELDS = {"max_length_mm": "maxLengthMm", "max_width_mm": "maxWidthMm", "max_height_mm": "maxHeightMm",
                 "max_payload_kg": "maxPayloadKg", "door_width_mm": "doorWidthMm", "door_height_mm": "doorHeightMm"}
_RATE_KEYS = {"volumeEurPerM3": "volume_eur_per_m3", "cratePanelEurPerM2": "crate_panel_eur_per_m2",
              "crateWoodEurPerM3": "crate_wood_eur_per_m3", "crateFixedEur": "crate_fixed_eur",
              "splitEngineeringEur": "split_engineering_eur", "splitExtraDays": "split_extra_days",
              "convoyWidthThresholdMm": "convoy_width_threshold_mm"}


def _positive(v: Any, name: str, allow_zero: bool = False) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 or (v == 0 and not allow_zero):
        raise ValueError(f"{name} must be a {'non-negative' if allow_zero else 'positive'} number.")
    return float(v)


def grid_with_overrides(overrides: dict[str, Any] | None, base: Grid = DEFAULT_GRID) -> Grid:
    """Replace prices and lead times with your own quotes.

        {"currency": "USD",
         "tariffs": {"40-std": {"thresholdEur": 5200, "leadTimeDays": 6}, "lcl": {"volumeEurPerM3": 120}},
         "oversize": {"thresholdEur": 14000, "leadTimeDays": 28},
         "rates": {"volumeEurPerM3": 40, "crateFixedEur": 500},
         "gauges": {"semi": {"maxWidthMm": 2500}}}

    (The field names keep "Eur" for compatibility: they are in whatever currency you set.) Unknown ids and keys are rejected,
    never ignored: a typo in a price must not silently leave the old price in place."""
    if not overrides:
        return base
    if not isinstance(overrides, dict):
        raise ValueError("grid overrides must be an object.")
    unknown = set(overrides) - {"currency", "tariffs", "oversize", "convoy", "rates", "gauges"}
    if unknown:
        raise ValueError(f"Unknown grid override(s): {sorted(unknown)}.")
    tariffs = dict(base.tariffs)
    gauges = {g.id: g for g in base.gauges}
    out = base
    if "currency" in overrides:
        cur = overrides["currency"]
        if not (isinstance(cur, str) and cur.isalpha() and 2 <= len(cur) <= 5):
            raise ValueError("currency must be a short code such as EUR, USD or NGN.")
        out = replace(out, currency=cur.upper())

    def tariff_from(spec: Any, old: Tariff, name: str) -> Tariff:
        if not isinstance(spec, dict) or set(spec) - {"thresholdEur", "leadTimeDays", "volumeEurPerM3"}:
            raise ValueError(f"{name} accepts thresholdEur, leadTimeDays and volumeEurPerM3.")
        return Tariff(_positive(spec["thresholdEur"], f"{name}.thresholdEur", True) if "thresholdEur" in spec else old.threshold_eur,
                      _positive(spec["leadTimeDays"], f"{name}.leadTimeDays", True) if "leadTimeDays" in spec else old.lead_time_days,
                      _positive(spec["volumeEurPerM3"], f"{name}.volumeEurPerM3", True) if "volumeEurPerM3" in spec else old.volume_eur_per_m3)

    for gid, spec in (overrides.get("tariffs") or {}).items():
        if gid not in tariffs:
            raise ValueError(f"Unknown gauge '{gid}' in tariffs. Known: {sorted(tariffs)}.")
        tariffs[gid] = tariff_from(spec, tariffs[gid], f"tariffs.{gid}")
    if "oversize" in overrides:
        out = replace(out, oversize=tariff_from(overrides["oversize"], out.oversize, "oversize"))
    if "convoy" in overrides:
        out = replace(out, convoy=tariff_from(overrides["convoy"], out.convoy, "convoy"))
    for key, val in (overrides.get("rates") or {}).items():
        if key not in _RATE_KEYS:
            raise ValueError(f"Unknown rate '{key}'. Known: {sorted(_RATE_KEYS)}.")
        out = replace(out, **{_RATE_KEYS[key]: _positive(val, f"rates.{key}", True)})
    for gid, spec in (overrides.get("gauges") or {}).items():
        if gid not in gauges:
            raise ValueError(f"Unknown gauge '{gid}'. Known: {sorted(gauges)}.")
        if not isinstance(spec, dict) or set(spec) - set(_GAUGE_FIELDS.values()):
            raise ValueError(f"gauges.{gid} accepts {sorted(_GAUGE_FIELDS.values())}.")
        gauges[gid] = replace(gauges[gid], **{k: _positive(spec[v], f"gauges.{gid}.{v}") for k, v in _GAUGE_FIELDS.items() if v in spec})
    return replace(out, gauges=tuple(gauges[g.id] for g in base.gauges), tariffs=tariffs)


# ------------------------------------------------------------------ verdicts

@dataclass(frozen=True)
class GaugeCheck:
    gauge: Gauge
    fits: bool
    confidence: str                 # comfortable | tight | rejected
    reasons: tuple[str, ...]        # length | width | height | door-width | door-height | payload
    tightest_margin_mm: int
    tightest_on: str


def check_gauge(crate: Crate, gauge: Gauge) -> GaugeCheck:
    o = crate.outer
    margins = [("length", gauge.max_length_mm - o.length_mm), ("width", gauge.max_width_mm - o.width_mm), ("height", gauge.max_height_mm - o.height_mm)]
    if gauge.door_width_mm is not None:
        margins.append(("door-width", gauge.door_width_mm - o.width_mm))
    if gauge.door_height_mm is not None:
        margins.append(("door-height", gauge.door_height_mm - o.height_mm))
    reasons = [r for r, m in margins if m < 0]
    if crate.gross_kg > gauge.max_payload_kg:
        reasons.append("payload")                      # a real constraint with no millimetre margin: kept out of the tightest-margin calculation
    tightest = margins[0]
    for m in margins[1:]:
        if m[1] < tightest[1]:
            tightest = m
    fits = not reasons
    confidence = "rejected" if not fits else "tight" if tightest[1] < TIGHT_MARGIN_MM else "comfortable"
    return GaugeCheck(gauge, fits, confidence, tuple(reasons), js_round(tightest[1]), tightest[0])


def check_all(crate: Crate, grid: Grid = DEFAULT_GRID) -> list[GaugeCheck]:
    return [check_gauge(crate, g) for g in grid.gauges]


# ------------------------------------------------------------------ costs

@dataclass(frozen=True)
class Costing:
    crate_eur: int
    threshold_eur: float
    volume_eur: int
    total_eur: float
    lead_time_days: float
    label: str | None = None
    assumed_halves: Triplet | None = None


def _volume_m3(t: Triplet) -> float:
    return t.length_mm * t.width_mm * t.height_mm / 1e9


def crate_cost(crate: Crate, grid: Grid = DEFAULT_GRID) -> int:
    panel_m2, wood_m3 = crate_quantities(crate)
    return js_round(panel_m2 * grid.crate_panel_eur_per_m2 + wood_m3 * grid.crate_wood_eur_per_m3 + grid.crate_fixed_eur)


def cost_for_gauge(crate: Crate, check: GaugeCheck, grid: Grid = DEFAULT_GRID) -> Costing:
    tariff = grid.tariffs.get(check.gauge.id)
    if tariff is None:
        raise ValueError(f"No tariff for gauge {check.gauge.id}.")
    crate_eur = crate_cost(crate, grid)
    rate = tariff.volume_eur_per_m3 if tariff.volume_eur_per_m3 is not None else grid.volume_eur_per_m3
    volume_eur = js_round(_volume_m3(crate.outer) * rate)
    return Costing(crate_eur, tariff.threshold_eur, volume_eur, crate_eur + tariff.threshold_eur + volume_eur, tariff.lead_time_days)


def cheapest_fit(crate: Crate, checks: list[GaugeCheck], mode: str | None = None, grid: Grid = DEFAULT_GRID) -> GaugeCheck | None:
    """The cheapest IN TOTAL of the gauges that fit (not the cheapest flat fee: groupage has a 280 flat fee and is priced by the
    cubic metre, so ranking on the flat fee would make it win even when a bulky crate makes it dearer than a full container).
    Restricted to one shipping mode when given: the mode is an input of the study, not an optimisation result."""
    fitting = [c for c in checks if c.fits and (mode is None or c.gauge.mode == mode)]
    if not fitting:
        return None
    return min(fitting, key=lambda c: cost_for_gauge(crate, c, grid).total_eur)       # min() keeps the first on ties, like a stable sort


def cost_oversize(crate: Crate, grid: Grid = DEFAULT_GRID) -> Costing:
    """Branch one of 'nothing fits': assume out-of-gauge. Past the road width limit this is a convoy: an authorisation, weeks of it."""
    convoy = crate.outer.width_mm > grid.convoy_width_threshold_mm
    tariff = grid.convoy if convoy else grid.oversize
    crate_eur = crate_cost(crate, grid)
    volume_eur = js_round(_volume_m3(crate.outer) * grid.volume_eur_per_m3)
    return Costing(crate_eur, tariff.threshold_eur, volume_eur, crate_eur + tariff.threshold_eur + volume_eur, tariff.lead_time_days,
                   label="Abnormal road convoy" if convoy else grid.oversize_label)


def cost_split(machine: Triplet, mass_kg: float, grid: Grid = DEFAULT_GRID) -> Costing:
    """Branch two: break down into two crates. The tool does NOT cut: it does not read the assembly tree and the decision is an
    engineering one. It states an assumption (halve the largest dimension, share the mass equally), prices it, and lets you choose."""
    dims = [("length_mm", machine.length_mm), ("width_mm", machine.width_mm), ("height_mm", machine.height_mm)]
    largest = max(dims, key=lambda d: d[1])[0]       # max() keeps the first of equal values
    half = replace(machine, **{largest: getattr(machine, largest) / 2})
    half_crate = build_crate(half, mass_kg / 2)
    crate_eur = crate_cost(half_crate, grid) * 2
    volume_eur = js_round(_volume_m3(half_crate.outer) * 2 * grid.volume_eur_per_m3)
    t = grid.tariffs["40-std"]       # two crates share one container if each fits: one threshold, plus the engineering of the split
    return Costing(crate_eur, t.threshold_eur, volume_eur, crate_eur + t.threshold_eur + volume_eur + grid.split_engineering_eur,
                   t.lead_time_days + grid.split_extra_days, label="Break down into two crates", assumed_halves=half_crate.outer)


_DIMENSION = {"length": "length", "width": "width", "height": "height", "door-width": "door width", "door-height": "door height", "payload": "payload"}
_REFUSAL = {"door-width": "too wide for the doors", "door-height": "too tall for the doors", "payload": "payload exceeded",
            "length": "too long", "width": "too wide", "height": "too tall"}


def explain(check: GaugeCheck) -> str:
    if check.fits:
        if check.confidence == "tight":
            return f"just fits: {check.tightest_margin_mm} mm on {_DIMENSION[check.tightest_on]}, confirm with the crate maker"
        return f"fits: tightest margin {check.tightest_margin_mm} mm on {_DIMENSION[check.tightest_on]}"
    return "rejected: " + ", ".join(_REFUSAL[r] for r in check.reasons)
