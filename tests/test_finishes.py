"""Finishes: material text to a look, the same table in the GLB and in the web viewer."""
import json
import re
import struct
import tempfile
from pathlib import Path

import numpy as np
import pytest

import finishes
import mesh_formats as mf

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("text, name", [
    ("316 stainless", "stainless"),
    ("stainless steel", "stainless"),          # not mistaken for plain steel
    ("Steel", "steel"),
    ("S235 steel", "steel"),
    ("cast iron", "cast_iron"),
    ("blue painted steel", "paint_blue"),      # the paint is what you see
    ("painted red", "paint_red"),
    ("powder coated black", "paint_black"),
    ("chrome plated", "chrome"),
    ("zinc plated", "zinc"),
    ("galvanised", "zinc"),
    ("NBR 70", "rubber"),
    ("o-ring", "rubber"),
    ("black ABS", "plastic_black"),
    ("ABS", "plastic"),
    ("brass", "brass"),
    ("6061-T6", "aluminum"),
    ("", "aluminum"),
    (None, "aluminum"),
])
def test_finish_for(text, name):
    assert finishes.finish_for(text).name == name


def test_every_finish_has_a_sane_look():
    for _, f in finishes.FINISH_TABLE + [("", finishes.ALUMINUM)]:
        assert 0 <= f.metalness <= 1 and 0 <= f.roughness <= 1 and 0 <= f.color <= 0xFFFFFF
    names = [f.name for _, f in finishes.FINISH_TABLE]
    assert len(names) == len(set(names))


def test_gltf_base_colour_is_linear():
    black = finishes.gltf_material(finishes.Finish("k", 0x000000, 0, 1))["pbrMetallicRoughness"]["baseColorFactor"]
    white = finishes.gltf_material(finishes.Finish("w", 0xFFFFFF, 0, 1))["pbrMetallicRoughness"]["baseColorFactor"]
    mid = finishes.gltf_material(finishes.Finish("m", 0x808080, 0, 1))["pbrMetallicRoughness"]["baseColorFactor"]
    assert black == [0.0, 0.0, 0.0, 1.0] and white == [1.0, 1.0, 1.0, 1.0]
    assert mid[0] == pytest.approx(0.2158, abs=1e-3)     # sRGB 128 is about 0.216 linear, not 0.5


def test_viewer_uses_the_same_table():
    js = (ROOT / "frontend" / "viewer-look.js").read_text(encoding="utf-8")
    assert finishes.viewer_js_block() in js
    a = finishes.ALUMINUM
    assert f"const ALUMINUM = {{ color: 0x{a.color:06x}, metalness: {a.metalness}, roughness: {a.roughness} }};" in js


def test_sync_tool_reports_no_drift():
    import subprocess
    import sys
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "sync_viewer_finishes.py"), "--check"], cwd=ROOT)
    assert r.returncode == 0, "run: python tools/sync_viewer_finishes.py"


# ------------------------------------------------------------------ in the GLB ---

def _box(dx=0.0):
    v = np.array([[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0], [0, 0, 10], [10, 0, 10], [10, 10, 10], [0, 10, 10]], float)
    v[:, 0] += dx
    t = np.array([[0, 2, 1], [0, 3, 2], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4],
                  [1, 2, 6], [1, 6, 5], [2, 3, 7], [2, 7, 6], [3, 0, 4], [3, 4, 7]])
    return v, t


def _doc(path):
    data = Path(path).read_bytes()
    jlen, _ = struct.unpack("<II", data[12:20])
    return json.loads(data[20:20 + jlen])


def _glb(parts, **kw):
    out = Path(tempfile.mkdtemp()) / "m.glb"
    mf.write_glb(out, [(n, *_box(i * 20)) for i, n in enumerate(parts)], **kw)
    return _doc(out)


def test_glb_without_materials_keeps_the_old_neutral_grey():
    doc = _glb(["a", "b"])
    assert [m["name"] for m in doc["materials"]] == ["part"]
    assert all(m["primitives"][0]["material"] == 0 for m in doc["meshes"])


def test_glb_gives_each_part_its_finish_and_shares_equal_ones():
    doc = _glb(["housing", "bolt_1", "bolt_2", "seal"],
               materials={"housing": "blue paint", "bolt_1": "zinc", "bolt_2": "zinc plated", "seal": "NBR rubber"})
    names = [m["name"] for m in doc["materials"]]
    assert sorted(names) == ["paint_blue", "rubber", "zinc"]            # one material per finish, not per part
    by_part = {m["name"]: doc["materials"][m["primitives"][0]["material"]]["name"] for m in doc["meshes"]}
    assert by_part == {"housing": "paint_blue", "bolt_1": "zinc", "bolt_2": "zinc", "seal": "rubber"}
    blue = next(m for m in doc["materials"] if m["name"] == "paint_blue")["pbrMetallicRoughness"]
    assert blue["metallicFactor"] == pytest.approx(0.1) and blue["roughnessFactor"] == pytest.approx(0.42)


def test_glb_part_missing_from_the_mapping_stays_neutral():
    doc = _glb(["a", "b"], materials={"a": "chrome"})
    assert sorted(m["name"] for m in doc["materials"]) == ["chrome", "part"]
    a, b = doc["meshes"]
    assert doc["materials"][a["primitives"][0]["material"]]["name"] == "chrome"
    assert doc["materials"][b["primitives"][0]["material"]]["name"] == "part"


def test_glb_unknown_material_text_becomes_aluminium_not_grey():
    doc = _glb(["a"], materials={"a": "mystery alloy"})
    assert [m["name"] for m in doc["materials"]] == ["aluminum"]
