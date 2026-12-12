// node --test tests/assembly-panel.test.mjs   The pure logic of the assembly panel: tree, hide, isolate, ghost, picking, markup.
import test from "node:test";
import assert from "node:assert/strict";
import * as P from "../frontend/assembly-panel.js";

const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const parts = ["base", "housing", "bearing_1", "bearing_2", "shaft"].map((name) => ({ name, label: name.replace("_", " ") }));
const names = parts.map((p) => p.name);
const tree = { housing: "base", bearing_1: "housing", bearing_2: "housing", shaft: "bearing_1" };

test("a parts tree follows the mates and lists every part once", () => {
  const rows = P.buildTree(parts, tree);
  assert.deepEqual(rows.map((r) => [r.name, r.depth]), [["base", 0], ["housing", 1], ["bearing_1", 2], ["shaft", 3], ["bearing_2", 2]]);
  assert.deepEqual(rows.find((r) => r.name === "housing").children, ["bearing_1", "bearing_2"]);
});

test("no tree gives a flat list in the given order", () => {
  for (const t of [null, undefined, {}, "x", 5]) {
    const rows = P.buildTree(parts, t);
    assert.deepEqual(rows.map((r) => r.name), names);
    assert.ok(rows.every((r) => r.depth === 0 && r.children.length === 0));
  }
});

test("a bad tree flattens, it never loses a part or hangs", () => {
  const loop = P.buildTree(parts, { base: "shaft", housing: "base", shaft: "housing" });         // a loop
  assert.deepEqual([...loop.map((r) => r.name)].sort(), [...names].sort());
  const self = P.buildTree(parts, { base: "base", housing: "ghost" });                             // itself, and a part that is not there
  assert.deepEqual(self.map((r) => [r.name, r.depth]).filter(([n]) => n === "base" || n === "housing"), [["base", 0], ["housing", 0]]);
  assert.equal(new Set(loop.map((r) => r.name)).size, names.length);
});

test("junk in the parts list is ignored", () => {
  assert.deepEqual(P.buildTree(null, tree), []);
  assert.deepEqual(P.buildTree([null, { label: "no name" }, { name: "a" }], null).map((r) => [r.name, r.label]), [["a", "a"]]);
});

test("a branch is the part and everything on it", () => {
  const rows = P.buildTree(parts, tree);
  assert.deepEqual(P.branchOf(rows, "housing").sort(), ["bearing_1", "bearing_2", "housing", "shaft"]);
  assert.deepEqual(P.branchOf(rows, "bearing_2"), ["bearing_2"]);
  assert.deepEqual(P.branchOf(rows, "nope"), []);
});

test("toggle hides and shows one part and leaves the old state alone", () => {
  const s0 = P.initialState();
  const s1 = P.reduce(s0, { type: "toggle", name: "shaft" });
  assert.ok(s1.hidden.has("shaft") && !s0.hidden.has("shaft"));
  assert.ok(!P.reduce(s1, { type: "toggle", name: "shaft" }).hidden.has("shaft"));
});

test("picking a part selects it, picking it again lets go, and a hidden part becomes visible when picked", () => {
  let s = P.reduce(P.initialState(), { type: "toggle", name: "shaft" });
  s = P.reduce(s, { type: "select", name: "shaft" });
  assert.equal(s.selected, "shaft"); assert.ok(!s.hidden.has("shaft"));
  assert.equal(P.reduce(s, { type: "select", name: "shaft" }).selected, null);
  assert.equal(P.reduce(s, { type: "select", name: null }).selected, null);
});

test("isolate hides the rest, and isolating again brings everything back", () => {
  const s1 = P.reduce(P.initialState(), { type: "isolate", name: "housing", names });
  assert.deepEqual([...s1.hidden].sort(), ["base", "bearing_1", "bearing_2", "shaft"]);
  assert.equal(s1.selected, "housing");
  const s2 = P.reduce(s1, { type: "isolate", name: "housing", names });
  assert.equal(s2.hidden.size, 0);
  const s3 = P.reduce(s1, { type: "isolate", name: "shaft", names });             // a different part: moves the isolation
  assert.ok(!s3.hidden.has("shaft") && s3.hidden.has("housing"));
});

test("show all, hide all and a whole branch", () => {
  const rows = P.buildTree(parts, tree);
  let s = P.reduce(P.initialState(), { type: "hideAll", names });
  assert.equal(P.counts(names, s).shown, 0);
  s = P.reduce(s, { type: "showAll" });
  assert.equal(P.counts(names, s).hidden, 0);
  const b = P.branchOf(rows, "housing");
  s = P.reduce(s, { type: "branch", names: b });
  assert.deepEqual([...s.hidden].sort(), [...b].sort());
  s = P.reduce(s, { type: "branch", names: b });                                   // the same click shows them again
  assert.equal(s.hidden.size, 0);
  assert.equal(P.reduce(s, { type: "mystery" }), s);
});

test("ghost mode makes everything but the selected part see-through", () => {
  let s = P.reduce(P.initialState(), { type: "select", name: "bearing_1" });
  const m = P.partStates(names, s);
  assert.deepEqual(m.get("bearing_1"), { visible: true, selected: true, opacity: 1 });
  assert.equal(m.get("housing").opacity, P.GHOST_OPACITY);
  s = P.reduce(s, { type: "ghost", on: false });
  assert.ok([...P.partStates(names, s).values()].every((x) => x.opacity === 1));
});

test("nothing is ghosted when nothing is selected, and hidden parts stay hidden", () => {
  let s = P.reduce(P.initialState(), { type: "toggle", name: "shaft" });
  const m = P.partStates(names, s);
  assert.ok([...m.values()].every((x) => x.opacity === 1));
  assert.equal(m.get("shaft").visible, false);
});

test("a selected part that is then hidden stops ghosting the rest", () => {
  let s = P.reduce(P.initialState(), { type: "select", name: "bearing_1" });
  s = P.reduce(s, { type: "toggle", name: "bearing_1" });
  assert.ok([...P.partStates(names, s).values()].every((x) => x.opacity === 1));
  assert.equal(P.partStates(names, { ...s, selected: "gone" }).get("base").opacity, 1);     // a selection for a part that is not there
});

test("a ray hit is traced up to the part that owns it", () => {
  const root = {}, partA = { parent: root }, meshA = { parent: partA }, edges = { parent: partA }, stray = { parent: root };
  const lookup = new Map([[partA, "housing"]]);
  assert.equal(P.nameFromObject(meshA, lookup), "housing");
  assert.equal(P.nameFromObject(edges, lookup), "housing");
  assert.equal(P.nameFromObject(stray, lookup), null);
  assert.equal(P.nameFromObject(null, lookup), null);
  const a = {}, b = { parent: a }; a.parent = b;                                    // a loop in the parents cannot hang it
  assert.equal(P.nameFromObject(a, lookup), null);
});

test("markup escapes names, labels and colours that came from a plan", () => {
  const evil = [{ name: '"><img src=x onerror=alert(1)>', label: "<b>bold</b>" }];
  const html = P.rowsHtml(P.buildTree(evil, null), P.initialState(), esc, () => 'red;" onload="x');
  assert.ok(!html.includes("<img") && !html.includes("<b>bold") && !html.includes('onload="x'));
  assert.ok(html.includes("&lt;b&gt;bold&lt;/b&gt;"));
});

test("rows say whether a part is hidden or selected, and the eye button says what it will do", () => {
  let s = P.reduce(P.initialState(), { type: "toggle", name: "base" });
  s = P.reduce(s, { type: "select", name: "shaft" });
  const html = P.rowsHtml(P.buildTree(parts, tree), s, esc, null);
  assert.match(html, /data-name="base" data-hidden="true" data-selected="false"/);
  assert.match(html, /data-name="shaft" data-hidden="false" data-selected="true"/);
  assert.match(html, /aria-label="Show base"/); assert.match(html, /aria-label="Hide shaft"/);
});

test("the detail card names the part and its material, and says so when there is none", () => {
  assert.equal(P.detailHtml(null, esc), "");
  const a = P.detailHtml({ name: "bearing_1", label: "bearing 1", material: "316 stainless" }, esc);
  assert.ok(a.includes("316 stainless") && a.includes("Name in the plan"));
  assert.ok(P.detailHtml({ name: "x" }, esc).includes("Not set"));
});
