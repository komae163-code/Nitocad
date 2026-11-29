"""
Coupled assemblies: the AI says what sits on what, and code works out where every part goes.

An LLM is poor at coordinates, and a wrong one silently becomes a part floating in the air or sunk into its
neighbour. Here each part, except one base part, carries a "mate" that names another part it is placed against:

    {"name": "jar",  "part_type": "...", "parameters": {...}, "mate": {"type": "face", "to": "motor_base", "face": "+Z"}}
    {"name": "lid",  "part_type": "...", "parameters": {...}, "mate": {"type": "port", "to": "jar", "to_port": "top"}}
    {"name": "blade","part_type": "...", "parameters": {...}, "mate": {"type": "coaxial", "to": "jar", "axis": "Z", "along": "min", "offset": 10}}
    {"name": "hub",  "part_type": "wheel_hub", ..., "mate": {"type": "interface", "to": "knuckle", "this": "face", "other": "mount"}}

Four mate types, one pipeline:
  face, coaxial   mates.py, solved on exact bounding boxes
  port            plain words for the same thing (ports.py): top, bottom, front, back, left, right, axis. Works for
                  any part with no hand-written interfaces
  interface       the domain packs' real interfaces (bolt circles, bores), solved and rule-checked by mating.py,
                  the engine the older "mated" layout uses

Around that:
  * every part needs a unique name, and exactly one part (the base) has no mate
  * parts may be listed in any order, they are placed base first
  * a mate that points at a missing part, a cycle, or a second part with no mate is an error with a plain message,
    never a part left floating
  * the base sits centred on X and Y with its underside on z = 0, the same as the row layout
  * the mate each part was given is kept, so a later edit (a bigger jar) re-places everything that sits on it
  * "count" with "spacing" repeats one definition: copies named name_1..name_N, each with its own mate
  * "joint" (joints.py) says which parts move: revolute or slider, with a value, limits, an optional pivot
  * "subassembly" ("engine", "engine/pistons") groups parts so one group can be exploded on its own

Limit, on purpose: face and coaxial mates use bounding boxes, exact only for parts turned in multiples of 90 degrees.

Pure Python. No CAD kernel: the caller passes `bbox_of(part_type, parameters)` returning
(xmin, xmax, ymin, ymax, zmin, zmax) for the part built at the origin, and for interface mates
`interfaces_of(part_type, parameters)` returning {name: mating.Interface}.
"""
from __future__ import annotations

import copy
import math
import re
from typing import Any, Callable

import joints as J
import mates
import mating as M
import ports as P

_EXCLUDED_TYPES = ("", "assembly", "freeform", "unknown")
MAX_COPIES = 20_000   # not a design limit: stops a typo such as "1000000000 bolts" from hanging the server


def _snake(text: Any, limit: int = 40) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")[:limit]


def _path(text: Any) -> str:
    """A subassembly path: "Engine / Pistons" -> "engine/pistons"."""
    return "/".join(s for s in (_snake(seg) for seg in str(text).replace(".", "/").split("/")) if s)


def _vec3(value: Any, what: str, label: str) -> tuple[float, float, float]:
    try:
        nums = tuple(float(v) for v in value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} {what} must be three numbers") from None
    if len(nums) != 3 or not all(math.isfinite(v) for v in nums):
        raise ValueError(f"{label} {what} must be three numbers")
    return nums  # type: ignore[return-value]


def _instances(name: str, count: int, mate: dict[str, Any] | None, spacing: Any, label: str) -> list[tuple[str, dict[str, Any] | None]]:
    """[(name, mate)] for one part line. One copy keeps its name and mate. Several get name_1..name_N, with the
    mate's offset moved by `spacing` per copy: a number (mm along the axis) for a coaxial mate, [dx, dy, dz] for a face mate."""
    if count == 1:
        return [(name, mate)]
    if not mate:
        raise ValueError(f"{label} has a count of {count}, but the base part cannot be repeated. Give it a mate")
    if mate.get("type") == "interface":
        raise ValueError(f"{label}: an interface mate cannot be repeated with a count. List each copy with its own mate")
    if spacing is None:
        raise ValueError(f"{label} has a count of {count}, so it needs a spacing: how far apart the copies sit")
    out: list[tuple[str, dict[str, Any] | None]] = []
    if mate.get("type") == "coaxial":
        try:
            step = float(spacing)
            first = float(mate.get("offset", 0) or 0)
        except (TypeError, ValueError):
            raise ValueError(f"{label} spacing must be a number of mm for a coaxial mate") from None
        for k in range(count):
            m = copy.deepcopy(mate)
            m["offset"] = first + k * step
            out.append((f"{name}_{k + 1}", m))
        return out
    step3 = _vec3(spacing, "spacing", label)
    first3 = mate.get("offset", [0, 0, 0])
    if not (isinstance(first3, (list, tuple)) and len(first3) == 3):
        raise ValueError(f"{label} offset must be [dx, dy, dz] in mm")
    try:
        first3 = [float(v) for v in first3]
    except (TypeError, ValueError):
        raise ValueError(f"{label} offset must be [dx, dy, dz] in mm") from None
    for k in range(count):
        m = copy.deepcopy(mate)
        m["offset"] = [first3[j] + k * step3[j] for j in range(3)]
        out.append((f"{name}_{k + 1}", m))
    return out


def _ref(to: Any, names: list[str]) -> str:
    s = str(to or "")
    return s if s in names else _snake(s)


def _constrained_axes(nm: dict[str, Any]) -> set[int]:
    """Which of X, Y, Z (0, 1, 2) a normalized face or coaxial mate decides."""
    if nm["type"] == "coaxial":
        return {0, 1, 2}
    normal = {"X": 0, "Y": 1, "Z": 2}[nm["face"][1]]
    return {normal} | {k for k in range(3) if k != normal and nm["align"]["xyz"[k]] != "none"}


def _interface_pair(mate: dict[str, Any], parent: str, name: str, label: str, ifaces: Callable[[str], dict[str, Any]]):
    """(A, B, gap): the target's interface, this part's interface, and the gap the mate asks for."""
    this, other = mate.get("this"), mate.get("other")
    pif, cif = ifaces(parent), ifaces(name)
    if other not in pif:
        raise ValueError(f"{label}: '{parent}' has no interface '{other}' (it has: {', '.join(pif) or 'none'})")
    if this not in cif:
        raise ValueError(f"{label}: it has no interface '{this}' (it has: {', '.join(cif) or 'none'})")
    A, B = pif[other], cif[this]
    gap = mate.get("gap_mm")
    if gap is None:
        gap = max(float(A.data.get("standoff_mm", 0.0)), float(B.data.get("standoff_mm", 0.0)))
    return A, B, float(gap)


def _verify_interface(am: dict[str, Any], parent: str, name: str, what: str, ifaces: Callable[[str], dict[str, Any]],
                      state: dict[str, dict[str, Any]], *, T_child: M.Transform, notes: list[str],
                      primary_interface: bool = False) -> None:
    """An extra interface mate does not place anything: the part is already where its first mate put it. Check the two
    interfaces really meet there and that they are compatible, as the mated route does for a closing mate."""
    if am.get("type") != "interface":
        if primary_interface:
            raise ValueError(f"{what}: a part placed by an interface mate can only have interface mates as extras, "
                             f"not a {am.get('type')} mate")
        raise ValueError(f"{what}: unknown mate type '{am.get('type')}'")
    A, B, gap = _interface_pair(am, parent, name, what, ifaces)
    findings, _ = M.check_pair(A, B, f"{parent}.{am.get('other')}", f"{name}.{am.get('this')}")
    findings = list(findings) + M.verify_mate_world(
        A.frame.transformed(state[parent]["T"]), B.frame.transformed(T_child), gap, True,
        f"{parent}.{am.get('other')}", f"{name}.{am.get('this')}")
    bad = [f.message for f in findings if f.severity == "error"]
    if bad:
        raise ValueError(f"{what} does not hold: " + "; ".join(bad[:3]))
    notes.extend(f.message for f in findings if f.severity == "warning")


def couple_parts(
    raw_parts: Any,
    *,
    bbox_of: Callable[[str, dict[str, Any]], tuple[float, float, float, float, float, float]],
    known_types: Any,
    check_params: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    interfaces_of: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    aabb_of: Callable[[str, dict[str, Any], tuple[float, float, float]], tuple[float, float, float, float, float, float]] | None = None,
    notes: list[str] | None = None,
) -> list[dict[str, Any]]:
    """A parts list with a position for every part, from the mates the parts carry.

    Returns [{"name", "part_type", "parameters", "position", "rotation", "mate"?, "also"?, "joint"?, "subassembly"?, "pull"?}]
    with the base part first and the rest in the order they were placed. `notes` collects warnings.
    `aabb_of(part_type, parameters, rotation)` -> (xmin, ymin, zmin, xmax, ymax, zmax) of the real part turned by
    `rotation` (degrees, Rx @ Ry @ Rz) at the origin. With it, mates are exact for any rotation, not just quarter turns.
    Raises ValueError with a plain message."""
    if not isinstance(raw_parts, list) or not raw_parts:
        raise ValueError("the assembly has no parts")
    if len(raw_parts) < 2:
        raise ValueError("a coupled assembly needs at least two parts")
    notes = notes if notes is not None else []

    # ---- read every part
    explicit: set[str] = set()
    for part in raw_parts:
        if isinstance(part, dict) and part.get("name"):
            n = _snake(part["name"])
            if n in explicit:
                raise ValueError(f"two parts are both called '{n}'. Give each part its own name")
            explicit.add(n)
    taken = set(explicit)
    used_names: set[str] = set()
    entries: list[dict[str, Any]] = []
    for i, part in enumerate(raw_parts, start=1):
        if not isinstance(part, dict):
            raise ValueError(f"part {i} is not a part description")
        ptype = str(part.get("part_type") or "").strip().lower()
        if ptype in _EXCLUDED_TYPES:
            raise ValueError(f"part {i} has type '{ptype or 'none'}', which cannot be used in an assembly")
        if ptype not in known_types:
            raise ValueError(f"part {i} has an unknown type '{ptype}'")
        params = part.get("parameters", {})
        if not isinstance(params, dict):
            raise ValueError(f"part {i} parameters must be a dictionary")
        try:
            count = int(part.get("count", 1))
        except (TypeError, ValueError):
            raise ValueError(f"part {i} count must be a whole number") from None
        if not 1 <= count <= MAX_COPIES:
            raise ValueError(f"part {i} count must be from 1 to {MAX_COPIES}")
        name = _snake(part["name"]) if part.get("name") else ""
        if not name:
            base, k = _snake(ptype) or "part", 1
            name = base
            while name in taken:
                k += 1
                name = f"{base}_{k}"
            taken.add(name)
        label = f"part '{name}'"
        mate = part.get("mate")
        if mate is not None and not isinstance(mate, dict):
            raise ValueError(f"{label}: mate must be an object")
        if mate:
            mate = copy.deepcopy(mate)
            mate["to"] = _snake(mate.get("to") or "") if mate.get("type") != "interface" else str(mate.get("to") or "")
            if mate.get("type") == "port":
                mate = P.port_to_mate(mate, label)
                mate["to"] = _snake(mate.get("to") or "")
        also_raw = part.get("also")
        also: list[dict[str, Any]] = []
        if also_raw not in (None, [], ()):
            if not isinstance(also_raw, (list, tuple)):
                raise ValueError(f"{label}: also must be a list of mates")
            if not mate:
                raise ValueError(f"{label}: the base part has no mate, so it cannot have extra mates")
            if count != 1:
                raise ValueError(f"{label}: a repeated part cannot have extra mates. List each copy with its own mates")
            for k, am in enumerate(also_raw, start=1):
                if not isinstance(am, dict):
                    raise ValueError(f"{label}: extra mate {k} must be an object")
                am = copy.deepcopy(am)
                am["to"] = _snake(am.get("to") or "") if am.get("type") != "interface" else str(am.get("to") or "")
                if am.get("type") == "port":
                    am = P.port_to_mate(am, label)
                    am["to"] = _snake(am.get("to") or "")
                also.append(am)
        fixed_params = check_params(ptype, dict(params)) if check_params else dict(params)
        rot_in = part.get("base_rotation") if part.get("base_rotation") is not None else part.get("rotation", (0, 0, 0))
        rotation = _vec3(rot_in, "rotation", label)
        sub = _path(part["subassembly"]) if part.get("subassembly") else ""
        joint_raw = part.get("joint")
        for copy_name, copy_mate in _instances(name, count, mate or None, part.get("spacing"), label):
            if copy_name in used_names:
                raise ValueError(f"two parts are both called '{copy_name}'. Give each part its own name")
            used_names.add(copy_name)
            entries.append({
                "name": copy_name, "part_type": ptype, "parameters": dict(fixed_params), "rotation": rotation,
                "mate": copy_mate or None, "also": also, "joint": joint_raw, "subassembly": sub,
            })

    # ---- who is the base, who sits on whom
    names = [e["name"] for e in entries]
    for e in entries:
        if e["mate"]:
            e["mate"]["to"] = _ref(e["mate"].get("to"), names)
        for am in e["also"]:
            am["to"] = _ref(am.get("to"), names)
    roots = [e for e in entries if e["mate"] is None]
    if not roots:
        raise ValueError("every part has a mate, so nothing anchors the assembly. Leave the mate off the base part")
    if len(roots) > 1:
        listed = ", ".join(e["name"] for e in roots)
        raise ValueError(f"these parts have no mate, so nothing places them: {listed}. "
                         "Give each a mate to the part it sits on or fits into. Only the base part has none")
    for e in entries:
        if e["mate"] and e["mate"]["to"] not in names:
            raise ValueError(f"part '{e['name']}' is mated to '{e['mate']['to']}', which is not in the assembly "
                             f"(parts: {', '.join(names)})")
        if e["mate"] and e["mate"]["to"] == e["name"]:
            raise ValueError(f"part '{e['name']}' is mated to itself")
        for am in e["also"]:
            if am["to"] not in names:
                raise ValueError(f"part '{e['name']}' has an extra mate to '{am['to']}', which is not in the assembly "
                                 f"(parts: {', '.join(names)})")
            if am["to"] == e["name"]:
                raise ValueError(f"part '{e['name']}' is mated to itself")

    # ---- place base first, then anything whose target is already placed
    ordered: list[dict[str, Any]] = [roots[0]]
    placed = {roots[0]["name"]}
    pending = [e for e in entries if e is not roots[0]]
    while pending:
        nxt = [e for e in pending if e["mate"]["to"] in placed and all(am["to"] in placed for am in e["also"])]
        if not nxt:
            raise ValueError("these parts are mated only to each other, not to the base: "
                             + ", ".join(e["name"] for e in pending))
        for e in nxt:
            ordered.append(e)
            placed.add(e["name"])
        pending = [e for e in pending if e["name"] not in placed]
    by_name = {e["name"]: e for e in ordered}
    if ordered[0]["joint"] not in (None, {}):
        raise ValueError(f"part '{ordered[0]['name']}' is the base, so it cannot have a joint")

    # ---- measure
    boxes: dict[str, mates.AABB] = {}
    for e in ordered:
        try:
            xmin, xmax, ymin, ymax, zmin, zmax = bbox_of(e["part_type"], e["parameters"])
        except Exception as exc:  # noqa: BLE001 - any kernel error
            raise ValueError(f"could not build '{e['name']}': {exc}") from exc
        boxes[e["name"]] = (xmin, ymin, zmin, xmax, ymax, zmax)

    # ---- solve, one part at a time, base first
    iface_cache: dict[str, dict[str, Any]] = {}

    def ifaces(n: str) -> dict[str, Any]:
        if n not in iface_cache:
            if interfaces_of is None:
                raise ValueError(f"part '{n}': interface mates need the domain packs, which are not available here")
            try:
                iface_cache[n] = dict(interfaces_of(by_name[n]["part_type"], by_name[n]["parameters"]))
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"could not read the interfaces of '{n}': {exc}") from exc
        return iface_cache[n]

    exact = aabb_of is not None

    def rotated_box(e: dict[str, Any], rot: tuple[float, float, float]) -> mates.AABB:
        """The part's box after `rotation`, at the origin: measured on the real shape when the caller can, else
        from the corners of its local box (exact only for quarter turns)."""
        if aabb_of is None or mates.is_quarter_turn(rot):
            return mates.world_aabb(boxes[e["name"]], rot)
        try:
            return tuple(aabb_of(e["part_type"], e["parameters"], rot))  # type: ignore[return-value]
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"could not measure '{e['name']}' turned by {list(rot)}: {exc}") from exc

    def shifted(b: mates.AABB, pos: tuple[float, float, float]) -> mates.AABB:
        return (b[0] + pos[0], b[1] + pos[1], b[2] + pos[2], b[3] + pos[0], b[4] + pos[1], b[5] + pos[2])

    state: dict[str, dict[str, Any]] = {}
    earlier: dict[str, dict[str, Any]] = {}
    joints_in: dict[str, dict[str, Any]] = {}
    pulls: dict[str, tuple[float, float, float]] = {}
    for idx, e in enumerate(ordered):
        name, mate, label = e["name"], e["mate"], f"part '{e['name']}'"
        local = boxes[name]
        if idx == 0:
            rot = e["rotation"]
            rb = rotated_box(e, rot)
            pos = (-(rb[0] + rb[3]) / 2.0, -(rb[1] + rb[4]) / 2.0, -rb[2])
            T = M.transform_from_pose(pos, rot)
            held = {0, 1, 2}
        elif mate["type"] == "interface":
            parent = mate["to"]
            A, B, gap = _interface_pair(mate, parent, name, label, ifaces)
            a_world = A.frame.transformed(state[parent]["T"])
            T = M.solve_mate(a_world, B.frame, gap)
            findings, _ = M.check_pair(A, B, f"{parent}.{mate['other']}", f"{name}.{mate['this']}")
            bad = [f.message for f in findings if f.severity == "error"]
            if bad:
                raise ValueError(f"{label} does not fit {parent}: " + "; ".join(bad[:3]))
            notes.extend(f.message for f in findings if f.severity == "warning")
            pos, rot = T.t, J.euler_from_matrix(T.R)
            pulls[name] = a_world.axis
            rb = rotated_box(e, rot)
            held = {0, 1, 2}
        else:
            errors: list[str] = []
            nm = mates.validate_mate(mate, label, errors, earlier, e["rotation"], exact=exact)
            if errors:
                raise ValueError("; ".join(errors[:3]))
            rot = e["rotation"]
            rb = rotated_box(e, rot)
            try:
                pos = mates.solve_mate(nm, local, rot, state[mate["to"]]["aabb"], rotated_box=rb)
            except mates.MateError as exc:
                raise ValueError(str(exc)) from exc
            held = _constrained_axes(nm)
            # extra mates: they fill the directions the first mate leaves free, and must agree where both decide
            pos_l = list(pos)
            for k, am in enumerate(e["also"], start=1):
                what = f"{label}, extra mate {k} (to '{am['to']}')"
                if am.get("type") == "interface":
                    _verify_interface(am, am["to"], name, what, ifaces, state, T_child=M.transform_from_pose(tuple(pos_l), rot), notes=notes)
                    continue
                errs: list[str] = []
                an = mates.validate_mate(am, what, errs, earlier, rot, exact=exact)
                if errs:
                    raise ValueError("; ".join(errs[:3]))
                try:
                    pj = mates.solve_mate(an, local, rot, state[am["to"]]["aabb"], rotated_box=rb)
                except mates.MateError as exc:
                    raise ValueError(str(exc)) from exc
                for ax in _constrained_axes(an):
                    if ax in held:
                        if abs(pj[ax] - pos_l[ax]) > 0.05:
                            raise ValueError(
                                f"{what} puts it {pj[ax]:.3f} mm along {'XYZ'[ax]}, but its other mates put it at {pos_l[ax]:.3f}. "
                                f"If this mate should decide {'XYZ'[ax].lower()}, set \"align\": {{\"{'XYZ'[ax].lower()}\": \"none\"}} on the first mate")
                    else:
                        pos_l[ax] = pj[ax]
                        held = held | {ax}
            pos = (pos_l[0], pos_l[1], pos_l[2])
            T = M.transform_from_pose(pos, rot)
        if idx and mate["type"] == "interface":
            for k, am in enumerate(e["also"], start=1):
                _verify_interface(am, am["to"], name, f"{label}, extra mate {k} (to '{am['to']}')", ifaces, state, T_child=T, notes=notes,
                                  primary_interface=True)
        state[name] = {"T": T, "aabb": shifted(rb, tuple(pos)), "rot": rot, "rb": rb}
        earlier[name] = {"rotation": rot}
        if idx and e["joint"] not in (None, {}):
            jn = J.validate_joint(e["joint"], label, mate)
            if jn:
                joints_in[name] = jn

    # ---- move what has a joint, and what is mated onto it, to the joint's value
    tree = {e["name"]: e["mate"]["to"] for e in ordered if e["mate"]}
    base_T = {n: s["T"] for n, s in state.items()}
    try:
        def world_box(n: str, T: M.Transform) -> mates.AABB | None:
            if aabb_of is None:
                return None
            return shifted(rotated_box(by_name[n], J.euler_from_matrix(T.R)), T.t)

        posed, joints_out = J.pose([e["name"] for e in ordered], tree, joints_in, base_T, boxes, pulls, world_box)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc

    out: list[dict[str, Any]] = []
    for e in ordered:
        n = e["name"]
        T = posed[n]
        item: dict[str, Any] = {"name": n, "part_type": e["part_type"], "parameters": dict(e["parameters"])}
        if T is base_T[n]:
            rot_out = state[n]["rot"]
        else:
            rot_out = J.euler_from_matrix(T.R)
            if any(abs(a - b) > 1e-6 for a, b in zip(rot_out, state[n]["rot"])):
                item["base_rotation"] = state[n]["rot"]
            else:
                rot_out = state[n]["rot"]
        item["position"] = tuple(round(float(v), 3) for v in T.t)
        item["rotation"] = tuple(round(float(v), 4) + 0.0 for v in rot_out)
        if e["mate"]:
            item["mate"] = e["mate"]
        if e["also"]:
            item["also"] = e["also"]
        if n in joints_out:
            item["joint"] = joints_out[n]
        elif n in joints_in:
            item["joint"] = joints_in[n]
        if e["subassembly"]:
            item["subassembly"] = e["subassembly"]
        if n in pulls:
            item["pull"] = tuple(round(float(v), 6) + 0.0 for v in pulls[n])
        out.append(item)
    return out


# ----------------------------------------------------------------------------- a resolved interface assembly
def placed_parts_from_resolved(resolved: Any) -> list[dict[str, Any]]:
    """The interface route's result as a coupled parts list: every part with its position, rotation and the
    interface mate that placed it, plus `pull`, the way it comes off. This is what lets an assembly built by the
    mated route explode, take joints and subassemblies the same way a coupled one does.
    `resolved` is an assembly_spec.ResolvedAssembly."""
    def split(ref: str) -> tuple[str, str]:
        p, _, i = str(ref).partition(".")
        return p, i

    by_mate: dict[str, tuple[str, str, str, str, dict[str, Any]]] = {}
    for idx, m in enumerate(resolved.mates):
        a, b = split(m["a"]), split(m["b"])
        for child, c_if, parent, p_if in ((a[0], a[1], b[0], b[1]), (b[0], b[1], a[0], a[1])):
            part = resolved.parts.get(child)
            if part is not None and part.placed_by == f"mate:{idx}":
                by_mate[child] = (parent, p_if, child, c_if, m)
    used = {int(p.placed_by.split(":")[1]) for p in resolved.parts.values() if str(p.placed_by).startswith("mate:")}
    rank = {pid: i for i, pid in enumerate(resolved.order)}
    closing: dict[str, list[dict[str, Any]]] = {}
    for idx, m in enumerate(resolved.mates):
        if idx in used:
            continue
        a, b = split(m["a"]), split(m["b"])
        if a[0] not in rank or b[0] not in rank or a[0] == b[0]:
            continue
        child, c_if, parent, p_if = (a[0], a[1], b[0], b[1]) if rank[a[0]] > rank[b[0]] else (b[0], b[1], a[0], a[1])
        extra: dict[str, Any] = {"type": "interface", "to": parent, "this": c_if, "other": p_if}
        if m.get("gap_mm") is not None:
            extra["gap_mm"] = m["gap_mm"]
        closing.setdefault(child, []).append(extra)
    out: list[dict[str, Any]] = []
    for pid in resolved.order:
        rp = resolved.parts[pid]
        if rp.placement is None:
            continue
        item: dict[str, Any] = {
            "name": pid, "part_type": rp.part_type, "parameters": dict(rp.parameters),
            "position": tuple(round(float(v), 3) for v in rp.placement.t),
            "rotation": tuple(round(float(v), 4) + 0.0 for v in J.euler_from_matrix(rp.placement.R)),
        }
        if closing.get(pid):
            item["also"] = closing[pid]       # mates that tie the part in a second place: checked, they place nothing
        link = by_mate.get(pid)
        if link:
            parent, p_if, _child, c_if, m = link
            mate: dict[str, Any] = {"type": "interface", "to": parent, "this": c_if, "other": p_if}
            if m.get("gap_mm") is not None:
                mate["gap_mm"] = m["gap_mm"]
            item["mate"] = mate
            pr = resolved.parts[parent]
            itf = pr.interfaces.get(p_if)
            if itf is not None and pr.placement is not None:
                item["pull"] = tuple(round(float(v), 6) + 0.0 for v in itf.frame.transformed(pr.placement).axis)
        out.append(item)
    return out


# ---------------------------------------------------------------------------------------------- exploding
_FACE_DIR = {"+X": (1.0, 0.0, 0.0), "-X": (-1.0, 0.0, 0.0), "+Y": (0.0, 1.0, 0.0),
             "-Y": (0.0, -1.0, 0.0), "+Z": (0.0, 0.0, 1.0), "-Z": (0.0, 0.0, -1.0)}
_AXIS_DIR = {"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}


def _own_direction(part: dict[str, Any]) -> tuple[float, float, float] | None:
    """The way a part comes off the part it is mated to: along its slide if it is a slider, out along the face it
    rests on, along the shared axis, or out of the interface it is bolted to."""
    mate = part.get("mate")
    if not mate:
        return None
    joint = part.get("joint") or {}
    if joint.get("type") == "slider" and joint.get("axis_vector"):
        return tuple(float(v) for v in joint["axis_vector"])  # type: ignore[return-value]
    kind = mate.get("type")
    if kind == "face":
        return _FACE_DIR.get(str(mate.get("face")).upper())
    if kind == "coaxial":
        return _AXIS_DIR.get(str(mate.get("axis")).upper())
    if kind == "interface" and part.get("pull"):
        return tuple(float(v) for v in part["pull"])
    return None


def mate_tree(parts: list[dict[str, Any]]) -> tuple[str | None, dict[str, str]]:
    """(base, {part: the part it is mated to}) for a coupled parts list. (None, {}) when no part carries a mate."""
    names = [str(p.get("name")) for p in parts if isinstance(p, dict)]
    parent = {str(p["name"]): _ref(p["mate"].get("to"), names) for p in parts
              if isinstance(p, dict) and isinstance(p.get("mate"), dict) and p["mate"]}
    if not parent:
        return None, {}
    base = next((n for n in names if n not in parent), None)
    return base, {c: t for c, t in parent.items() if t in names}


def subassembly_tree(parts: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """{"engine": {"parts": [every part under it], "parent": None, "children": ["engine/pistons"]}, ...}.
    A part says where it belongs with "subassembly": "engine" or "engine/pistons"."""
    out: dict[str, dict[str, Any]] = {}
    for p in parts:
        path = _path(p.get("subassembly") or "")
        if not path:
            continue
        segs = path.split("/")
        for k in range(1, len(segs) + 1):
            key = "/".join(segs[:k])
            node = out.setdefault(key, {"parts": [], "parent": "/".join(segs[:k - 1]) or None, "children": []})
            node["parts"].append(str(p["name"]))
    for key, node in out.items():
        if node["parent"] and key not in out[node["parent"]]["children"]:
            out[node["parent"]]["children"].append(key)
    return out


def explode_plan(parts: list[dict[str, Any]], *, group: str | None = None, by: str | None = None) -> dict[str, Any] | None:
    """How a coupled assembly comes apart, from its mates. None when the parts carry no mates (use the radial default).

    Every part comes off along the face, axis, slide or interface it was mated on, and it also follows the part it sits
    on, so a lid rides up with the jar and then lifts clear of it. The result is for assembly_exploded.explode:
      directions  {part: unit vector}      scales {part: share of the full pull, 0 to 1}
      fixed       the base part            sequence  base first, then in the order to assemble
      tree        {part: part it is mated to}   subassemblies  {path: {parts, parent, children}}
      joints      {part: joint} for the parts meant to move
    `group` names a part (it and everything that sits on it come apart) or a subassembly such as "engine" (only its
    parts come apart, the rest stays put). `by="subassembly"` pulls each subassembly away as one block instead of
    taking it apart; with a `group` that is a subassembly, its child subassemblies become the blocks."""
    base, tree = mate_tree(parts)
    if base is None:
        return None
    by_name = {str(p["name"]): p for p in parts}
    order = [str(p["name"]) for p in parts]
    subs = subassembly_tree(parts)
    moving = set(by_name) - {base}
    scope: str | None = None
    if group is not None and group != "":
        g_part, g_path = _snake(group), _path(group)
        if g_part in by_name:
            if g_part != base:
                moving = {n for n in by_name if n != base and _under(n, g_part, tree)}
        elif g_path in subs:
            scope = g_path
            moving = {n for n in subs[g_path]["parts"] if n != base}
        else:
            raise ValueError(f"there is no part or subassembly called '{group}'")
    if by not in (None, "", "subassembly"):
        raise ValueError("by must be 'subassembly' or left out")
    zero = (0.0, 0.0, 0.0)

    def compute(override: dict[str, tuple[float, float, float]]) -> dict[str, tuple[float, float, float]]:
        total: dict[str, tuple[float, float, float]] = {}

        def vec(n: str, seen: tuple[str, ...] = ()) -> tuple[float, float, float]:
            if n in total:
                return total[n]
            if n == base or n not in moving or n in seen:
                return zero
            if n in override:
                total[n] = override[n]
                return total[n]
            own = _own_direction(by_name[n]) or zero
            up = vec(tree[n], seen + (n,)) if n in tree else zero       # a held parent adds nothing
            v = tuple(up[i] + own[i] for i in range(3))
            if math.sqrt(sum(x * x for x in v)) < 1e-9:      # a part that points back the way its parent went still moves
                v = own
            total[n] = v  # type: ignore[assignment]
            return total[n]

        for n in order:
            vec(n)
        return total

    total = compute({})
    if by == "subassembly":
        def block_key(n: str) -> str | None:
            path = _path(by_name[n].get("subassembly") or "")
            if scope:
                if not (path == scope or path.startswith(scope + "/")):
                    return None
                rest = path[len(scope):].lstrip("/")
                return f"{scope}/{rest.split('/')[0]}" if rest else None
            return path.split("/")[0] if path else None

        blocks: dict[str, list[str]] = {}
        for n in order:
            if n in moving and block_key(n):
                blocks.setdefault(block_key(n), []).append(n)  # type: ignore[arg-type]
        override: dict[str, tuple[float, float, float]] = {}
        for members in blocks.values():
            inside = set(members)
            root = next((n for n in members if tree.get(n) not in inside), members[0])
            for n in members:
                override[n] = total.get(root, zero)
        total = compute(override)

    longest = max((math.sqrt(sum(x * x for x in v)) for v in total.values()), default=0.0)
    directions: dict[str, tuple[float, float, float]] = {}
    scales: dict[str, float] = {}
    for n in order:
        if n == base:
            continue
        v = total.get(n)
        length = math.sqrt(sum(x * x for x in v)) if v else 0.0
        if n in moving and length > 1e-9 and longest > 1e-9:
            directions[n] = tuple(round(x / length, 6) for x in v)
            scales[n] = round(length / longest, 6)
        elif n not in moving:
            directions[n] = (0.0, 0.0, 1.0)              # held: an explicit direction with no pull
            scales[n] = 0.0
        # a moving part with no direction of its own is left out, so the radial default pulls it
    joints = {n: dict(p["joint"]) for n, p in by_name.items() if isinstance(p.get("joint"), dict) and p["joint"].get("type") not in (None, "fixed")}
    return {"fixed": base, "directions": directions, "scales": scales, "sequence": _assembly_order(base, tree, order),
            "tree": tree, "subassemblies": subs, "joints": joints, "scope": scope, "by": by or None}


def _under(name: str, group: str, tree: dict[str, str]) -> bool:
    seen: set[str] = set()
    while name and name not in seen:
        if name == group:
            return True
        seen.add(name)
        name = tree.get(name, "")
    return False


def _assembly_order(base: str, tree: dict[str, str], listed: list[str]) -> list[str]:
    """Base first, then each part after the part it sits on."""
    out, done = [base], {base}
    pending = [n for n in listed if n != base]
    while pending:
        ready = [n for n in pending if tree.get(n) in done]
        if not ready:
            out.extend(pending)
            break
        out.extend(ready)
        done.update(ready)
        pending = [n for n in pending if n not in done]
    return out
