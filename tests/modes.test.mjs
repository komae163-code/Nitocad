// node --test tests/modes.test.mjs   Pure tests for the Guided and Professional views (modes.js).
import test from "node:test";
import assert from "node:assert/strict";
import * as M from "../frontend/modes.js";

// the app's real esc(): escapes & < > but NOT quotes, so the modules must protect attributes themselves
const esc = (v) => String(v ?? "").replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
const mem = () => { const m = new Map(); return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), raw: m }; };
const BRACKET = { title: "50 mm Stepper Motor Mount", partType: "l_bracket", material: "Aluminium 6061", paid: false, notes: [], facts: {},
  params: { thickness_mm: 3, hole_diameter_mm: 5.5, width_mm: 60, fillet_radius_mm: 5, mystery_value: 7 } };
const ctx = (over) => ({ esc, versions: [{ id: "p1", title: "Motor mount" }, { id: "p2", title: "Thicker plate" }], currentId: "p2", hasRequirements: false, ...over });

// every attribute name used anywhere in the markup (values are skipped, so text that merely contains "onmouseover=" is fine)
const attrNames = (html) => [...html.matchAll(/<[a-z][^>]*>/gi)].flatMap((tag) => [...tag[0].matchAll(/\s([a-z_:][-\w:.]*)(?:="[^"]*")?/gi)].map((m) => m[1].toLowerCase()));

test("a mode is remembered, otherwise it follows how experienced the person said they are", () => {
  const st = mem();
  assert.equal(M.readMode(st, null), "guided"); assert.equal(M.readMode(st, "new"), "guided");
  assert.equal(M.readMode(st, "some"), "professional"); assert.equal(M.readMode(st, "expert"), "professional");
  assert.equal(M.saveMode(st, "professional"), true);
  assert.equal(M.readMode(st, "new"), "professional", "an explicit choice beats the experience default");
  assert.equal(M.saveMode(st, "guided"), true); assert.equal(M.readMode(st, "expert"), "guided");
});

test("bad stored values and blocked storage fall back safely, and bad modes are never saved", () => {
  const st = mem(); st.raw.set(M.MODE_KEY, "<script>");
  assert.equal(M.readMode(st, "expert"), "professional");
  assert.equal(M.readMode({ getItem() { throw new Error("blocked"); } }, "new"), "guided");
  assert.equal(M.saveMode(st, "wizard"), false); assert.equal(st.raw.get(M.MODE_KEY), "<script>");
  assert.equal(M.saveMode({ setItem() { throw new Error("private mode"); } }, "guided"), false);
});

test("keys split into a plain name and a unit", () => {
  assert.deepEqual(M.splitKey("wall_thickness_mm"), { base: "wall_thickness", unit: "mm", raw: "mm" });
  assert.deepEqual(M.splitKey("rotation_deg"), { base: "rotation", unit: "°", raw: "deg" });
  assert.deepEqual(M.splitKey("teeth"), { base: "teeth", unit: "", raw: "" });
  assert.deepEqual(M.splitKey("mm"), { base: "mm", unit: "", raw: "" });       // a bare unit word is a name, not a suffix
});

test("describeParam gives a label, the value with its unit, and a meaning only when the dictionary knows it", () => {
  const w = M.describeParam("wall_thickness_mm", 3);
  assert.deepEqual([w.label, w.text, w.meaning], ["Wall thickness", "3 mm", "How thick the walls are."]);
  assert.equal(M.describeParam("rotation_deg", 45).text, "45°");
  assert.equal(M.describeParam("fill_pct", 20).text, "20%");
  assert.equal(M.describeParam("teeth", 24).meaning, "How many teeth a gear has."); assert.equal(M.describeParam("teeth", 24).text, "24");
  assert.equal(M.describeParam("mystery_value", 7).meaning, null, "unknown parameters are shown as they are, never explained by guesswork");
  assert.equal(M.describeParam("finish", "anodised").text, "anodised");
  assert.equal(M.describeParam("hole_diameter_mm", 5.123456789).value, "5.1235");
  assert.equal(M.describeParam("width_mm", NaN).text, "NaN", "a non-finite number is not given a unit");
});

test("part types read as plain nouns, with a safe fallback", () => {
  assert.equal(M.partNoun("l_bracket"), "an L-bracket"); assert.equal(M.partNoun("gear"), "a gear"); assert.equal(M.partNoun("pcb_board"), "a circuit board");
  assert.equal(M.partNoun("steel_hanger"), "a steel hanger"); assert.equal(M.partNoun(""), "a part"); assert.equal(M.partNoun(undefined), "a part");
});

test("suggestions come from the sizes the part really has, stay within four, and always end with the helpful two", () => {
  const s = M.suggestionsFor(BRACKET);
  assert.ok(s.length <= 4); assert.deepEqual(s.slice(0, 4), ["Make the thickness 4 mm", "Make the holes 1 mm bigger", "Make it 10 mm wider", "Round the edges more"]);
  const bare = M.suggestionsFor({ params: {} });
  assert.deepEqual(bare, ["Explain this design", "What should I check before I manufacture it?"]);
  assert.deepEqual(M.suggestionsFor({ params: { wall_thickness_mm: 2.5, length_mm: 80, finish: "matt", height_mm: "tall" } }),
    ["Make the wall thickness 3.5 mm", "Make it 10 mm longer", "Explain this design", "What should I check before I manufacture it?"]);
  assert.equal(new Set(s).size, s.length, "no duplicates"); assert.deepEqual(M.suggestionsFor({}), bare);
});

test("Guided explains in plain words, and its next steps follow the real state of the part", () => {
  const free = M.guidedHtml(BRACKET, ctx());
  assert.match(free, /data-mode-view="guided"/); assert.match(free, /50 mm Stepper Motor Mount<\/span> is an L-bracket\. Made of Aluminium 6061\./);
  assert.match(free, /<b>Thickness<\/b> <span class="gd-val">3 mm<\/span><small>How thick the material is\.<\/small>/);
  assert.match(free, /<b>Mystery value<\/b> <span class="gd-val">7<\/span><\/li>/, "an unknown parameter has no explanation line");
  assert.match(free, /press Generate to unlock the STEP, DXF, PDF/); assert.match(free, /Add a requirement below/);
  assert.equal((free.match(/data-guided-say="/g) || []).length, 4);
  const paid = M.guidedHtml({ ...BRACKET, paid: true }, ctx({ hasRequirements: true }));
  assert.match(paid, /Your files are ready\. Open the Files tab/); assert.match(paid, /Check the requirements below/); assert.ok(!/press Generate/.test(paid));
});

test("Guided copes with a part with no sizes, no material and no title", () => {
  const html = M.guidedHtml({ partType: "gear", params: {}, paid: false }, ctx());
  assert.match(html, /Untitled part<\/span> is a gear\./); assert.match(html, /no sizes to show yet/); assert.ok(!/Made of/.test(html));
  assert.doesNotThrow(() => M.guidedHtml({}, ctx())); assert.doesNotThrow(() => M.professionalHtml({}, ctx({ versions: undefined })));
});

test("Professional shows exact values with units, the history, the properties and the export state", () => {
  const html = M.professionalHtml({ ...BRACKET, facts: { size_mm: [60.004, 40, 3], mass_g: 12.5 } }, ctx());
  assert.match(html, /data-mode-view="professional"/); assert.match(html, /<td>thickness_mm<\/td><td class="pro-v">3<\/td><td class="pro-u">mm<\/td>/);
  assert.match(html, /<td>hole_diameter_mm<\/td><td class="pro-v">5\.5<\/td>/); assert.match(html, /<td>part_type<\/td><td class="pro-v">l_bracket<\/td><td class="pro-u"><\/td>/);
  assert.match(html, /<td>material<\/td><td class="pro-v">Aluminium 6061<\/td><td class="pro-u"><\/td>/);
  assert.match(html, /<span>Size<\/span><b>60 x 40 x 3 mm<\/b>/); assert.match(html, /<span>Mass<\/span><b>12\.5 g<\/b>/); assert.match(html, /Free preview \(STL only\)/);
  assert.match(html, /data-pro-version="p1"><b>v1<\/b><span>Motor mount<\/span><\/button>/); assert.match(html, /class="pro-rev on" data-pro-version="p2" aria-current="true"><b>v2<\/b><span>Thicker plate<\/span><em>viewing<\/em>/);
  assert.match(html, /<span>STL<\/span><b class="ok">Available<\/b>/); assert.match(html, /<span>STEP<\/span><b class="locked">Locked<\/b>/); assert.match(html, /data-pro-tab="files"/);
  assert.match(M.professionalHtml({ ...BRACKET, paid: true }, ctx()), /<span>STEP<\/span><b class="ok">Available<\/b>/);
  assert.match(M.professionalHtml(BRACKET, ctx()), /<span>Size<\/span><b>Not computed for this part<\/b>/);
  assert.match(M.professionalHtml({ ...BRACKET, facts: { mass_note: "mass needs a material" } }, ctx()), /mass needs a material/);
});

test("everything from outside is escaped in both views", () => {
  const evil = '<img src=x onerror=alert(1)>"';
  const part = { title: evil, partType: evil, material: evil, paid: true, notes: [evil], facts: { mass_note: evil }, params: { [evil]: evil } };
  for (const html of [M.guidedHtml(part, ctx({ versions: [{ id: evil, title: evil }], currentId: evil })), M.professionalHtml(part, ctx({ versions: [{ id: evil, title: evil }], currentId: evil }))]) {
    assert.ok(!html.includes("<img src=x"), "no raw markup"); assert.ok(!/data-[a-z-]+="[^"]*onerror=alert\(1\)>"/.test(html), "no attribute breakout");
  }
});

test("the mode switch marks the current mode for assistive tech and carries the data the handler reads", () => {
  const html = M.modeSwitchHtml("professional", esc);
  assert.match(html, /role="radio" aria-checked="false" class="" data-mode="guided"[^>]*>Guided/);
  assert.match(html, /role="radio" aria-checked="true" class="on" data-mode="professional"[^>]*>Professional/);
  assert.deepEqual(M.MODES.map((m) => m.id), ["guided", "professional"]);
});

test("a quote in outside data cannot break out of an attribute (the app's esc does not escape quotes)", () => {
  const evil = 'x" onmouseover="alert(1)';
  const part = { title: "t", partType: "gear", paid: false, params: { [evil]: 5, thickness_mm: 3 } };
  const html = M.guidedHtml(part, ctx({ versions: [{ id: evil, title: "t" }], currentId: "other" })) + M.professionalHtml(part, ctx({ versions: [{ id: evil, title: "t" }], currentId: "other" }));
  assert.ok(!attrNames(html).some((n) => n.startsWith("on")), "no tag gained an event attribute");
  assert.match(html, /data-pro-version="x&quot; onmouseover=&quot;alert\(1\)"/);
});

/* ================================================================ assemblies and code-generated parts */

const ASM = { title: "Pump housing", partType: "assembly", params: {}, paid: false, notes: [], spec: { parameters: {} }, facts: { assembly: {
  overall_size_mm: [120.04, 80, 45.5], bom: { part_count: 12, line_count: 3, rows: [
    { item: 1, quantity: 1, names: ["body"], part_type: "box", material: "Aluminium 6061", total_mass_g: 200 },
    { item: 2, quantity: 4, names: ["screw_1", "screw_2", "screw_3", "screw_4"], part_type: "screw", material: null, total_mass_g: 8 },
    { item: 3, quantity: 7, names: ["washer_1"], part_type: "washer", material: "Steel", total_mass_g: null }] },
  mass_properties: { parts_counted: 12, mass_g: 345.6, complete: true, center_of_mass_mm: [60.04, 40, 22.25] },
  interferences: [], disconnected_groups: [], unchecked_pairs: [],
  parts: [{ name: "body", label: "Body", part_type: "box", position_mm: [0, 0, 0], size_mm: [120, 80, 45.5], mass_g: 200 }, { name: "lid", label: "Lid", part_type: "plate", position_mm: [0, 0, 45.5], size_mm: [120, 80, 3], mass_g: null }],
  bom_csv: "item,qty\n1,1\n" } } };
const withAsm = (over) => ({ ...ASM, facts: { assembly: { ...ASM.facts.assembly, ...over } } });
const CODE = { title: "Bracket v3", partType: "codegen", params: {}, paid: false, notes: [], facts: { size_mm: [50.123, 30, 12], mass_g: 41.2 },
  cgValues: { width: 33 }, spec: { parameters: { codegen: { id: "cg_ab12", values: { width: 30, hole_diameter_mm: 5.5, holes: 4 } } } } };

test("the kind of part is told apart the same way the studio does", () => {
  assert.equal(M.partKind(CODE), "codegen"); assert.equal(M.partKind(ASM), "assembly"); assert.equal(M.partKind(BRACKET), "part");
  assert.equal(M.partKind({ partType: "codegen" }), "part", "a codegen part with no saved code reference is shown as an ordinary part");
  assert.equal(M.partKind(null), "part"); assert.equal(M.partKind({}), "part");
});

test("Guided assembly says what it is, how big and how heavy, in plain words", () => {
  const html = M.guidedHtml(ASM, ctx());
  assert.match(html, /data-mode-view="guided"/); assert.match(html, /Pump housing<\/span> is an assembly of 12 parts\./);
  assert.match(html, /Overall it measures 120\.04 x 80 x 45\.5 mm\./); assert.match(html, /Together they weigh about 345\.6 g\./);
  assert.match(html, /No overlaps or floating parts found\./); assert.match(html, /does not check clearances or tolerances/);
  assert.match(html, /<b>4 x<\/b> screw_1<small>screw<\/small>/); assert.match(html, /<b>1 x<\/b> body<small>box, Aluminium 6061<\/small>/);
  assert.match(M.guidedHtml(withAsm({ bom: { part_count: 1, rows: [] } }), ctx()), /an assembly of 1 part\./);
});

test("Guided assembly explains problems and offers to fix them", () => {
  const html = M.guidedHtml(withAsm({ interferences: [{ a: "pin", b: "body", severity: "major", volume_mm3: 12.5 }, { a: "lid", b: "body", severity: "minor", volume_mm3: 0.2 }],
    disconnected_groups: [["handle", "knob"]], unchecked_pairs: [{ a: "x", b: "y", reason: "too complex" }] }), ctx());
  assert.match(html, /<li class="bad"><b>pin<\/b> and <b>body<\/b> overlap \(serious\)<\/li>/); assert.match(html, /<li class="warn"><b>lid<\/b> and <b>body<\/b> overlap<\/li>/);
  assert.ok(!/mm\u00b3/.test(html), "Guided gives no cubic millimetres");
  assert.match(html, /Not touching the rest: handle, knob/); assert.match(html, /Could not check <b>x<\/b> against <b>y<\/b>: too complex/);
  assert.match(html, /Overlap means two parts take up the same space/); assert.ok(!/No overlaps or floating parts found/.test(html));
  assert.match(html, /data-guided-say="Fix the overlapping parts"/); assert.match(html, /data-guided-say="Connect the parts that are not touching"/);
  assert.equal((html.match(/data-guided-say=/g) || []).length, 4, "never more than four chips");
  assert.match(html, /Fix what is listed under/);
});

test("Guided assembly is honest about a partial or missing weight, and does not guess a size", () => {
  assert.match(M.guidedHtml(withAsm({ mass_properties: { parts_counted: 5, mass_g: 100, complete: false } }), ctx()), /add up to 100 g\. Some parts have none yet, so the real total is more\./);
  const none = M.guidedHtml(withAsm({ mass_properties: {}, overall_size_mm: undefined }), ctx());
  assert.match(none, /The weight is not known yet\./); assert.ok(!/Overall it measures/.test(none));
});

test("Guided assembly keeps a long parts list short and the CSV button only when there is a CSV", () => {
  const rows = Array.from({ length: 20 }, (_, i) => ({ item: i + 1, quantity: 1, names: ["p" + i], part_type: "box" }));
  const html = M.guidedHtml(withAsm({ bom: { part_count: 20, rows } }), ctx());
  assert.match(html, /<details class="gd-more"><summary>Show 12 more<\/summary>/); assert.equal((html.match(/<li><b>1 x<\/b>/g) || []).length, 20);
  assert.match(html, /data-bom-csv/); assert.ok(!/data-bom-csv/.test(M.guidedHtml(withAsm({ bom_csv: undefined }), ctx())));
  const fb = M.guidedHtml(withAsm({ bom: { part_count: 2, rows: [] } }), ctx()); assert.match(fb, /<li>Body<small>box<\/small><\/li>/);
  assert.match(M.guidedHtml(withAsm({ bom: {}, parts: [] }), ctx()), /There is no parts list yet\./);
});

test("Guided assembly points to the exploded view only for a vehicle", () => {
  assert.ok(!/exploded view/.test(M.guidedHtml(ASM, ctx())));
  assert.match(M.guidedHtml({ ...ASM, spec: { parameters: { vehicle: { name: "cart" } } } }, ctx()), /Open the Files tab for the exploded view/);
});

test("Professional assembly shows exact figures, the counts, the volumes and a per-part table", () => {
  const html = M.professionalHtml(withAsm({ interferences: [{ a: "pin", b: "body", severity: "major", volume_mm3: 12.5 }, { a: "lid", b: "body", severity: "minor", volume_mm3: 0.2 }],
    disconnected_groups: [["handle"]], unchecked_pairs: [{ a: "x", b: "y", reason: "r" }] }), ctx());
  assert.match(html, /data-mode-view="professional"/); assert.match(html, /<span>Parts<\/span><b>12 \(3 on the list\)<\/b>/); assert.match(html, /<span>Size<\/span><b>120\.04 x 80 x 45\.5 mm<\/b>/);
  assert.match(html, /<span>Mass<\/span><b>345\.6 g<\/b>/); assert.match(html, /<span>Centre of mass<\/span><b>60, 40, 22\.3 mm<\/b>/);
  assert.match(html, /2 overlaps \(1 serious\), 1 group not touching the rest, 1 pair not checked\./);
  assert.match(html, /overlap by 12\.5 mm\u00b3 \(serious\)/); assert.match(html, /<th>Position mm<\/th>/); assert.match(html, /<td>0, 0, 45\.5<\/td><td>120 x 80 x 3<\/td><td>-<\/td>/);
  assert.match(html, /data-pro-version="p1"/); assert.match(html, /<span>STEP<\/span><b class="locked">Locked<\/b>/); assert.match(html, /data-bom-csv/);
  assert.match(html, /<td>part_type<\/td><td class="pro-v">assembly<\/td>/);
});

test("Professional assembly falls back to the grouped list, and reports a partial mass without inventing a centre", () => {
  const html = M.professionalHtml(withAsm({ parts: [], mass_properties: { parts_counted: 5, mass_g: 100, complete: false } }), ctx());
  assert.match(html, /<th>Qty<\/th>/); assert.match(html, /<span>Mass<\/span><b>100 g \(partial\)<\/b>/); assert.match(html, /<span>Centre of mass<\/span><b>Needs the mass of every part<\/b>/);
  const empty = M.professionalHtml({ partType: "assembly" }, ctx());
  assert.match(empty, /<span>Mass<\/span><b>unknown<\/b>/); assert.match(empty, /There is no parts list yet\./); assert.match(empty, /0 overlaps \(0 serious\)/);
});

test("Guided code-generated part keeps the slider box the studio fills, and says what the sliders do", () => {
  const html = M.guidedHtml(CODE, ctx({ hasRequirements: true }));
  assert.match(html, /data-mode-view="guided"/); assert.equal((html.match(/id="cgSliders"/g) || []).length, 1);
  assert.match(html, /Bracket v3<\/span> is a part that was written as code\. It measures 50\.12 x 30 x 12 mm\. It weighs about 41\.2 g\./);
  assert.match(html, /No AI is used and nothing is charged/); assert.match(html, /not saved as a new version/);
  assert.match(html, /Check the requirements below/); assert.match(html, /already included/);
  assert.equal((html.match(/data-guided-say=/g) || []).length, 2);
  const bare = M.guidedHtml({ ...CODE, facts: {} }, ctx()); assert.ok(!/It measures/.test(bare) && !/weighs/.test(bare));
});

test("Professional code-generated part lists the model, the live values and the files that are already included", () => {
  const html = M.professionalHtml(CODE, ctx());
  assert.match(html, /<td>model<\/td><td class="pro-v">cg_ab12<\/td><td class="pro-u"><\/td>/);
  assert.match(html, /<td>width<\/td><td class="pro-v" data-cg-val="width">33<\/td>/, "a moved slider (cgValues) wins over the saved value");
  assert.match(html, /<td>hole_diameter_mm<\/td><td class="pro-v" data-cg-val="hole_diameter_mm">5\.5<\/td><td class="pro-u">mm<\/td>/);
  assert.equal((html.match(/id="cgSliders"/g) || []).length, 1);
  for (const n of ["STEP", "STL", "ZIP"]) assert.match(html, new RegExp(`<span>${n}</span><b class="ok">Available</b>`));
  assert.match(html, /href="codegen\.html"/); assert.match(html, /data-pro-tab="files"/); assert.match(html, /Included \(STEP, STL, ZIP\)/);
});

test("assemblies and code-generated parts cannot be broken by outside text, or by missing data", () => {
  const evil = '<img src=x onerror=alert(1)>"';
  const asm = { title: evil, partType: "assembly", notes: [evil], paid: true, facts: { assembly: { overall_size_mm: [evil], bom: { part_count: evil, rows: [{ item: evil, quantity: evil, names: [evil], part_type: evil, material: evil }] },
    interferences: [{ a: evil, b: evil, severity: "major", volume_mm3: evil }], disconnected_groups: [[evil]], unchecked_pairs: [{ a: evil, b: evil, reason: evil }],
    parts: [{ name: evil, label: evil, part_type: evil, position_mm: [evil], size_mm: [evil], mass_g: evil }], mass_properties: { parts_counted: 1, mass_g: evil, complete: true, center_of_mass_mm: [evil] } } } };
  const code = { title: evil, partType: "codegen", notes: [evil], facts: { size_mm: [evil], mass_note: evil }, cgValues: { [evil]: evil }, spec: { parameters: { codegen: { id: evil, values: { [evil]: evil } } } } };
  for (const part of [asm, code]) for (const html of [M.guidedHtml(part, ctx({ versions: [{ id: evil, title: evil }], currentId: evil })), M.professionalHtml(part, ctx({ versions: [{ id: evil, title: evil }], currentId: evil }))]) {
    assert.ok(!html.includes("<img src=x"), "no raw markup"); assert.ok(!/data-[a-z-]+="[^"]*"[^>]*onerror/.test(html), "no attribute breakout");
    assert.ok(!attrNames(html).some((n) => n.startsWith("on")), "no event handler attributes");
  }
  for (const part of [{ partType: "assembly" }, { partType: "assembly", facts: {} }, { partType: "assembly", facts: { assembly: null } }, { partType: "codegen", spec: { parameters: { codegen: { id: "x" } } } }]) {
    assert.doesNotThrow(() => M.guidedHtml(part, ctx())); assert.doesNotThrow(() => M.professionalHtml(part, ctx({ versions: undefined })));
  }
});

test("studio.js sends every kind of part through the mode views and keeps the hooks they rely on", async () => {
  const { readFileSync } = await import("node:fs");
  const src = readFileSync(new URL("../frontend/studio.js", import.meta.url), "utf8");
  assert.match(src, /if \(isCodegen\(part\)\) \{ panel\.innerHTML = stateCard \+ modeSpecsHtml\(part, c\) \+ requirementsHtml\(part\); codegenMount\(part\); return; \}/);
  assert.match(src, /panel\.innerHTML = stateCard \+ \(isVehicle\(part\) \? vehicleBoxHtml\(part\) : ""\) \+ modeSpecsHtml\(part, c\) \+ requirementsHtml\(part\);/);
  assert.ok(!/function assemblyHtml|function codegenSpecsHtml|assemblyHtml\(part\)|codegenSpecsHtml\(part\)/.test(src), "the old fixed panels are gone");
  assert.match(src, /\[data-cg-val\]/, "moving a slider updates the Professional values table");
  assert.match(src, /data-bom-csv/, "the parts-list download is still handled");
  // the ids and attributes the views must carry for those handlers to find them
  assert.match(M.guidedHtml(CODE, ctx()), /id="cgSliders"/); assert.match(M.professionalHtml(CODE, ctx()), /data-cg-val="width"/); assert.match(M.guidedHtml(ASM, ctx()), /data-bom-csv/);
});
