/* NitoCAD stress analysis: the page's logic with no DOM and no three.js, so it can be tested with plain node.
   analysis.js (the page) and tests/analysis-core.test.mjs both use this file.

   Everything here is units-careful on purpose: the person types millimetres, newtons, MPa and GPa; the backend (fea_api.py) wants
   millimetres for mesh sizes, newtons for force, pascals for explicit material numbers, and METRES for selector boxes and points. */
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.NitoAnalysis = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  /* Names the backend's material table knows (materials.py). The backend, not this list, decides the numbers. */
  var MATERIALS = [
    "6061-T6", "7075-T6", "S235 steel", "C45 steel", "4140 steel", "304 stainless", "316 stainless", "Ti-6Al-4V",
    "cast iron", "brass", "copper", "PLA", "ABS", "PETG", "nylon", "POM", "polycarbonate", "acrylic",
  ];

  var STRATEGIES = [
    ["minXPlanar", "Flat face at the lowest X"], ["maxXPlanar", "Flat face at the highest X"],
    ["minYPlanar", "Flat face at the lowest Y"], ["maxYPlanar", "Flat face at the highest Y"],
    ["minZPlanar", "Flat face at the lowest Z (bottom)"], ["maxZPlanar", "Flat face at the highest Z (top)"],
    ["largestPlanar", "Largest flat face"], ["centroidInBox", "Faces inside a box (mm)"], ["nearestToPoint", "Face nearest a point (mm)"],
  ];

  function FormError(message) { this.name = "FormError"; this.message = message; this.stack = (new Error(message)).stack; }
  FormError.prototype = Object.create(Error.prototype);
  FormError.prototype.constructor = FormError;

  function number(value, label, opts) {
    opts = opts || {};
    var text = value === null || value === undefined ? "" : String(value).trim();
    if (text === "") {
      if (opts.required) throw new FormError(label + " is required.");
      return null;
    }
    var n = Number(text.replace(",", "."));
    if (!isFinite(n)) throw new FormError(label + " must be a number.");
    if (opts.positive && !(n > 0)) throw new FormError(label + " must be greater than 0.");
    if (opts.min !== undefined && n < opts.min) throw new FormError(label + " must be at least " + opts.min + ".");
    if (opts.max !== undefined && n > opts.max) throw new FormError(label + " must be at most " + opts.max + ".");
    return n;
  }

  function triple(values, label) {
    var out = [];
    ["x", "y", "z"].forEach(function (axis, i) { out.push(number(values && values[i], label + " " + axis, { required: true })); });
    return out;
  }

  var MM = 0.001; /* the backend wants selector boxes and points in metres */

  /* region: {strategy, min:[x,y,z], max:[x,y,z], point:[x,y,z]} with boxes and points in millimetres */
  function region(r, label) {
    if (!r || !r.strategy) throw new FormError("Choose a face for " + label + ".");
    if (!STRATEGIES.some(function (s) { return s[0] === r.strategy; })) throw new FormError("Unknown face choice for " + label + ".");
    var selector = { strategy: r.strategy };
    if (r.strategy === "centroidInBox") {
      var lo = triple(r.min, label + " box minimum"), hi = triple(r.max, label + " box maximum");
      for (var i = 0; i < 3; i++) if (lo[i] > hi[i]) throw new FormError(label + ": the box minimum must not exceed its maximum.");
      selector.min = lo.map(function (v) { return v * MM; });
      selector.max = hi.map(function (v) { return v * MM; });
    } else if (r.strategy === "nearestToPoint") {
      selector.point = triple(r.point, label + " point").map(function (v) { return v * MM; });
    }
    return { selector: selector };
  }

  function material(m) {
    if (!m || m.kind === "name") {
      if (!m || MATERIALS.indexOf(m.name) < 0) throw new FormError("Choose a material.");
      return { name: m.name };
    }
    var e = number(m.eGpa, "Young's modulus (GPa)", { required: true, positive: true });
    var nu = number(m.nu, "Poisson's ratio", { required: true });
    if (!(nu > -1 && nu < 0.5)) throw new FormError("Poisson's ratio must be between -1 and 0.5.");
    var out = {
      elasticModulusPa: e * 1e9, poissonRatio: nu,
      densityKgPerM3: number(m.densityKgM3, "Density (kg/m3)", { required: true, positive: true }),
    };
    var y = number(m.yieldMpa, "Yield strength (MPa)", { positive: true });
    if (y !== null) out.yieldStrengthPa = y * 1e6;
    return out;
  }

  /* form: {mode: "static"|"topology", material, supports:[region], loads:[{region, fx, fy, fz, unit}],
            mesh:{order, sizeMm}, expectedMaxExtentMm, topology:{volumePct, iterations, featureMm}} */
  function buildRequest(form, stepBase64) {
    if (!stepBase64) throw new FormError("Choose a STEP file first.");
    if (!form.supports || !form.supports.length) throw new FormError("Add at least one fixed face.");
    if (!form.loads || !form.loads.length) throw new FormError("Add at least one load.");
    var body = {
      stepBase64: stepBase64,
      material: material(form.material),
      supports: form.supports.map(function (r, i) { return region(r, "Fixed face " + (i + 1)); }),
      loads: form.loads.map(function (l, i) {
        var label = "Load " + (i + 1);
        var unit = l.unit === "kN" ? "kN" : "N";
        var f = { x: number(l.fx, label + " X force", {}) || 0, y: number(l.fy, label + " Y force", {}) || 0, z: number(l.fz, label + " Z force", {}) || 0, unit: unit };
        if (f.x === 0 && f.y === 0 && f.z === 0) throw new FormError(label + " needs a force in at least one direction.");
        return { region: region(l.region, label + " face"), force: f };
      }),
    };
    var order = form.mesh && form.mesh.order === 1 ? 1 : 2;
    var mesh = { elementOrder: form.mode === "topology" ? 1 : order };
    var size = number(form.mesh && form.mesh.sizeMm, "Mesh size (mm)", { positive: true });
    if (size !== null) mesh.sizeMm = size;
    body.mesh = mesh;
    var ext = number(form.expectedMaxExtentMm, "Part size (mm)", { positive: true });
    if (ext !== null) body.expectedMaxExtentMm = ext;
    if (form.mode === "topology") {
      var t = form.topology || {};
      var pct = number(t.volumePct, "Material to keep (%)", { required: true, min: 5, max: 95 });
      var iters = number(t.iterations, "Iterations", { required: true, min: 1, max: 200 });
      if (iters !== Math.floor(iters)) throw new FormError("Iterations must be a whole number.");
      body.objective = { objective: "minimizeCompliance" };
      body.constraints = [{ constraint: "volumeFraction", value: pct / 100 }];
      body.config = { maxIterations: iters, unit: "mm" };
      var feat = number(t.featureMm, "Smallest feature (mm)", { positive: true });
      if (feat !== null) body.config.minimumFeatureSize = feat;
    }
    return body;
  }

  /* ---------------------------------------------------------------- jobs */

  var CATEGORY_TEXT = {
    validation: "The request was not accepted.",
    unavailableIntegration: "The analysis tools are not available on this server.",
    solver: "The analysis could not be completed.",
    cancellation: "The analysis was cancelled.",
    timeout: "The analysis took too long and was stopped.",
  };

  function describeError(err) {
    if (!err) return "The analysis failed.";
    return (CATEGORY_TEXT[err.category] || "The analysis failed.") + " " + (err.message || "") + (err.code ? " (" + err.code + ")" : "");
  }

  /* Poll until the job leaves queued/running. fetchJob() returns the job JSON; onProgress gets each new step message. */
  function pollJob(fetchJob, onProgress, opts) {
    opts = opts || {};
    var interval = opts.intervalMs || 1000, timeout = opts.timeoutMs || 35 * 60 * 1000;
    var sleep = opts.sleep || function (ms) { return new Promise(function (r) { setTimeout(r, ms); }); };
    var now = opts.now || Date.now, started = now(), seen = 0;
    function loop() {
      return fetchJob().then(function (job) {
        var steps = job.steps || [];
        for (; seen < steps.length; seen++) if (onProgress) onProgress(steps[seen].message, job);
        if (job.status === "done" || job.status === "failed" || job.status === "cancelled") return job;
        if (opts.shouldStop && opts.shouldStop()) return job;
        if (now() - started > timeout) throw new FormError("Stopped waiting for the analysis. It may still be running on the server.");
        return sleep(interval).then(loop);
      });
    }
    return loop();
  }

  /* ---------------------------------------------------------------- colours and geometry */

  var STOPS = [[0.0, 0.16, 0.30, 0.78], [0.25, 0.10, 0.70, 0.85], [0.5, 0.20, 0.75, 0.30], [0.75, 0.95, 0.85, 0.15], [1.0, 0.85, 0.15, 0.12]];

  function colormap(t) {
    if (!(t === t)) return [0.6, 0.6, 0.6];
    t = Math.min(1, Math.max(0, t));
    for (var i = 1; i < STOPS.length; i++) {
      if (t <= STOPS[i][0]) {
        var a = STOPS[i - 1], b = STOPS[i], u = (t - a[0]) / (b[0] - a[0]);
        return [a[1] + (b[1] - a[1]) * u, a[2] + (b[2] - a[2]) * u, a[3] + (b[3] - a[3]) * u];
      }
    }
    return [STOPS[4][1], STOPS[4][2], STOPS[4][3]];
  }

  function range(values) {
    var lo = Infinity, hi = -Infinity;
    for (var i = 0; i < values.length; i++) { var v = values[i]; if (v === v && isFinite(v)) { if (v < lo) lo = v; if (v > hi) hi = v; } }
    if (lo === Infinity) return { min: 0, max: 1 };
    if (hi === lo) hi = lo + 1;
    return { min: lo, max: hi };
  }

  /* values -> flat [r,g,b,...] colours. `lim` optionally fixes the range (for example to cap stress at yield). */
  function fieldColors(values, lim) {
    var r = lim || range(values), out = new Array(values.length * 3);
    for (var i = 0; i < values.length; i++) {
      var c = colormap((values[i] - r.min) / (r.max - r.min));
      out[3 * i] = c[0]; out[3 * i + 1] = c[1]; out[3 * i + 2] = c[2];
    }
    return { colors: out, min: r.min, max: r.max };
  }

  function extent(positions) {
    var lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
    positions.forEach(function (p) { for (var a = 0; a < 3; a++) { if (p[a] < lo[a]) lo[a] = p[a]; if (p[a] > hi[a]) hi[a] = p[a]; } });
    return { min: lo, max: hi, size: [hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2]] };
  }

  /* A displacement scale that makes the largest movement about `frac` of the part size, so a 0.1 mm deflection on a 1 m beam is visible. */
  function autoScale(positions, deformed, frac) {
    var size = Math.max.apply(null, extent(positions).size), maxd = 0;
    for (var i = 0; i < positions.length; i++) {
      var d = Math.hypot(deformed[i][0] - positions[i][0], deformed[i][1] - positions[i][1], deformed[i][2] - positions[i][2]);
      if (d > maxd) maxd = d;
    }
    if (!(maxd > 0) || !(size > 0)) return 1;
    return Math.max(1, (frac || 0.05) * size / maxd);
  }

  function scaledPositions(positions, deformed, scale) {
    var out = new Array(positions.length * 3);
    for (var i = 0; i < positions.length; i++) {
      for (var a = 0; a < 3; a++) out[3 * i + a] = positions[i][a] + (deformed[i][a] - positions[i][a]) * scale;
    }
    return out;
  }

  /* ---------------------------------------------------------------- result text */

  function fmt(v, digits) {
    if (v === null || v === undefined || !isFinite(v)) return "-";
    var d = digits === undefined ? 3 : digits;
    var a = Math.abs(v);
    if (a !== 0 && (a >= 1e6 || a < 1e-3)) return Number(v).toExponential(2);
    return Number(v).toLocaleString("en-US", { maximumFractionDigits: d });
  }

  function summaryRows(result) {
    var s = result.summary || {}, rows = [];
    rows.push(["Largest movement", fmt(s.maxDisplacementMm, 4) + " mm"]);
    rows.push(["Peak von Mises stress", fmt(s.maxVonMisesMpa, 2) + " MPa"]);
    if (s.yieldStrengthMpa) rows.push(["Peak stress / yield", fmt(s.yieldRatio, 2) + (s.yieldRatio > 1 ? "  (above yield)" : "")]);
    rows.push(["Mass of the meshed part", fmt(s.massKg, 3) + " kg"]);
    rows.push(["Material", String(s.material || "")]);
    rows.push(["Elements / nodes", fmt(s.elements, 0) + " / " + fmt(s.nodes, 0) + " (" + s.elementType + ")"]);
    return rows;
  }

  function topologyRows(result) {
    var m = result.metrics || {};
    return [
      ["Material kept", fmt((m.volumeFraction || 0) * 100, 1) + " %"],
      ["Mass before / after", fmt(m.baselineMassKg, 3) + " kg / " + fmt(m.finalMassKg, 3) + " kg"],
      ["Stiffness cost (compliance)", fmt(m.baselineComplianceJ, 4) + " J to " + fmt(m.finalComplianceJ, 4) + " J"],
      ["Settled", m.converged ? "Yes" : "No: stopped at the iteration limit"],
      ["Analyses run", fmt(m.analysisCount, 0)],
    ];
  }

  function historyPoints(result) {
    return (result.iterationHistory || []).map(function (h) { return [h.iteration, h.volumeFraction * 100]; });
  }

  /* ArrayBuffer -> base64 in chunks (String.fromCharCode.apply overflows the stack on a whole 20 MB file). */
  function base64FromBuffer(buffer) {
    var bytes = new Uint8Array(buffer), chunk = 0x8000, parts = [];
    for (var i = 0; i < bytes.length; i += chunk) parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + chunk)));
    return (typeof btoa === "function" ? btoa : function (b) { return Buffer.from(b, "binary").toString("base64"); })(parts.join(""));
  }

  var MAX_STEP_BYTES = 20 * 1024 * 1024; /* keep in step with FEA_MAX_STEP_BYTES in config.py */

  function checkFile(name, size) {
    if (!/\.(step|stp)$/i.test(String(name || ""))) throw new FormError("Choose a STEP file (.step or .stp).");
    if (!(size > 0)) throw new FormError("That file is empty.");
    if (size > MAX_STEP_BYTES) throw new FormError("That file is larger than " + (MAX_STEP_BYTES / 1048576) + " MB.");
  }

  return {
    base64FromBuffer: base64FromBuffer, checkFile: checkFile, MAX_STEP_BYTES: MAX_STEP_BYTES,
    MATERIALS: MATERIALS, STRATEGIES: STRATEGIES, FormError: FormError, buildRequest: buildRequest, region: region, material: material,
    describeError: describeError, pollJob: pollJob, colormap: colormap, fieldColors: fieldColors, range: range, extent: extent,
    autoScale: autoScale, scaledPositions: scaledPositions, fmt: fmt, summaryRows: summaryRows, topologyRows: topologyRows,
    historyPoints: historyPoints, number: number,
  };
});
