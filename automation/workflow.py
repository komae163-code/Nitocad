"""Workflow definitions: structured, versioned data (never just a chat transcript)."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .errors import DefinitionError
from .registry import Registry

ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,47}$")
MAX_TASKS = 100
MAX_REQUIREMENTS = 200
MAX_ATTEMPTS_CAP = 5
MAX_TIMEOUT_CAP = 3600
MAX_LEVERS = 20


@dataclass(frozen=True)
class TaskDef:
    id: str
    type: str
    depends_on: tuple[str, ...] = ()
    params: dict[str, Any] = field(default_factory=dict)
    max_attempts: int = 1
    timeout_seconds: int = 300
    title: str = ""


@dataclass(frozen=True)
class WorkflowDef:
    id: str
    version: int
    name: str
    tasks: tuple[TaskDef, ...]
    requirements: tuple[dict[str, str], ...] = ()
    levers: tuple[dict[str, Any], ...] = ()      # inputs a fix may change, with bounds and which requirement they help

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "version": self.version, "name": self.name,
                "requirements": [dict(r) for r in self.requirements], "levers": [dict(x) for x in self.levers],
                "tasks": [{"id": t.id, "type": t.type, "title": t.title, "depends_on": list(t.depends_on),
                           "params": t.params, "max_attempts": t.max_attempts, "timeout_seconds": t.timeout_seconds}
                          for t in self.tasks]}


def find_cycle(deps: dict[str, list[str]]) -> list[str] | None:
    """Return one cycle as a list of ids, or None. Iterative DFS, so a 100-task chain cannot blow the stack."""
    WHITE, GREY, BLACK = 0, 1, 2
    colour = {k: WHITE for k in deps}
    for root in deps:
        if colour[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        path = [root]
        colour[root] = GREY
        while stack:
            node, it = stack[-1]
            for nxt in it:
                if nxt not in colour:
                    continue
                if colour[nxt] == GREY:
                    return path[path.index(nxt):] + [nxt]
                if colour[nxt] == WHITE:
                    colour[nxt] = GREY
                    path.append(nxt)
                    stack.append((nxt, iter(deps[nxt])))
                    break
            else:
                colour[node] = BLACK
                path.pop()
                stack.pop()
    return None


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _parse_levers(raw: Any, declared: set[str], errs: list[str]) -> list[dict[str, Any]]:
    """A lever is an input a fix may change: where it is (a dotted path into the run's inputs), how far it may go (min, max),
    how big one step is, and which requirement it helps ("improves": {"R2": "-"} means lowering it helps R2). `gain` is optional:
    how much the measured value moves per unit of the lever, so a step can be sized from the margin."""
    out: list[dict[str, Any]] = []
    if raw in (None, []):
        return out
    if not isinstance(raw, list) or len(raw) > MAX_LEVERS:
        errs.append(f"levers: a list of at most {MAX_LEVERS}")
        return out
    seen: set[str] = set()
    for i, lv in enumerate(raw):
        w = f"levers[{i}]"
        if not isinstance(lv, dict) or not isinstance(lv.get("id"), str) or not ID_RE.match(lv["id"]):
            errs.append(f"{w}: needs an id (letters, digits, _ . -)")
            continue
        w = f"lever {lv['id']}"
        if lv["id"] in seen:
            errs.append(f"{w}: duplicate id")
        seen.add(lv["id"])
        path = lv.get("path")
        if not isinstance(path, str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_\-]*(\.[A-Za-z0-9_\-]+)*$", path) or len(path) > 200:
            errs.append(f"{w}.path: a dotted path into the inputs, like spec.parts.5.parameters.outer_diameter_mm")
            continue
        lo, hi, step = lv.get("min"), lv.get("max"), lv.get("step")
        if not (_num(lo) and _num(hi) and _num(step)) or not lo < hi or step <= 0 or step > (hi - lo):
            errs.append(f"{w}: needs numbers min < max and 0 < step <= max - min")
            continue
        dflt = lv.get("default")
        if dflt is not None and (not _num(dflt) or not lo <= dflt <= hi):
            errs.append(f"{w}.default: a number from min to max")
        gain = lv.get("gain")
        if gain is not None and (not _num(gain) or gain <= 0):
            errs.append(f"{w}.gain: a positive number (measured units per lever unit)")
        imp = lv.get("improves")
        if not isinstance(imp, dict) or not imp or any(d not in ("+", "-") for d in imp.values()):
            errs.append(f"{w}.improves: like {{\"R2\": \"-\"}}, '+' if raising the lever helps that requirement and '-' if lowering it helps")
            continue
        out.append({"id": lv["id"], "path": path, "min": lo, "max": hi, "step": step, "default": dflt, "gain": gain, "improves": dict(imp)})
    return out


def parse_definition(raw: Any, registry: Registry) -> WorkflowDef:
    """Validate a definition and return it, or raise DefinitionError listing every problem."""
    errs: list[str] = []
    if not isinstance(raw, dict):
        raise DefinitionError("The workflow must be a JSON object.")
    wid = raw.get("id")
    if not isinstance(wid, str) or not ID_RE.match(wid):
        errs.append("id: letters, digits, _ . - only, starting with a letter, up to 48 characters")
    version = raw.get("version", 1)
    if not isinstance(version, int) or isinstance(version, bool) or not 1 <= version <= 10_000:
        errs.append("version: a whole number from 1")
    name = raw.get("name") or wid or ""
    if not isinstance(name, str) or len(name) > 120:
        errs.append("name: text up to 120 characters")

    reqs: list[dict[str, str]] = []
    seen_r: set[str] = set()
    for i, r in enumerate(raw.get("requirements") or []):
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not ID_RE.match(r["id"]):
            errs.append(f"requirements[{i}]: needs an id (letters, digits, _ . -)")
            continue
        if r["id"] in seen_r:
            errs.append(f"requirements[{i}]: duplicate id {r['id']}")
        seen_r.add(r["id"])
        reqs.append({"id": r["id"], "text": str(r.get("text", ""))[:300]})
    if len(reqs) > MAX_REQUIREMENTS:
        errs.append(f"requirements: at most {MAX_REQUIREMENTS}")

    levers = _parse_levers(raw.get("levers"), seen_r, errs)

    raw_tasks = raw.get("tasks")
    tasks: list[TaskDef] = []
    if not isinstance(raw_tasks, list) or not raw_tasks:
        errs.append("tasks: give at least one task")
        raw_tasks = []
    if len(raw_tasks) > MAX_TASKS:
        errs.append(f"tasks: at most {MAX_TASKS}")
        raw_tasks = raw_tasks[:MAX_TASKS]
    ids: set[str] = set()
    for i, t in enumerate(raw_tasks):
        where = f"tasks[{i}]"
        if not isinstance(t, dict):
            errs.append(f"{where}: must be an object")
            continue
        tid, ttype = t.get("id"), t.get("type")
        if not isinstance(tid, str) or not ID_RE.match(tid):
            errs.append(f"{where}.id: letters, digits, _ . - only")
            continue
        where = f"task {tid}"
        if tid in ids:
            errs.append(f"{where}: duplicate id")
        ids.add(tid)
        if not isinstance(ttype, str) or not registry.knows(ttype):
            errs.append(f"{where}.type: {ttype!r} is not an available task type")
        deps = t.get("depends_on") or []
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            errs.append(f"{where}.depends_on: a list of task ids")
            deps = []
        if len(set(deps)) != len(deps):
            errs.append(f"{where}.depends_on: repeats a task")
        params = t.get("params") or {}
        if not isinstance(params, dict):
            errs.append(f"{where}.params: must be an object")
            params = {}
        attempts = t.get("max_attempts", 1)
        if not isinstance(attempts, int) or isinstance(attempts, bool) or not 1 <= attempts <= MAX_ATTEMPTS_CAP:
            errs.append(f"{where}.max_attempts: 1 to {MAX_ATTEMPTS_CAP}")
            attempts = 1
        timeout = t.get("timeout_seconds", 300)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= MAX_TIMEOUT_CAP:
            errs.append(f"{where}.timeout_seconds: 1 to {MAX_TIMEOUT_CAP}")
            timeout = 300
        tasks.append(TaskDef(id=tid, type=str(ttype), depends_on=tuple(deps), params=params, max_attempts=attempts,
                             timeout_seconds=timeout, title=str(t.get("title", ""))[:120]))
    for t in tasks:
        for d in t.depends_on:
            if d not in ids:
                errs.append(f"task {t.id}: depends on {d!r}, which is not in this workflow")
            if d == t.id:
                errs.append(f"task {t.id}: depends on itself")
    if not errs:
        cyc = find_cycle({t.id: list(t.depends_on) for t in tasks})
        if cyc:
            errs.append("dependency cycle: " + " -> ".join(cyc))
    if errs:
        raise DefinitionError(errs)
    return WorkflowDef(id=wid, version=version, name=name, tasks=tuple(tasks), requirements=tuple(reqs), levers=tuple(levers))
