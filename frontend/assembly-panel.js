/* NitoCAD Workspace: the assembly panel. A parts tree with show and hide per part, isolate, ghost mode and click to select.
   Pure functions, no DOM and no three.js, tested with node (tests/assembly-panel.test.mjs). studio.js owns the viewer: it
   feeds this module the part names and the tree, asks `partStates` what each part should look like, and applies that.

   state: { hidden: Set<name>, selected: name | null, ghost: boolean }
   Ghost: while a part is selected, every other visible part is drawn see-through so the selected one can be seen inside. */

export const GHOST_OPACITY = 0.18;

export const initialState = () => ({ hidden: new Set(), selected: null, ghost: true });

/* parts: [{name, label}], tree: {part: the part it is mated to} (or null). Returns rows in tree order:
   [{name, label, depth, children: [name]}]. A name in `tree` that is not a part, or a loop, makes that part a root,
   so a bad tree can only flatten the list, never lose a part or hang. */
export function buildTree(parts, tree) {
  const list = Array.isArray(parts) ? parts.filter((p) => p && typeof p.name === "string") : [];
  const names = new Set(list.map((p) => p.name));
  const parentOf = (n) => {
    const p = tree && typeof tree === "object" ? tree[n] : null;
    return typeof p === "string" && p !== n && names.has(p) ? p : null;
  };
  const kids = new Map(list.map((p) => [p.name, []]));
  const roots = [];
  for (const p of list) {
    // a part whose chain of parents comes back to itself is a root
    let cur = parentOf(p.name), steps = 0, loop = false;
    while (cur !== null && steps++ <= list.length) { if (cur === p.name) { loop = true; break; } cur = parentOf(cur); }
    const par = loop || steps > list.length ? null : parentOf(p.name);
    if (par === null) roots.push(p); else kids.get(par).push(p);
  }
  const byName = new Map(list.map((p) => [p.name, p]));
  const out = [], seen = new Set();
  const walk = (p, depth) => {
    if (seen.has(p.name)) return;
    seen.add(p.name);
    out.push({ name: p.name, label: p.label || p.name, depth, children: kids.get(p.name).map((k) => k.name) });
    kids.get(p.name).forEach((k) => walk(k, depth + 1));
  };
  roots.forEach((r) => walk(r, 0));
  // anything left over (only possible inside a loop) is listed at the top level
  list.forEach((p) => walk(byName.get(p.name), 0));
  return out;
}

/* names a branch covers: the part and everything under it */
export function branchOf(rows, name) {
  const by = new Map(rows.map((r) => [r.name, r]));
  const out = [], stack = [name], seen = new Set();
  while (stack.length) {
    const n = stack.pop();
    if (seen.has(n) || !by.has(n)) continue;
    seen.add(n); out.push(n);
    by.get(n).children.forEach((c) => stack.push(c));
  }
  return out;
}

/* Pure reducer. Returns a new state and never changes the old one.
   actions: toggle {name} | select {name|null} | isolate {name, names} | showAll | hideAll {names}
            | branch {names} | ghost {on} */
export function reduce(state, action) {
  const hidden = new Set(state.hidden);
  switch (action.type) {
    case "toggle":
      if (hidden.has(action.name)) hidden.delete(action.name); else hidden.add(action.name);
      return { ...state, hidden };
    case "select": {
      const sel = action.name === state.selected ? null : (action.name ?? null);   // picking the same part again lets go of it
      if (sel) hidden.delete(sel);                                                   // you cannot select what you cannot see
      return { ...state, hidden, selected: sel };
    }
    case "isolate": {
      const others = (action.names || []).filter((n) => n !== action.name);
      const alreadyAlone = others.length > 0 && others.every((n) => hidden.has(n)) && !hidden.has(action.name);
      if (alreadyAlone) return { ...state, hidden: new Set() };                      // isolating again brings everything back
      others.forEach((n) => hidden.add(n)); hidden.delete(action.name);
      return { ...state, hidden, selected: action.name };
    }
    case "showAll":
      return { ...state, hidden: new Set() };
    case "hideAll":
      (action.names || []).forEach((n) => hidden.add(n));
      return { ...state, hidden };
    case "branch": {
      const names = action.names || [];
      const allHidden = names.length > 0 && names.every((n) => hidden.has(n));
      names.forEach((n) => (allHidden ? hidden.delete(n) : hidden.add(n)));
      return { ...state, hidden };
    }
    case "ghost":
      return { ...state, ghost: !!action.on };
    default:
      return state;
  }
}

/* What each part should look like: Map name -> {visible, opacity, selected}. */
export function partStates(names, state) {
  const out = new Map();
  const sel = state.selected && names.includes(state.selected) && !state.hidden.has(state.selected) ? state.selected : null;
  for (const n of names) {
    const visible = !state.hidden.has(n);
    const selected = n === sel;
    out.set(n, { visible, selected, opacity: visible && sel && state.ghost && !selected ? GHOST_OPACITY : 1 });
  }
  return out;
}

export function counts(names, state) {
  const hidden = names.filter((n) => state.hidden.has(n)).length;
  return { total: names.length, shown: names.length - hidden, hidden };
}

/* A hit from a ray is a mesh somewhere inside a part's group. lookup: Map(object -> part name) of those groups. */
export function nameFromObject(obj, lookup) {
  for (let o = obj, guard = 0; o && guard < 64; o = o.parent, guard++) if (lookup.has(o)) return lookup.get(o);
  return null;
}

/* ---- markup. Every value that came from a model or a file is escaped by `esc`. ---- */

export function rowsHtml(rows, state, esc, swatchOf) {
  return rows.map((r) => {
    const hidden = state.hidden.has(r.name), sel = state.selected === r.name;
    const eye = `<button type="button" class="ap-eye" data-ap="eye" aria-pressed="${hidden ? "false" : "true"}" aria-label="${hidden ? "Show" : "Hide"} ${esc(r.label)}">` +
      `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${hidden ? '<path d="M3 3l18 18M10.6 6.2A9.7 9.7 0 0 1 12 6c5 0 8.5 4.2 9.5 6-0.4 0.8-1.3 2-2.6 3.1M6.2 7.4C4.3 8.7 3.1 10.5 2.5 12c1 1.8 4.5 6 9.5 6 1.4 0 2.7-0.3 3.8-0.8"/>' : '<path d="M2.5 12C3.5 10.2 7 6 12 6s8.5 4.2 9.5 6c-1 1.8-4.5 6-9.5 6s-8.5-4.2-9.5-6z"/><circle cx="12" cy="12" r="2.6"/>'}</svg></button>`;
    const branch = r.children.length ? `<button type="button" class="ap-branch" data-ap="branch" aria-label="Show or hide ${esc(r.label)} and what sits on it" title="This part and what sits on it">${r.children.length}</button>` : "";
    const sw = swatchOf ? `<i class="ap-sw" style="background:${esc(swatchOf(r.name))}"></i>` : "";
    return `<div class="ap-row" role="listitem" data-name="${esc(r.name)}" data-hidden="${hidden}" data-selected="${sel}" style="--d:${Math.min(r.depth, 6)}">` +
      `${eye}${sw}<button type="button" class="ap-pick" data-ap="pick" aria-pressed="${sel}">${esc(r.label)}</button>${branch}</div>`;
  }).join("");
}

/* part: {name, label, material, tris} */
export function detailHtml(part, esc) {
  if (!part) return "";
  const rows = [["Part", part.label || part.name], ["Material", part.material || "Not set"]];
  if (part.name && part.label && part.name !== part.label) rows.push(["Name in the plan", part.name]);
  return `<div class="ap-detail">${rows.map(([k, v]) => `<div><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("")}` +
    `<div class="ap-actions"><button type="button" data-ap="isolate">Isolate</button><button type="button" data-ap="clear">Clear</button></div></div>`;
}
