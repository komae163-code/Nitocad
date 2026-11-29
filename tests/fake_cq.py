"""
A tiny stand-in for CadQuery that models solids as point-membership functions, so the enclosure template's
coordinates and boolean wiring can be checked without OpenCASCADE. It supports only what cad_templates/enclosure.py
calls. It is NOT a geometry kernel: fillets are ignored and nothing here says anything about validity of real solids.
"""
from __future__ import annotations

import math
import sys
import types


class Vector:
    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z


def _inside_polygon(x, y, pts):
    inside = False
    n = len(pts)
    for i in range(n):
        (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


class Solid:
    def __init__(self, f):
        self.f = f

    @staticmethod
    def makeCylinder(r, h, pnt, d):
        axis = (d.x, d.y, d.z)

        def f(x, y, z):
            rel = (x - pnt.x, y - pnt.y, z - pnt.z)
            t = sum(rel[i] * axis[i] for i in range(3))
            perp = math.sqrt(max(sum(c * c for c in rel) - t * t, 0.0))
            return 0 <= t <= h and perp <= r
        return Solid(f)


class Workplane:
    def __init__(self, plane="XY", f=None):
        self.f = f
        self._z = 0.0
        self._c = (0.0, 0.0)
        self._circles: list[float] = []
        self._poly = None

    # -- construction
    def box(self, l, w, h, centered=True):
        assert centered is False, "the template always uses centered=False"
        return Workplane(f=lambda x, y, z: 0 <= x <= l and 0 <= y <= w and 0 <= z <= h)

    def workplane(self, offset=0.0):
        self._z += offset
        return self

    def center(self, x, y):
        self._c = (x, y)
        return self

    def circle(self, r):
        self._circles.append(r)
        return self

    def polyline(self, pts):
        self._poly = list(pts)
        return self

    def close(self):
        return self

    def extrude(self, h):
        z0, (cx, cy) = self._z, self._c
        if self._poly is not None:
            pts = self._poly
            return Workplane(f=lambda x, y, z: z0 <= z <= z0 + h and _inside_polygon(x, y, pts))
        radii = list(self._circles)
        outer, inners = radii[0], radii[1:]

        def f(x, y, z):
            d = math.hypot(x - cx, y - cy)
            return z0 <= z <= z0 + h and d <= outer and not any(d < r for r in inners)
        return Workplane(f=f)

    def translate(self, v):
        dx, dy, dz = v
        g = self.f
        return Workplane(f=lambda x, y, z: g(x - dx, y - dy, z - dz))

    # -- booleans
    @staticmethod
    def _pred(o):
        return o.f

    def union(self, o):
        a, b = self.f, self._pred(o)
        return Workplane(f=lambda x, y, z: a(x, y, z) or b(x, y, z))

    def cut(self, o):
        a, b = self.f, self._pred(o)
        return Workplane(f=lambda x, y, z: a(x, y, z) and not b(x, y, z))

    def has(self, x, y, z):
        return bool(self.f(x, y, z))


def install():
    """Register fake `cadquery` and `cad_templates._safe_ops` modules; returns the fake cq module."""
    cq = types.ModuleType("cadquery")
    cq.Workplane, cq.Solid, cq.Vector = Workplane, Solid, Vector
    pkg = types.ModuleType("cad_templates")
    pkg.__path__ = []
    safe = types.ModuleType("cad_templates._safe_ops")
    safe.safe_fillet = lambda wp, radius, selector=None, **k: wp            # corners are not modelled
    sys.modules.update({"cadquery": cq, "cad_templates": pkg, "cad_templates._safe_ops": safe})
    return cq
