// Run with: node --test tests/analysis-core.test.mjs   (Node 20 or newer; no packages needed)
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const A = require("../frontend/analysis-core.js");

const BOX = { strategy: "centroidInBox", min: [0, -50, -50], max: [10, 50, 50] };
const form = (over) => Object.assign({
  mode: "static",
  material: { kind: "name", name: "6061-T6" },
  supports: [{ strategy: "minXPlanar" }],
  loads: [{ region: { strategy: "maxXPlanar" }, fx: "", fy: "-1000", fz: "", unit: "N" }],
  mesh: { order: 2, sizeMm: "" }, expectedMaxExtentMm: "",
  topology: { volumePct: "40", iterations: "30", featureMm: "" },
}, over);
const build = (over) => A.buildRequest(form(over), "U1RFUA==");

test("a plain static request carries names, forces in newtons and no stray fields", () => {
  const r = build();
  assert.equal(r.stepBase64, "U1RFUA==");
  assert.deepEqual(r.material, { name: "6061-T6" });
  assert.deepEqual(r.supports, [{ selector: { strategy: "minXPlanar" } }]);
  assert.deepEqual(r.loads[0].force, { x: 0, y: -1000, z: 0, unit: "N" });
  assert.deepEqual(r.mesh, { elementOrder: 2 });
  assert.ok(!("expectedMaxExtentMm" in r) && !("objective" in r));
});

test("millimetre boxes and points become metres for the backend, and only those", () => {
  const r = build({ supports: [{ strategy: "centroidInBox", min: ["0", "-50", "-50"], max: ["10", "50", "50"] }],
                    loads: [{ region: { strategy: "nearestToPoint", point: ["1000", "0", "25"] }, fx: "5", unit: "kN" }] });
  assert.deepEqual(r.supports[0].selector.min, [0, -0.05, -0.05]);
  assert.deepEqual(r.supports[0].selector.max, [0.01, 0.05, 0.05]);
  assert.deepEqual(r.loads[0].region.selector.point, [1, 0, 0.025]);
  assert.equal(r.loads[0].force.unit, "kN");
  assert.equal(r.loads[0].force.x, 5);                       // the force itself is NOT rescaled: the unit field carries kN
});

test("decimal commas are accepted, nonsense is refused with the field named", () => {
  assert.equal(build({ mesh: { order: 2, sizeMm: "2,5" } }).mesh.sizeMm, 2.5);
  assert.throws(() => build({ mesh: { order: 2, sizeMm: "big" } }), /Mesh size \(mm\) must be a number/);
  assert.throws(() => build({ mesh: { order: 2, sizeMm: "0" } }), /greater than 0/);
  assert.throws(() => build({ loads: [{ region: { strategy: "maxXPlanar" }, fx: "1e999" }] }), /must be a number/);
});

test("the form refuses what the backend would refuse, before the upload", () => {
  assert.throws(() => A.buildRequest(form(), ""), /Choose a STEP file/);
  assert.throws(() => build({ supports: [] }), /fixed face/);
  assert.throws(() => build({ loads: [] }), /at least one load/);
  assert.throws(() => build({ loads: [{ region: { strategy: "maxXPlanar" }, fx: "0", fy: "", fz: "0" }] }), /needs a force/);
  assert.throws(() => build({ material: { kind: "name", name: "unobtainium" } }), /Choose a material/);
  assert.throws(() => build({ supports: [{ strategy: "centroidInBox", min: ["5", "0", "0"], max: ["1", "1", "1"] }] }), /minimum must not exceed/);
  assert.throws(() => build({ supports: [{ strategy: "centroidInBox", min: ["0", "0"], max: ["1", "1", "1"] }] }), /required/);
  assert.throws(() => build({ supports: [{ strategy: "warp" }] }), /Unknown face/);
});

test("custom material converts GPa and MPa to pascals and validates Poisson's ratio", () => {
  const m = A.material({ kind: "custom", eGpa: "70", nu: "0.33", densityKgM3: "2700", yieldMpa: "250" });
  assert.deepEqual(m, { elasticModulusPa: 70e9, poissonRatio: 0.33, densityKgPerM3: 2700, yieldStrengthPa: 250e6 });
  assert.ok(!("yieldStrengthPa" in A.material({ kind: "custom", eGpa: "70", nu: "0.33", densityKgM3: "2700", yieldMpa: "" })));
  assert.throws(() => A.material({ kind: "custom", eGpa: "70", nu: "0.5", densityKgM3: "2700" }), /between -1 and 0.5/);
  assert.throws(() => A.material({ kind: "custom", eGpa: "0", nu: "0.3", densityKgM3: "2700" }), /greater than 0/);
});

test("topology forces first-order elements and builds the formulation", () => {
  const r = build({ mode: "topology", mesh: { order: 2, sizeMm: "" }, topology: { volumePct: "40", iterations: "30", featureMm: "4" } });
  assert.equal(r.mesh.elementOrder, 1);
  assert.deepEqual(r.objective, { objective: "minimizeCompliance" });
  assert.deepEqual(r.constraints, [{ constraint: "volumeFraction", value: 0.4 }]);
  assert.deepEqual(r.config, { maxIterations: 30, unit: "mm", minimumFeatureSize: 4 });
  assert.throws(() => build({ mode: "topology", topology: { volumePct: "2", iterations: "30" } }), /at least 5/);
  assert.throws(() => build({ mode: "topology", topology: { volumePct: "40", iterations: "2.5" } }), /whole number/);
  assert.throws(() => build({ mode: "topology", topology: { volumePct: "40", iterations: "500" } }), /at most 200/);
});

test("the expected-size check is passed through when given", () => {
  assert.equal(build({ expectedMaxExtentMm: "1000" }).expectedMaxExtentMm, 1000);
});

// ---------------------------------------------------------------- jobs

const sleepNow = () => Promise.resolve();

test("pollJob reports each step once and stops at a final state", async () => {
  const states = [
    { status: "queued", steps: [] },
    { status: "running", steps: [{ message: "Checking the request" }] },
    { status: "running", steps: [{ message: "Checking the request" }, { message: "Meshing the part" }] },
    { status: "done", steps: [{ message: "Checking the request" }, { message: "Meshing the part" }], result: { kind: "staticResult" } },
  ];
  let i = 0; const seen = [];
  const job = await A.pollJob(async () => states[Math.min(i++, states.length - 1)], (m) => seen.push(m), { sleep: sleepNow });
  assert.equal(job.status, "done");
  assert.deepEqual(seen, ["Checking the request", "Meshing the part"]);
});

test("pollJob returns failed and cancelled jobs instead of throwing", async () => {
  for (const status of ["failed", "cancelled"]) {
    const job = await A.pollJob(async () => ({ status, steps: [], error: { category: "solver", code: "X", message: "m" } }), null, { sleep: sleepNow });
    assert.equal(job.status, status);
  }
});

test("pollJob gives up after its timeout and can be told to stop", async () => {
  let t = 0;
  await assert.rejects(A.pollJob(async () => ({ status: "running", steps: [] }), null, { sleep: sleepNow, now: () => (t += 1000), timeoutMs: 5000 }), /Stopped waiting/);
  let calls = 0;
  const job = await A.pollJob(async () => { calls++; return { status: "running", steps: [] }; }, null, { sleep: sleepNow, shouldStop: () => calls >= 3 });
  assert.equal(calls, 3);
  assert.equal(job.status, "running");
});

test("a fetch error inside polling propagates", async () => {
  await assert.rejects(A.pollJob(async () => { throw new Error("offline"); }, null, { sleep: sleepNow }), /offline/);
});

test("errors read in plain language with the code kept", () => {
  assert.match(A.describeError({ category: "unavailableIntegration", code: "FEA_INTEGRATION_UNAVAILABLE", message: "gmsh missing" }), /not available on this server\. gmsh missing \(FEA_INTEGRATION_UNAVAILABLE\)/);
  assert.match(A.describeError({ category: "timeout", message: "slow" }), /took too long/);
  assert.match(A.describeError(null), /failed/);
});

// ---------------------------------------------------------------- colours and geometry

test("the colour map runs blue to red, clamps, and greys out missing values", () => {
  const lo = A.colormap(0), hi = A.colormap(1);
  assert.ok(lo[2] > lo[0] && hi[0] > hi[2]);                 // blue-ish at the bottom, red-ish at the top
  assert.deepEqual(A.colormap(-5), lo);
  assert.deepEqual(A.colormap(7), hi);
  assert.deepEqual(A.colormap(NaN), [0.6, 0.6, 0.6]);
  for (const t of [0, 0.1, 0.33, 0.5, 0.74, 0.99, 1]) A.colormap(t).forEach((c) => assert.ok(c >= 0 && c <= 1));
});

test("fieldColors uses the data range unless a limit is given", () => {
  const a = A.fieldColors([10, 20, 30]);
  assert.equal(a.min, 10); assert.equal(a.max, 30); assert.equal(a.colors.length, 9);
  assert.deepEqual(a.colors.slice(0, 3), A.colormap(0));
  const b = A.fieldColors([10, 20, 30], { min: 0, max: 20 });
  assert.deepEqual(b.colors.slice(6, 9), A.colormap(1));      // 30 is above the limit: clamped to the top colour
  const flat = A.fieldColors([5, 5, 5]);
  assert.ok(flat.max > flat.min);                              // a constant field does not divide by zero
  assert.equal(A.range([NaN, Infinity]).min, 0);
});

test("autoScale makes the biggest movement about 5 % of the part and never shrinks it", () => {
  const pos = [[0, 0, 0], [1000, 0, 0], [1000, 100, 0]];
  const def = [[0, 0, 0], [1000, -0.19, 0], [1000, 99.81, 0]];  // 0.19 mm of deflection on a 1 m part
  const s = A.autoScale(pos, def, 0.05);
  assert.ok(Math.abs(s - 0.05 * 1000 / 0.19) < 1e-6);
  assert.equal(A.autoScale(pos, pos, 0.05), 1);                // no movement: scale 1
  assert.equal(A.autoScale(pos, [[0, 0, 0], [1000, 400, 0], [1000, 500, 0]], 0.05), 1);   // huge movement already: never below 1
  const out = A.scaledPositions(pos, def, 10);
  assert.deepEqual(out.slice(3, 6), [1000, -1.9, 0]);
  assert.equal(out.length, 9);
});

test("extent measures the box of a point list", () => {
  const e = A.extent([[0, 0, 0], [2, 3, 4], [-1, 1, 1]]);
  assert.deepEqual(e.min, [-1, 0, 0]); assert.deepEqual(e.size, [3, 3, 4]);
});

// ---------------------------------------------------------------- result text

test("summary rows show units and flag a result above yield", () => {
  const rows = A.summaryRows({ summary: { maxDisplacementMm: 0.1892, maxVonMisesMpa: 312.4, yieldStrengthMpa: 235, yieldRatio: 1.33, massKg: 78.5, material: "S235 steel", elements: 1200, nodes: 2300, elementType: "C3D10" } });
  const map = Object.fromEntries(rows);
  assert.equal(map["Largest movement"], "0.1892 mm");
  assert.equal(map["Peak von Mises stress"], "312.4 MPa");
  assert.match(map["Peak stress / yield"], /1\.33.*above yield/);
  assert.equal(map["Elements / nodes"], "1,200 / 2,300 (C3D10)");
  const noYield = Object.fromEntries(A.summaryRows({ summary: { maxDisplacementMm: 1, maxVonMisesMpa: 2, massKg: 3, material: "x", elements: 1, nodes: 1, elementType: "C3D4" } }));
  assert.ok(!("Peak stress / yield" in noYield));
});

test("topology rows and history points", () => {
  const res = { metrics: { volumeFraction: 0.402, baselineMassKg: 10, finalMassKg: 4.02, baselineComplianceJ: 1, finalComplianceJ: 1.6, converged: false, analysisCount: 13 },
                iterationHistory: [{ iteration: 1, volumeFraction: 0.95 }, { iteration: 2, volumeFraction: 0.9 }] };
  const m = Object.fromEntries(A.topologyRows(res));
  assert.equal(m["Material kept"], "40.2 %");
  assert.match(m["Settled"], /No: stopped at the iteration limit/);
  assert.deepEqual(A.historyPoints(res), [[1, 95], [2, 90]]);
});

test("fmt handles missing values and very small or large numbers", () => {
  assert.equal(A.fmt(null), "-"); assert.equal(A.fmt(NaN), "-"); assert.equal(A.fmt(undefined), "-");
  assert.equal(A.fmt(0), "0"); assert.equal(A.fmt(1234.5678, 2), "1,234.57");
  assert.match(A.fmt(0.0000123), /e-5/); assert.match(A.fmt(2.5e7), /e\+7/);
});

test("base64 matches node's own encoder, including for a file bigger than one chunk", () => {
  const big = new Uint8Array(100_000).map((_, i) => (i * 7 + 3) % 256);
  assert.equal(A.base64FromBuffer(big.buffer), Buffer.from(big).toString("base64"));
  assert.equal(A.base64FromBuffer(new Uint8Array([]).buffer), "");
  assert.equal(A.base64FromBuffer(new TextEncoder().encode("ISO-10303-21;").buffer), Buffer.from("ISO-10303-21;").toString("base64"));
});

test("file checks name the problem", () => {
  assert.doesNotThrow(() => A.checkFile("Bracket.STEP", 1000));
  assert.doesNotThrow(() => A.checkFile("a.stp", 1));
  assert.throws(() => A.checkFile("a.stl", 1000), /Choose a STEP file/);
  assert.throws(() => A.checkFile("a.step", 0), /empty/);
  assert.throws(() => A.checkFile("a.step", A.MAX_STEP_BYTES + 1), /larger than 20 MB/);
});
