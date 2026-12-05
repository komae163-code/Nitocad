"""
Proposals for fixing failed requirements. Deterministic and bounded: no AI is involved, and nothing here changes anything.

The workflow declares *levers*: inputs a fix may change (a dotted path into the run's inputs), how far each may go, how big one
step is, and which requirement it helps and in which direction. When a requirement fails, the proposal moves the first lever that
helps it and still has room, by one step (or by the amount the measured margin calls for, if the lever declares a `gain`), and
never past its bounds. A requirement with no lever, a lever with no room, or two requirements pulling one lever in opposite
directions is reported as *unresolved*, for a person to decide. The result is a patch of run inputs: applying it is the ordinary
"next revision" re-run, so only what the change reaches runs again and approvals are asked for again.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from typing import Any

_MISSING = object()


def get_path(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return _MISSING
    return cur


def set_path(obj: Any, path: str, value: Any) -> Any:
    """A deep copy of obj with the value at path replaced. A missing last key in an existing object is created; a missing
    parent is an error (a lever must point at something that exists)."""
    out = copy.deepcopy(obj)
    parts = path.split(".")
    cur = out
    for part in parts[:-1]:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise KeyError(path)
    last = parts[-1]
    if isinstance(cur, dict):
        cur[last] = value
    elif isinstance(cur, list) and last.isdigit() and int(last) < len(cur):
        cur[int(last)] = value
    else:
        raise KeyError(path)
    return out


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def margin(detail: dict[str, Any]) -> float | None:
    """How far the measured value is from passing, in its own units (positive), or None if that is not a number."""
    op, want, got = detail.get("op"), detail.get("expected"), detail.get("measured")
    if not (_is_num(want) and _is_num(got)):
        return None
    if op in ("ge", "gt"):
        return max(0.0, want - got)
    if op in ("le", "lt"):
        return max(0.0, got - want)
    if op == "approx":
        return abs(got - want)
    return None


def _describe(op: Any, want: Any) -> str:
    return {"ge": "at least", "gt": "more than", "le": "at most", "lt": "less than", "approx": "about", "eq": "equal to", "ne": "not"}.get(op, str(op)) + f" {want}"


def next_revision(rev: str) -> str:
    m = re.match(r"^(.*?)(\d+)$", rev)
    out = f"{m.group(1)}{int(m.group(2)) + 1}" if m else f"{rev}-fix1"
    return out[:40]


def propose(inputs: dict[str, Any], levers: list[dict[str, Any]], requirements: list[dict[str, Any]],
            evidence: list[dict[str, Any]]) -> dict[str, Any]:
    """requirements: the validation rows (id, text, status). evidence: the run's evidence records, oldest first."""
    latest_fail: dict[str, dict[str, Any]] = {}
    for e in evidence:
        if e["status"] == "FAIL":
            latest_fail[e["requirement"]] = e
    wants: dict[str, dict[str, Any]] = {}          # lever id -> {direction, delta, requirements, reason}
    unresolved: list[dict[str, str]] = []
    for r in requirements:
        if r["status"] != "FAIL":
            continue
        rid = r["id"]
        helpers = [lv for lv in levers if rid in lv["improves"]]
        if not helpers:
            unresolved.append({"requirement": rid, "reason": "No lever is declared for this requirement, so there is nothing safe to change automatically."})
            continue
        det = (latest_fail.get(rid) or {}).get("detail") or {}
        m = margin(det)
        chosen = None
        why_not: list[str] = []
        for lv in helpers:
            cur = get_path(inputs, lv["path"])
            if cur is _MISSING:
                cur = lv.get("default")
            if not _is_num(cur):
                why_not.append(f"{lv['id']} has no current value (set a default or fix its path)")
                continue
            direction = 1 if lv["improves"][rid] == "+" else -1
            room = (lv["max"] - cur) if direction > 0 else (cur - lv["min"])
            if room <= 1e-9:
                why_not.append(f"{lv['id']} is already at its {'maximum' if direction > 0 else 'minimum'} ({cur})")
                continue
            delta = lv["step"]
            if lv.get("gain") and m:
                delta = max(lv["step"], math.ceil(m * 1.1 / lv["gain"] / lv["step"]) * lv["step"])
            chosen = (lv, cur, direction, min(delta, room))
            break
        if chosen is None:
            unresolved.append({"requirement": rid, "reason": "; ".join(why_not) or "No usable lever."})
            continue
        lv, cur, direction, delta = chosen
        w = wants.setdefault(lv["path"], {"lever": lv, "cur": cur, "direction": direction, "delta": delta, "requirements": [], "notes": []})
        if w["direction"] != direction:
            w["conflict"] = True
        w["delta"] = max(w["delta"], delta)
        w["requirements"].append(rid)
        if det.get("measured") is not None:
            w["notes"].append(f"{rid}: measured {det.get('measured')}, needs {_describe(det.get('op'), det.get('expected'))}")
    changes: list[dict[str, Any]] = []
    for w in wants.values():
        lv = w["lever"]
        if w.get("conflict"):
            for rid in w["requirements"]:
                unresolved.append({"requirement": rid, "reason": f"{lv['path']} would have to move both ways to satisfy {', '.join(w['requirements'])}; a person has to choose."})
            continue
        new = round(w["cur"] + w["direction"] * w["delta"], 6)
        changes.append({"lever": lv["id"], "path": lv["path"], "from": w["cur"], "to": new, "requirements": w["requirements"],
                        "reason": "; ".join(w["notes"]) or "requirement failed"})
    patch: dict[str, Any] = {}
    for ch in changes:
        top = ch["path"].split(".")[0]
        base = patch[top] if top in patch else inputs.get(top)
        rest = ch["path"].split(".", 1)[1] if "." in ch["path"] else None
        patch[top] = ch["to"] if rest is None else set_path(base, rest, ch["to"])
    if changes:
        rationale = " ".join(f"{c['reason']}. Move {c['lever']} from {c['from']} to {c['to']}." for c in changes)
    else:
        rationale = "No automatic fix is possible; see what is unresolved."
    pid = hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()[:12] if changes else None
    return {"id": pid, "changes": changes, "inputsPatch": patch, "unresolved": unresolved, "rationale": rationale, "source": "rule"}
