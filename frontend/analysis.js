/* NitoCAD stress analysis page (embedded in the Workspace as a tool, also usable on its own).
   The form -> request logic and the result formatting live in analysis-core.js, which is tested with node.
   This file is the DOM and the 3D view. */
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";

const A = window.NitoAnalysis, Auth = window.NitoAuth, BASE = Auth.API_BASE;
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const state = { file: null, jobId: null, stop: false, result: null, viewer: null };

/* ---------------------------------------------------------------- server calls (same conventions as the civil page) */
function detailText(d) {
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map((x) => (x && x.msg ? (x.loc ? x.loc.filter((p) => p !== "body").join(".") + ": " : "") + x.msg : String(x))).join("; ");
  return "That input was not accepted. Check the numbers and try again.";
}
async function call(path, method, body) {
  const s = Auth.getSession();
  if (!s) { show(false); return { error: "Please sign in first." }; }
  let res;
  try {
    res = await fetch(BASE + path, { method, headers: { Authorization: "Bearer " + s.session_id, ...(body ? { "Content-Type": "application/json" } : {}) }, body: body ? JSON.stringify(body) : undefined });
  } catch (e) { return { error: "Could not reach the server. Check your connection." }; }
  if (res.status === 401) { Auth.clearSession(); show(false); return { error: "Your session ended. Sign in again." }; }
  let data = null; try { data = await res.json(); } catch (e) { /* empty body */ }
  if (!res.ok) {
    if (res.status === 429) return { error: "Too many requests. Wait a minute and try again." };
    if (res.status === 413) return { error: "That file is too large for the server." };
    if (res.status === 503) return { error: (data && typeof data.detail === "string" ? data.detail : "The analysis tools are not available on this server.") };
    return { error: detailText(data && data.detail) };
  }
  return { data };
}

function show(signedIn) { $("gate").style.display = signedIn ? "none" : "block"; $("app").style.display = signedIn ? "block" : "none"; }

/* ---------------------------------------------------------------- the form */
function el(tag, attrs, children) {
  const n = document.createElement(tag);
  Object.entries(attrs || {}).forEach(([k, v]) => { if (k === "class") n.className = v; else if (k === "text") n.textContent = v; else n.setAttribute(k, v); });
  (children || []).forEach((c) => n.appendChild(c));
  return n;
}
function field(label, attrs) { const i = el("input", Object.assign({ inputmode: "decimal" }, attrs)); return { box: el("label", {}, [document.createTextNode(label), i]), input: i }; }

/* A face chooser: a list of ways to pick a face, plus the extra boxes some of them need (millimetres). */
function regionBlock(defaultStrategy) {
  const sel = el("select", { "aria-label": "Which face" });
  A.STRATEGIES.forEach(([v, t]) => sel.appendChild(Object.assign(el("option", { value: v, text: t }), { selected: v === defaultStrategy })));
  const extra = el("div", { class: "wide", style: "display:contents" });
  const mins = ["x", "y", "z"].map((a) => field("min " + a, {})), maxs = ["x", "y", "z"].map((a) => field("max " + a, {})), pts = ["x", "y", "z"].map((a) => field("point " + a, {}));
  const groups = { centroidInBox: [...mins, ...maxs], nearestToPoint: pts };
  function refresh() {
    extra.replaceChildren();
    (groups[sel.value] || []).forEach((f) => extra.appendChild(f.box));
  }
  sel.addEventListener("change", refresh); refresh();
  const wrap = el("label", { class: "wide" }, [document.createTextNode("Face"), sel]);
  return {
    nodes: [wrap, extra],
    read: () => ({ strategy: sel.value, min: mins.map((f) => f.input.value), max: maxs.map((f) => f.input.value), point: pts.map((f) => f.input.value) }),
  };
}

const supports = [], loads = [];
function removable(list, host, row, obj) {
  const x = el("button", { class: "xbtn", type: "button", "aria-label": "Remove", text: "Remove" });
  x.addEventListener("click", () => { list.splice(list.indexOf(obj), 1); row.remove(); });
  return x;
}
function addSupport(strategy) {
  const rb = regionBlock(strategy || "minXPlanar"), row = el("div", { class: "rowbox" }, rb.nodes), obj = { read: rb.read };
  row.appendChild(removable(supports, $("supports"), row, obj)); supports.push(obj); $("supports").appendChild(row);
}
function addLoad(strategy) {
  const rb = regionBlock(strategy || "maxXPlanar"), row = el("div", { class: "rowbox" }, rb.nodes);
  const fx = field("Force X", { placeholder: "0" }), fy = field("Force Y", { placeholder: "0" }), fz = field("Force Z", { placeholder: "0" });
  const unit = el("select", { "aria-label": "Force unit" }, [el("option", { value: "N", text: "N" }), el("option", { value: "kN", text: "kN" })]);
  [fx, fy, fz].forEach((f) => row.appendChild(f.box)); row.appendChild(el("label", {}, [document.createTextNode("Unit"), unit]));
  const obj = { read: () => ({ region: rb.read(), fx: fx.input.value, fy: fy.input.value, fz: fz.input.value, unit: unit.value }) };
  row.appendChild(removable(loads, $("loads"), row, obj)); loads.push(obj); $("loads").appendChild(row);
}
$("addSupport").addEventListener("click", () => addSupport());
$("addLoad").addEventListener("click", () => addLoad());
addSupport("minXPlanar"); addLoad("maxXPlanar");

A.MATERIALS.forEach((m) => $("matSel").appendChild(el("option", { value: m, text: m })));
$("matSel").appendChild(el("option", { value: "__custom", text: "Custom values..." }));
$("matSel").addEventListener("change", () => { $("matCustom").style.display = $("matSel").value === "__custom" ? "grid" : "none"; });

const MODE_NOTE = {
  static: "Second-order elements give trustworthy stress. First-order elements are far too stiff in bending and under-predict stress.",
  topology: "Shows where material can go: a concept layout from first-order elements, not a manufacturable part. It runs many analyses, so it takes a few minutes. Redesign the shape in CAD and re-check it before relying on it.",
};
function mode() { return document.querySelector('input[name="mode"]:checked').value; }
document.querySelectorAll('input[name="mode"]').forEach((r) => r.addEventListener("change", () => {
  const m = mode(); $("staticOpts").style.display = m === "static" ? "grid" : "none"; $("topoOpts").style.display = m === "topology" ? "grid" : "none"; $("modeNote").textContent = MODE_NOTE[m];
}));

$("file").addEventListener("change", async () => {
  const f = $("file").files[0]; state.file = null;
  if (!f) { $("fileInfo").textContent = "No file chosen."; return; }
  try { A.checkFile(f.name, f.size); } catch (e) { $("fileInfo").innerHTML = '<span class="fail">' + esc(e.message) + "</span>"; return; }
  $("fileInfo").textContent = "Reading " + f.name + "...";
  try {
    const buf = await f.arrayBuffer();
    state.file = { name: f.name, b64: A.base64FromBuffer(buf) };
    $("fileInfo").textContent = f.name + " (" + (f.size / 1048576).toFixed(2) + " MB). Ready.";
  } catch (e) { $("fileInfo").innerHTML = '<span class="fail">Could not read that file.</span>'; }
});

function gatherForm() {
  const m = mode(), custom = $("matSel").value === "__custom";
  return {
    mode: m,
    material: custom ? { kind: "custom", eGpa: $("mE").value, nu: $("mNu").value, densityKgM3: $("mRho").value, yieldMpa: $("mY").value } : { kind: "name", name: $("matSel").value },
    supports: supports.map((s) => s.read()), loads: loads.map((l) => l.read()),
    mesh: { order: Number($("order").value), sizeMm: m === "topology" ? $("tMesh").value : $("meshSize").value },
    expectedMaxExtentMm: $("extent").value,
    topology: { volumePct: $("tVol").value, iterations: $("tIter").value, featureMm: $("tFeat").value },
  };
}

/* ---------------------------------------------------------------- running */
function setBusy(on) { $("run").disabled = on; $("cancel").style.display = on ? "inline-flex" : "none"; }
function progress(msg) { const li = el("li", { text: msg }); $("steps").appendChild(li); }
const fail = (text) => `<div class="err">${esc(text)}</div>`;

async function run() {
  $("runErr").innerHTML = ""; $("steps").replaceChildren(); $("results").style.display = "none";
  let body;
  try { body = A.buildRequest(gatherForm(), state.file && state.file.b64); } catch (e) {
    $("runErr").innerHTML = fail(e instanceof A.FormError ? e.message : "Something is wrong with the form."); return;
  }
  setBusy(true); state.stop = false; progress("Sending the part");
  const started = await call(mode() === "topology" ? "/fea/topology" : "/fea/static", "POST", body);
  if (started.error) { $("runErr").innerHTML = fail(started.error); setBusy(false); return; }
  state.jobId = started.data.jobId;
  try {
    const job = await A.pollJob(async () => { const r = await call("/fea/jobs/" + state.jobId, "GET"); if (r.error) throw new Error(r.error); return r.data; }, progress, { shouldStop: () => state.stop });
    if (job.status === "done") showResult(job.result);
    else if (job.status === "cancelled") $("runErr").innerHTML = '<p class="note">Cancelled.</p>';
    else if (job.status === "failed") $("runErr").innerHTML = fail(A.describeError(job.error));
    else $("runErr").innerHTML = '<p class="note">Stopped watching. The analysis may still be running on the server.</p>';
  } catch (e) { $("runErr").innerHTML = fail(e.message || "Lost contact with the server."); }
  setBusy(false);
}
$("run").addEventListener("click", run);
$("cancel").addEventListener("click", async () => { $("cancel").disabled = true; if (state.jobId) await call("/fea/jobs/" + state.jobId + "/cancel", "POST"); $("cancel").disabled = false; });

/* ---------------------------------------------------------------- results */
function kv(rows) { return '<div class="kv">' + rows.map(([k, v]) => `<div><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("") + "</div>"; }
function checks(list) { return (list || []).map((c) => `<div class="check"><b class="${c.status === "pass" ? "pass" : "fail"}">${c.status === "pass" ? "PASS" : "FAIL"}</b><span><b style="min-width:0">${esc(c.title)}.</b> ${esc(c.detail)}</span></div>`).join(""); }
function chart(points) {
  if (!points.length) return "";
  const W = 640, H = 200, P = 40, xs = points.map((p) => p[0]), ys = points.map((p) => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs) || 1, y0 = Math.min(...ys, 0), y1 = Math.max(...ys, 100);
  const X = (x) => P + (x - x0) / (x1 - x0 || 1) * (W - P - 10), Y = (y) => H - P + 8 - (y - y0) / (y1 - y0 || 1) * (H - P - 4);
  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Material kept against iteration"><line x1="${P}" y1="${H - P + 8}" x2="${W - 10}" y2="${H - P + 8}" stroke="#999"/><line x1="${P}" y1="4" x2="${P}" y2="${H - P + 8}" stroke="#999"/>` +
    `<polyline fill="none" stroke="#E8601C" stroke-width="2" points="${points.map((p) => X(p[0]).toFixed(1) + "," + Y(p[1]).toFixed(1)).join(" ")}"/>` +
    `<text x="${P}" y="${H - 8}" font-size="10" fill="#666">iteration 1</text><text x="${W - 70}" y="${H - 8}" font-size="10" fill="#666">${x1}</text><text x="2" y="${Y(y1) + 4}" font-size="10" fill="#666">${A.fmt(y1, 0)} %</text><text x="2" y="${Y(y0) + 4}" font-size="10" fill="#666">${A.fmt(y0, 0)} %</text>` +
    `<text x="${P + 6}" y="14" font-size="11" fill="#E8601C">material kept (%)</text></svg>`;
}

function showResult(result) {
  state.result = result; $("results").style.display = "block";
  const topo = result.kind === "topologyResult";
  $("resTitle").textContent = topo ? "Where material can be removed" : "Stress and movement";
  $("kv").innerHTML = kv(topo ? A.topologyRows(result) : A.summaryRows(result)) + checks(result.checks);
  $("warns").innerHTML = (result.warnings || []).map((w) => `<div class="warn">${esc(w)}</div>`).join("");
  $("scope").textContent = result.scope || "";
  $("chart").innerHTML = topo ? chart(A.historyPoints(result)) : "";
  buildViewTools(result, topo);
  $("results").scrollIntoView({ behavior: "smooth", block: "start" });
}

/* ---------------------------------------------------------------- 3D view */
function makeViewer(canvas) {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: false });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  const scene = new THREE.Scene(); scene.background = new THREE.Color(0xEDF2F4);
  const camera = new THREE.PerspectiveCamera(32, 1, 0.001, 100); camera.up.set(0, 0, 1);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x8899aa, 1.1));
  const sun = new THREE.DirectionalLight(0xffffff, 1.6); sun.position.set(1, -2, 3); scene.add(sun);
  const controls = new OrbitControls(camera, canvas);
  const V = { renderer, scene, camera, controls, mesh: null, fitted: false, touched: false };
  controls.addEventListener("start", () => { V.touched = true; });
  const render = () => renderer.render(scene, camera);
  controls.addEventListener("change", render);
  /* Fit by the narrower of the vertical and horizontal view angles, so a long part is not cut off on a tall, narrow phone canvas. */
  function fit() {
    const s = V.mesh.geometry.boundingSphere, vHalf = THREE.MathUtils.degToRad(camera.fov / 2);
    const half = Math.min(vHalf, Math.atan(Math.tan(vHalf) * camera.aspect)), d = s.radius / Math.sin(half) * 1.1;
    camera.near = d / 200; camera.far = d * 20; camera.position.set(s.center.x + d * 0.6, s.center.y - d * 0.8, s.center.z + d * 0.5);
    controls.target.copy(s.center); camera.updateProjectionMatrix(); controls.update();
  }
  function resize() {
    const w = canvas.clientWidth || 600, h = canvas.clientHeight || 400;
    renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix();
    if (V.mesh && !V.touched) fit();            // the canvas may be laid out after the first mesh arrives, or rotated
    render();
  }
  new ResizeObserver(resize).observe(canvas);
  V.render = render;
  V.setMesh = (positions, triangles, colors) => {
    if (V.mesh) { scene.remove(V.mesh); V.mesh.geometry.dispose(); V.mesh.material.dispose(); }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(Float32Array.from(positions), 3));
    g.setAttribute("color", new THREE.BufferAttribute(Float32Array.from(colors), 3));
    g.setIndex(new THREE.BufferAttribute(Uint32Array.from(triangles), 1));
    g.computeVertexNormals(); g.computeBoundingSphere();
    V.mesh = new THREE.Mesh(g, new THREE.MeshStandardMaterial({ vertexColors: true, side: THREE.DoubleSide, roughness: 0.75, metalness: 0.05 }));
    scene.add(V.mesh);
    if (!V.fitted) { fit(); V.fitted = true; }
    render();
  };
  resize();
  return V;
}
const flat = (tris) => tris.reduce((acc, t) => { acc.push(t[0], t[1], t[2]); return acc; }, []);
function legend(min, max, unit) {
  const stops = [0, 0.25, 0.5, 0.75, 1].map((t) => { const c = A.colormap(t); return `rgb(${c.map((v) => Math.round(v * 255)).join(",")}) ${t * 100}%`; });
  $("legendBar").style.background = "linear-gradient(90deg," + stops.join(",") + ")";
  $("legMin").textContent = A.fmt(min, 3) + " " + unit; $("legMax").textContent = A.fmt(max, 3) + " " + unit;
}

function buildViewTools(result, topo) {
  const tools = $("viewTools"); tools.replaceChildren();
  if (!state.viewer) state.viewer = makeViewer($("view"));
  state.viewer.fitted = false;
  const V = state.viewer;
  if (topo) {
    const which = el("select", { "aria-label": "Shape" }, [el("option", { value: "optimized", text: "Optimized shape" }), el("option", { value: "baseline", text: "Original shape" })]);
    tools.appendChild(el("label", {}, [document.createTextNode("Show "), which]));
    const draw = () => {
      if (which.value === "baseline") {
        const m = result.baselineMesh, pos = m.positions.flat();
        V.setMesh(pos, flat(m.triangles), new Array(pos.length).fill(0.72)); legend(0, 1, ""); $("legNote").textContent = "The original part, before any material was removed.";
      } else {
        const m = result.optimizedMesh, pos = m.positions.flat(), fc = A.fieldColors(m.fields.density, { min: 0, max: 1 });
        V.setMesh(pos, flat(m.triangles), fc.colors); legend(0, 1, ""); $("legNote").textContent = "Colour shows how much of the material around each point was kept: red is solid, blue is the edge of what was removed.";
      }
    };
    which.addEventListener("change", draw); draw(); return;
  }
  const m = result.mesh, pos = m.positions, fields = { stress: { label: "Stress (MPa)", v: m.fields.vonMisesStress.map((p) => p / 1e6), unit: "MPa" }, move: { label: "Movement (mm)", v: m.fields.displacement.map((d) => d * 1000), unit: "mm" } };
  const fieldSel = el("select", { "aria-label": "Colour by" }, [el("option", { value: "stress", text: fields.stress.label }), el("option", { value: "move", text: fields.move.label })]);
  const defl = el("input", { type: "checkbox", id: "deflected" }); const scale = el("input", { type: "range", min: "1", max: "500", value: "1", "aria-label": "Movement exaggeration" }); const scaleTxt = el("span", { text: "x1" });
  const yieldBox = el("input", { type: "checkbox", id: "capYield" });
  tools.appendChild(el("label", {}, [document.createTextNode("Colour by "), fieldSel]));
  tools.appendChild(el("label", {}, [defl, document.createTextNode("Show movement")]));
  tools.appendChild(el("label", {}, [document.createTextNode("Exaggeration "), scale, scaleTxt]));
  const ys = result.summary.yieldStrengthMpa;
  if (ys) tools.appendChild(el("label", {}, [yieldBox, document.createTextNode("Cap colours at yield (" + A.fmt(ys, 0) + " MPa)")]));
  const auto = A.autoScale(pos, m.deformedPositions, 0.05); scale.value = String(Math.min(500, Math.round(auto))); scaleTxt.textContent = "x" + scale.value;
  const draw = () => {
    const f = fields[fieldSel.value], lim = fieldSel.value === "stress" && ys && yieldBox.checked ? { min: 0, max: ys } : null, fc = A.fieldColors(f.v, lim);
    const p = defl.checked ? A.scaledPositions(pos, m.deformedPositions, Number(scale.value)) : pos.flat();
    V.setMesh(p, flat(m.triangles), fc.colors); legend(fc.min, fc.max, f.unit);
    $("legNote").textContent = (fieldSel.value === "stress" ? "Von Mises stress at the mesh nodes. Read it away from fixed faces and small loaded areas." : "How far each point moves under the load.") + (defl.checked ? " The shape is drawn exaggerated x" + scale.value + " so the movement is visible." : "");
  };
  [fieldSel, defl, scale, yieldBox].forEach((c) => c.addEventListener("input", () => { scaleTxt.textContent = "x" + scale.value; draw(); }));
  draw();
}

$("dl").addEventListener("click", () => {
  if (!state.result) return;
  const url = URL.createObjectURL(new Blob([JSON.stringify(state.result)], { type: "application/json" }));
  const a = el("a", { href: url, download: "analysis-result.json" }); document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 2000);
});

/* ---------------------------------------------------------------- start */
async function start() {
  const s = Auth.getSession(); show(!!s);
  if (!s) return;
  const r = await call("/fea/status", "GET");
  if (r.data && !r.data.available) { const b = $("toolsMissing"); b.style.display = "block"; b.textContent = "The analysis tools are not installed on this server yet (" + (r.data.missing || []).join(", ") + "). The page works, but a run will be refused until they are."; }
  else if (r.error) { const b = $("toolsMissing"); b.style.display = "block"; b.textContent = r.error; }
}
Auth.onChange((s) => { show(!!s); if (s) start(); });
start();
