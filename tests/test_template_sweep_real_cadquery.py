"""
Seeded random sweep of the two new templates with REAL CadQuery, the same idea as the repo's test_template_geometry.py:
random parameters go through the real validator, and every accepted set must build ONE valid solid of positive volume.
For the crate the bounding box must equal the outer size the shipping study reports.
"""
import random

import pytest

pytestmark = pytest.mark.requires_cadquery
cq = pytest.importorskip("cadquery")


def _is_ok(shape):
    solids = shape.solids().vals()
    return len(solids) >= 1 and all(s.isValid() for s in solids)


def test_crate_sweep_builds_one_valid_solid_of_the_study_size():
    from cad_templates import generate_shipping_crate
    from shipping.params import describe_machine_crate
    from validator import validate_parameters
    rng = random.Random(20261130)
    built = 0
    for _ in range(40):
        p = {"machine_length_mm": rng.choice([60, 300, 800, 1500, 2400, 6000, 12000]) * rng.uniform(0.8, 1.2),
             "machine_width_mm": rng.choice([60, 300, 800, 1500, 2400]) * rng.uniform(0.8, 1.2),
             "machine_height_mm": rng.choice([60, 300, 900, 1800, 2600]) * rng.uniform(0.8, 1.2),
             "mass_kg": rng.choice([1, 20, 800, 5000, 40000]) * rng.uniform(0.8, 1.2)}
        p, res = validate_parameters("shipping_crate", p)
        if res.errors:
            continue
        shape = generate_shipping_crate(dict(p))
        assert len(shape.solids().vals()) == 1 and _is_ok(shape), p
        bb = shape.val().BoundingBox()
        outer = describe_machine_crate(p)["poses"][0]["crateOuter"]
        got = sorted([bb.xlen, bb.ylen, bb.zlen])
        assert got == pytest.approx(sorted([outer["lengthMm"], outer["widthMm"], outer["heightMm"]]), rel=1e-3, abs=1.0), (p, got, outer)
        built += 1
    assert built >= 20


def test_enclosure_sweep_builds_valid_solids():
    import json
    from pathlib import Path
    from cad_templates import generate_enclosure
    from validator import validate_parameters
    boards = [b["id"] for b in json.loads((Path(__file__).resolve().parent.parent / "enclosure" / "boards.json").read_text())] + ["none"]
    rng = random.Random(20261130)
    built = 0
    for _ in range(60):
        p = {"board": rng.choice(boards), "part": rng.choice(["case", "lid"]), "board_rotation_deg": rng.choice([0, 90, 180, 270]),
             "lid_style": rng.choice(["screw", "slip"]), "wall_mm": rng.uniform(0.5, 9),
             "ports": rng.choice(["all", "none"]), "vent_walls": rng.sample(["N", "E", "S", "W", "lid"], rng.randint(0, 3)),
             "cutouts": [{"wall": rng.choice(["N", "E", "S", "W", "lid"]), "shape": rng.choice(["rect", "circle"]), "cx": rng.uniform(0, 80),
                          "z": rng.uniform(0, 30), "w": rng.uniform(2, 25), "h": rng.uniform(2, 15), "d": rng.uniform(2, 20)} for _ in range(rng.randint(0, 3))]}
        if p["board"] == "none":
            p.update(inner_length_mm=rng.uniform(30, 150), inner_width_mm=rng.uniform(30, 100), inner_height_mm=rng.uniform(10, 50))
        p, res = validate_parameters("enclosure", p)
        if res.errors:
            continue
        shape = generate_enclosure(dict(p))
        solids = shape.solids().vals()
        assert solids and all(s.isValid() and s.Volume() > 0 for s in solids), p
        built += 1
    assert built >= 30
