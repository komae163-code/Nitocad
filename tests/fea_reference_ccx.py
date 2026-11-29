#!/usr/bin/env python3
"""
TEST DOUBLE for CalculiX. It is NOT CalculiX.

A small, independent linear-elastic finite-element solver (numpy + scipy) that reads the subset of the CalculiX deck
that fea/calculix.py writes (*NODE, *ELEMENT C3D4/C3D10, *MATERIAL/*ELASTIC, *SOLID SECTION, *BOUNDARY, *CLOAD) and
writes job.frd and job.dat in the CalculiX layout. It lets the tests drive the real wrapper end to end and compare the
physics with beam theory. It cannot tell us whether a deck is valid for the real ccx: that needs a run with ccx.

Usage (by the wrapper):  fea_reference_ccx.py job      -> reads ./job.inp, writes ./job.frd, ./job.dat
         fea_reference_ccx.py -v      -> prints a version line
Failure tests: REF_CCX_MODE = fail | skipdat. An inverted element is rejected on its own merits (detJ <= 0), as ccx does.
"""
import os
import sys

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla

a, b = 0.5854101966249685, 0.1381966011250105
TET4_POINTS = [(b, b, b), (a, b, b), (b, a, b), (b, b, a)]   # barycentric-like (xi, eta, zeta) for the 4-point rule
TET_WEIGHT = 1.0 / 24.0                                       # volume 1/6 split into 4


def parse(path):
    nodes, elements, sets, boundary, cloads = {}, {}, {}, [], []
    mat = {}
    section = None
    elem_type = None
    cur = None
    for raw in open(path):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("*"):
            head = line.upper().replace(" ", "")
            cur = head.split(",")[0]
            if cur == "*ELEMENT":
                elem_type = "C3D10" if "TYPE=C3D10" in head else "C3D4"
            if cur in ("*NSET", "*ELSET"):
                key = [p for p in head.split(",") if p.startswith(("NSET=", "ELSET="))][0].split("=")[1]
                sets[key] = []
                sets["_cur"] = key
            if cur == "*MATERIAL":
                mat["_cur"] = head.split("NAME=")[1].split(",")[0]
            if cur == "*SOLIDSECTION":
                el = [p for p in head.split(",") if p.startswith("ELSET=")][0].split("=")[1]
                m = [p for p in head.split(",") if p.startswith("MATERIAL=")][0].split("=")[1]
                section = (section or []) + [(el, m)]
            continue
        f = [x for x in line.split(",") if x != ""]
        if cur == "*NODE":
            nodes[int(f[0])] = [float(v) for v in f[1:4]]
        elif cur == "*ELEMENT":
            elements[int(f[0])] = [int(v) for v in f[1:]]
        elif cur in ("*NSET", "*ELSET"):
            sets[sets["_cur"]].extend(int(v) for v in f)
        elif cur == "*ELASTIC":
            mat[mat["_cur"]] = (float(f[0]), float(f[1]))
        elif cur == "*BOUNDARY":
            boundary.append((f[0], int(f[1]), int(f[2])))
        elif cur == "*CLOAD":
            cloads.append((int(f[0]), int(f[1]), float(f[2])))
    return nodes, elements, sets, boundary, cloads, mat, section


def shape10(xi, eta, zeta):
    l = np.array([1 - xi - eta - zeta, xi, eta, zeta])
    dl = np.array([[-1, -1, -1], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=float)
    # ccx corner order 1-4, mids: 5(1-2) 6(2-3) 7(3-1) 8(1-4) 9(2-4) 10(3-4)
    pairs = [(0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3)]
    N = np.zeros(10)
    dN = np.zeros((10, 3))
    for i in range(4):
        N[i] = l[i] * (2 * l[i] - 1)
        dN[i] = (4 * l[i] - 1) * dl[i]
    for k, (i, j) in enumerate(pairs):
        N[4 + k] = 4 * l[i] * l[j]
        dN[4 + k] = 4 * (l[i] * dl[j] + l[j] * dl[i])
    return N, dN


def shape4():
    dN = np.array([[-1, -1, -1], [1, 0, 0], [0, 1, 0], [0, 0, 1]], dtype=float)
    return dN


def bmatrix(dNdx):
    n = dNdx.shape[0]
    B = np.zeros((6, 3 * n))
    for i in range(n):
        dx, dy, dz = dNdx[i]
        B[0, 3 * i] = dx
        B[1, 3 * i + 1] = dy
        B[2, 3 * i + 2] = dz
        B[3, 3 * i], B[3, 3 * i + 1] = dy, dx
        B[4, 3 * i + 1], B[4, 3 * i + 2] = dz, dy
        B[5, 3 * i], B[5, 3 * i + 2] = dz, dx
    return B


def element_matrices(X, kind, D):
    """returns Ke and a function giving nodal stress contributions (6 comps at each node via extrapolation)."""
    n = len(X)
    K = np.zeros((3 * n, 3 * n))
    if kind == "C3D4":
        dN = shape4()
        J = X.T @ dN
        detJ = np.linalg.det(J)
        dNdx = dN @ np.linalg.inv(J)
        B = bmatrix(dNdx)
        K = B.T @ D @ B * abs(detJ) / 6.0
        return K, detJ, [B]
    Bs = []
    detmin = 1
    for (xi, eta, zeta) in TET4_POINTS:
        N, dN = shape10(xi, eta, zeta)
        J = X.T @ dN
        detJ = np.linalg.det(J)
        detmin = min(detmin, detJ)
        dNdx = dN @ np.linalg.inv(J)
        B = bmatrix(dNdx)
        K += B.T @ D @ B * abs(detJ) * TET_WEIGHT
        Bs.append(B)
    return K, detmin, Bs


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "-v":
        print("reference-ccx 0.0 (test double, not CalculiX)")
        return 0
    mode = os.environ.get("REF_CCX_MODE", "")
    if mode == "fail":
        print("*ERROR something went wrong")
        return 1
    nodes, elements, sets, boundary, cloads, mat, section = parse("job.inp")
    ids = sorted(nodes)
    idx = {n: i for i, n in enumerate(ids)}
    ndof = 3 * len(ids)
    rows, cols, vals = [], [], []
    el_to_mat = {}
    for elset, m in section:
        for e in sets[elset]:
            el_to_mat[e] = m
    store = {}
    for e, conn in elements.items():
        E, nu = mat[el_to_mat[e]]
        lam = E * nu / ((1 + nu) * (1 - 2 * nu))
        mu = E / (2 * (1 + nu))
        D = np.array([[lam + 2 * mu, lam, lam, 0, 0, 0], [lam, lam + 2 * mu, lam, 0, 0, 0], [lam, lam, lam + 2 * mu, 0, 0, 0],
                      [0, 0, 0, mu, 0, 0], [0, 0, 0, 0, mu, 0], [0, 0, 0, 0, 0, mu]])
        kind = "C3D10" if len(conn) == 10 else "C3D4"
        X = np.array([nodes[n] for n in conn])
        K, detJ, Bs = element_matrices(X, kind, D)
        if (detJ if kind == "C3D4" else detJ) <= 0:
            print(f"*ERROR in e_c3d: nonpositive jacobian determinant in element {e}")
            return 201
        dofs = np.array([3 * idx[n] + c for n in conn for c in range(3)])
        r, c = np.meshgrid(dofs, dofs, indexing="ij")
        rows.append(r.ravel()); cols.append(c.ravel()); vals.append(K.ravel())
        store[e] = (conn, dofs, Bs, D, kind)
    Kg = sp.coo_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(ndof, ndof)).tocsr()
    f = np.zeros(ndof)
    for n, d, v in cloads:
        f[3 * idx[n] + d - 1] += v
    fixed = np.zeros(ndof, bool)
    for setname, d1, d2 in boundary:
        for n in sets[setname]:
            for d in range(d1, d2 + 1):
                fixed[3 * idx[n] + d - 1] = True
    free = ~fixed
    u = np.zeros(ndof)
    u[free] = spla.spsolve(Kg[free][:, free].tocsc(), f[free])
    rf = Kg @ u - f   # internal force minus external: reaction at fixed dofs excludes the applied load there
    rf_internal = Kg @ u
    # nodal stress: average element stress (at gauss points / centroid) over elements touching each node
    acc = {n: np.zeros(6) for n in ids}
    cnt = {n: 0 for n in ids}
    for e, (conn, dofs, Bs, D, kind) in store.items():
        ue = u[dofs]
        s = np.mean([D @ (B @ ue) for B in Bs], axis=0)
        for n in conn:
            acc[n] += s
            cnt[n] += 1
    if os.environ.get("REF_CCX_MODE") == "skipdat":
        pass
    with open("job.frd", "w") as fo:
        fo.write("    1C\n")
        fo.write(" -4  DISP        4    1\n -5  D1          1    2    1    0\n -5  D2          1    2    2    0\n -5  D3          1    2    3    0\n -5  ALL         1    2    0    0    1ALL\n")
        for n in ids:
            i = idx[n]
            fo.write(" -1" + f"{n:10d}" + "".join(f"{v:12.5E}" for v in u[3 * i:3 * i + 3]) + "\n")
        fo.write(" -3\n")
        fo.write(" -4  STRESS      6    1\n -5  SXX         1    4    1    1\n -5  SYY         1    4    2    2\n -5  SZZ         1    4    3    3\n -5  SXY         1    4    1    2\n -5  SYZ         1    4    2    3\n -5  SZX         1    4    3    1\n")
        for n in ids:
            s = acc[n] / cnt[n]
            fo.write(" -1" + f"{n:10d}" + "".join(f"{v:12.5E}" for v in s) + "\n")
        fo.write(" -3\n")
    if mode != "skipdat":
        with open("job.dat", "w") as fd:
            fd.write("\n forces (fx,fy,fz) for set SUPPORT and time  0.1000000E+01\n\n")
            for n in sorted(sets["SUPPORT"]):
                i = idx[n]
                fd.write(f"{n:10d}" + "".join(f"{v:14.6E}" for v in rf_internal[3 * i:3 * i + 3] * 1.0) + "\n")
            fd.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
