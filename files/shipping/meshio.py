"""
Read the vertices of a mesh file for the footprint step. numpy only, bounded, nothing executed.

Formats: binary and ASCII STL, and OBJ (vertex lines). STEP, IGES and BREP go through NitoCAD's sandboxed converter first
(file_import.process_cad), which hands back an STL, so they end up here too. Units are not inferred here: the study resolves them.
"""
from __future__ import annotations

import re

import numpy as np

MAX_BYTES = 150 * 1024 * 1024
MAX_TRIANGLES = 2_500_000
MAX_VERTICES = 3_000_000

_STL_DTYPE = np.dtype([("normal", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])
_FLOAT = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_ASCII_VERTEX = re.compile(rb"vertex\s+(" + _FLOAT.encode() + rb")\s+(" + _FLOAT.encode() + rb")\s+(" + _FLOAT.encode() + rb")")


class MeshError(ValueError):
    """The file is not a readable mesh, or is outside the size bounds."""


def _finish(points: np.ndarray) -> np.ndarray:
    if points.size == 0:
        raise MeshError("The file contains no vertices.")
    if not np.all(np.isfinite(points)):
        raise MeshError("The file contains non-finite coordinates.")
    # a vertex is shared by about six triangles: dedupe in single precision (the file's own precision) to shorten the later hull work
    unique = np.unique(points.astype(np.float32), axis=0)
    return unique.astype(float)


def parse_stl(data: bytes) -> np.ndarray:
    if len(data) > MAX_BYTES:
        raise MeshError("The mesh file is too large.")
    if len(data) >= 84:
        n = int.from_bytes(data[80:84], "little")
        if len(data) == 84 + 50 * n:                                    # the exact size identifies binary STL (many writers start it with "solid")
            if n == 0:
                raise MeshError("The STL contains no triangles.")
            if n > MAX_TRIANGLES:
                raise MeshError(f"The STL has more than {MAX_TRIANGLES:,} triangles; simplify it first.")
            tri = np.frombuffer(data, dtype=_STL_DTYPE, count=n, offset=84)
            return _finish(tri["v"].reshape(-1, 3).astype(float))
    head = data[:512].lstrip().lower()
    if not head.startswith(b"solid") or b"facet" not in data[:4096].lower():
        raise MeshError("This does not look like an STL file (binary size mismatch, and no ASCII 'solid ... facet' header).")
    found = _ASCII_VERTEX.findall(data)
    if not found:
        raise MeshError("The ASCII STL contains no vertices.")
    if len(found) > 3 * MAX_TRIANGLES:
        raise MeshError(f"The STL has more than {MAX_TRIANGLES:,} triangles; simplify it first.")
    return _finish(np.array(found, dtype=float))


def parse_obj(data: bytes) -> np.ndarray:
    if len(data) > MAX_BYTES:
        raise MeshError("The mesh file is too large.")
    pts: list[tuple[float, float, float]] = []
    for line in data.decode("utf-8", "replace").splitlines():
        if line.startswith("v "):
            parts = line.split()
            if len(parts) < 4:
                raise MeshError("An OBJ vertex line has fewer than three coordinates.")
            try:
                pts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            except ValueError as error:
                raise MeshError("An OBJ vertex line has a coordinate that is not a number.") from error
            if len(pts) > MAX_VERTICES:
                raise MeshError(f"The OBJ has more than {MAX_VERTICES:,} vertices; simplify it first.")
    return _finish(np.array(pts, dtype=float))


def load_vertices(data: bytes, filename: str) -> np.ndarray:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext == "stl":
        return parse_stl(data)
    if ext == "obj":
        return parse_obj(data)
    raise MeshError("Mesh files must be .stl or .obj (STEP, IGES and BREP are converted first).")
