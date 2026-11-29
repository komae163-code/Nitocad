"""Synthetic meshes for the FEA tests (no gmsh needed): a box split into tetrahedra, first or second order."""
from __future__ import annotations

import itertools
import stat
import sys
from pathlib import Path

from fea.mesh import assemble_mesh

HERE = Path(__file__).resolve().parent


def reference_ccx(tmp_path: Path, mode: str = "") -> str:
    """An executable wrapper that runs the test-double solver with this Python (the wrapper passes `mode` to it,
    because the real runner hands the solver a clean environment)."""
    script = tmp_path / f"ccx_ref_{mode or 'ok'}"
    script.write_text(f"#!/bin/sh\nREF_CCX_MODE={mode} exec {sys.executable} {HERE / 'fea_reference_ccx.py'} \"$@\"\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


_TETS = [(0, 1, 3, 7), (0, 1, 5, 7), (0, 4, 5, 7), (0, 4, 6, 7), (0, 2, 6, 7), (0, 2, 3, 7)]  # Kuhn split of a hexahedron


def box_mesh(lx, ly, lz, nx, ny, nz, *, order=1, support="x0", load="x1", invert_first=False):
    """Box [0,lx]x[0,ly]x[0,lz] in metres. support/load are faces: x0 or x1 (end faces)."""
    nodes: dict[tuple, int] = {}
    coords: list[tuple[int, tuple]] = []

    def node(p):
        key = tuple(round(v, 12) for v in p)
        if key not in nodes:
            nodes[key] = len(nodes) + 1
            coords.append((nodes[key], key))
        return nodes[key]

    tets = []
    for i, j, k in itertools.product(range(nx), range(ny), range(nz)):
        corner = [(i + dx, j + dy, k + dz) for dz in (0, 1) for dy in (0, 1) for dx in (0, 1)]
        ids = [node((c[0] * lx / nx, c[1] * ly / ny, c[2] * lz / nz)) for c in corner]
        for t in _TETS:
            tets.append(tuple(ids[v] for v in t))
    # orient positively
    import numpy as np
    pos = {n: np.array(p) for n, p in coords}
    fixed = []
    for t in tets:
        a, b, c, d = (pos[n] for n in t)
        fixed.append(t if np.linalg.det(np.array([b - a, c - a, d - a])) > 0 else (t[1], t[0], t[2], t[3]))
    tets = fixed
    if invert_first:                      # one inverted element, as a real mesher can produce
        t = tets[0]
        tets[0] = (t[1], t[0], t[2], t[3])

    def face_nodes(x):
        return [n for n, p in coords if abs(p[0] - x) < 1e-9]

    def boundary_faces(x):
        tris = []
        on = set(face_nodes(x))
        seen = set()
        for t in tets:
            for f in ((t[0], t[1], t[2]), (t[0], t[1], t[3]), (t[0], t[2], t[3]), (t[1], t[2], t[3])):
                if set(f) <= on and tuple(sorted(f)) not in seen:
                    seen.add(tuple(sorted(f)))
                    tris.append(f)
        return tris

    xs = {"x0": 0.0, "x1": lx}
    sup_nodes = set(face_nodes(xs[support]))
    load_faces = boundary_faces(xs[load])
    all_tris = []
    seen_all: dict = {}
    for t in tets:
        for f in ((t[0], t[1], t[2]), (t[0], t[1], t[3]), (t[0], t[2], t[3]), (t[1], t[2], t[3])):
            seen_all.setdefault(tuple(sorted(f)), []).append(f)
    all_tris = [v[0] for v in seen_all.values() if len(v) == 1]

    raw_tets = [(i + 1, t) for i, t in enumerate(tets)]
    if order == 2:
        mids: dict[tuple, int] = {}

        def mid(a, b):
            key = tuple(sorted((a, b)))
            if key not in mids:
                p = (np.array(pos[a]) + np.array(pos[b])) / 2
                mids[key] = node(tuple(p))
                pos[mids[key]] = p
            return mids[key]

        new = []
        for e, t in raw_tets:
            n0, n1, n2, n3 = t
            # gmsh type-11 order: 4=01, 5=12, 6=20, 7=30, 8=32, 9=31
            new.append((e, (n0, n1, n2, n3, mid(n0, n1), mid(n1, n2), mid(n2, n0), mid(n3, n0), mid(n3, n2), mid(n3, n1))))
        raw_tets = new
        faces6 = []
        for f in load_faces:
            a, b, c = f
            faces6.append((a, b, c, mid(a, b), mid(b, c), mid(c, a)))
        load_faces = faces6
        sup_nodes = set(sup_nodes)
        for key, m in mids.items():
            if abs(coords[m - 1][1][0] - xs[support]) < 1e-9:
                sup_nodes.add(m)
    bounds = (0.0, 0.0, 0.0, lx, ly, lz)
    return assemble_mesh(coords, raw_tets, all_tris, frozenset(sup_nodes), [load_faces], order, bounds)
