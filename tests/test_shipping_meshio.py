"""Mesh reading for the shipping study: binary and ASCII STL, OBJ, and the ways a bad file must fail."""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path

_HERE = _Path(__file__).resolve().parent
for _p in (str(_HERE), str(_HERE.parent)):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import itertools
import math
import struct

import numpy as np
import pytest

from shipping import footprint as F
from shipping import meshio as M


def box_triangles(l, w, h, deg=0.0):
    r = math.radians(deg)
    corners = {}
    for i, (x, y, z) in enumerate(itertools.product((-l / 2, l / 2), (-w / 2, w / 2), (0, h))):
        corners[i] = (x * math.cos(r) - y * math.sin(r), x * math.sin(r) + y * math.cos(r), z)
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = []
    for a, b, c, d in quads:
        tris += [(corners[a], corners[b], corners[c]), (corners[a], corners[c], corners[d])]
    return tris


def binary_stl(tris, header=b"solid exported by a CAD tool"):
    out = bytearray(header.ljust(80, b" ")[:80]) + struct.pack("<I", len(tris))
    for t in tris:
        out += struct.pack("<3f", 0, 0, 0)
        for v in t:
            out += struct.pack("<3f", *v)
        out += b"\x00\x00"
    return bytes(out)


def ascii_stl(tris):
    lines = ["solid test"]
    for t in tris:
        lines.append("facet normal 0 0 0\n outer loop")
        lines += [f"  vertex {v[0]:.6f} {v[1]:.6f} {v[2]:.6e}" for v in t]
        lines.append(" endloop\nendfacet")
    lines.append("endsolid test")
    return "\n".join(lines).encode()


def obj(tris):
    pts = [v for t in tris for v in t]
    return ("# box\n" + "\n".join(f"v {p[0]} {p[1]} {p[2]}" for p in pts) + "\nf 1 2 3\n").encode()


def test_binary_stl_even_when_the_header_starts_with_solid():
    pts = M.parse_stl(binary_stl(box_triangles(2000, 800, 1000)))
    assert len(pts) == 8 and np.allclose(pts.max(axis=0) - pts.min(axis=0), [2000, 800, 1000], atol=1e-3)


def test_ascii_stl_and_obj_give_the_same_vertices():
    tris = box_triangles(2000, 800, 1000, 25)
    a, b, c = M.parse_stl(binary_stl(tris)), M.parse_stl(ascii_stl(tris)), M.parse_obj(obj(tris))
    for x in (b, c):
        assert len(x) == 8 and np.allclose(np.sort(x, axis=0), np.sort(a, axis=0), atol=1e-2)


def test_file_to_footprint_end_to_end_recovers_the_rotated_box():
    pts = M.load_vertices(binary_stl(box_triangles(2200, 900, 1900, 33)), "machine.STL")
    poses = F.build_poses(pts, "z")
    a = poses.poses[1].footprint
    assert abs(a.length_mm - 2200) < 5 and abs(a.width_mm - 900) < 5 and abs(a.height_mm - 1900) < 1
    assert poses.poses[0].footprint.width_mm > a.width_mm + 400                       # the file-aligned box is far wider


@pytest.mark.parametrize("data,why", [
    (b"", "no vertices|STL"), (b"hello world", "STL"), (b"solid x\nfacet normal 0 0 0\nendfacet\nendsolid", "no vertices"),
    (binary_stl(box_triangles(1, 1, 1))[:-7], "STL"),                                    # truncated binary: size no longer matches
    (binary_stl([]), "no triangles"),
])
def test_bad_stl_files_fail_with_a_clear_message(data, why):
    import re
    with pytest.raises(M.MeshError) as e:
        M.parse_stl(data)
    assert re.search(why, str(e.value))


def test_non_finite_and_malformed_values_are_rejected():
    bad = [((float("nan"), 0, 0), (1, 0, 0), (0, 1, 0))]
    with pytest.raises(M.MeshError, match="non-finite"):
        M.parse_stl(binary_stl(bad))
    with pytest.raises(M.MeshError):
        M.parse_obj(b"v 1 2\n")
    with pytest.raises(M.MeshError):
        M.parse_obj(b"v 1 2 three\n")
    with pytest.raises(M.MeshError, match="no vertices"):
        M.parse_obj(b"# nothing here\n")


def test_size_bounds_are_enforced(monkeypatch):
    monkeypatch.setattr(M, "MAX_TRIANGLES", 5)
    with pytest.raises(M.MeshError, match="more than"):
        M.parse_stl(binary_stl(box_triangles(1, 1, 1)))
    monkeypatch.setattr(M, "MAX_VERTICES", 3)
    with pytest.raises(M.MeshError, match="more than"):
        M.parse_obj(obj(box_triangles(1, 1, 1)))
    monkeypatch.setattr(M, "MAX_BYTES", 10)
    with pytest.raises(M.MeshError, match="too large"):
        M.parse_obj(b"v 1 2 3\n" * 5)


def test_extension_decides_the_parser_and_unknown_ones_are_refused():
    assert len(M.load_vertices(obj(box_triangles(1, 1, 1)), "a.obj")) == 8
    for name in ("a.step", "a.glb", "noext"):
        with pytest.raises(M.MeshError, match=".stl or .obj"):
            M.load_vertices(b"x", name)
