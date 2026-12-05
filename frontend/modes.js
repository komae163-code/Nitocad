/* NitoCAD Workspace: Guided and Professional modes.
   One project, two ways to look at it, switchable at any time:
     Guided       plain words, what each size means, what to do next, things worth asking.
     Professional exact values and units, revision history, geometry properties and export state.
   Both are built only from what a part really carries (its type, parameters, material, versions, files, facts). Nothing is guessed: a
   parameter the dictionary does not know is shown as it is, without an explanation. Pure functions, no DOM, tested with node. */

export const MODES = [
  { id: "guided", label: "Guided", hint: "Plain words and the next step" },
  { id: "professional", label: "Professional", hint: "Exact values, history and files" },
];
export const MODE_KEY = "nitocad_mode_v1";

/* People who said they are experienced start in Professional; everyone else in Guided. An explicit choice always wins. */
export const defaultModeFor = (level) => (level === "some" || level === "expert" ? "professional" : "guided");
export function readMode(storage, level) {
  try {
    const v = storage.getItem(MODE_KEY);
    if (MODES.some((m) => m.id === v)) return v;
  } catch (e) { /* blocked storage: fall back to the default */ }
  return defaultModeFor(level);
}
export function saveMode(storage, mode) {
  if (!MODES.some((m) => m.id === mode)) return false;
  try { storage.setItem(MODE_KEY, mode); return true; } catch (e) { return false; }
}

/* ---------------------------------------------------------------- parameters */

const UNITS = { mm: "mm", cm: "cm", m: "m", in: "in", deg: "°", kg: "kg", g: "g", n: "N", mpa: "MPa", pct: "%" };
const MEANING = {
  length: "How long it is.", width: "How wide it is.", height: "How tall it is.", depth: "How deep it is.",
  thickness: "How thick the material is.", wall: "How thick the walls are.", wall_thickness: "How thick the walls are.",
  diameter: "The distance straight across a circle.", radius: "Half the diameter: from the centre to the edge.",
  hole_diameter: "The size of each hole, straight across.", hole: "The size of the hole.", holes: "How many holes there are.", hole_count: "How many holes there are.",
  bore: "The hole through the middle, for a shaft.", bore_diameter: "The hole through the middle, for a shaft.",
  fillet: "How rounded the edges are.", fillet_radius: "How rounded the edges are. A bigger number is rounder.", chamfer: "The size of the angled cut on an edge.",
  teeth: "How many teeth a gear has.", num_teeth: "How many teeth a gear has.", module: "The size of a gear tooth. Gears that mesh need the same module.",
  pitch: "The distance from one repeat to the next.", clearance: "Extra room left so parts fit together.", offset: "How far something is moved from its normal place.",
  spacing: "The gap between repeated features.", slot_width: "How wide the slot is.", slot_length: "How long the slot is.", angle: "The angle it is set at.",
  count: "How many of them there are.", quantity: "How many of them there are.",
};

/* the app's esc() leaves quotes alone (fine in text), so anything placed inside an attribute also gets its quotes escaped */
const attr = (esc, v) => esc(v).replace(/"/g, "&quot;");
const titleCase = (s) => s.charAt(0).toUpperCase() + s.slice(1);
/* "wall_thickness_mm" -> {base: "wall_thickness", unit: "mm"} */
export function splitKey(key) {
  const parts = String(key).split("_"), last = parts[parts.length - 1].toLowerCase();
  if (parts.length > 1 && UNITS[last]) return { base: parts.slice(0, -1).join("_").toLowerCase(), unit: UNITS[last], raw: last };
  return { base: String(key).toLowerCase(), unit: "", raw: "" };
}

/* -> {key, label, value, unit, text, meaning|null}. `text` is the value with its unit; a non-number keeps its own text. */
export function describeParam(key, value) {
  const { base, unit } = splitKey(key);
  const isNum = typeof value === "number" && Number.isFinite(value);
  const shown = isNum ? String(+value.toFixed(4)) : String(value);
  return {
    key: String(key), label: titleCase(base.replace(/_/g, " ")), value: shown, unit,
    text: shown + (unit && isNum ? (unit === "°" || unit === "%" ? unit : " " + unit) : ""),
    meaning: MEANING[base] || null,
  };
}

const PART_NOUN = {
  l_bracket: "an L-bracket", bracket: "a bracket", mounting_plate: "a mounting plate", plate: "a flat plate", simple_box: "a box", box: "a box", enclosure: "an enclosure",
  gear: "a gear", spur_gear: "a gear", shaft: "a shaft", flange: "a flange", washer: "a washer", pcb_board: "a circuit board", shipping_crate: "a shipping crate",
  assembly: "an assembly of parts", building_part: "a building part", freeform: "a custom shape",
};
export function partNoun(partType) {
  const t = String(partType || "");
  if (PART_NOUN[t]) return PART_NOUN[t];
  const words = t.replace(/_/g, " ").trim();
  return words ? "a " + words : "a part";
}

/* Up to four things worth asking for, made from the sizes this part really has. */
export function suggestionsFor(part) {
  const out = [], seen = new Set();
  const push = (s) => { if (s && !seen.has(s) && out.length < 4) { seen.add(s); out.push(s); } };
  for (const [key, value] of Object.entries(part.params || {})) {
    const { base } = splitKey(key), n = typeof value === "number" && Number.isFinite(value) ? value : null;
    if (n === null) continue;
    if ((base === "thickness" || base === "wall" || base === "wall_thickness") && n > 0) push(`Make the ${base.replace(/_/g, " ")} ${+(n + 1).toFixed(2)} mm`);
    else if ((base === "hole_diameter" || base === "hole") && n > 0) push("Make the holes 1 mm bigger");
    else if (base === "length") push("Make it 10 mm longer");
    else if (base === "width") push("Make it 10 mm wider");
    else if (base === "height") push("Make it 10 mm taller");
    else if (base === "fillet" || base === "fillet_radius") push("Round the edges more");
  }
  push("Explain this design");
  push("What should I check before I manufacture it?");
  return out;
}

/* ---------------------------------------------------------------- the two views */


/* ---------------------------------------------------------------- what kind of part

   An ordinary part is built from named sizes. An assembly is made of other parts (its facts carry a parts list and checks). A
   code-generated part ("codegen") was written as code and is adjusted with sliders. Each kind has its own Guided and Professional
   view, and both views keep the controls the studio looks for (#cgSliders, data-bom-csv). Same test the studio uses for "codegen". */
export function partKind(part) {
  const p = part || {};
  if (p.partType === "codegen" && p.spec && p.spec.parameters && p.spec.parameters.codegen) return "codegen";
  if (p.partType === "assembly") return "assembly";
  return "part";
}

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const sizeText = (arr) => (Array.isArray(arr) && arr.length ? arr.map((n) => +Number(n).toFixed(2)).join(" x ") + " mm" : null);
const num1 = (v) => +(+v).toFixed(1);
const ASK_TWO = ["Explain this design", "What should I check before I manufacture it?"];

/* shared pieces of the views */
const chipsHtml = (list, esc) => list.map((s) => `<button type="button" class="chip" data-guided-say="${attr(esc, s)}">${esc(s)}</button>`).join("");
const notesHtml = (part, esc, cls, title) => (part.notes && part.notes.length ? `<section class="${cls}"><b>${title}</b><ul class="gd-list">${part.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></section>` : "");
function revisionsHtml(ctx) {
  const vers = ctx.versions || [], esc = ctx.esc;
  const history = vers.length ?
    vers.map((v, i) => `<button type="button" class="pro-rev${v.id === ctx.currentId ? " on" : ""}" data-pro-version="${attr(esc, v.id)}"${v.id === ctx.currentId ? ' aria-current="true"' : ""}><b>v${i + 1}</b><span>${esc(v.title || "")}</span>${v.id === ctx.currentId ? "<em>viewing</em>" : ""}</button>`).join("") :
    `<p class="gd-quiet">No earlier versions.</p>`;
  return `<section class="pro-sec"><b>Revision history</b><div class="pro-revs">${history}</div></section>`;
}
/* items: [name, available, description] */
const exportHtml = (items, esc, extra) => `<section class="pro-sec"><b>Export</b><div class="pro-export">${items.map(([n, open, d]) =>
  `<div><span>${esc(n)}</span><b class="${open ? "ok" : "locked"}">${open ? "Available" : "Locked"}</b><small>${esc(d)}</small></div>`).join("")}</div>${extra || `<button type="button" class="home-link" data-pro-tab="files">Open the Files tab</button>`}</section>`;
const propsHtml = (props, esc) => `<section class="pro-sec"><b>Properties</b><div class="est-rows">${props.map(([k, v]) => `<div><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("")}</div></section>`;
function paramsHtml(rows, esc) {
  const body = rows.map(([k, v, cell]) => {
    const p = describeParam(k, v);
    return `<tr><td>${esc(k)}</td><td class="pro-v"${cell ? ` data-cg-val="${attr(esc, k)}"` : ""}>${esc(p.value)}</td><td class="pro-u">${esc(k === "part_type" || k === "material" || k === "model" ? "" : p.unit)}</td></tr>`;
  }).join("");
  return `<section class="pro-sec"><b>Parameters</b><table class="pro-table"><thead><tr><th>Name</th><th>Value</th><th>Unit</th></tr></thead><tbody>${body}</tbody></table></section>`;
}
const nextStepsHtml = (steps, esc) => `<section class="gd-card"><b>What to do next</b><ol class="gd-steps">${steps.map((t) => `<li>${esc(t)}</li>`).join("")}</ol></section>`;
const REQ_STEP = (has) => (has ? "Check the requirements below. \u201cNot measured\u201d means it has not been checked yet." : "Add a requirement below, such as a size it must fit inside, so it can be checked.");
const FILES_STEP = (paid) => (paid ? "Your files are ready. Open the Files tab to download them." : "When it looks right, press Generate to unlock the STEP, DXF, PDF and other files.");

/* ---------------------------------------------------------------- ordinary parts */

/* part: {title, partType, params, material, paid, facts, notes}   ctx: {esc, versions:[{id,title}], currentId, hasRequirements} */
function guidedPartHtml(part, ctx) {
  const esc = ctx.esc, params = Object.entries(part.params || {}).map(([k, v]) => describeParam(k, v));
  const sizes = params.length ?
    `<ul class="gd-list">${params.map((p) => `<li><b>${esc(p.label)}</b> <span class="gd-val">${esc(p.text)}</span>${p.meaning ? `<small>${esc(p.meaning)}</small>` : ""}</li>`).join("")}</ul>` :
    `<p class="gd-quiet">This part has no sizes to show yet.</p>`;
  const steps = [
    "Look at it from every side in the viewer. Drag to turn it, and use the measure tool to check a size.",
    "Not right? Say what to change in the chat. Every change makes a new version, so you can always go back.",
    REQ_STEP(ctx.hasRequirements), FILES_STEP(part.paid),
  ];
  const material = part.material ? ` Made of ${esc(part.material)}.` : "";
  return `<div class="gd" data-mode-view="guided">` +
    `<section class="gd-card"><b>What you have</b><p><span class="gd-name">${esc(part.title || "Untitled part")}</span> is ${esc(partNoun(part.partType))}.${material}</p></section>` +
    `<section class="gd-card"><b>Its sizes</b>${sizes}</section>` + nextStepsHtml(steps, esc) +
    `<section class="gd-card"><b>Try asking</b><div class="gd-chips">${chipsHtml(suggestionsFor(part), esc)}</div></section>` + notesHtml(part, esc, "gd-card", "Notes on this part") + `</div>`;
}

function professionalPartHtml(part, ctx) {
  const esc = ctx.esc, f = part.facts || {};
  const rows = [["part_type", part.partType || ""], ...Object.entries(part.params || {})];
  if (part.material) rows.push(["material", part.material]);
  const props = [];
  props.push(["Size", sizeText(f.size_mm) || "Not computed for this part"]);
  props.push(["Mass", f.mass_g != null ? f.mass_g + " g" : f.mass_note ? String(f.mass_note) : "Not computed for this part"]);
  props.push(["Files", part.paid ? "Generated" : "Free preview (STL only)"]);
  return `<div class="pro" data-mode-view="professional">` + paramsHtml(rows, esc) + propsHtml(props, esc) + revisionsHtml(ctx) +
    exportHtml(FILE_FORMATS.map(([n, d]) => [n, part.paid || n === "STL", d]), esc) + notesHtml(part, esc, "pro-sec", "Notes") + `</div>`;
}

/* ---------------------------------------------------------------- assemblies
   Built only from what the build report carries (part.facts.assembly): parts list, overall size, mass, and the overlap and
   floating-part checks. A vehicle plan (when there is one) is drawn by the studio above these views. */
function asmFacts(part) {
  const a = (part.facts && part.facts.assembly) || {}, bom = a.bom || {}, mp = a.mass_properties || {};
  const whole = (v) => (Number.isFinite(+v) && +v > 0 ? Math.round(+v) : 0);   // counts are numbers: anything else becomes 0, never text
  return { a, bom, mp, count: whole(bom.part_count), lines: whole(bom.line_count),
    size: Array.isArray(a.overall_size_mm) && a.overall_size_mm.length ? a.overall_size_mm : null,
    cg: mp.complete && Array.isArray(mp.center_of_mass_mm) ? mp.center_of_mass_mm : null,
    inter: a.interferences || [], groups: a.disconnected_groups || [], skipped: a.unchecked_pairs || [], per: a.parts || [], rows: bom.rows || [] };
}
const isVehiclePart = (part) => !!(part.spec && part.spec.parameters && part.spec.parameters.vehicle);
const hasProblems = (f) => f.inter.length > 0 || f.groups.length > 0 || f.skipped.length > 0;

function asmFindingsHtml(f, esc, exact) {
  const li = [];
  f.inter.forEach((i) => { const major = i.severity === "major"; li.push(`<li class="${major ? "bad" : "warn"}"><b>${esc(i.a)}</b> and <b>${esc(i.b)}</b> overlap${exact ? ` by ${esc(i.volume_mm3)} mm\u00b3` : ""}${major ? " (serious)" : ""}</li>`); });
  f.groups.forEach((g) => li.push(`<li class="warn">Not touching the rest: ${[].concat(g).map(esc).join(", ")}</li>`));
  f.skipped.forEach((x) => li.push(`<li class="warn">Could not check <b>${esc(x.a)}</b> against <b>${esc(x.b)}</b>: ${esc(x.reason)}</li>`));
  return li.length ? `<ul class="asm-find">${li.join("")}</ul>` : `<p class="asm-ok">No overlaps or floating parts found.</p>`;
}
const bomButton = (f) => (f.a.bom_csv ? `<button type="button" class="btn btn-ghost btn-sm" data-bom-csv>Download parts list (CSV)</button>` : "");

function guidedAssemblyHtml(part, ctx) {
  const esc = ctx.esc, f = asmFacts(part), vehicle = isVehiclePart(part);
  const weight = !f.mp.parts_counted ? "The weight is not known yet." : f.mp.complete ? `Together they weigh about ${esc(f.mp.mass_g)} g.` :
    `The parts with a known weight add up to ${esc(f.mp.mass_g)} g. Some parts have none yet, so the real total is more.`;
  const size = f.size ? ` Overall it measures ${esc(sizeText(f.size))}.` : "";
  const what = f.count ? `an assembly of ${plural(f.count, "part", "parts")}` : "an assembly";
  const explain = f.inter.length ? `<p class="asm-fine">Overlap means two parts take up the same space. That is sometimes meant, such as a pin pushed into a hole, so check the serious ones first.</p>` : "";
  const items = f.rows.length ?
    f.rows.map((r) => `<li>${r.quantity != null ? `<b>${esc(r.quantity)} x</b> ` : ""}${esc((r.names || [])[0] || r.item || "Part")}<small>${esc([r.part_type, r.material].filter(Boolean).join(", "))}</small></li>`) :
    f.per.map((p) => `<li>${esc(p.label || p.name)}<small>${esc(p.part_type || "")}</small></li>`);
  const SHOW = 8, shown = items.slice(0, SHOW), rest = items.slice(SHOW);
  const list = !items.length ? `<p class="gd-quiet">There is no parts list yet.</p>` :
    `<ul class="gd-list">${shown.join("")}</ul>` + (rest.length ? `<details class="gd-more"><summary>Show ${rest.length} more</summary><ul class="gd-list">${rest.join("")}</ul></details>` : "");
  const steps = [
    "Look at it from every side in the viewer. Drag to turn it." + (vehicle ? " Open the Files tab for the exploded view, which pulls the parts apart." : ""),
    hasProblems(f) ? "Fix what is listed under \u201cDo the parts fit together?\u201d by saying in the chat which part to move. Every change makes a new version." :
      "Not right? Say what to change in the chat. Every change makes a new version, so you can always go back.",
    REQ_STEP(ctx.hasRequirements), FILES_STEP(part.paid),
  ];
  const ask = [];
  if (f.inter.length) ask.push("Fix the overlapping parts");
  if (f.groups.length) ask.push("Connect the parts that are not touching");
  const chips = ask.concat(["Explain this assembly", ASK_TWO[1]]).slice(0, 4);
  return `<div class="gd" data-mode-view="guided">` +
    `<section class="gd-card"><b>What you have</b><p><span class="gd-name">${esc(part.title || "Untitled assembly")}</span> is ${what}.${size} ${weight}</p></section>` +
    `<section class="gd-card"><b>Do the parts fit together?</b>${asmFindingsHtml(f, esc, false)}${explain}<p class="asm-fine">This only checks the shapes. It does not check clearances or tolerances.</p></section>` +
    `<section class="gd-card"><b>Its parts</b>${list}${bomButton(f)}</section>` + nextStepsHtml(steps, esc) +
    `<section class="gd-card"><b>Try asking</b><div class="gd-chips">${chipsHtml(chips, esc)}</div></section>` + notesHtml(part, esc, "gd-card", "Notes on this assembly") + `</div>`;
}

function professionalAssemblyHtml(part, ctx) {
  const esc = ctx.esc, f = asmFacts(part);
  const major = f.inter.filter((i) => i.severity === "major").length;
  const mass = !f.mp.parts_counted ? "unknown" : f.mp.mass_g + " g" + (f.mp.complete ? "" : " (partial)");
  const props = [["Parts", `${f.count} (${f.lines} on the list)`], ["Size", sizeText(f.size) || "Not computed"], ["Mass", mass],
    ["Centre of mass", f.cg ? f.cg.map(num1).join(", ") + " mm" : f.mp.parts_counted && !f.mp.complete ? "Needs the mass of every part" : "Not computed"],
    ["Files", part.paid ? "Generated" : "Free preview (STL only)"]];
  const summary = `${plural(f.inter.length, "overlap", "overlaps")} (${major} serious), ${plural(f.groups.length, "group", "groups")} not touching the rest, ${plural(f.skipped.length, "pair", "pairs")} not checked.`;
  const per = f.per.map((p) => `<tr><td title="${attr(esc, p.name)}">${esc(p.label || p.name)}<small>${esc(p.part_type || "")}</small></td><td>${esc((p.position_mm || []).map(num1).join(", "))}</td>` +
    `<td>${p.size_mm ? esc(p.size_mm.map(num1).join(" x ")) : ""}</td><td>${p.mass_g != null ? esc(p.mass_g) : "-"}</td></tr>`).join("");
  const bom = f.rows.map((r) => `<tr><td>${esc(r.item)}</td><td>${esc(r.quantity)}</td><td>${esc((r.names || []).length > 1 ? r.names[0] + " +" + (r.names.length - 1) : (r.names || [])[0] || "")}<small>${esc(r.part_type)}</small></td>` +
    `<td>${esc(r.material || "-")}</td><td>${r.total_mass_g == null ? "-" : esc(r.total_mass_g)}</td></tr>`).join("");
  const table = per ? `<div class="asm-scroll"><table class="asm-table"><thead><tr><th>Part</th><th>Position mm</th><th>Size mm</th><th>g</th></tr></thead><tbody>${per}</tbody></table></div>` :
    bom ? `<div class="asm-scroll"><table class="asm-table"><thead><tr><th>#</th><th>Qty</th><th>Part</th><th>Material</th><th>g</th></tr></thead><tbody>${bom}</tbody></table></div>` : `<p class="gd-quiet">There is no parts list yet.</p>`;
  const rows = [["part_type", part.partType || ""], ...Object.entries(part.params || {})];
  return `<div class="pro" data-mode-view="professional">` + paramsHtml(rows, esc) + propsHtml(props, esc) +
    `<section class="pro-sec"><b>Checks</b><p class="asm-fine" style="margin:0 0 8px">${esc(summary)}</p>${asmFindingsHtml(f, esc, true)}<p class="asm-fine">Geometric checks only. Not a fit, clearance or tolerance analysis.</p></section>` +
    `<section class="pro-sec"><b>Parts list</b>${table}${bomButton(f)}</section>` + revisionsHtml(ctx) +
    exportHtml(FILE_FORMATS.map(([n, d]) => [n, part.paid || n === "STL", d]), esc) + notesHtml(part, esc, "pro-sec", "Notes") + `</div>`;
}

/* ---------------------------------------------------------------- code-generated parts
   The shape is a program, so there are no named sizes to explain. What the part does carry: the model id, the values the sliders
   hold, its measured size and mass, and its files (already paid for when the code was written). The studio fills #cgSliders. */
function cgInfo(part) {
  const g = part.spec.parameters.codegen;
  return { id: g.id, values: Object.assign({}, g.values || {}, part.cgValues || {}) };
}
const CG_NOTE = "Moving a slider runs the saved code again. No AI is used and nothing is charged. These changes are not saved as a new version, so to keep one, ask for it in the chat.";
const CG_FILES = [["STEP", true, "3D solid for CAD and CAM"], ["STL", true, "Mesh for 3D printing"], ["ZIP", true, "STEP, STL, the code, and credits for any library parts"]];

function guidedCodegenHtml(part, ctx) {
  const esc = ctx.esc, f = part.facts || {}, size = sizeText(f.size_mm);
  const mass = f.mass_g != null ? ` It weighs about ${esc(f.mass_g)} g.` : f.mass_note ? ` ${esc(f.mass_note)}.` : "";
  const steps = [
    "Look at it from every side in the viewer. Drag to turn it, and use the measure tool to check a size.",
    "Move the sliders to change it. The shape updates as you move them.",
    "To keep a change as a new version, ask for it in the chat.",
    REQ_STEP(ctx.hasRequirements),
    "Your files are already included. Open the Files tab to download the STEP, the STL or a ZIP with the code.",
  ];
  return `<div class="gd" data-mode-view="guided">` +
    `<section class="gd-card"><b>What you have</b><p><span class="gd-name">${esc(part.title || "Untitled part")}</span> is a part that was written as code.${size ? ` It measures ${esc(size)}.` : ""}${mass}</p></section>` +
    `<section class="gd-card"><b>Adjust it for free</b><p>${esc(CG_NOTE)}</p><div id="cgSliders">Loading the sliders...</div></section>` + nextStepsHtml(steps, esc) +
    `<section class="gd-card"><b>Try asking</b><div class="gd-chips">${chipsHtml(ASK_TWO, esc)}</div></section>` + notesHtml(part, esc, "gd-card", "Notes on this part") + `</div>`;
}

function professionalCodegenHtml(part, ctx) {
  const esc = ctx.esc, f = part.facts || {}, g = cgInfo(part);
  const rows = [["part_type", part.partType || ""], ["model", g.id], ...Object.entries(g.values).map(([k, v]) => [k, v, true])];
  const props = [["Size", sizeText(f.size_mm) || "Not computed for this part"], ["Mass", f.mass_g != null ? f.mass_g + " g" : f.mass_note ? String(f.mass_note) : "Not computed for this part"],
    ["Files", "Included (STEP, STL, ZIP)"]];
  const extra = `<button type="button" class="home-link" data-pro-tab="files">Open the Files tab</button> <a class="home-link" href="codegen.html">Open the code page</a>`;
  return `<div class="pro" data-mode-view="professional">` + paramsHtml(rows, esc) + propsHtml(props, esc) +
    `<section class="pro-sec"><b>Sliders</b><p class="asm-fine" style="margin:0 0 8px">${esc(CG_NOTE)}</p><div id="cgSliders">Loading the sliders...</div></section>` +
    revisionsHtml(ctx) + exportHtml(CG_FILES, esc, extra) + notesHtml(part, esc, "pro-sec", "Notes") + `</div>`;
}

/* ---------------------------------------------------------------- the two views */

const FILE_FORMATS = [["STEP", "3D solid for CAD and CAM"], ["IGES", "3D solid, older systems"], ["DXF", "2D cut layers"], ["PDF", "1:1 drawing"], ["GLB", "3D model for the web"], ["3MF", "3D model for slicers"], ["STL", "Mesh for 3D printing"]];
const GUIDED = { part: guidedPartHtml, assembly: guidedAssemblyHtml, codegen: guidedCodegenHtml };
const PROFESSIONAL = { part: professionalPartHtml, assembly: professionalAssemblyHtml, codegen: professionalCodegenHtml };
export const guidedHtml = (part, ctx) => GUIDED[partKind(part)](part, ctx);
export const professionalHtml = (part, ctx) => PROFESSIONAL[partKind(part)](part, ctx);

export function modeSwitchHtml(mode, esc) {
  return MODES.map((m) => `<button type="button" role="radio" aria-checked="${m.id === mode}" class="${m.id === mode ? "on" : ""}" data-mode="${m.id}" title="${attr(esc, m.hint)}">${esc(m.label)}</button>`).join("");
}
