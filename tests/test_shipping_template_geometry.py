"""
Real-geometry checks for the shipping_crate template (needs CadQuery/OCCT, so marked requires_cadquery):

    pytest -m requires_cadquery tests/test_shipping_template_geometry.py

test_shipping_template_wiring.py proves the placement with a fake kernel; this proves the real solid is valid, single, the right size
and hollow where the machine goes. It was written without a CadQuery install to run it on: treat a failure as a real finding.
"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import pytest

cq = pytest.importorskip("cadquery", reason="requires a real CadQuery/OCCT install")

from cad_templates import TEMPLATES  # noqa: E402
from shipping.crate import build_crate  # noqa: E402
from shipping.footprint import Triplet  # noqa: E402

pytestmark = pytest.mark.requires_cadquery
GEN = TEMPLATES["shipping_crate"]
CASES = [(1130, 530, 1170, 52), (2000, 1500, 1800, 2000), (3000, 1600, 1500, 8000), (6000, 2500, 2400, 14_000)]


@pytest.mark.parametrize("l,w,h,kg", CASES)
def test_crate_is_one_valid_solid_of_exactly_the_checked_outer_size(l, w, h, kg):
    wp = GEN({"machine_length_mm": l, "machine_width_mm": w, "machine_height_mm": h, "mass_kg": kg})
    solids = wp.solids().vals()
    assert len(solids) == 1 and solids[0].isValid()
    crate = build_crate(Triplet(l, w, h), kg)
    bb = wp.val().BoundingBox()
    assert bb.xlen == pytest.approx(crate.outer.length_mm, abs=0.05)
    assert bb.ylen == pytest.approx(crate.outer.width_mm, abs=0.05)
    assert bb.zlen == pytest.approx(crate.outer.height_mm, abs=0.05)
    assert bb.zmin == pytest.approx(0.0, abs=0.05)


def test_the_machine_space_is_empty_and_the_walls_are_solid():
    p = {"machine_length_mm": 2000, "machine_width_mm": 1500, "machine_height_mm": 1800, "mass_kg": 2000}
    crate = build_crate(Triplet(2000, 1500, 1800), 2000)
    solid = GEN(p).val()
    z_mid = crate.skid_height_mm + crate.floor_thickness_mm + crate.inner.height_mm / 2
    assert not solid.isInside(cq.Vector(0, 0, z_mid))
    assert solid.isInside(cq.Vector(0, crate.outer.width_mm / 2 - 3, z_mid))            # inside a side panel
    assert solid.isInside(cq.Vector(0, 0, crate.skid_height_mm + crate.floor_thickness_mm / 2))   # the floor
    assert solid.isInside(cq.Vector(0, 0, crate.outer.height_mm - 3))                  # the roof panel


def test_volume_grows_with_mass_because_skids_and_floor_grow():
    small = GEN({"machine_length_mm": 2000, "machine_width_mm": 1500, "machine_height_mm": 1800, "mass_kg": 800}).val().Volume()
    heavy = GEN({"machine_length_mm": 2000, "machine_width_mm": 1500, "machine_height_mm": 1800, "mass_kg": 20_000}).val().Volume()
    assert heavy > small


def test_validator_to_template_contract():
    from validator import validate_parameters
    params, res = validate_parameters("shipping_crate", {"machine_length_mm": 6000, "machine_width_mm": 3200, "machine_height_mm": 3400, "mass_kg": 12_000})
    assert not res.errors and res.warnings and "gauge" in res.warnings[0]               # fits nothing: a warning, still a valid crate
    assert GEN(dict(params)).solids().vals()[0].isValid()
