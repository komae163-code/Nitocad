// Runs the real analysis.js against a fake page and fake server (no browser, no three.js, no network):
//   node --test tests/analysis-page.test.mjs        (Node 22 or newer)
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire, register } from "node:module";
import { fileURLToPath } from "node:url";
import path from "node:path";

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
register("./stub-loader.mjs", import.meta.url);
const A = require("../frontend/analysis-core.js");
const htmlText = fs.readFileSync(path.join(here, "../frontend/analysis.html"), "utf8");

// ---------------------------------------------------------------- a very small fake DOM
class FakeEl {
  constructor(tag) { this.tagName = String(tag).toUpperCase(); this.children = []; this.attrs = {}; this.style = {}; this.listeners = {}; this._v = undefined; this.checked = false; this.disabled = false; this.className = ""; this._text = ""; this.innerHTML = ""; this.parent = null; }
  // like a browser, a <select> with no explicit value reports its selected (or first) option
  get value() {
    if (this._v !== undefined) return this._v;
    if (this.tagName !== "SELECT") return "";
    const o = this.children.find((c) => c.selected) || this.children[0];
    return o ? (o.attrs.value ?? o._text) : "";
  }
  set value(v) { this._v = String(v); }
  get textContent() { return this._text + this.children.map((c) => c.textContent || "").join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "value") this.value = String(v); if (k === "placeholder") this.placeholder = String(v); }
  appendChild(c) { c.parent = this; this.children.push(c); return c; }
  replaceChildren(...n) { this.children = []; n.forEach((c) => this.appendChild(c)); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  async fire(t) { for (const f of this.listeners[t] || []) await f({ target: this }); }
  click() { return this.fire("click"); }
  scrollIntoView() {} observe() {}
}
const ids = {};
for (const id of new Set([...htmlText.matchAll(/id="([A-Za-z0-9_]+)"/g)].map((m) => m[1]))) ids[id] = new FakeEl("div");
const defaults = { mNu: "0.3", tVol: "40", tIter: "30" };
Object.entries(defaults).forEach(([k, v]) => { ids[k].value = v; });
ids.matSel.value = "6061-T6"; ids.order.value = "2";
const radios = [Object.assign(new FakeEl("input"), { value: "static", checked: true }), Object.assign(new FakeEl("input"), { value: "topology" })];
const walk = (n, out = []) => { out.push(n); n.children.forEach((c) => walk(c, out)); return out; };
const fakeDocument = {
  getElementById: (id) => ids[id] || null, createElement: (t) => new FakeEl(t), createTextNode: (t) => Object.assign(new FakeEl("#text"), { _text: String(t) }),
  querySelectorAll: (sel) => (sel.includes("mode") ? radios : []), querySelector: () => radios.find((r) => r.checked), body: new FakeEl("body"),
};

// ---------------------------------------------------------------- fake sign-in and a fake server
let session = { session_id: "s1", expires_at: "2099-01-01" };
const authListeners = [];
const Auth = { API_BASE: "https://api.test", getSession: () => session, clearSession: () => { session = null; }, onChange: (f) => authListeners.push(f) };
const sent = [];                       // every request the page made
let routes = {};
globalThis.fetch = async (url, init = {}) => {
  const p = url.replace("https://api.test", ""), method = init.method || "GET";
  sent.push({ p, method, headers: init.headers, body: init.body ? JSON.parse(init.body) : null });
  const handler = routes[method + " " + p];
  if (!handler) return { ok: false, status: 404, json: async () => ({ detail: "no route " + method + " " + p }) };
  const { status = 200, body } = await handler(init);
  return { ok: status < 400, status, json: async () => body };
};
globalThis.window = { NitoAnalysis: A, NitoAuth: Auth, devicePixelRatio: 1 };
globalThis.document = fakeDocument;
globalThis.ResizeObserver = class { constructor(f) { this.f = f; } observe() {} };
ids.view.clientWidth = 600; ids.view.clientHeight = 400;

await import("../frontend/analysis.js");
const three = await import("./stubs/three.mjs");

// a canned backend result with a 4-node, 2-triangle surface, shaped like fea/service.py's output
const STATIC = {
  kind: "staticResult",
  summary: { maxDisplacementMm: 0.1892, maxVonMisesMpa: 312.4, yieldStrengthMpa: 276, yieldRatio: 1.13, massKg: 78.5, material: "6061-T6", elements: 1200, nodes: 2300, elementType: "C3D10" },
  checks: [{ id: "equilibrium", title: "Reactions balance the applied load", status: "pass", detail: "Relative imbalance 2.00e-06 (limit 1e-02)." }],
  warnings: ["Peak stress is read at mesh nodes <b>careful</b>"], scope: "Linear-elastic, small-displacement.",
  mesh: { positions: [[0, 0, 0], [1, 0, 0], [1, 0.1, 0], [0, 0.1, 0]], deformedPositions: [[0, 0, 0], [1, -0.0002, 0], [1, 0.0998, 0], [0, 0.1, 0]], triangles: [[0, 1, 2], [0, 2, 3]],
          fields: { displacement: [0, 0.0002, 0.0002, 0], vonMisesStress: [1e6, 3e8, 2e8, 5e6] } },
};
const TOPO = {
  kind: "topologyResult",
  metrics: { volumeFraction: 0.402, baselineMassKg: 10, finalMassKg: 4.02, baselineComplianceJ: 1, finalComplianceJ: 1.6, converged: true, analysisCount: 13 },
  iterationHistory: [{ iteration: 1, volumeFraction: 0.95 }, { iteration: 2, volumeFraction: 0.4 }], checks: [], warnings: ["Concept layout only."], scope: "Not certified.",
  baselineMesh: { positions: [[0, 0, 0], [1, 0, 0], [0, 1, 0]], triangles: [[0, 1, 2]] },
  optimizedMesh: { positions: [[0, 0, 0], [1, 0, 0], [0, 1, 0]], triangles: [[0, 1, 2]], fields: { density: [1, 0.5, 0] } },
};
const stepFile = (name = "bracket.step") => ({ name, size: 24, arrayBuffer: async () => new TextEncoder().encode("ISO-10303-21;\nHEADER;").buffer });
const inputsIn = (id, placeholder) => walk(ids[id]).filter((n) => n.tagName === "INPUT" && n.placeholder === placeholder);
const flush = () => new Promise((r) => setTimeout(r, 0));
const lastMesh = () => three.log.meshes[three.log.meshes.length - 1];

test("the page starts signed in and asks the server whether the tools exist", async () => {
  routes = { "GET /fea/status": async () => ({ body: { available: false, missing: ["gmsh"], versions: {} } }) };
  await authListeners[0](session); await flush();
  assert.equal(ids.app.style.display, "block"); assert.equal(ids.gate.style.display, "none");
  assert.equal(ids.toolsMissing.style.display, "block"); assert.match(ids.toolsMissing.textContent, /gmsh/);
  assert.equal(sent.at(-1).headers.Authorization, "Bearer s1");
});

test("the default form has one fixed face and one load row, and the material list is filled", () => {
  assert.equal(ids.supports.children.length, 1); assert.equal(ids.loads.children.length, 1);
  assert.ok(ids.matSel.children.length >= A.MATERIALS.length + 1);
});

test("running without a file or a force never reaches the server", async () => {
  sent.length = 0;
  await ids.run.click();
  assert.match(ids.runErr.innerHTML, /Choose a STEP file/); assert.equal(sent.length, 0); assert.equal(ids.run.disabled, false);
  ids.file.files = [stepFile()]; await ids.file.fire("change"); await flush();
  assert.match(ids.fileInfo.textContent, /bracket\.step.*Ready/);
  await ids.run.click();
  assert.match(ids.runErr.innerHTML, /needs a force/); assert.equal(sent.length, 0);
});

test("a wrong file type is rejected on choosing it", async () => {
  ids.file.files = [{ name: "part.stl", size: 10, arrayBuffer: async () => new ArrayBuffer(10) }]; await ids.file.fire("change");
  assert.match(ids.fileInfo.innerHTML, /Choose a STEP file/);
  ids.file.files = [stepFile()]; await ids.file.fire("change"); await flush();
});

test("a static run sends the right request, shows progress, and draws the stress", async () => {
  routes = {
    "POST /fea/static": async () => ({ status: 202, body: { jobId: "j1", status: "queued" } }),
    "GET /fea/jobs/j1": async () => ({ body: { jobId: "j1", status: "done", steps: [{ message: "Meshing the part" }, { message: "Solving (1,200 elements)" }], result: STATIC } }),
  };
  inputsIn("loads", "0")[1].value = "-1000";            // Force Y
  sent.length = 0; three.log.meshes.length = 0;
  await ids.run.click(); await flush();
  const post = sent.find((s) => s.p === "/fea/static");
  assert.ok(post, "the request was sent");
  assert.equal(post.body.stepBase64, Buffer.from("ISO-10303-21;\nHEADER;").toString("base64"));
  assert.deepEqual(post.body.material, { name: "6061-T6" });
  assert.deepEqual(post.body.supports, [{ selector: { strategy: "minXPlanar" } }]);
  assert.deepEqual(post.body.loads, [{ region: { selector: { strategy: "maxXPlanar" } }, force: { x: 0, y: -1000, z: 0, unit: "N" } }]);
  assert.deepEqual(post.body.mesh, { elementOrder: 2 });
  assert.deepEqual(ids.steps.children.map((c) => c.textContent), ["Sending the part", "Meshing the part", "Solving (1,200 elements)"]);
  assert.equal(ids.results.style.display, "block"); assert.equal(ids.run.disabled, false); assert.equal(ids.cancel.style.display, "none");
  assert.match(ids.kv.innerHTML, /Peak von Mises stress<\/span><b>312\.4 MPa/); assert.match(ids.kv.innerHTML, /PASS/);
  assert.match(ids.kv.innerHTML, /above yield/);
  assert.ok(!ids.warns.innerHTML.includes("<b>careful"), "server text is escaped"); assert.match(ids.warns.innerHTML, /&lt;b&gt;careful/);
  const m = lastMesh();
  assert.equal(m.geometry.attributes.position.array.length, 12); assert.equal(m.geometry.index.array.length, 6); assert.equal(m.geometry.attributes.color.array.length, 12);
  assert.match(ids.legMax.textContent, /^300 MPa$/); assert.match(ids.legMin.textContent, /^1 MPa$/);
});

test("the view controls recolour the same mesh, cap at yield, and show the deformed shape", async () => {
  const tools = walk(ids.viewTools), by = (label) => tools.find((n) => n.attrs && n.attrs["aria-label"] === label);
  const before = three.log.meshes.length;
  const colorBy = by("Colour by"); colorBy.value = "move"; await colorBy.fire("input");
  assert.equal(three.log.meshes.length, before + 1); assert.match(ids.legMax.textContent, /0\.2 mm/);
  const cap = tools.find((n) => n.attrs && n.attrs.id === "capYield"), defl = tools.find((n) => n.attrs && n.attrs.id === "deflected");
  colorBy.value = "stress"; cap.checked = true; await cap.fire("input");
  assert.equal(ids.legMax.textContent, "276 MPa");                                  // the colour range is capped at the material's yield
  defl.checked = true; await defl.fire("input");
  const pos = lastMesh().geometry.attributes.position.array;
  assert.ok(pos[4] < 0, "the tip node moves down when the deformed shape is shown");
  assert.match(ids.legNote.textContent, /exaggerated/);
});

test("download makes a JSON blob of the result", async () => {
  let blob = null; const realCreate = URL.createObjectURL; URL.createObjectURL = (b) => { blob = b; return "blob:x"; };
  await ids.dl.click(); URL.createObjectURL = realCreate;
  assert.ok(blob); assert.equal(JSON.parse(await blob.text()).kind, "staticResult");
});

test("a topology run uses first-order elements and shows the shape and the history", async () => {
  radios[0].checked = false; radios[1].checked = true;
  for (const r of radios) await r.fire("change");
  assert.equal(ids.topoOpts.style.display, "grid"); assert.equal(ids.staticOpts.style.display, "none");
  routes = {
    "POST /fea/topology": async () => ({ status: 202, body: { jobId: "j2" } }),
    "GET /fea/jobs/j2": async () => ({ body: { status: "done", steps: [], result: TOPO } }),
  };
  sent.length = 0; three.log.meshes.length = 0;
  await ids.run.click(); await flush();
  const post = sent.find((s) => s.p === "/fea/topology");
  assert.equal(post.body.mesh.elementOrder, 1);
  assert.deepEqual(post.body.constraints, [{ constraint: "volumeFraction", value: 0.4 }]); assert.equal(post.body.config.maxIterations, 30);
  assert.match(ids.resTitle.textContent, /removed/); assert.match(ids.kv.innerHTML, /40\.2 %/); assert.match(ids.chart.innerHTML, /<polyline/);
  assert.equal(lastMesh().geometry.attributes.position.array.length, 9);
  const which = walk(ids.viewTools).find((n) => n.tagName === "SELECT"); which.value = "baseline"; await which.fire("change");
  assert.match(ids.legNote.textContent, /before any material was removed/);
});

test("server failures reach the person in plain words and free the run button", async () => {
  radios[1].checked = false; radios[0].checked = true;
  routes = { "POST /fea/static": async () => ({ status: 503, body: { detail: "Analysis tools are not installed on this server: gmsh." } }) };
  await ids.run.click(); await flush();
  assert.match(ids.runErr.innerHTML, /not installed on this server: gmsh/); assert.equal(ids.run.disabled, false);
  routes = { "POST /fea/static": async () => ({ status: 422, body: { detail: [{ loc: ["body", "mesh", "sizeMm"], msg: "Input should be greater than 0" }] } }) };
  await ids.run.click(); await flush();
  assert.match(ids.runErr.innerHTML, /mesh\.sizeMm: Input should be greater than 0/);
  routes = { "POST /fea/static": async () => ({ status: 429, body: {} }) };
  await ids.run.click(); await flush();
  assert.match(ids.runErr.innerHTML, /Too many requests/);
});

test("a failed job shows its category, code and message; a cancelled one says so", async () => {
  routes = { "POST /fea/static": async () => ({ status: 202, body: { jobId: "j3" } }),
             "GET /fea/jobs/j3": async () => ({ body: { status: "failed", steps: [], error: { category: "solver", code: "SOLVER_FORCE_IMBALANCE", message: "does not balance" } } }) };
  await ids.run.click(); await flush();
  assert.match(ids.runErr.innerHTML, /could not be completed\. does not balance \(SOLVER_FORCE_IMBALANCE\)/);
  routes["GET /fea/jobs/j3"] = async () => ({ body: { status: "cancelled", steps: [] } });
  await ids.run.click(); await flush();
  assert.match(ids.runErr.innerHTML, /Cancelled/);
});

test("cancel asks the server to cancel the running job", async () => {
  sent.length = 0; routes = { "POST /fea/jobs/j3/cancel": async () => ({ body: { status: "cancelled" } }) };
  await ids.cancel.click();
  assert.ok(sent.some((s) => s.p === "/fea/jobs/j3/cancel" && s.method === "POST"));
});

test("an expired session sends the person back to the gate", async () => {
  routes = { "POST /fea/static": async () => ({ status: 401, body: {} }) };
  await ids.run.click(); await flush();
  assert.equal(ids.gate.style.display, "block"); assert.equal(ids.app.style.display, "none");
});

test("custom material values and a box face are converted for the backend", async () => {
  session = { session_id: "s2", expires_at: "2099-01-01" };
  routes = { "POST /fea/static": async () => ({ status: 202, body: { jobId: "j4" } }), "GET /fea/jobs/j4": async () => ({ body: { status: "done", steps: [], result: STATIC } }) };
  ids.matSel.value = "__custom"; await ids.matSel.fire("change");
  assert.equal(ids.matCustom.style.display, "grid");
  ids.mE.value = "70"; ids.mNu.value = "0.33"; ids.mRho.value = "2700"; ids.mY.value = "250"; ids.extent.value = "1000"; ids.meshSize.value = "5";
  const supportSelect = walk(ids.supports).find((n) => n.tagName === "SELECT"); supportSelect.value = "centroidInBox"; await supportSelect.fire("change");
  const boxIn = walk(ids.supports).filter((n) => n.tagName === "INPUT"); assert.equal(boxIn.length, 6);
  ["0", "-50", "-50", "10", "50", "50"].forEach((v, i) => { boxIn[i].value = v; });
  sent.length = 0;
  await ids.run.click(); await flush();
  const post = sent.find((s) => s.p === "/fea/static");
  assert.deepEqual(post.body.material, { elasticModulusPa: 70e9, poissonRatio: 0.33, densityKgPerM3: 2700, yieldStrengthPa: 250e6 });
  assert.deepEqual(post.body.supports[0].selector, { strategy: "centroidInBox", min: [0, -0.05, -0.05], max: [0.01, 0.05, 0.05] });
  assert.equal(post.body.expectedMaxExtentMm, 1000); assert.equal(post.body.mesh.sizeMm, 5);
});
