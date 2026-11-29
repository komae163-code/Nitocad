"""
Connection points for any part, with no hand-written interfaces.

Every part, whatever its shape, has these ports, read from its real bounding box:

    top  bottom  front  back  left  right     the six faces (top +Z, front -Y, right +X)
    axis                                      the vertical centre line (Z), for anything round or centred

A mate can name them in plain words instead of axes:

    {"type": "port", "to": "jar", "to_port": "top", "port": "bottom"}      this part's bottom meets the jar's top
    {"type": "port", "to": "jar", "to_port": "axis", "port": "axis", "along": "min", "offset": 10}   shares its centre line

"port" is optional: the opposite of to_port is assumed (something rests on a top, hangs from a bottom). Both
forms are turned into the face and coaxial mates mates.py already solves, so there is one solver.

Parts from a domain pack (the automotive wheel hub, rotor, knuckle...) also have hand-written interfaces with real
bolt circles and bores. Those are used with {"type": "interface", ...}. Ports are the fallback that works for
everything else: a TV panel, a pump housing, a farm gate, an enclosure.

Not here: ports on individual holes and pins, which need the CAD kernel. Pure Python.
"""
from __future__ import annotations

import copy
from typing import Any

PORT_FACE = {"top": "+Z", "bottom": "-Z", "front": "-Y", "back": "+Y", "left": "-X", "right": "+X"}
PORT_OPPOSITE = {"top": "bottom", "bottom": "top", "front": "back", "back": "front", "left": "right", "right": "left"}
PORT_NAMES = tuple(PORT_FACE) + ("axis",)
_NORMAL = {"top": (0.0, 0.0, 1.0), "bottom": (0.0, 0.0, -1.0), "front": (0.0, -1.0, 0.0),
           "back": (0.0, 1.0, 0.0), "left": (-1.0, 0.0, 0.0), "right": (1.0, 0.0, 0.0)}


def port_to_mate(mate: dict[str, Any], label: str) -> dict[str, Any]:
    """The face or coaxial mate a port mate stands for. Raises ValueError with a plain message."""
    to_port = str(mate.get("to_port", "")).lower()
    port = mate.get("port")
    port = None if port is None else str(port).lower()
    if to_port not in PORT_NAMES:
        raise ValueError(f"{label}: to_port must be one of {', '.join(PORT_NAMES)}")
    if to_port == "axis":
        if port not in (None, "axis"):
            raise ValueError(f"{label}: the axis port meets an axis port")
        return {"type": "coaxial", "to": mate.get("to"), "axis": str(mate.get("axis", "Z")).upper(),
                "along": mate.get("along", "min"), "offset": mate.get("offset", 0)}
    if port is None:
        port = PORT_OPPOSITE[to_port]
    if port not in PORT_FACE:
        raise ValueError(f"{label}: port must be one of {', '.join(PORT_NAMES)}")
    if port != PORT_OPPOSITE[to_port]:
        raise ValueError(f"{label}: its {port} port cannot meet the target's {to_port} port. "
                         f"A {to_port} port meets a {PORT_OPPOSITE[to_port]} port")
    out: dict[str, Any] = {"type": "face", "to": mate.get("to"), "face": PORT_FACE[to_port]}
    for key in ("gap", "align", "offset"):
        if key in mate:
            out[key] = copy.deepcopy(mate[key])
    return out


def bbox_ports(box: tuple[float, float, float, float, float, float]) -> dict[str, dict[str, Any]]:
    """Ports of a part from its box (xmin, xmax, ymin, ymax, zmin, zmax), in the same frame as the box."""
    x0, x1, y0, y1, z0, z1 = box
    cx, cy, cz = (x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2
    at = {"top": (cx, cy, z1), "bottom": (cx, cy, z0), "front": (cx, y0, cz), "back": (cx, y1, cz),
          "left": (x0, cy, cz), "right": (x1, cy, cz)}
    out: dict[str, dict[str, Any]] = {n: {"kind": "face", "origin": at[n], "normal": _NORMAL[n]} for n in PORT_FACE}
    out["axis"] = {"kind": "axis", "origin": (cx, cy, cz), "axis": (0.0, 0.0, 1.0)}
    return out


def world_ports(parts: list[dict[str, Any]], bbox_of: Any) -> dict[str, dict[str, dict[str, Any]]]:
    """{part name: ports} in assembly coordinates for a placed parts list.
    bbox_of(part_type, parameters) -> (xmin, xmax, ymin, ymax, zmin, zmax). Quarter-turn rotations only."""
    import mates
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for p in parts:
        x0, x1, y0, y1, z0, z1 = bbox_of(p["part_type"], p.get("parameters") or {})
        rot = tuple(float(v) for v in p.get("rotation", (0, 0, 0)))
        pos = tuple(float(v) for v in p.get("position", (0, 0, 0)))
        wb = mates.world_aabb((x0, y0, z0, x1, y1, z1), rot, pos)
        out[str(p["name"])] = bbox_ports((wb[0], wb[3], wb[1], wb[4], wb[2], wb[5]))
    return out
